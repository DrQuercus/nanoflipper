"""The 3D view: what the server reads of a run folder (the topology, the coordinates of a .gro file, the films of
the steps) and the routes that serve it."""
from __future__ import annotations

import struct
from pathlib import Path

import pytest

from conftest import run_until
from nanoflipper import jobscript, viewdata

MARTINI_TOP = """; a coarse-grained system: two lipids, ions, water
[ atomtypes ]
; name mass charge ptype c6 c12
Q5   72.0  0.000 A 0.0 0.0
N4a  72.0  0.000 A 0.0 0.0
C1   72.0  0.000 A 0.0 0.0
TQ5  36.0  0.000 A 0.0 0.0
W    72.0  0.000 A 0.0 0.0

[ moleculetype ]
POPE 1
[ atoms ]
; nr type resnr residue atom cgnr charge mass
1 Q5  1 POPE PO4 1 -1.0
2 N4a 1 POPE GL1 2
3 C1  1 POPE C1A 3 0.0 72.0
[ bonds ]
1 2 1 0.47 1250
[ constraints ]
2 3 1 0.37

[ moleculetype ]
NA 1
[ atoms ]
1 TQ5 1 NA NA 1 1.0

[ moleculetype ]
CL 1
[ atoms ]
1 TQ5 1 CL CL 1 -1.0

[ moleculetype ]
W 1
[ atoms ]
1 W 1 W W 1 0.0

[ system ]
test
[ molecules ]
POPE 3
NA 2
CL 1
W 4
"""


def gro(atoms: list[tuple[str, str]], box: float = 4.0, decimals: int = 3) -> str:
    """A .gro file of the given residues and atoms, laid on a line one nanometre apart."""
    width = decimals + 5
    lines = ["made for a test", f"{len(atoms):5d}"]
    for i, (residue, atom) in enumerate(atoms, 1):
        x = float(i)
        lines.append(f"{i:5d}{residue:<5}{atom:>5}{i:5d}{x:{width}.{decimals}f}{x + 0.5:{width}.{decimals}f}{x + 0.25:{width}.{decimals}f}")
    lines.append(f"{box:10.5f}{box:10.5f}{box:10.5f}")
    return "\n".join(lines) + "\n"


SYSTEM = [("POPE", "PO4"), ("POPE", "GL1"), ("POPE", "C1A")] * 3 + [("NA", "NA"), ("NA", "NA"), ("CL", "CL")] + [("W", "W")] * 4


def molstar_residues(text: str) -> list[tuple[str, int]]:
    """The residues Mol* 5.13 makes of a topology (its reader of the GROMACS format): the copies of a molecule of
    one residue are numbered from its number up, those of a molecule of several keep their numbers, and a new
    residue starts only where the number changes."""
    blocks: dict[str, list[tuple[int, str]]] = {}
    order: list[tuple[str, int]] = []
    section = current = ""
    for line in text.splitlines():
        if line.startswith("["):
            section = line.strip("[] ")
            continue
        words = line.split()
        if section == "moleculetype":
            current = words[0]
            blocks[current] = []
        elif section == "atoms":
            blocks[current].append((int(words[2]), words[3]))
        elif section == "molecules":
            order.append((words[0], int(words[1])))
    residues: list[tuple[str, int]] = []
    last = None
    for name, count in order:
        atoms = blocks[name]
        single = len({number for number, _ in atoms}) == 1
        for copy in range(count):
            for number, residue in atoms:
                number += copy if single else 0
                if number != last:
                    residues.append((residue, number))
                    last = number
    return residues


# ------------------------------------------------------------------ the topology
def test_a_topology_is_reduced_to_atoms_bonds_and_molecules():
    top = viewdata.reduce(MARTINI_TOP)
    assert (top.atoms, top.water_atoms, top.coarse) == (16, 4, True)
    assert top.molecules == [("POPE", 3), ("NA", 2), ("CL", 1), ("W", 4)]
    atoms = [line.split() for line in top.text.splitlines() if len(line.split()) == 8]
    assert len(atoms) == 6 and all(len(atom) == 8 for atom in atoms)
    # what a line leaves to its atom type (mass, charge) is taken from [ atomtypes ]
    pope = {atom[4]: atom for atom in atoms if atom[3] == "POPE"}
    assert pope["PO4"][6:] == ["-1.0", "72.0"] and pope["GL1"][6:] == ["0.000", "72.0"]
    # bonds and constraints both make bonds
    assert "[ bonds ]\n1 2 1\n2 3 1\n" in top.text
    assert top.text.rstrip().endswith("[ molecules ]\nPOPE 3\nNA 2\nCL 1\nW 4")

    dry = viewdata.reduce(MARTINI_TOP, water=False)
    assert (dry.atoms, dry.water_atoms) == (12, 0) and "W 4" not in dry.text and "\nW 1\n" not in dry.text


