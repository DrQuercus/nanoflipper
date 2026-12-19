"""All-atom scenes: what is kept of a structure, how molecules are placed, what the recipe gives, and whole builds."""
from __future__ import annotations

import importlib.util
import io
import json
import runpy
import shutil
import subprocess
import tarfile
import urllib.error
from pathlib import Path

import pytest

from conftest import make_config, new_simulation, run_until
from nanoflipper import builder, cli, jobscript, structures
from nanoflipper.builder import BuilderSettings, RecipeError
from nanoflipper.config import ConfigError, parse_config
from nanoflipper.manager import Manager, ManagerError
from test_agent import call

VILLIN = Path(__file__).parent / "data" / "1vii.pdb"
HELPERS = Path(builder.__file__).parent / "helpers"
AMBER = {"ambertools": True, "amber_python": "amber-python"}


def helper(name: str):
    spec = importlib.util.spec_from_file_location(name, HELPERS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def atom(serial: int, name: str, resname: str, chain: str, resid: int, xyz: tuple[float, float, float], record: str = "ATOM", element: str = "") -> str:
    field = f" {name:<3}" if len(name) < 4 else name
    return (f"{record:<6}{serial:>5} {field} {resname:>3} {chain}{resid:>4}    {xyz[0]:8.3f}{xyz[1]:8.3f}{xyz[2]:8.3f}  1.00  0.00"
            f"          {element or name[0]:>2}")


def residue(serial: int, resname: str, chain: str, resid: int, x: float, extra: tuple[tuple[str, tuple[float, float, float]], ...] = ()) -> list[str]:
    """A residue whose backbone runs along x: N, CA, C, O, then what the test adds, 3.8 Å from the next one."""
    atoms = [("N", (x, 0, 0)), ("CA", (x + 1.4, 0.5, 0)), ("C", (x + 2.5, 0, 0)), ("O", (x + 2.6, -1.2, 0)), *extra]
    return [atom(serial + i, name, resname, chain, resid, xyz) for i, (name, xyz) in enumerate(atoms)]


def peptide() -> str:
    """Two chains with what real files hold: hydrogens, water, a ligand, a second conformation, a missing stretch,
    a disulfide bridge, residue and atom names of other force fields."""
    lines = ["HEADER    TEST", "MODEL        1"]
    lines += residue(1, "CYS", "A", 1, 0.0, (("CB", (1.5, 2.0, 0)), ("SG", (1.5, 3.8, 0)), ("HG", (1.5, 4.9, 0)), ("H", (0, -1, 0))))
    lines += residue(10, "MSE", "A", 2, 3.7, (("CB", (5.2, 2.0, 0)), ("SE", (5.2, 3.0, 1.0))))
    lines[-1] = lines[-1].replace("ATOM  ", "HETATM")
    lines += residue(20, "ILE", "A", 3, 7.4, (("CB", (8.9, 2.0, 0)), ("CD", (8.9, 3.0, 1.0)), ("XX", (9.9, 3.0, 1.0))))
    lines += residue(30, "HSD", "A", 9, 30.0)                                          # residues 4 to 8 are missing
    lines += residue(40, "CYS", "A", 10, 33.7, (("CB", (1.5, 2.0, 2.0)), ("SG", (1.5, 3.8, 2.0)), ("OT1", (36.3, -1.2, 0)), ("OT2", (36.9, 1.0, 0))))
    lines.append(atom(50, "CA", "ALA", "A", 11, (40.0, 0.5, 0)))                       # a residue without its backbone
    lines += residue(60, "LYS", "B", 1, 0.0, (("CB", (1.5, 2.0, 30.0)),))
    lines[-5:] = [line[:46] + f"{30.0:8.3f}" + line[54:] for line in lines[-5:]]
    lines.append(atom(70, "CA", "GLY", "B", 2, (5.1, 0.5, 30.0)).replace(" CA  GLY", " CA BGLY"))   # another conformation
    lines += [atom(80, "O", "HOH", "A", 101, (15, 15, 15), "HETATM"), atom(81, "PG", "ATP", "A", 201, (17, 15, 15), "HETATM"), "ENDMDL",
              "MODEL        2", atom(1, "N", "ALA", "A", 1, (50, 50, 50)), "ENDMDL"]
    return "\n".join(lines) + "\n"


def scene_settings(**more) -> BuilderSettings:
    return BuilderSettings(ambertools=True, **more)


SCENE = builder.BUILDERS["all_atom_scene"]


# ---------------------------------------------------------------- structures
def test_a_molecule_is_prepared_for_tleap():
    molecule = structures.prepare_molecule(peptide())
    report = molecule.report
    assert report["chains"] == {"A": 5, "B": 1} and report["segments"] == 3 and report["residues"] == 6
    assert report["gaps"] == [{"chain": "A", "after": "3", "before": "9"}]
    assert report["disulfides"] == [["A 1", "A 10"]] and report["hydrogens_removed"] == 2
    assert report["removed"] == {"ATP": 1, "HOH": 1} and report["residues_removed"] == 1 and report["atoms_removed"] == 1
    assert report["charge"] == 1          # the lysine; the bridged cysteines and the histidine are neutral
    text = molecule.text()
    names = [(line[17:20], line[12:16].strip()) for line in text.splitlines() if line.startswith("ATOM")]
    assert ("CYX", "SG") in names and ("CYS", "SG") not in names and not any(name.startswith("H") for _, name in names)
    assert ("MET", "SD") in names and ("ILE", "CD1") in names and ("HID", "CA") in names and ("ILE", "XX") not in names
    assert ("CYX", "OXT") in names and ("CYX", "O") in names and ("GLY", "CA") not in names
    assert text.count("TER") == 3 and "HOH" not in text and "MSE" not in text
    assert structures.prepare_molecule(text).report["atoms"] == report["atoms"]       # what was prepared stays as it is
    # the middle of the atoms that are kept, and how far they reach from it
    kept = molecule.atoms
    assert report["center_nm"][2] == pytest.approx(sum(a.z for a in kept) / len(kept) / 10, abs=1e-3)
    assert report["radius_nm"] >= report["size_nm"][0] / 2 - 0.01


def test_a_structure_that_cannot_be_prepared_says_why():
    with pytest.raises(RecipeError, match="No protein"):
        structures.prepare_molecule("HETATM    1  O   HOH A   1      15.000  15.000  15.000  1.00  0.00           O\n")
    trace = "\n".join(atom(i, "CA", "ALA", "A", i, (3.8 * i, 0, 0)) for i in range(1, 6))
    with pytest.raises(RecipeError, match="only alpha carbons"):
        structures.prepare_molecule(trace)
    assert structures.clean_pdb(trace)[1]["residues"] == 5                             # the other builders take it as it is


def test_rotations_are_about_the_axes_of_the_scene_in_order():
    assert structures.quaternion([0, 0, 0, 2]) == (0, 0, 0, 1)
    assert structures.quaternion([0, 0, 0, -1]) == (0, 0, 0, 1)                        # one rotation, one way to write it
    for bad in ([0, 0, 0, 0], [1, 0, 0], "x", [1, 0, 0, float("nan")], [True, 0, 0, 1]):
        with pytest.raises(RecipeError):
            structures.quaternion(bad)
    with pytest.raises(RecipeError):
        structures.quaternion_from_degrees([90, 0])

    def turned(degrees, vector):
        r = structures.rotation_matrix(structures.quaternion_from_degrees(degrees))
        return [round(sum(r[i][j] * vector[j] for j in range(3)), 6) for i in range(3)]

    assert turned([90, 0, 0], [0, 1, 0]) == [0, 0, 1]
    assert turned([0, 0, 90], [1, 0, 0]) == [0, 1, 0]
    assert turned([90, 0, 90], [0, 1, 0]) == [0, 0, 1]                                 # about x first: y goes to z, which z leaves alone
    assert turned([0, 90, 90], [0, 0, 1]) == [0, 1, 0]                                 # about y first: z goes to x, then to y


def test_placing_turns_a_molecule_about_its_middle_and_moves_it():
    molecule = structures.prepare_molecule(VILLIN.read_text())
    cx, cy, cz = molecule.center
    placed = structures.place(molecule, [1.0, 2.0, 3.0], structures.quaternion_from_degrees([0, 0, 90]))
    before, after = molecule.atoms, [a for segment in placed for res in segment for a in res]
    assert len(after) == len(before) == 295
    for a, b in zip(before[:20], after[:20]):
        assert b.x == pytest.approx(-(a.y - cy) + 10) and b.y == pytest.approx((a.x - cx) + 20) and b.z == pytest.approx(a.z - cz + 30)
    middle = [sum(getattr(a, axis) for a in after) / len(after) for axis in "xyz"]
    assert middle == pytest.approx([10, 20, 30], abs=0.01)


def test_a_scene_is_assembled_as_one_file_tleap_can_read():
    molecule = structures.prepare_molecule(peptide())
    here = structures.place(molecule, molecule.report["center_nm"], (0, 0, 0, 1))
    there = structures.place(molecule, [c + 6 for c in molecule.report["center_nm"]], structures.quaternion_from_degrees([0, 0, 30]))
    text, summary = structures.assemble([("first", here), ("second", there)])
    lines = [line for line in text.splitlines() if line.startswith("ATOM")]
    assert summary["atoms"] == len(lines) == 2 * molecule.report["atoms"] and summary["segments"] == 6 and text.count("TER") == 6
    assert sorted({line[21] for line in lines}) == list("ABCDEF")                       # a letter for each continuous chain
    assert [int(line[22:26]) for line in lines if line[12:16] == " CA "] == list(range(1, 13))     # numbered as tleap counts them
    assert summary["bonds"] == [[1, 5], [7, 11]] and summary["charge"] == 2 and summary["residues"] == 12
    assert summary["high_nm"][0] > summary["low_nm"][0] and summary["radius_xy_nm"] > 3
    with pytest.raises(RecipeError, match="first and second are on top of each other"):
        structures.assemble([("first", here), ("second", structures.place(molecule, [c + 0.05 for c in molecule.report["center_nm"]], (0, 0, 0, 1)))])
    assert structures.assemble([]) == ("", {"atoms": 0, "residues": 0, "segments": 0, "bonds": []})


def test_a_structure_is_downloaded_from_a_public_database():
    asked = []

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def opener(request, timeout):
        asked.append(request.full_url)
        if "1bad" in request.full_url.lower():
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)
        if "9net" in request.full_url.lower():
            raise urllib.error.URLError("no route to host")
        return Response(b"ATOM      1  N   ALA A   1      10.000  10.000  10.000\n")

    assert structures.fetch("rcsb", "1vii", opener).startswith("ATOM")
    assert structures.fetch("OPM", " 1PY6 ", opener).startswith("ATOM")
    assert asked == ["https://files.rcsb.org/download/1VII.pdb", "https://opm-assets.storage.googleapis.com/pdb/1py6.pdb"]
    with pytest.raises(RecipeError, match="1BAD is not in OPM.*membrane proteins only"):
        structures.fetch("opm", "1bad", opener)
    with pytest.raises(RecipeError, match="could not reach the Protein Data Bank.*give it instead"):
        structures.fetch("rcsb", "9net", opener)
    for source, code in [("pdbe", "1vii"), ("rcsb", "vii1"), ("rcsb", "1vii/../x"), ("rcsb", ""), ("rcsb", "1v i")]:
        with pytest.raises(RecipeError):
            structures.fetch(source, code, opener)
    assert len(asked) == 4                                                              # nothing is asked for a code that is not one


