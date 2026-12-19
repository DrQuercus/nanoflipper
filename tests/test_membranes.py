"""The membranes of known organisms: what was measured, the model a builder makes of it, what it leaves out."""
from __future__ import annotations

from pathlib import Path

import pytest

from conftest import run_until
from nanoflipper import builder, lipids, membranes
from nanoflipper.builder import BuilderSettings, RecipeError
from test_agent import call
from test_lipids import MARTINI_FILE

SCENE = builder.BUILDERS["all_atom_scene"]
MARTINI = builder.BUILDERS["martini_membrane"]
AMBER = {"ambertools": True, "amber_python": "amber-python"}
ALL_ATOM = list(lipids.amber())


def by_name(entries):
    return {entry["name"]: entry for entry in entries}


def test_every_membrane_says_where_its_numbers_come_from():
    presets = by_name(membranes.for_builder("all_atom_scene", ALL_ATOM))
    assert list(presets) == ["ecoli_inner", "bsubtilis", "erythrocyte", "popc", "popc_cholesterol"]
    for entry in presets.values():
        assert entry["available"] and entry["title"] and entry["summary"]
        # a membrane of an organism has measurements, each with an article that has a PubMed id and a DOI
        assert bool(entry["measured"]) == (entry["kind"] == "organism") == bool(entry["approximations"])
        cited = {ref["key"] for ref in entry["references"]}
        assert cited == {item["reference"] for item in entry["measured"]}
        for ref in entry["references"]:
            assert ref["pmid"].isdigit() and ref["doi"].startswith("10.") and ref["url"] == f"https://doi.org/{ref['doi']}"
            assert str(ref["year"]) in ref["text"] and ref["title"] in ref["text"]
        # every lipid of the model exists, and says what it stands for when the membrane is one of an organism
        for row in entry["lipids_upper"] + entry["lipids_lower"]:
            assert row["name"] in ALL_ATOM and row["ratio"] > 0 and bool(row["stands_for"]) == (entry["kind"] == "organism")
    assert {ref["key"]: ref["pmid"] for entry in presets.values() for ref in entry["references"]} == {
        "romantsov2009": "19539601", "bogdanov2020": "32537497", "bernat2016": "27550437", "willdigg2021": "34046426",
        "kingston2011": "21542858", "lorent2020": "32367017"}
    assert "author correction" in presets["erythrocyte"]["references"][0]["note"].lower()


def test_the_model_of_a_membrane_follows_from_what_was_measured():
    presets = by_name(membranes.for_builder("all_atom_scene", ALL_ATOM))
    # E. coli: PE 79, PG 18, cardiolipin 4 mol% (Romantsov 2009, Table 1); each cardiolipin becomes two PG
    coli = presets["ecoli_inner"]
    assert coli["measured"][0]["values"] == [["PE", 79], ["PG", 18], ["cardiolipin", 4]] and coli["measured"][0]["where"] == "Table 1"
    assert membranes.composition(coli["lipids_upper"]) == [{"name": "POPE", "ratio": 79.0}, {"name": "POPG", "ratio": 18.0 + 2 * 4}]
    assert coli["lipids_lower"] == [] and not coli["asymmetric"] and "two phosphates and four acyl chains" in coli["approximations"][0]
    assert coli["measured"][2]["values"] == [["PE", "61 ± 3"]]
    # B. subtilis: the middle of the ranges measured at 24 h (Bernat 2016), cardiolipin as two PG
    subtilis = presets["bsubtilis"]
    assert membranes.composition(subtilis["lipids_upper"]) == [{"name": "POPG", "ratio": 67 + 2 * 4.5}, {"name": "POPE", "ratio": 26.0}]
    assert "(approximate)" in subtilis["title"] and any("glucolipids" in text for text in subtilis["approximations"])
    assert any("branched" in text for text in subtilis["approximations"]) and any("Lysyl-" in text for text in subtilis["approximations"])
    # the erythrocyte (Lorent 2020, Table 1): each leaflet as published, to the last species
    red = presets["erythrocyte"]
    outer, inner = red["measured"][0]["values"], red["measured"][1]["values"]
    assert round(sum(value for _, value in outer), 6) == 100.0 and round(sum(value for _, value in inner), 6) == 100.0
    assert red["asymmetric"] and len(red["lipids_upper"]) == 9 and len(red["lipids_lower"]) == 8
    for rows, measured in ((red["lipids_upper"], outer), (red["lipids_lower"], inner)):
        phospholipids = sum(row["ratio"] for row in rows if row["name"] != "CHL1")
        left_out = sum(value for name, value in measured if name.startswith("PI "))
        assert round(phospholipids + left_out, 6) == 100.0            # only phosphatidylinositol is left out
        cholesterol = next(row["ratio"] for row in rows if row["name"] == "CHL1")
        assert abs(cholesterol / (cholesterol + phospholipids) - 0.40) < 0.0005       # 40 mol% of each leaflet
    upper = {row["name"]: row["ratio"] for row in red["lipids_upper"]}
    lower = {row["name"]: row["ratio"] for row in red["lipids_lower"]}
    assert upper["PSM"] == 22.4 and upper["OSM"] == 18.5 and upper["SSM"] == 14.4 and upper["POPC"] == 22.2
    assert lower["PAPS"] == 33.1 and lower["OAPE"] == round(6.9 + 13.7 + 3.7, 1) and lower["POPC"] == 13.0 + 7.0
    # what cannot be built is said, with the measurement that shows why
    missing = {item["membrane"]: item for item in membranes.not_offered()}
    assert "lysyl-PG 11-22 %" in missing["Staphylococcus aureus"]["why"] and missing["Staphylococcus aureus"]["reference"]["pmid"] == "25226591"
    assert "Cardiolipin" in missing["Mitochondria, inner membrane"]["why"] and missing["Mitochondria, inner membrane"]["reference"] is None


