"""The lipid library: what the builders can place, and what each lipid is."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import run_until
from nanoflipper import builder, lipids
from nanoflipper.builder import BuilderSettings, RecipeError
from nanoflipper.config import ConfigError, parse_config

SCENE = builder.BUILDERS["all_atom_scene"]
VILLIN = Path(__file__).parent / "data" / "1vii.pdb"
AMBER = {"ambertools": True, "amber_python": "amber-python"}
MARTINI_FILE = """;;;;; Martini 3 - Database of PC, PE, PS, PA and PG phospholipids
;;;;; Version: 3.0.0_v1

;;;;;; Martini lipid topology for C16:0/18:1 PC (POPC), generated using:
;
; Description:
;   A general model phosphatidylcholine (PC) lipid corresponding to atomistic e.g. C16:0/18:1 1-palmitoyl-2-oleoyl (POPC) tails.
; Parameterization:
;   This topology follows the standard Martini 3 lipid definitions.
;@INSANE alhead=C P, allink=G G, altail=CDCC CCCC, alname=POPC, charge=0.0
[moleculetype]
  POPC          1

;;;;;; Martini lipid topology for C16:0/18:1 PG (POPG)
;
; Description:
;   A general model phosphatidylglycerol (PG) lipid corresponding to atomistic e.g. C16:0/18:1 1-palmitoyl-2-oleoyl (POPG) tails.
; Parameterization:
;   Standard.
;@INSANE alhead=GL0 P, allink=G G, altail=CDCC CCCC, alname=POPG, charge=-1.0
[moleculetype]
  POPG          1