# -------------------------------------------------------------------- recipe
def scene(recipe: dict, given: dict | None = None, **more):
    return SCENE.prepare(recipe, scene_settings(**more), {"villin": VILLIN.read_text()} if given is None else given)


def test_a_scene_recipe_is_completed_and_checked():
    with pytest.raises(RecipeError, match="ambertools = true"):
        SCENE.prepare({"objects": []}, BuilderSettings(), {})
    assert SCENE.describe(BuilderSettings())["available"] is False and SCENE.describe(scene_settings())["structure"] == "scene"
    clean, files, report = scene({"objects": [{"structure": "villin"}, {"structure": "villin", "name": "below", "position": [0, 0, 1.0],
                                                                        "rotation_deg": [180, 0, 0]}]})
    first, second = clean["objects"]
    assert first == {"structure": "villin", "name": "villin", "position": report["structures"]["villin"]["center_nm"], "rotation": [0, 0, 0, 1]}
    assert second["name"] == "below" and second["rotation"] == [1, 0, 0, 0]
    assert clean["membrane"] is True and clean["lipids_upper"] == clean["lipids_lower"] == [{"name": "POPC", "ratio": 1.0}]
    assert clean["force_field"] == "ff14SB" and clean["water"] == "tip3p" and clean["temperature"] == 303.15
    assert set(files) == {"input/villin.pdb", "solute.pdb", "leap.in", "leap_molecules.in", "amber_to_gromacs.py", "amber_salt.py", "packing_contacts.py", "probe.mdp"}
    assert files["solute.pdb"].count("TER") == 2 and report["atoms"] == 590 and report["charge"] == 4
    assert json.loads(json.dumps(clean)) == clean                                       # it is stored as JSON
    same = scene({"objects": [{"structure": "villin"}, {"structure": "villin", "position": [0, 0, 1.0]}]})[0]["objects"]
    assert [o["name"] for o in same] == ["villin", "villin (2)"]                        # two objects are told apart
    for recipe, given, message in [
        ({"objects": [{"structure": "other"}]}, None, "structure 'other' is not one of the structures given"),
        ({"objects": [{"structure": "villin", "scale": 2}]}, None, "unknown key"),
        ({"objects": [{"structure": "villin", "rotation": [0, 0, 0, 1], "rotation_deg": [0, 0, 0]}]}, None, "not both"),
        ({"objects": [{"structure": "villin", "position": [0, 0]}]}, None, "position is"),
        ({"objects": [{"structure": "villin", "position": [0, 0, 1e9]}]}, None, "position is"),
        ({"objects": ["villin"]}, None, "is an object"),
        ({"objects": []}, None, "No object places the structure"),
        ({"objects": [], "membrane": False}, {}, "An empty scene"),
        ({"objects": []}, {}, "A bilayer alone needs a size"),
        ({"objects": [], "box_x": 6}, {}, "go together"),
        ({"objects": [{"structure": "villin"}], "box_x": 3, "box_y": 3}, None, "the box needs at least"),
        ({"objects": [{"structure": "villin"}], "lipids_upper": [{"name": "XYPC", "ratio": 1}]}, None, "not a lipid this builder places"),
        ({"objects": [{"structure": "villin"}], "lipids_upper": []}, None, "at least one lipid"),
        ({"objects": [{"structure": "villin"}], "water": "spc"}, None, "water"),
        ({"objects": [{"structure": "v"}]}, {"v": "nothing"}, "Structure v: No protein"),
        ({"objects": [{"structure": "a b"}]}, {"a b": VILLIN.read_text()}, "Structure name"),
        ({"objects": [{"structure": "villin"}, {"structure": "villin"}]}, None, "on top of each other"),
    ]:
        with pytest.raises(RecipeError, match=message):
            scene(recipe, given)
    with pytest.raises(RecipeError, match="at most"):
        scene({"objects": [{"structure": "villin"}] * (builder.MAX_OBJECTS + 1)})


def test_the_box_of_a_scene_follows_the_molecules_or_is_given():
    report = structures.prepare_molecule(VILLIN.read_text()).report
    size = report["size_nm"]
    here = {"structure": "villin", "position": [0, 0, 0]}
    # with a bilayer: square in x and y around the farthest atom, water above the leaflets or the molecule
    scene_ = scene({"objects": [here], "box_margin": 2.0, "water_thickness": 1.5})[0]["scene"]
    assert scene_["fixed"] is False and scene_["box_nm"][0] == scene_["box_nm"][1]
    assert 2 * 2.0 + size[0] * 0.9 < scene_["box_nm"][0] < 2 * 2.0 + 2 * (report["radius_nm"] + builder.HYDROGEN_NM) + 0.01
    assert scene_["box_nm"][2] == pytest.approx(2 * (builder.LEAFLET_NM + 1.5), abs=0.01)
    high = scene({"objects": [{"structure": "villin", "position": [0, 0, 6]}], "water_thickness": 1.5})[0]["scene"]
    assert high["box_nm"][2] == pytest.approx(high["high_nm"][2] + 1.5 + builder.LEAFLET_NM + 1.5, abs=0.01)
    given = scene({"objects": [here], "box_x": 7, "box_y": 6})[0]["scene"]
    assert given["fixed"] is True and given["box_nm"][:2] == [7, 6]
    alone = scene({"objects": [], "box_x": 6, "box_y": 5, "water_thickness": 2}, {})[0]["scene"]
    assert alone == {"atoms": 0, "residues": 0, "segments": 0, "bonds": [], "charge": 0, "small_atoms": 0, "box_nm": [6, 5, 8.6], "fixed": True,
                     "ligands": []}
    # in water: a cube around the longest side, which tleap is asked larger since its water settles
    water = scene({"objects": [here], "membrane": False, "box_margin": 1.5, "water_thickness": 1.5, "salt": 0.15})[0]["scene"]
    side = max(size) + 3.0
    assert water["box_nm"] == [pytest.approx(side, abs=0.02)] * 3
    assert water["salt_pairs"] == round(0.15 * 0.6022 * (side ** 3 - 295 * 0.017))
    for i in range(3):
        assert water["buffer"][i] == pytest.approx((side / builder.TLEAP_SHRINK - size[i] - builder.TLEAP_PAD) / 2 * 10, abs=0.2)
    flat = scene({"objects": [here], "membrane": False, "box_x": 9, "box_y": 5, "water_thickness": 1.0, "salt": 0})[0]["scene"]
    assert flat["box_nm"] == [9, 5, pytest.approx(size[2] + 2, abs=0.02)] and flat["salt_pairs"] == 0


