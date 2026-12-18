"""Small molecules in all-atom scenes: what is read of their files, how they follow a protein, how they are built."""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import new_simulation, run_until
from nanoflipper import builder, ligands, structures
from nanoflipper.builder import BuilderSettings, RecipeError
from test_agent import call
from test_scene import AMBER, REAL_AMBER, VILLIN, calls_of

DATA = Path(__file__).parent / "data"
BENZAMIDINE = (DATA / "benzamidine.sdf").read_text()        # C7 H9 N2, charge +1, drawn by RDKit from its SMILES
HELPERS = Path(builder.__file__).parent / "helpers"
SCENE = builder.BUILDERS["all_atom_scene"]
WATER_SDF = """water
  test

  3  2  0  0  0  0  0  0  0  0999 V2000
    0.0000    0.0000    0.0000 O   0  0  0  0  0  0  0  0  0  0  0  0
    0.9572    0.0000    0.0000 H   0  0  0  0  0  0  0  0  0  0  0  0
   -0.2400    0.9266    0.0000 H   0  0  0  0  0  0  0  0  0  0  0  0
  1  2  1  0
  1  3  1  0
M  END
$$$$
"""


def as_mol2(ligand: ligands.Ligand, charges: bool = False) -> str:
    text = ligand.antechamber_input("XYZ")[0]
    return text.replace(" 0.0000\n", " 0.0556\n") if charges else text


def as_pdb(ligand: ligands.Ligand) -> str:
    return ligands.pdb_records(ligand.atoms, "BEN", 1).replace("TER", "") + "END\n"


def test_a_small_molecule_is_read_from_an_sdf_a_mol2_or_a_pdb_file():
    sdf = ligands.read_ligand(BENZAMIDINE)
    report = sdf.report
    assert report["kind"] == "ligand" and report["format"] == "sdf" and report["formula"] == "C7 H9 N2" and report["charge"] == 1
    assert report["atoms"] == 18 and report["heavy_atoms"] == 9 and report["bonds"] == 18 and report["mass"] == pytest.approx(121.2, abs=0.1)
    assert [name for name, *_ in sdf.atoms][:9] == ["N1", "C1", "N2", "C2", "C3", "C4", "C5", "C6", "C7"]      # named here, in the order of the file
    assert len({name for name, *_ in sdf.atoms}) == 18 and 0.3 < report["radius_nm"] < 0.5
    text, kind = sdf.antechamber_input("L01")
    assert kind == "mol2" and text.splitlines()[1] == "L01" and "@<TRIPOS>BOND" in text and text.count(" L01 ") == 18
    assert {line.split()[3] for line in text.split("@<TRIPOS>BOND\n")[1].splitlines()} == {"1", "2"}
    # the same molecule as MOL2: partial charges give its net charge; without them, none is known
    assert ligands.read_ligand(as_mol2(sdf, charges=True)).report["charge"] == 1
    mol2 = ligands.read_ligand(as_mol2(sdf))
    assert mol2.report["format"] == "mol2" and mol2.report["charge"] is None and mol2.report["formula"] == "C7 H9 N2" and len(mol2.bonds) == 18
    # as PDB: no bond, antechamber will find them from the hydrogens
    pdb = ligands.read_ligand(as_pdb(sdf))
    assert pdb.report["format"] == "pdb" and pdb.bonds == [] and pdb.report["formula"] == "C7 H9 N2"
    assert pdb.antechamber_input("L02")[1] == "pdb" and pdb.antechamber_input("L02")[0].startswith("HETATM    1  N1  L02")
    assert pdb.report["center_nm"] == pytest.approx(report["center_nm"], abs=1e-3)
    # the charges of the atom block count when no "M  CHG" line replaces them
    assert ligands.read_ligand(BENZAMIDINE.replace("M  CHG  1   3   1\n", "")).report["charge"] == 0
    chlorine = ligands.read_ligand(WATER_SDF.replace(" O   0  0", " Cl  0  5").replace("   -0.2400    0.9266    0.0000 H ", "   -0.2400    0.9266    0.0000 Br"))
    assert chlorine.report["formula"] == "H Br Cl" and chlorine.report["charge"] == -1
    assert chlorine.view().splitlines()[0][12:16] == "Cl1 " and chlorine.view().splitlines()[0][76:78] == "Cl"
    assert ligands.kind_of(BENZAMIDINE) == ligands.kind_of(as_mol2(sdf)) == ligands.kind_of(as_pdb(sdf)) == "ligand"
    assert ligands.kind_of(VILLIN.read_text()) == "protein"