def test_a_recipe_takes_the_lipids_of_a_known_membrane():
    settings = BuilderSettings(ambertools=True)
    clean = SCENE.prepare({"objects": [], "box_x": 8, "box_y": 8, "membrane_preset": "ecoli_inner"}, settings, {})[0]
    assert clean["membrane_preset"] == "ecoli_inner"
    assert clean["lipids_upper"] == clean["lipids_lower"] == [{"name": "POPE", "ratio": 79.0}, {"name": "POPG", "ratio": 26.0}]
    red = SCENE.prepare({"objects": [], "box_x": 10, "box_y": 10, "membrane_preset": "erythrocyte"}, settings, {})[0]
    assert red["membrane_preset"] == "erythrocyte" and [l["name"] for l in red["lipids_lower"]][:2] == ["PAPS", "OAPE"]
    assert "--lipids PAPS:OAPE:POPC:PHPE:POPE:DPPC:PSM:CHL1//POPC:PSM:OSM:SSM:PAPC:SOPC:DOPC:SAPS:CHL1" in SCENE.script(red, settings, "gmx")
    # the log of the build says where the composition comes from
    script = SCENE.script(clean, settings, "gmx")
    assert "echo 'Membrane: Escherichia coli, inner membrane (exponential growth)'" in script
    assert "measured (Romantsov 2009, Table 1;" in script and "PE 79, PG 18, cardiolipin 4" in script and "doi:10.1016/j.bbamem.2009.06.010" in script
    assert "$(" not in script.replace("$((", "")
    # leaflets given with the preset win, and the recipe no longer bears its name
    changed = SCENE.prepare({"objects": [], "box_x": 8, "box_y": 8, "membrane_preset": "ecoli_inner",
                             "lipids_upper": [{"name": "POPE", "ratio": 3}, {"name": "POPG", "ratio": 1}]}, settings, {})[0]
    assert changed["membrane_preset"] == "" and "Membrane: Escherichia" not in SCENE.script(changed, settings, "gmx")
    same = SCENE.prepare({"objects": [], "box_x": 8, "box_y": 8, "membrane_preset": "ecoli_inner",
                          "lipids_upper": [{"name": "POPG", "ratio": 26}, {"name": "POPE", "ratio": 79}]}, settings, {})[0]
    assert same["membrane_preset"] == "ecoli_inner"
    plain = SCENE.prepare({"objects": [], "box_x": 8, "box_y": 8}, settings, {})[0]
    assert plain["membrane_preset"] == "" and plain["lipids_upper"] == [{"name": "POPC", "ratio": 1.0}]
    with pytest.raises(RecipeError, match="'yeast' is not a known membrane of this builder .ecoli_inner, bsubtilis, erythrocyte"):
        SCENE.prepare({"objects": [], "box_x": 8, "box_y": 8, "membrane_preset": "yeast"}, settings, {})
    # a server that does not place a lipid of the model says so
    narrow = BuilderSettings(ambertools=True, amber_lipids=["POPC", "POPE"])
    with pytest.raises(RecipeError, match="membrane_preset ecoli_inner: This server does not place POPG"):
        SCENE.prepare({"objects": [], "box_x": 8, "box_y": 8, "membrane_preset": "ecoli_inner"}, narrow, {})
    assert "ecoli_inner" not in next(f for f in SCENE.fields(narrow) if f["name"] == "membrane_preset")["choices"]