def test_the_inputs_of_tleap_follow_the_scene():
    bridged = peptide()
    clean, files, report = scene({"objects": [{"structure": "p"}], "force_field": "ff19SB", "water": "opc", "cation": "K+"}, {"p": bridged})
    assert report["bonds"] == [[1, 5]]
    assert files["leap_molecules.in"].splitlines() == [
        "source leaprc.protein.ff19SB", "source leaprc.lipid21", "source leaprc.water.opc", "sys = loadpdb ../solute.pdb",
        "bond sys.1.SG sys.5.SG", "savepdb sys molecules.pdb", "quit"]
    assert files["leap.in"].splitlines()[3:] == [
        "sys = loadpdb packed.pdb", "bond sys.1.SG sys.5.SG", "setBox sys vdw", "addionsrand sys K+ 0", "addionsrand sys Cl- 0",
        "source salt.in", "saveamberparm sys system.prmtop system.inpcrd", "quit"]
    unsalted = scene({"objects": [{"structure": "p"}], "salt": 0}, {"p": bridged})[1]
    assert "source salt.in" not in unsalted["leap.in"] and "amber_salt.py" not in unsalted
    water = scene({"objects": [{"structure": "p"}], "membrane": False}, {"p": bridged})
    lines = water[1]["leap.in"].splitlines()
    pairs = water[0]["scene"]["salt_pairs"]
    assert lines[3] == "sys = loadpdb ../solute.pdb" and lines[4] == "bond sys.1.SG sys.5.SG" and lines[5].startswith("solvatebox sys TIP3PBOX { ")
    assert lines[6:] == ["addionsrand sys Na+ 0", "addionsrand sys Cl- 0", f"addionsrand sys Na+ {pairs}", f"addionsrand sys Cl- {pairs}",
                         "saveamberparm sys system.prmtop system.inpcrd", "quit"]
    assert "leap_molecules.in" not in water[1] and "lipids_upper" in water[0] and water[0]["lipids_upper"] == []


def test_the_protocol_of_a_scene_lets_the_restraints_go():
    membrane = SCENE.protocol(scene({"objects": [{"structure": "villin"}], "equilibration_ps": 400, "production_ns": 2, "temperature": 310})[0])
    assert list(membrane) == ["step1_minimization.mdp", *[f"step{i}_equilibration.mdp" for i in range(2, 8)], "step8_production.mdp"]

    def options(text: str) -> dict[str, str]:
        return {key.strip(): value.strip() for key, _, value in (line.partition("=") for line in text.splitlines() if "=" in line)}

    steps = [options(text) for text in membrane.values()]
    assert steps[0]["define"] == steps[1]["define"] == "-DPOSRES -DPOSRES_FC_BB=4000.0 -DPOSRES_FC_SC=2000.0 -DPOSRES_FC_LIPID=1000.0"
    assert steps[6]["define"] == "-DPOSRES -DPOSRES_FC_BB=50.0 -DPOSRES_FC_SC=0.0 -DPOSRES_FC_LIPID=0.0" and "define" not in steps[7]
    assert [s["dt"] for s in steps[1:]] == ["0.001"] * 3 + ["0.002"] * 4
    assert [int(s["nsteps"]) for s in steps[1:]] == [100000] * 3 + [200000] * 3 + [1000000]
    assert [s["pcoupl"] for s in steps[1:]] == ["no", "no"] + ["c-rescale"] * 5 and steps[3]["pcoupltype"] == "semiisotropic"
    assert steps[1]["gen-vel"] == "yes" and steps[2]["continuation"] == "yes" and steps[3]["refcoord-scaling"] == "com"
    assert "refcoord-scaling" not in steps[7] and steps[7]["tc-grps"] == "Protein Membrane Solvent" and steps[7]["ref-t"] == "310 310 310"
    assert steps[7]["coulombtype"] == "PME" and steps[7]["rvdw"] == "1.0" and steps[7]["constraints"] == "h-bonds"
    water = [options(text) for text in SCENE.protocol(scene({"objects": [{"structure": "villin"}], "membrane": False})[0]).values()]
    assert len(water) == 5 and water[4]["tc-grps"] == "Protein Solvent" and water[2]["pcoupltype"] == "isotropic"
    assert water[1]["define"].endswith("-DPOSRES_FC_LIPID=0.0") and water[1]["pcoupl"] == "no"
    alone = SCENE.protocol(scene({"objects": [], "box_x": 6, "box_y": 6}, {})[0])
    assert options(alone["step8_production.mdp"])["tc-grps"] == "Membrane Solvent"


def test_the_script_of_a_scene_is_valid_bash_and_asks_the_tools_what_the_recipe_says(tmp_path):
    settings = scene_settings(packmol_memgen_options="--nloop 50", amber_python="amber.python")
    recipe = {"objects": [{"structure": "villin", "position": [0, 0, 0]}], "lipids_upper": [{"name": "POPC", "ratio": 3}, {"name": "CHL1", "ratio": 1}],
              "lipids_lower": [{"name": "POPE", "ratio": 2}], "box_margin": 1.2, "water_thickness": 2}
    clean = SCENE.prepare(recipe, settings, {"villin": VILLIN.read_text()})[0]
    assert [s["name"] for s in SCENE.stages(clean)] == ["molecules", "membrane", "topology", "convert", "check"]
    assert "POPC 3 : CHL1 1" in SCENE.stages(clean)[1]["title"] and "ff14SB, Lipid21, TIP3P" in SCENE.stages(clean)[2]["title"]
    script = SCENE.script(clean, settings, "gmx")
    # packmol-memgen reads the lower leaflet first
    assert ("packmol-memgen --pdb molecules.pdb --preoriented --notprotonate --nottrim --lipids POPE//POPC:CHL1 --ratio 2//3:1 --dist_wat 20 "
            "--dist 12 --nocounter --nloop 20 --nloop_all 100 --fflip lipid21 --overwrite --noprogress --output packed.pdb "
            '--packmol "$NF_PACKMOL" ${NF_PACKMOL_CPUS[@]+"${NF_PACKMOL_CPUS[@]}"} --nloop 50') in script     # what the administrator adds comes last, and wins
    # the threads only for a version that knows the option (AmberTools 25 does not)
    assert 'packmol-memgen --help > packmol-memgen.help 2>&1 || true\n  if grep -q -e "--cpus" packmol-memgen.help; then NF_PACKMOL_CPUS=(--cpus "$NF_THREADS"); fi' in script
    assert "amber.python ../amber_salt.py packed.pdb 0.15 Na+ Cl- > salt.in" in script and "amber.python ../amber_to_gromacs.py system.prmtop system.inpcrd 0" in script
    given = SCENE.prepare({**recipe, "box_x": 8, "box_y": 7}, settings, {"villin": VILLIN.read_text()})[0]
    assert f"--dims 80 70 {given['scene']['box_nm'][2] * 10:g} --nocounter" in SCENE.script(given, settings, "gmx")
    alone = SCENE.prepare({"objects": [], "box_x": 6, "box_y": 5, "salt": 0}, settings, {})[0]
    lonely = SCENE.script(alone, settings, "gmx")
    assert "packmol-memgen --lipids POPC//POPC --ratio 1//1 --dist_wat 17.5 --dims 60 50 0 --nocounter" in lonely
    assert "--pdb" not in lonely and "stage_molecules" not in lonely and "amber_salt.py" not in lonely
    assert [s["name"] for s in SCENE.stages(alone)] == ["membrane", "topology", "convert", "check"]
    water = SCENE.prepare({**recipe, "membrane": False}, settings, {"villin": VILLIN.read_text()})[0]
    assert [s["name"] for s in SCENE.stages(water)] == ["topology", "convert", "check"] and "packmol-memgen" not in SCENE.script(water, settings, "gmx")
    for recipe_ in (clean, given, alone, water):
        sim = {"uid": "S1", "project_uid": "P1", "spec": {"kind": "build", "steps": SCENE.stages(recipe_)}}
        lane = make_config(tmp_path).lanes[0]
        text = jobscript.render_build(sim, tmp_path, lane, {"num_cpus": 2}, SCENE.script(recipe_, settings, lane.gmx), setup=SCENE.setup(settings))
        path = tmp_path / "job.sh"
        path.write_text(text)
        assert subprocess.run(["bash", "-n", str(path)], capture_output=True).returncode == 0
        assert "$(" not in text and "`" not in text                                    # a command substitution can run the traps of the job


def test_the_tools_of_a_scene_come_from_their_own_part_of_the_configuration():
    config = parse_config({"builder": {"ambertools": True, "amber_registry": ["ambertools"], "registry": ["insane"], "setup": "export A=1",
                                       "amber_setup": "export AMBERHOME=/opt/amber\nexport PATH=$AMBERHOME/bin:$PATH", "tleap": "tleap",
                                       "packmol_memgen": "packmol-memgen", "packmol_memgen_options": "--nloop 30", "amber_python": "python3",
                                       "amber_lipids": ["POPC", "POPE"], "fetch": False}})
    settings = config.builder
    assert settings.ambertools and not settings.fetch and settings.amber_lipids == ["POPC", "POPE"]
    assert SCENE.registry(settings) == ["insane", "ambertools"] and builder.BUILDERS["martini_membrane"].registry(settings) == ["insane"]
    assert SCENE.setup(settings) == "export A=1\nexport AMBERHOME=/opt/amber\nexport PATH=$AMBERHOME/bin:$PATH"
    assert builder.BUILDERS["protein_in_water"].setup(settings) == "export A=1"
    assert [f["choices"] for f in SCENE.fields(settings) if f["name"] == "lipids_upper"] == [["POPC", "POPE"]]
    for bad in ({"ambertools": "yes"}, {"fetch": 1}, {"amber_registry": "ambertools"}, {"amber_setup": ["x"]}, {"tleap": "a\nb"}, {"amber": True}):
        with pytest.raises(ConfigError):
            parse_config({"builder": bad})