def test_a_small_molecule_that_cannot_be_built_says_why():
    sdf = ligands.read_ligand(BENZAMIDINE)
    bare = "\n".join(line for line in as_pdb(sdf).splitlines() if line[76:78].strip() != "H")
    for text, message in [
        (bare, "has no hydrogens"),
        (BENZAMIDINE.replace("V2000", "V3000"), "V3000"),
        (BENZAMIDINE.replace(" N   0", " Fe  0", 1), "element Fe is not one GAFF2 describes"),
        (BENZAMIDINE.replace(" 18 18  0", " 18 99  0"), "cannot be read"),
        ("@<TRIPOS>MOLECULE\nx\n@<TRIPOS>ATOM\n1 C1 0 0\n", "cannot be read"),
        ("@<TRIPOS>MOLECULE\nx\n@<TRIPOS>ATOM\n@<TRIPOS>BOND\n", "No atom in this file"),
    ]:
        with pytest.raises(RecipeError, match=message):
            ligands.read_ligand(text)
    big = WATER_SDF.splitlines()
    atoms = [big[5]] * (ligands.MAX_LIGAND_ATOMS + 1)
    with pytest.raises(RecipeError, match="more than the 250 a small molecule may have"):
        ligands.read_ligand("\n".join([*big[:3], f"{len(atoms):>3}  0  0  0  0  0  0  0  0  0999 V2000", *atoms, "M  END"]))


def scene(recipe: dict, given: dict, **more):
    return SCENE.prepare(recipe, BuilderSettings(ambertools=True, **more), given)