def test_a_martini_membrane_takes_the_models_its_lipids_allow(tmp_path):
    folder = tmp_path / "martini"
    folder.mkdir()
    (folder / builder.MARTINI_FILES[1]).write_text(MARTINI_FILE.replace("POPG", "POPE").replace("PG", "PE") + MARTINI_FILE.split(";;;;;; Martini lipid topology for C16:0/18:1 PG")[1].join(["\n;;;;;; Martini lipid topology for C16:0/18:1 PG", ""]))
    settings = BuilderSettings(martini_dir=str(folder))
    assert sorted(MARTINI.lipids(settings)) == ["POPC", "POPE", "POPG"]
    presets = by_name(membranes.for_builder("martini_membrane", MARTINI.lipids(settings)))
    assert presets["ecoli_inner"]["available"] and presets["bsubtilis"]["available"] and presets["popc"]["available"]
    assert not presets["erythrocyte"]["available"] and "neither sphingomyelin nor cholesterol" in presets["erythrocyte"]["reason"]
    assert not presets["popc_cholesterol"]["available"]
    assert next(f for f in MARTINI.fields(settings) if f["name"] == "membrane_preset")["choices"] == ["", "ecoli_inner", "bsubtilis", "popc"]
    clean = MARTINI.clean({"membrane_preset": "bsubtilis"}, settings, False)
    assert clean["membrane_preset"] == "bsubtilis" and clean["lipids_upper"] == [{"name": "POPG", "ratio": 76.0}, {"name": "POPE", "ratio": 26.0}]
    script = MARTINI.script(clean, settings, "gmx")
    assert "-u POPG:76 -u POPE:26" in script and "echo 'Membrane: Bacillus subtilis, phospholipids of the membrane (approximate)'" in script
    with pytest.raises(RecipeError, match="membrane_preset erythrocyte: The Martini 3.0.0 lipid file has neither"):
        MARTINI.clean({"membrane_preset": "erythrocyte"}, settings, False)


def test_a_recipe_is_checked_before_it_is_built(make_app):
    client = make_app(builder=AMBER)
    client.post("/api/projects", json={"title": "Scenes"})
    checked = client.post("/api/builders/all_atom_scene/check", json={"recipe": {
        "objects": [], "box_x": 4, "box_y": 4, "membrane_preset": "erythrocyte", "force_field": "ff19SB", "time_step": "4", "seed": 7}})
    assert checked.status_code == 200, checked.text
    data = checked.json()
    assert data["builder"] == "all_atom_scene" and data["recipe"]["membrane_preset"] == "erythrocyte" and data["recipe"]["seed"] == 7
    assert [stage["name"] for stage in data["stages"]] == ["membrane", "topology", "convert", "check"]
    assert data["preset"]["title"].startswith("Human erythrocyte") and data["summary"]["box_nm"][:2] == [4.0, 4.0]
    warnings = [item["text"] for item in data["advice"] if item["level"] == "warning"]
    notes = [item["text"] for item in data["advice"] if item["level"] == "note"]
    assert warnings[0].startswith("ff19SB with TIP3P water") and "doi:10.1021/acs.jctc.9b00591" in warnings[0]
    # 16 nm² of leaflet: the rarest lipids of the model come to less than half a molecule, which the tool rounds to none
    assert any(text.startswith("The upper leaflet has room for about 42 lipids") and "SAPS (0.4)" in text and "places none" in text
               for text in warnings)
    assert any(text.startswith("The lower leaflet has room for about 35 lipids") and "PSM (0.4)" in text for text in warnings)
    assert any("Human erythrocyte" in text for text in notes) and any(text.startswith("4 fs with a bilayer") for text in notes)
    assert any(text.startswith("The seed of the velocities is fixed") for text in notes)
    # nothing was created
    assert client.get("/api/projects/P1").json()["status_counts"] == {}
    # a bilayer away from what Lipid21 was validated with
    other = client.post("/api/builders/all_atom_scene/check", json={"recipe": {
        "objects": [], "box_x": 6, "box_y": 6, "force_field": "ff19SB", "water": "opc", "cutoff": "1.2", "lipids_upper": [{"name": "POPC", "ratio": 4}, {"name": "ERG", "ratio": 1}]}}).json()
    told = [item["text"] for item in other["advice"]]
    assert any(text.startswith("A bilayer in OPC water: Lipid21 was validated in TIP3P water") for text in told)
    assert any(text.startswith("A bilayer with a cut-off of 1.2 nm") for text in told) and any(text.startswith("ERG: parameters from Lipid_ext") for text in told)
    assert not any("ff19SB with TIP3P" in text for text in told)
    thick = client.post("/api/builders/all_atom_scene/check", json={"recipe": {"objects": [], "box_x": 6, "box_y": 6, "water_thickness": 10}}).json()
    assert [item["text"][:72] for item in thick["advice"]] == ["10 nm of water above and below: PACKMOL-Memgen uses 1.75 nm by default, "]
    quiet = client.post("/api/builders/all_atom_scene/check", json={"recipe": {"objects": [], "box_x": 6, "box_y": 6}}).json()
    assert quiet["advice"] == [] and quiet["preset"] is None
    # a small molecule alone in water can have a box under twice the cut-off
    small = {**quiet["recipe"], "membrane": False, "scene": {**quiet["recipe"]["scene"], "box_nm": [2.4, 2.4, 2.4]}}
    assert [item["text"][:46] for item in SCENE.advice(small, BuilderSettings(ambertools=True))] == ["The box is 2.4 nm in its shortest direction: G"]
    # what the creation of the build would refuse is refused the same way
    refused = client.post("/api/builders/all_atom_scene/check", json={"recipe": {"objects": [], "box_x": 5, "box_y": 5, "water": "tip5p"}})
    assert refused.status_code == 400 and "tip5p" in refused.json()["detail"]
    assert client.post("/api/builders/all_atom_scene/check", json={"recipe": {}, "title": "x"}).status_code == 400
    assert client.post("/api/builders/nothing/check", json={"recipe": {}}).status_code == 400