# ------------------------------------------------------ what runs in the job
def test_the_salt_is_counted_from_the_water_of_the_packed_system(tmp_path):
    salt = helper("amber_salt")
    water = [f"ATOM  {i:>5}  {name} WAT  {i // 3:>4}       2.000   2.000   2.000" for i in range(3 * 1110) for name in [("O  ", "H1 ", "H2 ")[i % 3]]]
    assert salt.pairs([*water, "ATOM      1  O   ALA A   1       0.000   0.000   0.000", "TER", "END"], 0.15) == (1110, 3)
    assert salt.pairs(water, 0.0) == (1110, 0) and salt.pairs([], 0.15) == (0, 0)
    packed = tmp_path / "packed.pdb"
    packed.write_text("\n".join(water) + "\n")
    out = subprocess.run(["python3", str(HELPERS / "amber_salt.py"), str(packed), "0.5", "K+", "Cl-"], capture_output=True, text=True)
    assert out.returncode == 0 and out.stdout.splitlines()[1:] == ["addionsrand sys K+ 10", "addionsrand sys Cl- 10"]


def test_restraints_and_index_groups_are_added_to_what_parmed_writes():
    convert = helper("amber_to_gromacs")
    top = """[ defaults ]
1 2 yes 0.5 0.8333

[ atomtypes ]
N N 7 14.01 0.0 A 0.325 0.711

[ moleculetype ]
system1 3

[ atoms ]
;   nr  type  resnr residue  atom   cgnr    charge       mass
     1    N3      1    MET      N      1   0.1592  14.010000   ; qtot 0.159200
     2     H      1    MET     H1      2   0.1984   1.008000
     3    CX      1    MET     CA      3   0.0221  12.010000
     4    2C      1    MET     CB      4   0.0865  12.010000
     5     C      1    MET      C      5   0.6123  12.010000
     6     O      1    MET      O      6  -0.5713  16.000000

[ bonds ]
1 2 1 0.101 363171.2

[ moleculetype ]
system2 3

[ atoms ]
     1    cD      1     PA    C12      1  -0.0  12.010000
     2    pA      2     PC    P31      2   1.1  30.970000

[ moleculetype ]
CHL 3

[ atoms ]
     1    oH      1    CHL     O1      1  -0.6  16.000000

[ moleculetype ]
WAT 3

[ atoms ]
     1    OW      1    WAT      O      1  -0.834  16.000000

[ settles ]
1 1 0.09572 0.15139

[ system ]
Generic title

[ molecules ]
system1 1
system2 40
CHL 10
WAT 5000
"""
    text, counts = convert.restraints(top)
    assert counts == {"backbone": 4, "side chains": 1, "lipids": 2, "small molecules": 0}
    protein, lipid, sterol, water = text.split("[ moleculetype ]")[1:]
    assert "#define POSRES_FC_BB 1000.0" in text.split("[ moleculetype ]")[0] and "[ atomtypes ]" in text.split("[ moleculetype ]")[0]
    assert ("#ifdef POSRES\n[ position_restraints ]\n; atom type fx fy fz\n     1 1 POSRES_FC_BB POSRES_FC_BB POSRES_FC_BB\n"
            "     3 1 POSRES_FC_BB POSRES_FC_BB POSRES_FC_BB\n     4 1 POSRES_FC_SC POSRES_FC_SC POSRES_FC_SC\n") in protein
    assert "     2 1 " not in protein and protein.index("[ bonds ]") < protein.index("[ position_restraints ]")
    assert "     2 1 0.0 0.0 POSRES_FC_LIPID\n#endif" in lipid and "     1 1 0.0 0.0 POSRES_FC_LIPID" in sterol
    assert "position_restraints" not in water and water.rstrip().endswith("WAT 5000") and "[ settles ]" in water
    found = convert.groups(["MET", "MET", "PA", "PC", "OL", "CHL", "WAT", "WAT", "Na+", "Cl-"])
    assert found == {"System": list(range(1, 11)), "Protein": [1, 2], "Membrane": [3, 4, 5, 6], "Solvent": [7, 8, 9, 10]}
    assert list(convert.groups(["WAT", "PC"])) == ["System", "Membrane", "Solvent"]
    index = convert.index_text({"System": list(range(1, 33)), "Solvent": [7, 8]})
    assert index.splitlines()[0] == "[ System ]" and len(index.splitlines()[1].split()) == 15 and index.endswith("[ Solvent ]\n7 8\n")


# ------------------------------------------------------------- whole builds
def calls_of(path: Path, tool: str) -> list[dict]:
    return [call_ for call_ in map(json.loads, path.read_text().splitlines()) if call_["tool"] == tool]


def test_a_scene_with_a_bilayer_is_built_then_simulated(make_app, amber_calls):
    client = make_app(builder=AMBER)
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Scenes"})
    offered = client.get("/api/builders").json()
    assert offered[0]["name"] == "all_atom_scene" and offered[0]["available"] and offered[0]["fields"][0]["type"] == "objects"
    seen = client.post("/api/builders/inspect", json={"structure": peptide(), "scene": True}).json()
    assert seen["disulfides"] == [["A 1", "A 10"]] and seen["text"].count("TER") == 3 and len(seen["center_nm"]) == 3
    assert "text" not in client.post("/api/builders/inspect", json={"structure": peptide()}).json()
    recipe = {"objects": [{"structure": "pep", "name": "Peptide", "position": [0, 0, 0]},
                          {"structure": "villin", "position": [0, 0, 6.0], "rotation_deg": [0, 90, 0]}],
              "lipids_upper": [{"name": "POPC", "ratio": 3}, {"name": "CHL1", "ratio": 1}], "lipids_lower": [{"name": "POPE", "ratio": 1}], "cation": "K+"}
    created = client.post("/api/projects/P1/builds", json={"builder": "all_atom_scene", "title": "Two in a bilayer", "recipe": recipe, "queue": True,
                                                           "structures": {"pep": seen["text"], "villin": VILLIN.read_text()}})
    assert created.status_code == 200, created.text
    build = created.json()
    assert [s["name"] for s in build["steps"]] == ["molecules", "membrane", "topology", "convert", "check"]
    assert build["spec"]["molecule"]["structures"]["pep"]["gaps"] and build["spec"]["molecule"]["box_nm"][2] > 10
    assert build["spec"]["recipe"]["scene"]["bonds"] == [[1, 5]] and build["resources"]["num_gpus"] == 0
    run_dir = Path(build["folder"])
    assert {"input/pep.pdb", "input/villin.pdb", "solute.pdb", "leap.in", "leap_molecules.in", "amber_to_gromacs.py", "amber_salt.py"} <= {
        str(p.relative_to(run_dir)) for p in run_dir.rglob("*") if p.is_file()}
    done = run_until(manager, "P1", "S1", ("completed", "failed"))
    assert done["status"] == "completed", manager.log_tail("P1", "S1")["text"]
    packed = calls_of(amber_calls, "packmol-memgen")[0]["args"]
    assert packed[:6] == ["--pdb", "molecules.pdb", "--preoriented", "--notprotonate", "--nottrim", "--lipids"] and "POPE//POPC:CHL1" in packed
    assert "--nocounter" in packed and "--salt" not in packed and packed[packed.index("--dist") + 1] == "15"
    first, second = calls_of(amber_calls, "tleap")
    assert first["script"] == "leap_molecules.in" and "bond sys.1.SG sys.5.SG" in first["commands"]
    assert second["commands"][-7:] == ["addionsrand sys K+ 0", "addionsrand sys Cl- 0", "source salt.in", "addionsrand sys K+ 1", "addionsrand sys Cl- 1",
                                       "saveamberparm sys system.prmtop system.inpcrd", "quit"]       # the salt, counted from 370 water molecules
    system = run_dir / "system"
    assert {"system.gro", "topol.top", "index.ndx", "recipe.json", "step1_minimization.mdp", "step8_production.mdp"} <= {p.name for p in system.iterdir()}
    top, index = (system / "topol.top").read_text(), (system / "index.ndx").read_text()
    assert "POSRES_FC_BB" in top and "POSRES_FC_LIPID\n" in top and "K+ 1" in top and "[ Protein ]" in index and "[ Membrane ]" in index
    described = client.get("/api/projects/P1/simulations/S1").json()
    assert described["built"]["folder"] == str(system) and described["built"]["box_nm"] == [5.0, 5.0, 8.0]
    assert client.get("/api/projects/P1/simulations/S1/file", params={"path": "input/pep.pdb"}).text == seen["text"]   # the editor opens it again
    found = client.get("/api/fs", params={"path": str(system)}).json()["detected"]
    assert found["structure"] == "system.gro" and found["index"] == "index.ndx" and len(found["steps"]) == 8
    sim = client.post("/api/projects/P1/simulations", json={"title": "Run", "input_dir": str(system), "queue": True})
    assert sim.status_code == 200, sim.text
    assert run_until(manager, "P1", "S2", ("completed", "failed"))["status"] == "completed"