def test_rigid_water_gets_its_bonds_and_hydrogens_mean_all_atoms():
    text = """[ atomtypes ]
OW 8 15.9994 0.0 A 0 0
HW 1 1.008 0.0 A 0 0
[ moleculetype ]
SOL 2
[ atoms ]
1 OW 1 SOL OW 1 -0.834
2 HW 1 SOL HW1 1 0.417
3 HW 1 SOL HW2 1 0.417
[ settles ]
1 1 0.09572 0.15139
[ molecules ]
SOL 3
"""
    top = viewdata.reduce(text)
    assert top.coarse is False and top.atoms == top.water_atoms == 9
    assert "[ bonds ]\n1 2 1\n1 3 1\n" in top.text
    assert "1.008" in top.text                       # the mass of the atom type, on the eighth column


def test_unreadable_topologies_say_why():
    with pytest.raises(viewdata.TopologyError, match="no \\[ molecules \\]"):
        viewdata.reduce("[ moleculetype ]\nX 1\n[ atoms ]\n1 C 1 X C 1 0 12\n")
    with pytest.raises(viewdata.TopologyError, match="LIG, which the topology does not define"):
        viewdata.reduce("[ molecules ]\nLIG 1\n")
    with pytest.raises(viewdata.TopologyError, match="not a name and a count"):
        viewdata.reduce("[ moleculetype ]\nX 1\n[ atoms ]\n1 C 1 X C 1 0 12\n[ molecules ]\nX many\n")


def test_neighbouring_molecules_never_become_one_residue():
    # an ion after an ion, both numbered 1: Mol* would read one residue of two atoms
    top = viewdata.reduce(MARTINI_TOP)
    naive = ("[ moleculetype ]\nNA 1\n[ atoms ]\n1 NA 1 NA NA 1 1 23\n[ moleculetype ]\nCL 1\n[ atoms ]\n1 CL 1 CL CL 1 -1 35\n"
             "[ molecules ]\nNA 1\nCL 1\n")
    assert molstar_residues(naive) == [("NA", 1)] and molstar_residues(viewdata.reduce(naive).text) == [("NA", 1), ("CL", 2)]
    assert molstar_residues(top.text) == [("POPE", 1), ("POPE", 2), ("POPE", 3), ("NA", 1), ("NA", 2), ("CL", 1),
                                          ("W", 2), ("W", 3), ("W", 4), ("W", 5)]
    # a protein keeps the numbers of its topology; the ions before it end below its first number
    text = """[ moleculetype ]
NA 1
[ atoms ]
1 NA 5 NA NA 1 1 23
[ moleculetype ]
Protein 3
[ atoms ]
1 C 5 ALA CA 1 0 12
2 C 6 GLY CA 2 0 12
3 C 7 LYS CA 3 1 12
[ moleculetype ]
CL 1
[ atoms ]
1 CL 1 CL CL 1 -1 35
[ molecules ]
NA 5
Protein 2
CL 1
NA 1
Protein 1
"""
    top = viewdata.reduce(text)
    residues = molstar_residues(top.text)
    assert len(residues) == 5 + 2 * 3 + 1 + 1 + 3
    assert [number for name, number in residues if name in ("ALA", "GLY", "LYS")] == [5, 6, 7] * 3
    # a molecule named twice in [ molecules ] gets a moleculetype for each time, numbered apart
    assert "NA_2 1" in top.text and top.text.count("[ moleculetype ]") == 5
    assert top.text.rstrip().endswith("NA 5\nProtein 2\nCL 1\nNA_2 1\nProtein_2 1")