def test_the_membranes_are_listed_for_people_and_for_agents(make_app, amber_calls):
    client = make_app(builder=AMBER)
    data = client.get("/api/builders/all_atom_scene/membranes").json()
    assert [entry["name"] for entry in data["membranes"]] == ["ecoli_inner", "bsubtilis", "erythrocyte", "popc", "popc_cholesterol"]
    assert data["not_offered"][0]["membrane"] == "Staphylococcus aureus" and data["not_offered"][0]["reference"]["doi"] == "10.1371/journal.pone.0107426"
    assert client.get("/api/builders/protein_in_water/membranes").status_code == 404
    text, failed = call(client, "list_membranes")
    assert not failed and "ecoli_inner — Escherichia coli, inner membrane (exponential growth)" in text
    assert "measured (Romantsov 2009, Table 1; phospholipids of whole cells in exponential growth" in text and "PE 79, PG 18, cardiolipin 4" in text
    assert "upper leaflet: POPE 79, POPG 26" in text and "lower leaflet: the same as the upper one" in text
    assert "POPG: PG, 18 mol%, and cardiolipin, 4 mol%, as two PG each (18 + 2 × 4)" in text
    assert "PMID 19539601, https://doi.org/10.1016/j.bbamem.2009.06.010" in text and "Staphylococcus aureus: Its phospholipids were measured" in text
    assert "membrane_preset" in call(client, "list_builders")[0]
    # an agent reads the recipe before building: nothing is created, and the advice of the server is told
    client.post("/api/projects", json={"title": "Scenes"})
    asked = {"project": "P1", "builder": "all_atom_scene", "title": "Inner membrane", "check_only": True,
             "recipe": {"objects": [], "box_x": 6, "box_y": 6, "membrane_preset": "ecoli_inner", "force_field": "ff19SB"}}
    text, failed = call(client, "create_build", asked)
    assert not failed and text.startswith("Nothing was created. The build would run 4 stages:") and "WARNING: ff19SB with TIP3P water" in text
    assert "The membrane is the model \"Escherichia coli, inner membrane (exponential growth)\"" in text and "    - Cardiolipin is in neither Lipid21" in text
    assert client.get("/api/projects/P1").json()["status_counts"] == {}
    text, failed = call(client, "create_build", {**asked, "check_only": False, "queue": False, "recipe": {"objects": [], "box_x": 6, "box_y": 6}})
    assert not failed and "Created the build P1/S1" in text and "The server has no warning for this recipe." in text
    # an agent builds from the name alone
    made = client.post("/api/projects/P1/builds", json={"builder": "all_atom_scene", "title": "Inner membrane", "queue": True,
                                                        "recipe": {"objects": [], "box_x": 6, "box_y": 6, "membrane_preset": "ecoli_inner"}})
    assert made.status_code == 200, made.text
    uid = made.json()["uid"]
    done = run_until(client.app.state.manager, "P1", uid, ("completed", "failed"))
    assert done["status"] == "completed", done["error"]
    log = client.app.state.manager.log_tail("P1", uid, 40_000)["text"]
    assert "Membrane: Escherichia coli, inner membrane (exponential growth)" in log and "model: Cardiolipin is in neither Lipid21" in log
    assert "source: Romantsov T, Guan Z, Wood JM (2009) Cardiolipin and the osmotic stress responses of bacteria." in log
    assert "POPE:POPG" in Path(made.json()["folder"], "job.sh").read_text()