def test_a_time_step_of_four_femtoseconds_comes_with_heavier_hydrogens(make_app, amber_calls):
    # the recipe: 2 fs unless asked, and nothing else than 2 or 4
    assert scene({"objects": [{"structure": "villin"}]})[0]["time_step"] == 2
    assert scene({"objects": [{"structure": "villin"}], "time_step": 4})[0]["time_step"] == 4
    for bad in (3, "fast", 0.004, None):
        with pytest.raises(RecipeError, match="time_step"):
            scene({"objects": [{"structure": "villin"}], "time_step": bad})

    def options(text: str) -> dict[str, str]:
        return {key.strip(): value.strip() for key, _, value in (line.partition("=") for line in text.splitlines() if "=" in line)}

    # the protocol: the equilibration as it was, the production at 4 fs for the same time, written at the same pace
    slow = [options(text) for text in SCENE.protocol(scene({"objects": [{"structure": "villin"}], "production_ns": 2})[0]).values()]
    fast = [options(text) for text in SCENE.protocol(scene({"objects": [{"structure": "villin"}], "production_ns": 2, "time_step": 4})[0]).values()]
    assert fast[:-1] == slow[:-1]
    assert slow[-1]["dt"] == "0.002" and slow[-1]["nsteps"] == "1000000" and slow[-1]["nstxout-compressed"] == "5000"
    assert fast[-1]["dt"] == "0.004" and fast[-1]["nsteps"] == "500000" and fast[-1]["nstxout-compressed"] == fast[-1]["nstenergy"] == "2500"
    assert fast[-1]["constraints"] == "h-bonds" and fast[-1]["lincs-order"] == "6" and fast[-1]["lincs-iter"] == "2"
    assert "lincs-order" not in slow[-1] and "lincs-order" not in fast[-2]             # the defaults of GROMACS serve up to 2 fs
    # with a bilayer the production says which warning of grompp it accepts, and why; nothing of the kind in water or at 2 fs
    membrane = SCENE.protocol(scene({"objects": [{"structure": "villin"}], "production_ns": 2, "time_step": 4, "membrane": True})[0])
    text = membrane["step8_production.mdp"]
    assert "; nanoflipper: maxwarn 1\n" in text and "a double bond of the lipid tails" in text
    described = jobscript.describe_step("step8_production", "step8_production.mdp", text)
    assert described["maxwarn"] == 1 and described["dt_ps"] == 0.004
    assert "maxwarn" not in jobscript.describe_step("step7_equilibration", "step7_equilibration.mdp", membrane["step7_equilibration.mdp"])
    water_fast = SCENE.protocol(scene({"objects": [{"structure": "villin"}], "time_step": 4, "membrane": False})[0])["step5_production.mdp"]
    assert "nanoflipper: maxwarn" not in water_fast
    assert "nanoflipper: maxwarn" not in SCENE.protocol(scene({"objects": [{"structure": "villin"}], "membrane": True})[0])["step8_production.mdp"]
    # the build: the masses are repartitioned where the topology is written, and only when asked
    client = make_app(builder=AMBER)
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Scenes"})
    for title, more in (("Fast", {"time_step": 4}), ("Usual", {})):
        made = client.post("/api/projects/P1/builds", json={
            "builder": "all_atom_scene", "title": title, "queue": True, "structures": {"villin": VILLIN.read_text()},
            "recipe": {"membrane": False, "objects": [{"structure": "villin"}], **more}})
        assert made.status_code == 200, made.text
        uid = made.json()["uid"]
        assert run_until(manager, "P1", uid, ("completed", "failed"))["status"] == "completed", manager.log_tail("P1", uid)["text"]
    fast_dir, usual_dir = (Path(client.get(f"/api/projects/P1/simulations/{uid}").json()["folder"]) for uid in ("S1", "S2"))
    assert "amber_to_gromacs.py system.prmtop system.inpcrd 0  --hydrogen-mass 3.024\n" in (fast_dir / "job.sh").read_text()
    assert "grompp -f step5_production.mdp" in (fast_dir / "job.sh").read_text() and "-maxwarn 0)" in (fast_dir / "job.sh").read_text()
    assert "step5_production.mdp" not in (usual_dir / "job.sh").read_text()
    assert "--hydrogen-mass" not in (usual_dir / "job.sh").read_text()
    assert "hydrogen masses repartitioned: 3.024 Da" in manager.log_tail("P1", "S1")["text"]
    assert "dt                       = 0.004" in (fast_dir / "system" / "step5_production.mdp").read_text()
    assert "4 fs: the hydrogens of the molecules weigh 3.024 Da" in (fast_dir / "system" / "step5_production.mdp").read_text()
    assert "dt                       = 0.002" in (usual_dir / "system" / "step5_production.mdp").read_text()
    assert json.loads((fast_dir / "system" / "recipe.json").read_text())["recipe"]["time_step"] == 4


def test_an_octahedron_holds_the_scene_in_less_water(make_app, amber_calls):
    cube = scene({"objects": [{"structure": "villin"}], "membrane": False})[0]
    octahedron = scene({"objects": [{"structure": "villin"}], "membrane": False, "box_shape": "octahedron"})[0]
    assert cube["box_shape"] == "cube" and "box_shape" not in cube["scene"] and octahedron["scene"]["box_shape"] == "octahedron"
    # the same distance between a molecule and its images, in three quarters of the volume: fewer ions for the same salt
    assert octahedron["scene"]["box_nm"] == cube["scene"]["box_nm"] and octahedron["scene"]["image_distance"] == pytest.approx(
        cube["scene"]["box_nm"][0] / builder.OCTAHEDRON_SHRINK * 10, abs=0.06)
    assert 0.70 < octahedron["scene"]["salt_pairs"] / cube["scene"]["salt_pairs"] < 0.80 and "buffer" not in octahedron["scene"]
    for bad, reason in (({"membrane": True}, "a bilayer needs its rectangular box"), ({"membrane": False, "box_x": 6, "box_y": 6}, "leave box_x and box_y at 0"),
                        ({"membrane": False, "box_shape": "sphere"}, "box_shape")):
        with pytest.raises(RecipeError, match=reason):
            scene({"objects": [{"structure": "villin"}], "box_shape": "octahedron", **bad})
    files = scene({"objects": [{"structure": "villin"}], "membrane": False, "box_shape": "octahedron"})[1]
    assert {"leap_probe.in", "leap_template.in", "amber_octahedron.py"} <= set(files) and "leap.in" not in files
    assert "solvateoct sys TIP3PBOX 12\nsaveamberparm sys probe.prmtop probe.inpcrd" in files["leap_probe.in"]
    assert "solvateoct sys TIP3PBOX @BUFFER@\naddionsrand sys Na+ 0" in files["leap_template.in"]
    # the helper: the size of the box follows the distance asked, two for one, and never less than 8 Å of water
    helper = runpy.run_path(str(Path(builder.__file__).parent / "helpers" / "amber_octahedron.py"))
    assert helper["box_of"]("x\n  56.4582886  56.4582886  56.4582886 109.4712190 109.4712190 109.4712190\n") == (
        [56.4582886] * 3, [109.471219] * 3)
    assert helper["buffer_for"](56.458, 12.0, 67.458) == pytest.approx(17.5) and helper["buffer_for"](56.458, 12.0, 30.0) == 8.0
    # the build: a first box to learn its size, then the one wanted
    client = make_app(builder=AMBER)
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Scenes"})
    made = client.post("/api/projects/P1/builds", json={
        "builder": "all_atom_scene", "title": "In an octahedron", "queue": True, "structures": {"villin": VILLIN.read_text()},
        "recipe": {"membrane": False, "objects": [{"structure": "villin"}], "box_shape": "octahedron"}})
    assert made.status_code == 200 and [s["name"] for s in made.json()["steps"]] == ["topology", "convert", "check"], made.text
    assert run_until(manager, "P1", "S1", ("completed", "failed"))["status"] == "completed", manager.log_tail("P1", "S1")["text"]
    probe, final = calls_of(amber_calls, "tleap")
    assert probe["script"] == "leap_probe.in" and final["script"] == "leap.in"
    wanted = octahedron["scene"]["image_distance"]
    asked = float(next(command for command in final["commands"] if command.startswith("solvateoct")).split()[-1])
    assert asked == pytest.approx(12.0 + (wanted - 56.0) / 2, abs=0.01)           # the fake first box: 32 + 2 x 12 Å between images
    log = manager.log_tail("P1", "S1")["text"]
    assert f"first box: 56.00 Å between images with 12 Å around the molecules; {wanted:.2f} Å are wanted" in log
    folder = Path(made.json()["folder"])
    assert "$(" not in (folder / "job.sh").read_text().replace("$((", "")
    # what was built is told by the distance between its images: its box is not rectangular
    built = client.get("/api/projects/P1/simulations/S1").json()["built"]
    assert built["shape"] == "triclinic" and built["image_nm"] == pytest.approx(wanted / 10, abs=0.01) and built["box_nm"][0] == built["image_nm"]