"""


def test_the_all_atom_lipids_are_those_of_the_table_of_the_tool():
    table = lipids.amber()
    assert len(table) == 257 and lipids.amber_source().startswith("PACKMOL-Memgen")
    # what Lipid21 builds: five head groups with any two of seven chains, seven sphingomyelins, cholesterol
    by_class = {}
    for entry in table.values():
        by_class.setdefault((entry["class"], entry["experimental"]), []).append(entry["name"])
    assert len(by_class[("glycerophospholipid", False)]) == 5 * 49 and len(by_class[("sphingomyelin", False)]) == 7
    assert by_class[("sterol", False)] == ["CHL1"] and sorted(by_class[("sterol", True)]) == ["CAM", "ERG", "SIT", "STI"]
    popc = table["POPC"]
    assert popc["full_name"] == "1-palmitoyl-2-oleoyl-sn-glycero-3-phosphocholine" and popc["short"] == "16:0/18:1 PC"
    assert popc["head"] == "PC" and popc["head_name"] == "phosphatidylcholine" and popc["tails"] == [["palmitoyl", "16:0"], ["oleoyl", "18:1"]]
    assert popc["charge"] == 0 and popc["area_nm2"] == 0.67 and popc["area_exp_nm2"] == 0.64 and not popc["experimental"]
    assert table["DOPG"]["charge"] == -1 and table["POPS"]["charge"] == -1 and table["POPA"]["charge"] == -1 and table["POPE"]["charge"] == 0
    assert table["SDPE"]["short"] == "18:0/22:6 PE" if "SDPE" in table else table["SHPE"]["short"] == "18:0/22:6 PE"
    assert table["PSM"]["short"] == "sphingomyelin, N-palmitoyl (16:0)" and table["PSM"]["full_name"].startswith("N-palmitoyl-D-erythro-sphingosyl")
    assert table["ERG"]["full_name"] == "ergosterol" and table["ERG"]["experimental"] and "beta extension" in table["ERG"]["note"]
    assert "phopsho" not in json.dumps(table)                             # a misspelling of the table, put right
    assert not [name for name in table if name.endswith("PI")]             # their topology cannot be written for GROMACS
    # every lipid has what the estimates and the description need
    assert all(entry["area_nm2"] > 0 and entry["charge"] in (0, -1) and entry["short"] for entry in table.values())


def test_the_administrator_may_narrow_what_a_scene_holds():
    assert len(lipids.amber_allowed(BuilderSettings())) == 257
    assert len(lipids.amber_allowed(BuilderSettings(amber_lipid_ext=False))) == 253
    assert lipids.amber_allowed(BuilderSettings(amber_lipids=["POPC", "ERG", "NOPE"])) == ["POPC", "ERG"]
    assert lipids.amber_allowed(BuilderSettings(amber_lipids=["POPC", "ERG"], amber_lipid_ext=False)) == ["POPC"]
    assert parse_config({"builder": {"amber_lipid_ext": False}}).builder.amber_lipid_ext is False
    with pytest.raises(ConfigError, match="amber_lipid_ext is true or false"):
        parse_config({"builder": {"amber_lipid_ext": "no"}})
    choices = next(f for f in SCENE.fields(BuilderSettings(ambertools=True)) if f["name"] == "lipids_upper")["choices"]
    assert len(choices) == 257 and {"POPC", "SOPE", "HSM", "CHL1", "ERG"} <= set(choices)
    with pytest.raises(RecipeError, match="ERG"):
        SCENE.prepare({"objects": [], "box_x": 5, "box_y": 5, "lipids_upper": [{"name": "ERG", "ratio": 1}]},
                      BuilderSettings(ambertools=True, amber_lipid_ext=False), {})


def test_a_scene_with_another_sterol_loads_its_parameters_and_says_they_are_experimental(make_app, amber_calls):
    recipe = {"objects": [], "box_x": 5, "box_y": 5, "lipids_upper": [{"name": "POPC", "ratio": 4}, {"name": "ERG", "ratio": 1}],
              "lipids_lower": [{"name": "SOPE", "ratio": 2}, {"name": "LSM", "ratio": 1}, {"name": "SIT", "ratio": 1}]}
    clean, files, _ = SCENE.prepare(recipe, BuilderSettings(ambertools=True), {})
    assert clean["scene"]["lipid_ext"] == ["ERG", "SIT"] and "amber_lipid_ext.py" in files
    assert "source leaprc.lipid21\nsource leaprc.lipid_ext\nsource leaprc.water.tip3p" in files["leap.in"]
    # with a protein, the tleap that gives it its hydrogens before the packing has no lipid to read: no Lipid_ext there
    with_protein, protein_files, _ = SCENE.prepare({**recipe, "objects": [{"structure": "villin", "position": [0, 0, 4]}]},
                                                    BuilderSettings(ambertools=True), {"villin": VILLIN.read_text()})
    assert "lipid_ext" not in protein_files["leap_molecules.in"] and "source leaprc.lipid_ext" in protein_files["leap.in"]
    assert with_protein["scene"]["lipid_ext"] == ["ERG", "SIT"]
    plain, plain_files, _ = SCENE.prepare({**recipe, "lipids_upper": [{"name": "POPC", "ratio": 1}], "lipids_lower": []}, BuilderSettings(ambertools=True), {})
    assert "lipid_ext" not in plain["scene"] and "amber_lipid_ext.py" not in plain_files and "lipid_ext" not in plain_files["leap.in"]
    client = make_app(builder=AMBER)
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Scenes"})
    made = client.post("/api/projects/P1/builds", json={"builder": "all_atom_scene", "title": "With ergosterol", "queue": True, "recipe": recipe})
    assert made.status_code == 200, made.text
    done = run_until(manager, "P1", "S1", ("completed", "failed"))
    script = (Path(made.json()["folder"]) / "job.sh").read_text()
    assert "if ! amber-python ../amber_lipid_ext.py > lipid_ext.dir; then nf_fail" in script and 'tleap -I "$NF_LIPID_EXT" -f ../leap.in' in script
    assert "ERG, SIT: experimental parameters (Lipid_ext" in script and "$(" not in script.replace("$((", "")
    # the fake Python of the tests has no PACKMOL-Memgen: the build stops there, and says what it lacked
    assert done["status"] == "failed" and done["error"].startswith(
        "The job failed in step topology: The parameters of ERG, SIT (Lipid_ext) were not found: they come with PACKMOL-Memgen"), done["error"]
    assert "PACKMOL-Memgen is not a module of this Python" in manager.log_tail("P1", "S1")["text"]


def test_the_lipids_of_a_builder_are_told_with_what_they_are(make_app, tmp_path):
    folder = tmp_path / "martini"
    folder.mkdir()
    (folder / builder.MARTINI_FILES[1]).write_text(MARTINI_FILE)
    client = make_app(builder={**AMBER, "martini_dir": str(folder)})
    amber = client.get("/api/builders/all_atom_scene/lipids").json()
    assert amber["force_field"] == "Lipid21 (AMBER)" and amber["source"].startswith("PACKMOL-Memgen") and len(amber["lipids"]) == 257
    assert "starting guesses" in amber["note"]
    martini = client.get("/api/builders/martini_membrane/lipids").json()
    assert martini["source"] == "martini_v3.0.0_phospholipids_v1.itp 3.0.0_v1" and [l["name"] for l in martini["lipids"]] == ["POPC", "POPG"]
    popg = martini["lipids"][1]
    assert popg["full_name"] == "C16:0/18:1 PG" and popg["charge"] == -1 and popg["head_name"] == "phosphatidylglycerol"
    assert popg["description"].startswith("A general model phosphatidylglycerol (PG) lipid corresponding to atomistic")
    assert client.get("/api/builders/protein_in_water/lipids").status_code == 404
    # without the Martini files, nothing is made up
    bare = make_app(builder=AMBER)
    assert bare.get("/api/builders/martini_membrane/lipids").json()["lipids"] == []
    assert lipids.read_martini("") == {} and lipids.read_martini("no lipid here\n") == {}


def test_a_packing_that_did_not_converge_is_told_on_the_page_of_the_build(make_app, amber_calls, monkeypatch):
    recipe = {"objects": [], "box_x": 5, "box_y": 5, "lipids_upper": [{"name": "POPC", "ratio": 3}, {"name": "CHL1", "ratio": 1}]}
    client = make_app(builder=AMBER)
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Scenes"})
    assert client.post("/api/projects/P1/builds", json={"builder": "all_atom_scene", "title": "A bilayer", "queue": True, "recipe": recipe}).status_code == 200
    assert run_until(manager, "P1", "S1", ("completed", "failed"))["status"] == "completed"
    assert client.get("/api/projects/P1/simulations/S1").json()["warnings"] == []
    # PACKMOL reaches its limit of rounds: the real tool writes its best point all the same, and the build goes on
    monkeypatch.setenv("FAKE_PACKMOL_FORCED", "1")
    assert client.post("/api/projects/P1/builds", json={"builder": "all_atom_scene", "title": "A bilayer", "queue": True, "recipe": recipe}).status_code == 200
    assert run_until(manager, "P1", "S2", ("completed", "failed"))["status"] == "completed"
    told = client.get("/api/projects/P1/simulations/S2").json()["warnings"]
    # the fake system has all its lipid atoms at one point: the helper counts them as it would count real ones
    assert len(told) == 1 and told[0].startswith("PACKMOL stopped at its limit of rounds") and "more packing effort" in told[0]
    assert "pairs of atoms of different molecules start closer than 1 Å (the closest at 0.00 Å)" in told[0]
    assert "** PACKMOL stopped at its limit of rounds" in manager.log_tail("P1", "S2")["text"]
