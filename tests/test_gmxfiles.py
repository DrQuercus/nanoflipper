"""The readers of what GROMACS writes: energy files, logs, structures without water, .mdp options."""
from __future__ import annotations

import math
import struct
import subprocess
from pathlib import Path

import pytest

import edrfile
import toy_bilayer
from nanoflipper import gmxfiles
from nanoflipper.gmxfiles import EdrCache, EdrReader

TERMS = [("Potential", "kJ/mol"), ("Temperature", "K"), ("Box-X", "nm")]


def frames(count: int, start: int = 0) -> list[tuple[float, int, list[float]]]:
    return [(i * 2.0, i * 1000, [-1000.0 - i, 300.0 + (i % 5), 5.0]) for i in range(start, start + count)]


def read(path: Path) -> tuple[EdrReader, dict]:
    reader = EdrReader(path)
    reader.update()
    return reader, reader.describe()


@pytest.mark.parametrize("real", ["f", "d"], ids=["single precision", "double precision"])
@pytest.mark.parametrize("sums", [True, False], ids=["with averages", "without averages"])
def test_an_energy_file_is_read_frame_by_frame(tmp_path, real, sums):
    path = tmp_path / "md.edr"
    edrfile.write(path, TERMS, frames(7), real=real, sums=sums)
    reader, data = read(path)
    assert data["frames"] == 7 and data["times"] == [0.0, 2.0, 4.0, 6.0, 8.0, 10.0, 12.0] and data["last_step"] == 6000
    assert data["available"] == [{"name": n, "unit": u} for n, u in TERMS]
    potential, temperature, box = data["terms"]
    assert potential["values"] == [-1000.0 - i for i in range(7)] and potential["unit"] == "kJ/mol"
    assert temperature["last"] == 301.0 and temperature["mean"] == pytest.approx(sum(300 + i % 5 for i in range(7)) / 7)
    assert box["sd"] == 0.0 and reader.offset == path.stat().st_size
    assert [t["name"] for t in reader.describe(["Box-X"])["terms"]] == ["Box-X"]


def test_a_growing_file_is_read_from_where_the_reader_stopped(tmp_path):
    path = tmp_path / "md.edr"
    edrfile.write(path, TERMS, frames(3))
    reader, data = read(path)
    whole = edrfile.frame(6.0, 3000, [-1003.0, 303.0, 5.0])
    with open(path, "ab") as fh:
        fh.write(whole[:30])           # GROMACS is in the middle of writing a frame
    reader.update()
    assert reader.describe()["frames"] == 3
    with open(path, "ab") as fh:
        fh.write(whole[30:] + edrfile.frame(8.0, 4000, [-1004.0, 304.0, 5.0]))
    reader.update()
    data = reader.describe()
    assert data["frames"] == 5 and data["times"][-2:] == [6.0, 8.0] and reader.offset == path.stat().st_size


def test_a_run_continued_from_a_checkpoint_does_not_count_frames_twice(tmp_path):
    path = tmp_path / "md.edr"
    edrfile.write(path, TERMS, frames(10))
    reader, _ = read(path)
    # mdrun -cpi cuts the file back to the checkpoint (frame 6), then writes on from there
    edrfile.write(path, TERMS, frames(6))
    reader.update()
    assert reader.describe()["times"] == [0.0, 2.0, 4.0, 6.0, 8.0, 10.0]
    with open(path, "ab") as fh:
        fh.write(b"".join(edrfile.frame(t, step, values) for t, step, values in frames(4, start=6)))
    reader.update()
    data = reader.describe()
    assert data["times"] == [i * 2.0 for i in range(10)] and data["frames"] == 10
    # appended to a file that was not cut: the frames written again replace the ones read before
    reader2, _ = read(path)
    with open(path, "ab") as fh:
        fh.write(b"".join(edrfile.frame(t, step, values) for t, step, values in frames(3, start=8)))
    reader2.update()
    assert reader2.describe()["times"] == [i * 2.0 for i in range(11)]