def test_a_scene_in_water_and_a_bilayer_alone_are_built(make_app, amber_calls):
    client = make_app(builder=AMBER)
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Scenes"})
    water = client.post("/api/projects/P1/builds", json={
        "builder": "all_atom_scene", "title": "In water", "queue": True, "structures": {"villin": VILLIN.read_text()},
        "recipe": {"membrane": False, "objects": [{"structure": "villin"}], "water": "opc", "force_field": "ff19SB"}})
    assert water.status_code == 200 and [s["name"] for s in water.json()["steps"]] == ["topology", "convert", "check"], water.text
    assert run_until(manager, "P1", "S1", ("completed", "failed"))["status"] == "completed", manager.log_tail("P1", "S1")["text"]
    commands = calls_of(amber_calls, "tleap")[0]["commands"]
    assert commands[:4] == ["source leaprc.protein.ff19SB", "source leaprc.lipid21", "source leaprc.water.opc", "sys = loadpdb ../solute.pdb"]
    assert commands[4].startswith("solvatebox sys OPCBOX {") and not calls_of(amber_calls, "packmol-memgen")
    index = (Path(water.json()["folder"]) / "system" / "index.ndx").read_text()
    assert "[ Protein ]" in index and "[ Solvent ]" in index and "Membrane" not in index
    alone = client.post("/api/projects/P1/builds", json={"builder": "all_atom_scene", "title": "Bilayer", "queue": True,
                                                         "recipe": {"objects": [], "box_x": 6, "box_y": 5, "salt": 0}})
    assert alone.status_code == 200 and [s["name"] for s in alone.json()["steps"]] == ["membrane", "topology", "convert", "check"], alone.text
    assert run_until(manager, "P1", "S2", ("completed", "failed"))["status"] == "completed", manager.log_tail("P1", "S2")["text"]
    packed = calls_of(amber_calls, "packmol-memgen")[0]["args"]
    assert packed[:8] == ["--lipids", "POPC//POPC", "--ratio", "1//1", "--dist_wat", "17.5", "--dims", "60"] and "--pdb" not in packed
    assert not (Path(alone.json()["folder"]) / "solute.pdb").exists() and "Protein" not in (Path(alone.json()["folder"]) / "system" / "index.ndx").read_text()


@pytest.mark.parametrize("variable, stage, message, repaired", [
    ("FAKE_PACKMOL_FAIL", "membrane", "could not find a solution", True),
    # tleap ends well even when it refuses an atom: what shows is that no topology came out
    ("FAKE_TLEAP_FAIL", "topology", "tleap wrote no topology", True),
    ("FAKE_TLEAP_NO_BOND", "convert", "holds 0 disulfide bridge(s) where the scene has 1", False),
])
def test_a_scene_that_cannot_be_built_says_where_and_why(make_app, monkeypatch, amber_calls, variable, stage, message, repaired):
    client = make_app(builder=AMBER)
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Scenes"})
    monkeypatch.setenv(variable, "1")
    created = client.post("/api/projects/P1/builds", json={"builder": "all_atom_scene", "title": "Scene", "queue": True, "structures": {"p": peptide()},
                                                           "recipe": {"objects": [{"structure": "p", "position": [0, 0, 0]}]}})
    assert created.status_code == 200, created.text
    failed = run_until(manager, "P1", "S1", ("completed", "failed"))
    log = manager.log_tail("P1", "S1")["text"]
    assert failed["status"] == "failed" and f"in step {stage}" in failed["message"] and message in log, log
    if variable == "FAKE_TLEAP_FAIL":
        assert "does not have a type" in log                                             # what tleap said is in the log
    if repaired:
        monkeypatch.delenv(variable)
        client.post("/api/projects/P1/simulations/S1/queue")
        assert run_until(manager, "P1", "S1", ("completed", "failed"))["status"] == "completed", manager.log_tail("P1", "S1")["text"]
        assert len(calls_of(amber_calls, "packmol-memgen")) == (2 if variable == "FAKE_PACKMOL_FAIL" else 1)      # done stages are not run again


def test_what_a_scene_request_must_get_right(make_app, monkeypatch, tmp_path, inputs):
    client = make_app(builder=AMBER)
    client.post("/api/projects", json={"title": "Scenes"})
    (inputs / "villin.pdb").write_text(VILLIN.read_text())
    one = {"objects": [{"structure": "v"}]}

    def post(**body):
        return client.post("/api/projects/P1/builds", json={"builder": "all_atom_scene", "title": "Scene", **body})

    for body, message in [
        (dict(recipe=one), "structure 'v' is not one of the structures given with the recipe (none was given)"),
        (dict(recipe=one, structures={"v": ""}), "A structure of the request is empty"),
        (dict(recipe=one, structures={"v": {"file": "x"}}), "A structure is the text of a PDB file"),
        (dict(recipe=one, structures=["v"]), "structures is an object"),
        (dict(recipe=one, structure=VILLIN.read_text()), "takes its structures by name"),
        (dict(recipe=one, structures={"v": {"path": "/etc/passwd"}}), "outside the folders you may import from"),
        (dict(recipe={**one, "scale": 2}, structures={"v": VILLIN.read_text()}), "Unknown field(s) in the recipe: scale"),
        (dict(recipe={**one, "box_margin": 0.1}, structures={"v": VILLIN.read_text()}), "box_margin must be a number between 1 and 10"),
    ]:
        refused = post(**body)
        assert refused.status_code in (400, 403, 404) and message in refused.json()["detail"], refused.text
    refused = client.post("/api/projects/P1/builds", json={"builder": "protein_in_water", "title": "x", "structures": {"a": VILLIN.read_text()}})
    assert refused.status_code == 400 and "takes one structure, not several" in refused.json()["detail"]
    assert client.get("/api/projects/P1").json()["simulations"] == []                    # nothing was created by a request that was refused
    # a file of the server, and an entry of a database
    by_path = post(recipe=one, structures={"v": {"path": str(inputs / "villin.pdb")}})
    assert by_path.status_code == 200 and by_path.json()["spec"]["molecule"]["structures"]["v"]["residues"] == 36, by_path.text
    asked = []
    monkeypatch.setattr(structures, "fetch", lambda source, code: asked.append((source, code)) or VILLIN.read_text())
    fetched = post(recipe=one, structures={"v": {"source": "opm", "id": "1py6"}})
    assert fetched.status_code == 200 and asked == [("opm", "1py6")], fetched.text
    seen = client.post("/api/builders/inspect", json={"source": "rcsb", "id": "1vii", "scene": True})
    assert seen.status_code == 200 and seen.json()["residues"] == 36 and asked[-1] == ("rcsb", "1vii")
    assert client.post("/api/builders/inspect", json={"scene": True}).status_code == 400
    assert client.post("/api/builders/inspect", json={"structure": "x", "what": 1}).status_code == 400
    for folder, section, action, status, message in [
        ("closed", {**AMBER, "fetch": False}, lambda m: m.inspect_structure({"source": "rcsb", "id": "1vii"}, [], scene=True), 403, "switched off downloads"),
        ("without", {}, lambda m: m.create_build(m.create_project("Scenes")["uid"], builder="all_atom_scene", title="x", roots=[],
                                                  recipe={"objects": [], "box_x": 6, "box_y": 6}), 400, "ambertools = true"),
    ]:
        other = Manager(make_config(tmp_path / folder, builder=section))
        with pytest.raises(ManagerError, match=message) as refusal:
            action(other)
        assert refusal.value.status == status
        other.db.close()


def test_an_agent_composes_a_scene_through_its_tools(make_app, inputs, amber_calls):
    client = make_app(builder=AMBER)
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Scenes"})
    (inputs / "villin.pdb").write_text(VILLIN.read_text())
    listed, error = call(client, "list_builders")
    assert not error and "all_atom_scene — All-atom scene" in listed and "objects: Molecules — list of placed molecules" in listed
    assert "rotation_deg [about x, then y, then z]" in listed and "structures: several, by name" in listed
    seen, error = call(client, "inspect_structure", {"path": str(inputs / "villin.pdb")})
    assert not error and "36 residues in 1 chain(s) (A: 36), 295 atoms without hydrogens, net charge +2" in seen and "middle at [" in seen
    refused, error = call(client, "inspect_structure", {})
    assert error and "Give 'path', or 'source' and 'id'" in refused
    built, error = call(client, "create_build", {
        "project": "P1", "builder": "all_atom_scene", "title": "Villin on a bilayer", "structures": {"villin": {"path": str(inputs / "villin.pdb")}},
        "recipe": {"objects": [{"structure": "villin", "position": [0, 0, 4.5]}], "lipids_upper": [{"name": "DOPC", "ratio": 1}]}})
    assert not error, built
    assert "Created the build P1/S1" in built and "Structure villin:" in built and "Scene: 1 object(s), 295 protein atoms without hydrogens; box about" in built
    assert run_until(manager, "P1", "S1", ("completed", "failed"))["status"] == "completed", manager.log_tail("P1", "S1")["text"]
    refused, error = call(client, "create_build", {"project": "P1", "builder": "all_atom_scene", "title": "x", "structures": {"v": {"file": "x"}},
                                                   "recipe": {"objects": [{"structure": "v"}]}})
    assert error and "structures.v is" in refused
    by_text, error = call(client, "create_build", {"project": "P1", "builder": "all_atom_scene", "title": "x", "queue": False,
                                                   "structures": json.dumps({"v": str(inputs / "villin.pdb")}),
                                                   "recipe": {"membrane": False, "objects": [{"structure": "v"}]}})
    assert not error and "P1/S2" in by_text, by_text