def test_a_small_molecule_is_placed_alone_or_follows_a_protein():
    protein = structures.prepare_molecule(VILLIN.read_text())
    ligand = ligands.read_ligand(BENZAMIDINE)
    c, l = protein.report["center_nm"], ligand.report["center_nm"]
    given = {"villin": VILLIN.read_text(), "ben": BENZAMIDINE}
    # attached: its file is in the frame of the file of the protein, wherever the scene then puts the protein
    turn = [0, 0, 90]
    clean, files, report = scene({"membrane": False, "objects": [{"structure": "villin", "name": "Villin", "position": [1, 2, 3], "rotation_deg": turn},
                                                                 {"structure": "ben", "attached_to": "Villin"},
                                                                 {"structure": "ben", "name": "free", "position": [-3, 0, 0]}]}, given)
    attached, free = clean["objects"][1], clean["objects"][2]
    assert attached["attached_to"] == "Villin" and attached["rotation"] == clean["objects"][0]["rotation"]
    delta = [l[i] - c[i] for i in range(3)]
    assert attached["position"] == pytest.approx([1 - delta[1], 2 + delta[0], 3 + delta[2]], abs=1e-3)       # a quarter turn about z
    assert "attached_to" not in free and free["position"] == [-3, 0, 0]
    entry, = clean["scene"]["ligands"]
    assert entry == {"structure": "ben", "resname": "L01", "charge": 1, "input": "mol2", "format": "sdf", "atoms": 18}
    assert clean["ligand_charges"] == {"ben": 1} and clean["scene"]["small_atoms"] == 36 and clean["scene"]["charge"] == 2 + 1 + 1
    assert report["structures"]["ben"]["kind"] == "ligand" and report["structures"]["villin"]["kind"] == "protein"
    assert {"input/ben.sdf", "input/villin.pdb", "ligands/L01.mol2", "solute.pdb", "leap.in", "amber_charges.py"} <= set(files)
    assert files["input/ben.sdf"] == BENZAMIDINE                                   # as it was given: the editor opens it again
    solute = files["solute.pdb"].splitlines()
    small = [line for line in solute if line.startswith("HETATM")]
    assert len(small) == 36 and {line[17:20] for line in small} == {"L01"} and {int(line[22:26]) for line in small} == {37, 38}
    assert solute.count("TER") == 3 and solute[-1] == "END" and small[0][12:16] == " N1 " and small[0][76:78] == " N"
    # the atom of the attached copy is where the turn of the protein sends it
    x, y, z = (float(small[0][i:i + 8]) for i in (30, 38, 46))
    nx, ny, nz = ligand.atoms[0][2:]
    cx, cy, cz = protein.center
    assert (x, y, z) == pytest.approx((-(ny - cy) + 10, (nx - cx) + 20, (nz - cz) + 30), abs=2e-3)
    for recipe, message in [
        ({"objects": [{"structure": "villin"}, {"structure": "ben", "attached_to": "nobody"}]}, "attached_to names 'nobody'"),
        ({"objects": [{"structure": "villin"}, {"structure": "ben", "attached_to": "villin", "position": [0, 0, 0]}]}, "no position or rotation of its own"),
        ({"objects": [{"structure": "villin"}, {"structure": "ben", "name": "a", "position": [9, 0, 0]}, {"structure": "ben", "attached_to": "a"},
                      {"structure": "ben", "attached_to": "ben (2)"}]}, "attached_to names 'ben \\(2\\)'"),
        ({"objects": [{"structure": "villin"}, {"structure": "ben", "position": [9, 0, 0]}], "ligand_charges": {"villin": 1}}, "is not a small molecule"),
        ({"objects": [{"structure": "villin"}, {"structure": "ben", "position": [9, 0, 0]}], "ligand_charges": {"ben": 0.5}}, "whole number"),
        ({"objects": [{"structure": "villin"}, {"structure": "ben", "position": [9, 0, 0]}], "ligand_charges": ["ben"]}, "is an object"),
        ({"objects": [{"structure": "villin", "position": [0, 0, 0]}, {"structure": "ben", "position": [0, 0, 0]}]}, "on top of each other"),
    ]:
        with pytest.raises(RecipeError, match=message):
            scene({"membrane": False, **recipe}, given)
    assert scene({"membrane": False, "objects": [{"structure": "ben", "position": [0, 0, 0]}], "ligand_charges": {"ben": 0}},
                 {"ben": BENZAMIDINE})[0]["scene"]["ligands"][0]["charge"] == 0          # the recipe has the last word
    with pytest.raises(RecipeError, match="Structure x: .*has no hydrogens"):
        scene({"objects": [{"structure": "x"}]}, {"x": "\n".join(line for line in as_pdb(ligand).splitlines() if line[76:78].strip() != "H")})