def test_includes_are_read_in_the_run_folder_only(tmp_path):
    run = tmp_path / "run"
    (run / "toppar").mkdir(parents=True)
    (run / "toppar" / "lipid.itp").write_text("[ moleculetype ]\nPOPE 1\n[ atoms ]\n1 Q5 1 POPE PO4 1 -1 72\n")
    (run / "toppar" / "posre.itp").write_text("[ position_restraints ]\n1 1 1000 1000 1000\n")
    (run / "topol.top").write_text("""#define LOCAL
#include "toppar/lipid.itp"
#ifdef POSRES
#include "toppar/missing.itp"
#else
; no restraints
#endif
#ifdef LOCAL
#include "toppar/posre.itp"
#endif
[ system ]
x
[ molecules ]
POPE 2
""")
    text = viewdata.flatten(run / "topol.top", run)
    assert "POPE 1" in text and "position_restraints" in text and "missing" not in text and "#" not in text
    assert viewdata.reduce(text).atoms == 2
    (run / "topol.top").write_text('#include "charmm36.ff/forcefield.itp"\n')
    with pytest.raises(viewdata.TopologyError, match="not in the run folder"):
        viewdata.flatten(run / "topol.top", run)
    (tmp_path / "secret.itp").write_text("[ moleculetype ]\n")
    (run / "topol.top").write_text('#include "../secret.itp"\n')
    with pytest.raises(viewdata.TopologyError, match="outside the run folder"):
        viewdata.flatten(run / "topol.top", run)


def test_the_topology_grompp_wrote_comes_first(tmp_path):
    run = tmp_path / "run"
    (run / "work").mkdir(parents=True)
    (run / "topol.top").write_text(MARTINI_TOP)
    assert viewdata.find_topology([run], ["topol.top"], run) == (run / "topol.top", "topology")
    (run / "work" / viewdata.PROCESSED).write_text(MARTINI_TOP)
    assert viewdata.find_topology([run], ["topol.top"], run) == (run / "work" / viewdata.PROCESSED, "grompp")
    assert viewdata.find_topology([tmp_path / "none"], ["topol.top"], tmp_path / "none") is None
    top = viewdata.read_topology(run / "topol.top", "topology", run, False)
    assert top.atoms == 12 and viewdata.read_topology(run / "topol.top", "topology", run, False) is top     # read once


def test_the_names_that_sort_molecules():
    names = viewdata.names()
    assert {"SOL", "W", "TIP3"} <= set(names["water"]) and {"NA", "Na+", "CLA"} <= set(names["ions"])
    assert {"CHL", "CHOL"} <= set(names["sterols"]) and {"LAL", "SPM"} <= set(names["lipids"])
    assert not set(names["lipids"]) & set(names["sterols"]) and "ACT" not in names["lipids"]


# ------------------------------------------------------------------ coordinates
def test_a_gro_file_becomes_one_dcd_frame(tmp_path):
    path = tmp_path / "system.gro"
    path.write_text(gro(SYSTEM))
    assert viewdata.gro_atoms(path) == 16
    xs, ys, zs = viewdata.read_gro(path)
    assert len(xs) == 16 and (xs[0], ys[0], zs[0]) == (10.0, 15.0, 12.5)          # nanometres to ångströms
    assert len(viewdata.read_gro(path, water=False)[0]) == 12
    data, atoms = viewdata.gro_frame(path, False)
    assert atoms == 12
    # DCD: a head of 84 bytes (CORD, one frame), a title, the number of atoms, then x, y and z
    assert struct.unpack("<i4si", data[:12]) == (84, b"CORD", 1)
    title_end = 4 + 84 + 4 + 4 + 4 + 80 + 4
    assert struct.unpack("<iii", data[title_end:title_end + 12]) == (4, 12, 4)
    start = title_end + 12
    size, = struct.unpack("<i", data[start:start + 4])
    x = struct.unpack(f"<{size // 4}f", data[start + 4:start + 4 + size])
    assert size == 48 and x[:3] == (10.0, 20.0, 30.0)
    assert len(data) == start + 3 * (8 + 48)
    # GROMACS can write more decimals: the width of the fields is read from the file
    precise = tmp_path / "precise.gro"
    precise.write_text(gro(SYSTEM[:2], decimals=4))
    assert list(viewdata.read_gro(precise)[1]) == [15.0, 25.0]
    short = tmp_path / "short.gro"
    short.write_text("\n".join(gro(SYSTEM).splitlines()[:5]) + "\n")
    with pytest.raises(ValueError, match="ends after 3 of its 16 atoms"):
        viewdata.read_gro(short)


def test_the_atoms_of_a_film_are_read_in_its_first_frame(tmp_path):
    film = tmp_path / "step.film.xtc"
    film.write_bytes(struct.pack(">ii", 1995, 12) + b"\0" * 80)
    assert viewdata.xtc_atoms(film) == 12
    film.write_bytes(b"not a trajectory")
    assert viewdata.xtc_atoms(film) is None and viewdata.xtc_atoms(tmp_path / "none.xtc") is None