def test_the_viewer_and_the_3d_library_are_installed_from_their_packages(tmp_path, capsys):
    def package(files: dict[str, str]) -> Path:
        path = tmp_path / f"{len(list(tmp_path.iterdir()))}.tgz"
        with tarfile.open(path, "w:gz") as tar:
            for name, text in files.items():
                info = tarfile.TarInfo(f"package/{name}")
                info.size = len(text.encode())
                tar.addfile(info, io.BytesIO(text.encode()))
        return path

    molstar = package({"build/viewer/molstar.js": "molstar", "build/viewer/molstar.css": "css"})
    three = package({"build/three.module.js": "export * from './three.core.js';", "build/three.core.js": "core", "LICENSE": "MIT",
                     "examples/jsm/controls/OrbitControls.js": "import { Controls } from 'three';\nexport { OrbitControls };",
                     "examples/jsm/controls/TransformControls.js": "import {\n\tBoxGeometry\n} from 'three';"})
    dest = tmp_path / "viewer"
    cli.main(["fetch-viewer", "--dest", str(dest), "--tgz", str(molstar), "--three-tgz", str(three)])
    assert (dest / "molstar.js").read_text() == "molstar" and (dest / "three" / "three.core.js").read_text() == "core"
    assert "from './three.module.js'" in (dest / "three" / "OrbitControls.js").read_text()            # no package name in a browser
    assert "from 'three'" not in (dest / "three" / "TransformControls.js").read_text() and (dest / "three" / "LICENSE").is_file()
    broken = tmp_path / "broken.tgz"
    broken.write_text("not an archive")
    with pytest.raises(SystemExit, match="three: .*not an archive of the package"):
        cli.main(["fetch-viewer", "--dest", str(dest), "--tgz", str(molstar), "--three-tgz", str(broken)])
    with pytest.raises(SystemExit, match="molstar: files missing"):
        cli.main(["fetch-viewer", "--dest", str(dest), "--tgz", str(three), "--three-tgz", str(three)])


# ------------------------------------------------------ with the real tools
REAL_AMBER = pytest.mark.skipif(not (shutil.which("tleap") and shutil.which("packmol-memgen")) or shutil.which("tleap").startswith(str(Path(__file__).parent)),
                                reason="needs AmberTools (tleap, packmol-memgen) in the PATH")


def build_and_run(manager: Manager, uid: str, **short) -> tuple[dict, Path]:
    done = run_until(manager, "P1", uid, ("completed", "failed"), timeout=2400)
    assert done["status"] == "completed", manager.log_tail("P1", uid, 8000)["text"]
    built = manager.describe(done)["built"]
    sim = new_simulation(manager, Path(built["folder"]), resources={"num_cpus": 2, "num_gpus": 0}, nsteps=short)
    manager.queue("P1", sim["uid"])
    ran = run_until(manager, "P1", sim["uid"], ("completed", "failed"), timeout=1800)
    assert ran["status"] == "completed", manager.log_tail("P1", sim["uid"], 8000)["text"]
    return built, Path(ran["dir"]) if "dir" in ran else Path(manager.describe(ran)["folder"])


@pytest.mark.gromacs
@REAL_AMBER
def test_ambertools_build_a_scene_in_water_that_runs(amber_manager):
    manager = amber_manager
    manager.create_project("Scenes", owner="alice")
    recipe = {"membrane": False, "force_field": "ff19SB", "water": "opc", "cation": "K+", "box_margin": 1.0, "water_thickness": 1.0, "equilibration_ps": 4,
              "objects": [{"structure": "villin", "position": [0, 0, 0]}, {"structure": "villin", "position": [3.4, 0, 0], "rotation_deg": [0, 90, 0]}]}
    build = manager.create_build("P1", builder="all_atom_scene", title="Two villins", roots=[], recipe=recipe, given={"villin": VILLIN.read_text()},
                                 resources={"num_cpus": 2})
    manager.queue("P1", build["uid"])
    built, _ = build_and_run(manager, build["uid"], step5_production=500)
    wanted = build["spec"]["recipe"]["scene"]["box_nm"][0]
    assert built["box_nm"][0] == pytest.approx(wanted / builder.TLEAP_SHRINK, rel=0.06)       # what tleap makes, before the water settles
    top = (Path(built["folder"]) / "topol.top").read_text()
    index = (Path(built["folder"]) / "index.ndx").read_text()
    assert "virtual_sites3" in top and "K+" in top and "POSRES_FC_BB" in top and "[ Protein ]" in index and "Membrane" not in index


@pytest.mark.gromacs
@REAL_AMBER
def test_ambertools_build_an_octahedron_that_runs_with_a_quarter_less_water(amber_manager):
    manager = amber_manager
    manager.create_project("Scenes", owner="alice")
    recipe = {"membrane": False, "equilibration_ps": 4, "objects": [{"structure": "villin"}]}
    sizes = {}
    for shape in ("cube", "octahedron"):
        build = manager.create_build("P1", builder="all_atom_scene", title=f"Villin in a {shape}", roots=[], given={"villin": VILLIN.read_text()},
                                     recipe={**recipe, "box_shape": shape, "time_step": 4 if shape == "octahedron" else 2}, resources={"num_cpus": 2})
        manager.queue("P1", build["uid"])
        done = run_until(manager, "P1", build["uid"], ("completed", "failed"), timeout=1200)
        assert done["status"] == "completed", manager.log_tail("P1", build["uid"], 8000)["text"]
        sizes[shape] = (manager.describe(done)["built"], build["spec"]["recipe"]["scene"], build["uid"])
    cube, octahedron = sizes["cube"][0], sizes["octahedron"][0]
    announced = sizes["octahedron"][1]["box_nm"][0]
    # the same distance between images as the cube was announced with, in a box that is not rectangular
    assert sizes["cube"][1]["box_nm"] == sizes["octahedron"][1]["box_nm"] and octahedron["shape"] == "triclinic" and "shape" not in cube
    assert octahedron["image_nm"] == pytest.approx(announced / builder.OCTAHEDRON_SHRINK, rel=0.01)      # what tleap was asked for
    assert 0.70 < octahedron["particles"] / cube["particles"] < 0.80                                   # a quarter less
    job = manager.log_tail("P1", sizes["octahedron"][2], 200000)["text"]
    assert "first box:" in job and "net charge -0.000" in job or "net charge +0.000" in job
    # it runs, at 4 fs, and its box settles to the distance announced
    sim = new_simulation(manager, Path(octahedron["folder"]), resources={"num_cpus": 2, "num_gpus": 0}, nsteps={"step5_production": 2500})
    manager.queue("P1", sim["uid"])
    ran = run_until(manager, "P1", sim["uid"], ("completed", "failed"), timeout=1800)
    assert ran["status"] == "completed", manager.log_tail("P1", sim["uid"], 8000)["text"]
    folder = Path(manager.describe(ran)["folder"])
    box = [float(v) for v in (folder / "step5_production.gro").read_text().splitlines()[-1].split()]
    assert len(box) == 9 and box[0] == pytest.approx(announced, rel=0.03)
    # and its trajectory is analysed like any other
    made = manager.create_analysis("P1", sim["uid"])
    manager.queue("P1", made["uid"])
    assert run_until(manager, "P1", made["uid"], ("completed", "failed"), timeout=600)["status"] == "completed", manager.log_tail("P1", made["uid"], 8000)["text"]
    results = manager.analysis_results("P1", made["uid"])["results"]
    assert {"rmsd", "rmsf", "gyration", "film"} <= set(results) and "density" not in results


@pytest.mark.gromacs
@REAL_AMBER
def test_ambertools_build_a_bilayer_around_a_peptide_that_runs(amber_manager):
    manager = amber_manager
    manager.create_project("Scenes", owner="alice")
    recipe = {"objects": [{"structure": "villin", "position": [0, 0, 0]}], "box_x": 4.6, "box_y": 4.6, "water_thickness": 1.0, "equilibration_ps": 4,
              "time_step": 4,       # the production at 4 fs, with the hydrogens of the protein and of the lipids made heavy
              "lipids_upper": [{"name": "POPC", "ratio": 3}, {"name": "CHL1", "ratio": 1}], "lipids_lower": [{"name": "POPE", "ratio": 1}, {"name": "POPG", "ratio": 1}]}
    build = manager.create_build("P1", builder="all_atom_scene", title="Villin in a bilayer", roots=[], recipe=recipe, given={"villin": VILLIN.read_text()},
                                 resources={"num_cpus": 2})
    manager.queue("P1", build["uid"])
    built, _ = build_and_run(manager, build["uid"], step8_production=500)
    assert 9000 < built["particles"] < 40000
    top = (Path(built["folder"]) / "topol.top").read_text()
    index = (Path(built["folder"]) / "index.ndx").read_text()
    assert "POSRES_FC_LIPID" in top and "CHL" in top and "Na+" in top and all(f"[ {group} ]" in index for group in ("Protein", "Membrane", "Solvent"))
    job = manager.log_tail("P1", build["uid"], 200000)["text"]
    assert "water molecules:" in job and "net charge +0.000" in job
    assert built["box_nm"][0] == pytest.approx(4.6, rel=0.35)      # larger than asked until the lipids settle
    assert "hydrogen masses repartitioned: 3.024 Da" in job
    masses = {line.split()[7] for line in top.splitlines() if len(line.split()) >= 8 and line.split()[0].isdigit() and line.split()[4][:1] == "H"
              and line.split()[3] not in ("WAT", "HOH")}
    assert masses == {"3.024000"}                                   # every hydrogen of the molecules; water keeps 1.008
    ran = [sim for sim in manager.db.list_simulations("P1") if (sim["spec"].get("kind") or "simulation") == "simulation"][-1]
    assert ran["spec"]["steps"][-1]["dt_ps"] == 0.004 and "LINCS WARNING" not in (Path(manager.describe(ran)["folder"]) / "step8_production.log").read_text()
    # the run is then analysed: a protein and a bilayer, so every curve is there
    run = [sim for sim in manager.db.list_simulations("P1") if (sim["spec"].get("kind") or "simulation") == "simulation"][-1]
    made = manager.create_analysis("P1", run["uid"])
    manager.queue("P1", made["uid"])
    done = run_until(manager, "P1", made["uid"], ("completed", "failed"), timeout=600)
    assert done["status"] == "completed", manager.log_tail("P1", made["uid"], 8000)["text"]
    results = manager.analysis_results("P1", made["uid"])["results"]
    assert {"groups", "rmsd", "rmsf", "gyration", "density", "area", "film"} <= set(results)
    assert results["groups"]["Protein"] > 500 and 0 < results["rmsd"]["last"] < 1.0 and 0.5 < results["gyration"]["mean"] < 2.0
    assert len(results["rmsf"]["y"]) == 36 and 2.5 < results["density"]["thickness_nm"] < 5.5 and set(results["density"]["series"]) == {"Phosphates", "Water", "Protein"}