def test_the_build_of_a_scene_with_small_molecules_parametrizes_them_first(tmp_path):
    settings = BuilderSettings(ambertools=True, amber_python="amber.python")
    given = {"villin": VILLIN.read_text(), "ben": BENZAMIDINE, "wat": as_pdb(ligands.read_ligand(WATER_SDF))}
    recipe = {"objects": [{"structure": "villin", "position": [0, 0, 5]}, {"structure": "wat", "position": [3, 0, 5]},
                          {"structure": "ben", "position": [-3, 0, 5]}], "ligand_charges": {"ben": 1}}
    clean, files, _ = SCENE.prepare(recipe, settings, given)
    assert [s["name"] for s in SCENE.stages(clean)] == ["ligands", "molecules", "membrane", "topology", "convert", "check"]
    assert "GAFF2" in SCENE.stages(clean)[0]["title"] and "ff14SB, Lipid21, GAFF2, TIP3P" in SCENE.stages(clean)[3]["title"]
    assert [(e["structure"], e["resname"], e["input"], e["charge"]) for e in clean["scene"]["ligands"]] == [("wat", "L01", "pdb", 0), ("ben", "L02", "mol2", 1)]
    script = SCENE.script(clean, settings, "gmx")
    assert ("antechamber -i ../ligands/L01.pdb -fi pdb -o L01.gaff.mol2 -fo mol2 -c bcc -nc 0 -at gaff2 -rn L01 -an n -s 2 -pf y" in script
            and "antechamber -i ../ligands/L02.mol2 -fi mol2 -o L02.gaff.mol2 -fo mol2 -c bcc -nc 1 " in script)
    assert "amber.python ../amber_charges.py L02.gaff.mol2 1\n  parmchk2 -i L02.gaff.mol2 -f mol2 -o L02.frcmod -s gaff2" in script
    assert "amber.python ../amber_to_gromacs.py system.prmtop system.inpcrd 0 L01,L02" in script
    assert script.index("stage_ligands") < script.index("stage_molecules") < script.index("stage_membrane")
    for name in ("leap.in", "leap_molecules.in"):
        lines = files[name].splitlines()
        assert lines[3:8] == ["source leaprc.gaff2", "L01 = loadmol2 L01.gaff.mol2", "loadamberparams L01.frcmod", "L02 = loadmol2 L02.gaff.mol2",
                              "loadamberparams L02.frcmod"] and "loadpdb" in lines[8]
    assert "$(" not in script and subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True).returncode == 0
    water = SCENE.prepare({**recipe, "membrane": False}, settings, given)[0]
    assert [s["name"] for s in SCENE.stages(water)] == ["ligands", "topology", "convert", "check"]
    assert "Protein Solvent" in SCENE.protocol(water)["step5_production.mdp"]