def test_long_series_are_kept_as_block_averages(tmp_path, monkeypatch):
    monkeypatch.setattr(gmxfiles, "MAX_POINTS", 8)
    path = tmp_path / "md.edr"
    count = 103
    edrfile.write(path, [("Value", "")], [(float(i), i, [float(i)]) for i in range(count)])
    _, data = read(path)
    values, block = data["terms"][0]["values"], data["block"]
    assert block == 8 and len(values) == count // block and len(values) <= 16
    assert values == [sum(range(k * block, (k + 1) * block)) / block for k in range(count // block)]
    assert data["times"] == [float((k + 1) * block - 1) for k in range(count // block)]
    assert data["terms"][0]["mean"] == pytest.approx((count - 1) / 2) and data["terms"][0]["last"] == count - 1
    assert data["terms"][0]["sd"] == pytest.approx(math.sqrt((count * count - 1) / 12), rel=1e-6)


def test_data_blocks_after_the_energies_are_skipped(tmp_path):
    path = tmp_path / "md.edr"
    block_header = struct.pack(">ii", 7, 2) + struct.pack(">ii", 2, 3) + struct.pack(">ii", 0, 1)  # 3 doubles, 1 int
    blocks = struct.pack(">3d", 1.0, 2.0, 3.0) + struct.pack(">i", 42)
    path.write_bytes(edrfile.header(TERMS) + b"".join(
        edrfile.frame(t, step, values, nblocks=1, block_header=block_header, blocks=blocks) for t, step, values in frames(4)))
    _, data = read(path)
    assert data["frames"] == 4 and data["terms"][0]["values"] == [-1000.0, -1001.0, -1002.0, -1003.0]


def test_what_is_not_an_energy_file_is_said_so(tmp_path):
    path = tmp_path / "md.edr"
    path.write_bytes(b"this is not an energy file at all, only some text that is long enough")
    cache = EdrCache()
    assert "not an energy file" in cache.read(path)["error"]
    edrfile.write(path, TERMS, frames(2))
    with open(path, "ab") as fh:
        fh.write(b"\x01" * 64)
    assert "unexpected data" in cache.read(path)["error"]
    assert cache.read(tmp_path / "missing.edr") == {"frames": 0, "block": 1, "times": [], "terms": [], "available": []}


def test_the_cache_keeps_a_few_readers(tmp_path):
    cache = EdrCache(limit=2)
    for name in ("a", "b", "c"):
        edrfile.write(tmp_path / f"{name}.edr", TERMS, frames(2))
        assert cache.read(tmp_path / f"{name}.edr")["frames"] == 2
    assert len(cache._readers) == 2 and str(tmp_path / "a.edr") not in cache._readers


def test_the_log_tells_where_the_run_is(tmp_path):
    log = tmp_path / "md.log"
    assert gmxfiles.read_log(log) == {"step": None, "time_ps": None, "finished": False, "ns_per_day": None}
    log.write_text("Started mdrun on rank 0\n\n           Step           Time\n              0        0.00000\n\n"
                   "   Energies (kJ/mol)\n           Bond      Potential\n    1.6e+02   -1.2e+04\n\n"
                   "           Step           Time\n          25000       50.00000\n\n   Energies (kJ/mol)\n")
    assert gmxfiles.read_log(log) == {"step": 25000, "time_ps": 50.0, "finished": False, "ns_per_day": None}
    with open(log, "a") as fh:
        fh.write("                 (ns/day)    (hour/ns)\nPerformance:       87.531        0.274\nFinished mdrun on rank 0\n")
    done = gmxfiles.read_log(log)
    assert done["finished"] and done["ns_per_day"] == 87.531 and done["step"] == 25000


def test_water_is_left_out_of_a_structure(tmp_path):
    gro = ("Protein in water\n    5\n    1ALA     CA    1   1.000   1.000   1.000\n    2SOL     OW    2   2.000   2.000   2.000\n"
           "    2SOL    HW1    3   2.100   2.000   2.000\n    3W        W    4   3.000   3.000   3.000\n"
           "    4NA      NA    5   0.500   0.500   0.500\n   4.00000   4.00000   4.00000\n")
    dry = gmxfiles.without_water(gro, ".gro").splitlines()
    assert dry[1].strip() == "2" and [line[5:10].strip() for line in dry[2:-1]] == ["ALA", "NA"] and dry[-1] == gro.splitlines()[-1]
    assert gmxfiles.without_water("title\n    9\n broken\n", ".gro") == "title\n    9\n broken\n"
    pdb = ("CRYST1   40.000   40.000   40.000  90.00  90.00  90.00 P 1           1\n"
           "ATOM      1  CA  ALA A   1      10.000  10.000  10.000  1.00  0.00           C\n"
           "ATOM      2  OH2 TIP3W   2      20.000  20.000  20.000  1.00  0.00           O\n"
           "HETATM    3  O   HOH A   3      21.000  20.000  20.000  1.00  0.00           O\nEND\n")
    assert gmxfiles.without_water(pdb, ".pdb").splitlines() == [pdb.splitlines()[0], pdb.splitlines()[1], "END"]


def test_an_option_of_a_mdp_file_is_set_where_it_stands():
    text = "; production\nintegrator = md\nnsteps   = 500000 ; 1 ns\ndt = 0.002\nNSTEPS = 7\n"
    out = gmxfiles.set_mdp_option(text, "nsteps", "50000000")
    assert out.splitlines() == ["; production", "integrator = md", "nsteps                   = 50000000", "dt = 0.002"]
    assert gmxfiles.set_mdp_option("integrator = md\n", "nsteps", "10").splitlines()[-1] == "nsteps                   = 10"
    assert gmxfiles.set_mdp_option("ref-t = 300\n", "ref_t", "310").strip() == "ref_t                    = 310"


@pytest.mark.gromacs
def test_the_energies_read_are_the_ones_of_gmx_energy(tmp_path):
    folder = toy_bilayer.write(tmp_path / "bilayer", production_steps=3000)

    def gmx(*args: str, stdin: str = "") -> None:
        subprocess.run(["gmx", *args], cwd=folder, input=stdin, text=True, capture_output=True, check=True)

    gmx("grompp", "-f", "step1_em.mdp", "-c", "conf.gro", "-p", "topol.top", "-n", "index.ndx", "-o", "em.tpr")
    gmx("mdrun", "-deffnm", "em", "-ntmpi", "1", "-ntomp", "2")
    mdp = folder / "step3_npt.mdp"
    mdp.write_text(mdp.read_text().replace("continuation = yes", "continuation = no").replace("nstenergy = 1000", "nstenergy = 100"))
    gmx("grompp", "-f", "step3_npt.mdp", "-c", "em.gro", "-p", "topol.top", "-n", "index.ndx", "-o", "md.tpr", "-maxwarn", "1")
    gmx("mdrun", "-deffnm", "md", "-ntmpi", "1", "-ntomp", "2")
    names = ["Potential", "Temperature", "Pressure", "Box-X", "Box-Z", "Density"]
    gmx("energy", "-f", "md.edr", "-o", "reference.xvg", stdin="\n".join(names) + "\n\n")
    rows = [[float(x) for x in line.split()] for line in (folder / "reference.xvg").read_text().splitlines()
            if line and line[0] not in "#@"]
    _, data = read(folder / "md.edr")
    assert data["frames"] == len(rows) == 31 and data["times"] == [row[0] for row in rows]
    by_name = {term["name"]: term for term in data["terms"]}
    assert by_name["Box-X"]["unit"] == "nm" and by_name["Density"]["unit"] == "kg/m^3"
    # gmx energy writes its columns in the order of the file, whatever the order they were asked in
    order = [term["name"] for term in data["terms"] if term["name"] in names]
    for column, name in enumerate(order, 1):
        assert by_name[name]["values"] == pytest.approx([row[column] for row in rows], rel=2e-6), name
    assert gmxfiles.read_log(folder / "md.log")["step"] == 3000 and gmxfiles.read_log(folder / "md.log")["ns_per_day"] > 0