# ------------------------------------------- cut ends and states of protonation
def test_the_ends_left_by_missing_residues_are_closed_on_request():
    plain = structures.prepare_molecule(peptide())
    capped = structures.prepare_molecule(peptide(), caps=True)
    report = capped.report
    assert plain.report["caps"] == 0 and "caps_added" not in plain.report
    assert report["caps"] == report["caps_added"] == 2 and report["segments"] == 3 and report["gaps"] == plain.report["gaps"]
    assert report["charge"] == plain.report["charge"] and report["atoms"] == plain.report["atoms"] + 5      # ACE has three atoms, NME two
    first, second, other = capped.segments
    assert [residue[0].resname for residue in first] == ["CYX", "MET", "ILE", "NME"]
    assert [residue[0].resname for residue in second] == ["ACE", "HID", "CYX"] and [residue[0].resname for residue in other] == ["LYS"]

    def atom_of(residue, name):
        return next((a.x, a.y, a.z) for a in residue if a.label == name)

    def distance(a, b):
        return sum((a[i] - b[i]) ** 2 for i in range(3)) ** 0.5

    # each cap is bonded to its residue: 1.335 Å, where the peptide bond of the missing residue would be
    assert distance(atom_of(first[3], "N"), atom_of(first[2], "C")) == pytest.approx(1.335, abs=1e-3)
    assert distance(atom_of(second[0], "C"), atom_of(second[1], "N")) == pytest.approx(1.335, abs=1e-3)
    assert distance(atom_of(first[3], "N"), atom_of(first[2], "O")) > 2.0 and distance(atom_of(second[0], "CH3"), atom_of(second[0], "C")) == pytest.approx(1.522, abs=1e-3)
    assert [a.label for a in second[0]] == ["CH3", "C", "O"] and [a.label for a in first[3]] == ["N", "C"]
    # prepared again, nothing is added twice, and the caps do not pass for residues to cut around
    again = structures.prepare_molecule(capped.text(), caps=True)
    assert again.report["caps"] == 2 and "caps_added" not in again.report and again.report["atoms"] == report["atoms"]
    assert again.report["segments"] == 3 and structures.prepare_molecule(capped.text()).report["caps"] == 2
    # the true ends of the chains are left as they are
    assert structures.prepare_molecule(VILLIN.read_text(), caps=True).report["caps"] == 0


def test_residues_are_named_by_their_state_at_a_ph():
    usual = structures.prepare_molecule(VILLIN.read_text())
    assert usual.report["protonation"] == [] and "pka" not in usual.report and usual.report["charge"] == 2
    acid = structures.prepare_molecule(VILLIN.read_text(), ph=1.5)             # below the pKa of every carboxylic acid
    changes = acid.report["pka"]["changes"]
    carboxyls = sum(1 for residue in usual.segments[0] if residue[0].resname in ("ASP", "GLU"))
    assert acid.report["pka"]["ph"] == 1.5 and len(changes) == carboxyls > 0
    assert {change["to"] for change in changes} == {"ASH", "GLH"} and all(change["pka"] > 1.5 for change in changes)
    assert acid.report["charge"] == usual.report["charge"] + carboxyls
    assert [entry["state"] for entry in acid.report["protonation"]] == [change["to"] for change in changes]
    assert "ASH" in acid.text() and "ASP" not in acid.text()
    basic = structures.prepare_molecule(VILLIN.read_text(), ph=13.5)            # above the pKa of the lysines
    assert {change["to"] for change in basic.report["pka"]["changes"]} == {"LYN"} and basic.report["charge"] < usual.report["charge"]
    neutral = structures.prepare_molecule(VILLIN.read_text(), ph=7.0)
    assert neutral.report["pka"]["changes"] == [] and neutral.report["charge"] == 2
    # the names stay when the text is read again: the scene builds what was shown
    again = structures.prepare_molecule(acid.text())
    assert again.report["charge"] == acid.report["charge"] and len(again.report["protonation"]) == carboxyls and "pka" not in again.report
    clean = scene({"membrane": False, "objects": [{"structure": "villin"}]}, {"villin": acid.text()})
    assert clean[2]["charge"] == acid.report["charge"] and "GLH" in clean[1]["solute.pdb"]


def test_caps_and_states_are_asked_with_the_structure(make_app, inputs):
    client = make_app(builder=AMBER)
    client.post("/api/projects", json={"title": "Scenes"})
    (inputs / "villin.pdb").write_text(VILLIN.read_text())
    seen = client.post("/api/builders/inspect", json={"structure": peptide(), "scene": True, "caps": True, "ph": 1.5}).json()
    assert seen["caps"] == 2 and seen["pka"]["ph"] == 1.5 and "ACE" in seen["text"] and "NME" in seen["text"]
    for body, message in [({"structure": peptide(), "scene": True, "ph": 15}, "ph is a number between 0 and 14"),
                          ({"structure": peptide(), "scene": True, "caps": "yes"}, "caps is true or false")]:
        refused = client.post("/api/builders/inspect", json=body)
        assert refused.status_code == 400 and message in refused.json()["detail"]
    built = client.post("/api/projects/P1/builds", json={
        "builder": "all_atom_scene", "title": "Acid villin", "recipe": {"membrane": False, "objects": [{"structure": "v"}]},
        "structures": {"v": {"path": str(inputs / "villin.pdb"), "ph": 1.5}}})
    assert built.status_code == 200, built.text
    kept = (Path(built.json()["folder"]) / "input" / "v.pdb").read_text()
    assert "GLH" in kept and "GLU" not in kept and built.json()["spec"]["molecule"]["charge"] > 2
    listed, error = call(client, "inspect_structure", {"path": str(inputs / "villin.pdb"), "ph": 1.5})
    assert not error and "states by pKa at pH 1.5 (PROPKA), where they differ from the usual ones: " in listed and " to ASH (pKa " in listed
    made, error = call(client, "create_build", {"project": "P1", "builder": "all_atom_scene", "title": "By an agent", "queue": False,
                                                "structures": {"v": {"path": str(inputs / "villin.pdb"), "ph": 1.5, "caps": True}},
                                                "recipe": {"membrane": False, "objects": [{"structure": "v"}]}})
    assert not error and "residues named in a state that is not the usual one: " in made, made


def test_the_rounding_of_the_charges_of_a_topology_is_taken_out():
    """Seen with a real bilayer rich in sphingomyelin: each lipid 0.000003 e off a whole charge, 42 of them, and
    grompp refusing the system as charged."""
    spec = importlib.util.spec_from_file_location("amber_to_gromacs", HELPERS / "amber_to_gromacs.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    top = """[ defaults ]
1 2 yes 0.5 0.8333

[ moleculetype ]
; Name            nrexcl
system7          3

[ atoms ]
;   nr       type  resnr residue  atom   cgnr    charge       mass
    1         cA      1    SPM     C1      1 -0.24773600  12.010000   ; qtot -0.247736
    2         nA      1    SPM      N      2 -0.60000100  14.010000   ; qtot -0.847737
    3         hA      1    SPM     H1      3  0.84774000   1.008000   ; qtot 0.000003

[ bonds ]
    1 2 1

[ moleculetype ]
WAT          3

[ atoms ]
     1 OW 1 WAT O 1 -0.83400000 16.0
     2 HW 1 WAT H1 2 0.41700000 1.008
     3 HW 1 WAT H2 3 0.41700000 1.008

[ moleculetype ]
LIG          3

[ atoms ]
     1 c3 1 LIG C1 1 -0.50000000 12.01
     2 hc 1 LIG H1 2 0.52000000 1.008

[ system ]
test

[ molecules ]
system7 42
WAT 100
LIG 1
"""
    fixed, changed = helper.exact_charges(top)
    assert changed == [("system7", pytest.approx(3e-6))]                    # water is exact; 0.02 e is not rounding
    assert "    3         hA      1    SPM     H1      3  0.84773700   1.008000   ; qtot 0.000003" in fixed
    assert fixed.replace("0.84773700", "0.84774000") == top                  # nothing else moved
    charges = [float(line.split()[6]) for line in fixed.split("[ bonds ]")[0].splitlines() if line.strip()[:1].isdigit() and len(line.split()) > 7]
    assert abs(sum(charges)) < 1e-12 and helper.exact_charges(fixed) == (fixed, [])