def helper(name: str):
    spec = importlib.util.spec_from_file_location(name, HELPERS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_charges_of_a_small_molecule_are_made_to_add_up(tmp_path):
    charges = helper("amber_charges")
    rounded = [0.3331, 0.3331, 0.3331]            # as antechamber leaves them: 0.9993 for a charge of 1
    balanced = charges.balance(rounded, 1)
    assert sum(balanced) == pytest.approx(1.0, abs=1e-9) and max(abs(a - b) for a, b in zip(balanced, rounded)) < 0.001
    assert charges.balance([0.1, -0.1], 0) == [0.1, -0.1]
    path = tmp_path / "L01.gaff.mol2"
    path.write_text("@<TRIPOS>MOLECULE\nL01\n 3 2 1 0 0\nSMALL\nbcc\n\n@<TRIPOS>ATOM\n"
                    "      1 O1           0.0000     0.0000     0.0000 oh         1 L01      -0.333100\n"
                    "      2 H1           0.9572     0.0000     0.0000 ho         1 L01      -0.333100\n"
                    "      3 H2          -0.2400     0.9266     0.0000 ho         1 L01      -0.333100\n"
                    "@<TRIPOS>BOND\n     1     1     2 1\n     2     1     3 1\n")
    done = subprocess.run(["python3", str(HELPERS / "amber_charges.py"), str(path), "-1"], capture_output=True, text=True)
    assert done.returncode == 0 and "brought to -1" in done.stdout, done.stderr
    atoms = path.read_text().split("@<TRIPOS>ATOM\n")[1].split("@<TRIPOS>BOND")[0].splitlines()
    assert sum(float(line.split()[8]) for line in atoms) == pytest.approx(-1.0, abs=1e-9) and atoms[1].split()[:6] == ["2", "H1", "0.9572", "0.0000", "0.0000", "ho"]
    assert path.read_text().endswith("@<TRIPOS>BOND\n     1     1     2 1\n     2     1     3 1\n")
    wrong = subprocess.run(["python3", str(HELPERS / "amber_charges.py"), str(path), "0"], capture_output=True, text=True)
    assert wrong.returncode != 0 and "add up to -1.000, not to the net charge +0" in wrong.stderr


def test_small_molecules_are_held_and_grouped_with_the_proteins():
    convert = helper("amber_to_gromacs")
    top = ("[ defaults ]\n1 2 yes 0.5 0.8333\n\n[ moleculetype ]\nL01 3\n\n[ atoms ]\n"
           "     1    ca      1    L01     C1      1  -0.1  12.010000\n     2    ha      1    L01     H1      2   0.1   1.008000\n"
           "     3    n       1    L01      N      3   0.0  14.010000\n\n[ moleculetype ]\nPA 3\n\n[ atoms ]\n     1 cD 1 PA C12 1 0.0 12.01\n\n"
           "[ system ]\nx\n\n[ molecules ]\nL01 2\n")
    text, counts = convert.restraints(top, ("L01",))
    assert counts["small molecules"] == 2 and counts["backbone"] == 0
    assert "     1 1 POSRES_FC_SC POSRES_FC_SC POSRES_FC_SC\n     3 1 POSRES_FC_SC POSRES_FC_SC POSRES_FC_SC\n#endif" in text      # even an atom named N
    assert convert.restraints(top)[1]["small molecules"] == 0                           # unknown, it would pass for a lipid
    assert convert.groups(["ALA", "L01", "PC", "WAT"], ("L01",)) == {"System": [1, 2, 3, 4], "Protein": [1, 2], "Membrane": [3], "Solvent": [4]}


def test_a_scene_with_small_molecules_is_built_then_simulated(make_app, amber_calls, inputs):
    client = make_app(builder=AMBER)
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Scenes"})
    seen = client.post("/api/builders/inspect", json={"structure": BENZAMIDINE, "scene": True}).json()
    assert seen["kind"] == "ligand" and seen["formula"] == "C7 H9 N2" and seen["original"] == BENZAMIDINE and seen["text"].startswith("HETATM")
    (inputs / "ben.sdf").write_text(BENZAMIDINE)
    assert client.post("/api/builders/inspect", json={"structure_path": str(inputs / "ben.sdf"), "scene": True}).json()["charge"] == 1
    recipe = {"objects": [{"structure": "villin", "position": [0, 0, 5]}, {"structure": "ben", "name": "Benzamidine", "position": [3, 0, 5]},
                          {"structure": "ben", "name": "in the bilayer", "position": [0, 0, 0.5]}]}
    created = client.post("/api/projects/P1/builds", json={"builder": "all_atom_scene", "title": "With a ligand", "recipe": recipe, "queue": True,
                                                           "structures": {"villin": VILLIN.read_text(), "ben": {"path": str(inputs / "ben.sdf")}}})
    assert created.status_code == 200, created.text
    build = created.json()
    assert [s["name"] for s in build["steps"]] == ["ligands", "molecules", "membrane", "topology", "convert", "check"]
    assert build["spec"]["molecule"]["ligands"][0]["resname"] == "L01" and build["spec"]["recipe"]["ligand_charges"] == {"ben": 1}
    done = run_until(manager, "P1", "S1", ("completed", "failed"))
    assert done["status"] == "completed", manager.log_tail("P1", "S1")["text"]
    asked, = calls_of(amber_calls, "antechamber")                                    # once for the two copies
    assert asked["args"][:8] == ["-i", "../ligands/L01.mol2", "-fi", "mol2", "-o", "L01.gaff.mol2", "-fo", "mol2"] and asked["args"][asked["args"].index("-nc") + 1] == "1"
    first, second = calls_of(amber_calls, "tleap")
    assert "L01 = loadmol2 L01.gaff.mol2" in first["commands"] and "loadamberparams L01.frcmod" in second["commands"]
    run_dir = Path(build["folder"])
    log = manager.log_tail("P1", "S1")["text"]
    assert "L01.gaff.mol2: 18 charges" in log and "brought to +1" in log
    top, index = (run_dir / "system" / "topol.top").read_text(), (run_dir / "system" / "index.ndx").read_text()
    assert " L01 " in top and "POSRES_FC_SC" in top and "[ Protein ]" in index and "[ Membrane ]" in index
    assert client.get("/api/projects/P1/simulations/S1/file", params={"path": "input/ben.sdf"}).text == BENZAMIDINE
    sim = new_simulation(manager, run_dir / "system")
    manager.queue("P1", sim["uid"])
    assert run_until(manager, "P1", sim["uid"], ("completed", "failed"))["status"] == "completed"


def test_a_wrong_charge_stops_the_build_at_the_small_molecules(make_app, monkeypatch, amber_calls):
    client = make_app(builder=AMBER)
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Scenes"})
    monkeypatch.setenv("FAKE_ANTECHAMBER_FAIL", "1")
    client.post("/api/projects/P1/builds", json={"builder": "all_atom_scene", "title": "x", "queue": True, "structures": {"ben": BENZAMIDINE},
                                                 "recipe": {"membrane": False, "objects": [{"structure": "ben", "position": [0, 0, 0]}], "ligand_charges": {"ben": 0}}})
    failed = run_until(manager, "P1", "S1", ("completed", "failed"))
    log = manager.log_tail("P1", "S1")["text"]
    assert failed["status"] == "failed" and "in step ligands" in failed["message"] and "Check the net charge" in log
    assert not calls_of(amber_calls, "tleap")


def test_an_agent_places_a_small_molecule_in_its_protein(make_app, inputs, amber_calls):
    client = make_app(builder=AMBER)
    client.post("/api/projects", json={"title": "Scenes"})
    (inputs / "villin.pdb").write_text(VILLIN.read_text())
    (inputs / "ben.sdf").write_text(BENZAMIDINE)
    listed, _ = call(client, "list_builders")
    assert "ligand_charges: Net charge of the small molecules — object." in listed and "attached_to" in listed
    seen, error = call(client, "inspect_structure", {"path": str(inputs / "ben.sdf")})
    assert not error and "a small molecule: C7 H9 N2 (18 atoms with its hydrogens, 121.2 g/mol), net charge +1 from the file" in seen
    built, error = call(client, "create_build", {
        "project": "P1", "builder": "all_atom_scene", "title": "Complex", "queue": False,
        "structures": {"villin": {"path": str(inputs / "villin.pdb")}, "ben": {"path": str(inputs / "ben.sdf")}},
        "recipe": {"membrane": False, "objects": [{"structure": "villin", "name": "Villin", "position": [0, 0, 0]}, {"structure": "ben", "position": [3, 0, 0]}]}})
    assert not error and "Structure ben:\n  a small molecule: C7 H9 N2" in built and "1 kind(s) of small molecule" in built, built


# ------------------------------------------------------ with the real tools
@pytest.mark.gromacs
@REAL_AMBER
@pytest.mark.skipif(not shutil.which("antechamber"), reason="needs antechamber")
def test_ambertools_parametrize_a_small_molecule_that_runs_with_its_protein(amber_manager):
    manager = amber_manager
    manager.create_project("Scenes", owner="alice")
    recipe = {"membrane": False, "box_margin": 1.0, "water_thickness": 1.0, "equilibration_ps": 4,
              "objects": [{"structure": "villin", "position": [0, 0, 0]}, {"structure": "ben", "position": [1.9, 0.4, 0.2]},
                          {"structure": "ben", "position": [-1.9, 0.3, 0.5], "rotation_deg": [0, 90, 0]}]}
    build = manager.create_build("P1", builder="all_atom_scene", title="Villin and benzamidine", roots=[], recipe=recipe,
                                 given={"villin": VILLIN.read_text(), "ben": BENZAMIDINE}, resources={"num_cpus": 2})
    manager.queue("P1", build["uid"])
    done = run_until(manager, "P1", build["uid"], ("completed", "failed"), timeout=1200)
    log = manager.log_tail("P1", build["uid"], 200000)["text"]
    assert done["status"] == "completed", log[-6000:]
    assert "brought to +1" in log and "net charge +0.000" in log or "net charge -0.000" in log
    system = Path(manager.describe(done)["built"]["folder"])
    top = (system / "topol.top").read_text()
    molecules = top.split("[ molecules ]")[1]
    assert "L01" in molecules and json.dumps(molecules.split().count("L01")) == "1" and "POSRES_FC_SC" in top
    sim = new_simulation(manager, system, resources={"num_cpus": 2, "num_gpus": 0}, nsteps={"step5_production": 500})
    manager.queue("P1", sim["uid"])
    ran = run_until(manager, "P1", sim["uid"], ("completed", "failed"), timeout=1800)
    assert ran["status"] == "completed", manager.log_tail("P1", sim["uid"], 8000)["text"]