# ------------------------------------------------------------------ the job
def test_films_centre_the_lipids_first_and_leave_no_scratch_file():
    body = jobscript.BODY
    index = body[body.index("nf_view_index() {"):body.index("nf_live() {")]
    lipids, protein, every = (index.index(f"%({name})s") for name in ("centre_lipids", "centre_protein", "centre_all"))
    assert lipids < protein < every
    selections = jobscript.view_selections()
    assert "name" in selections["centre_lipids"] and "not resname" in selections["centre_lipids"]
    assert "SOL" in selections["view_select"] and "not resname" in selections["view_select"]
    film = body[body.index("nf_film() {"):body.index("# nf_step NAME")]
    assert "rm -f view.atoms" in film and "$(" not in film.replace("$((", "")


# ------------------------------------------------------------------ the routes
def test_the_view_routes_serve_structures_films_and_the_topology(make_app, inputs):
    client = make_app()
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Membranes"})
    client.post("/api/projects/P1/simulations", json={"title": "Run", "input_dir": str(inputs), "queue": True})
    run_until(manager, "P1", "S1", ("completed", "failed"))
    base = "/api/projects/P1/simulations/S1/view"
    folder = Path(client.get("/api/projects/P1/simulations/S1").json()["folder"])

    # the fake grompp copies topol.top, which includes a file without molecules: no topology to draw with
    info = client.get(base).json()
    assert info["topology"]["source"] is None and "no [ molecules ]" in info["topology"]["note"]
    missing = client.get(f"{base}/topology")
    assert missing.status_code == 404 and "No topology to show this system with" in missing.json()["detail"]

    (folder / viewdata.PROCESSED).write_text(MARTINI_TOP)
    (folder / "step10_npt.gro").write_text(gro(SYSTEM))
    (folder / "step10_npt.live.xtc").write_bytes(struct.pack(">ii", 1995, 12))
    info = client.get(base).json()
    assert info["kind"] == "simulation" and info["status"] == "completed" and info["running"] == ""
    assert info["latest"] == "step10_npt.gro"
    labels = {item["path"]: (item["label"], item["kind"]) for item in info["structures"]}
    assert labels["conf.gro"] == ("Starting structure (conf.gro)", "input")
    assert labels["step10_npt.gro"] == ("step10_npt: end of the step", "step")
    assert [item["path"] for item in info["structures"]][:2] == ["conf.gro", "step1_em.gro"]
    assert next(item for item in info["structures"] if item["path"] == "step10_npt.gro")["atoms"] == 16
    films = {film["path"]: film for film in info["films"]}
    assert set(films) == {"step1_em.film.xtc", "step2_nvt.film.xtc", "step10_npt.film.xtc", "step10_npt.live.xtc"}
    assert films["step2_nvt.film.xtc"]["atoms"] == 12 and films["step2_nvt.film.xtc"]["model"] == "conf.gro"
    assert films["step10_npt.live.xtc"]["kind"] == "live" and films["step10_npt.live.xtc"]["running"] is False
    assert info["topology"] == {"source": "grompp", "note": "", "dry_atoms": 12, "atoms": 16, "coarse": True}
    assert "W" in info["names"]["water"] and "CHL" in info["names"]["sterols"]

    wet, dry = client.get(f"{base}/topology"), client.get(f"{base}/topology", params={"water": "false"})
    assert wet.status_code == dry.status_code == 200 and wet.headers["content-type"].startswith("text/plain")
    assert wet.text.rstrip().endswith("W 4") and "W 4" not in dry.text

    frame = client.get(f"{base}/frame", params={"path": "step10_npt.gro", "water": "false"})
    assert frame.status_code == 200 and frame.content[4:8] == b"CORD"
    assert struct.unpack("<iii", frame.content[184:196]) == (4, 12, 4)
    (folder / "other.gro").write_text(gro(SYSTEM[:5]))
    other = client.get(f"{base}/frame", params={"path": "other.gro"})
    assert other.status_code == 409 and "holds 5 atoms, the topology 16" in other.json()["detail"]
    assert client.get(f"{base}/frame", params={"path": "step1_em.gro"}).status_code == 400       # not a real .gro
    assert client.get(f"{base}/frame", params={"path": "topol.top"}).status_code == 400
    assert client.get(f"{base}/frame", params={"path": "../../secret.gro"}).status_code in (400, 404)
