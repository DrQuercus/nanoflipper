"""The builders: what is kept of a structure, how a recipe is checked, what is written, and whole builds."""
from __future__ import annotations

import json
import os
import shutil
import re
import subprocess
from pathlib import Path

import pytest

from conftest import as_user, cryoplug_auth, make_config, new_simulation, run_until
from nanoflipper import builder, jobscript
from nanoflipper.builder import BuilderSettings, RecipeError
from nanoflipper.config import ConfigError, parse_config
from nanoflipper.manager import Manager, ManagerError

VILLIN = Path(__file__).parent / "data" / "1vii.pdb"
PDB = """HEADER    TEST
MODEL        1
ATOM      1  N   ALA A   1      10.000  10.000  10.000  1.00  0.00           N
ATOM      2  CA AALA A   1      11.000  10.000  10.000  0.60  0.00           C
ATOM      3  CA BALA A   1      11.200  10.000  10.000  0.40  0.00           C
ATOM      4  N   GLY A   2      12.000  10.000  10.000  1.00  0.00           N
ATOM      5  N   LYS B   1      10.000  30.000  10.000  1.00  0.00           N
HETATM    6  O   HOH A 101      15.000  15.000  15.000  1.00  0.00           O
HETATM    7  O   HOH A 102      16.000  15.000  15.000  1.00  0.00           O
HETATM    8  PG  ATP A 201      17.000  15.000  15.000  1.00  0.00           P
ENDMDL
MODEL        2
ATOM      1  N   ALA A   1      50.000  50.000  50.000  1.00  0.00           N
ENDMDL
"""
MARTINI = {"lipids_upper": [{"name": "POPC", "ratio": 7}, {"name": "POPS", "ratio": 3}]}


@pytest.fixture
def martini_dir(tmp_path) -> Path:
    folder = tmp_path / "martini"
    folder.mkdir()
    for name in builder.MARTINI_FILES:
        (folder / name).write_text("; a Martini file\n")
    (folder / builder.MARTINI_FILES[1]).write_text("[ moleculetype ]\n; name nrexcl\nPOPC 1\n\n[moleculetype]\nPOPS  1\n\n[ moleculetype ]\nXYPC 1\n")
    return folder


def settings(martini: Path | None = None) -> BuilderSettings:
    return BuilderSettings(martini_dir=str(martini) if martini else "")


# -------------------------------------------------------------- structures
def test_the_protein_of_a_pdb_file_is_kept_and_the_rest_reported():
    text, report = builder.clean_pdb(PDB)
    lines = text.splitlines()
    assert [line[12:16].strip() + line[17:20] + line[21] for line in lines if line.startswith("ATOM")] == ["NALAA", "CAALAA", "NGLYA", "NLYSB"]
    assert all(line[16] == " " for line in lines if line.startswith("ATOM"))            # one conformation, unmarked
    assert lines.count("TER") == 2 and lines[-1] == "END"                               # a break between the chains
    assert report == {"chains": {"A": 2, "B": 1}, "residues": 3, "atoms": 4, "size_nm": [0.2, 2.0, 0.0], "diameter_nm": 2.01,
                      "removed": {"ATP": 1, "HOH": 2}}
    villin = builder.clean_pdb(VILLIN.read_text())[1]
    assert villin["residues"] == 36 and villin["atoms"] == 295 and 3.0 < villin["diameter_nm"] < 3.4
    for bad in ("", "not a pdb at all\n", "HETATM    1  O   HOH A   1      15.000  15.000  15.000\n"):
        with pytest.raises(RecipeError, match="No protein"):
            builder.clean_pdb(bad)
    with pytest.raises(RecipeError, match="not a PDB file"):
        builder.clean_pdb("ATOM      1  N   ALA A   1      here    there  nowhere  1.00  0.00\n")


# ----------------------------------------------------------------- recipes
def test_a_recipe_is_completed_with_defaults_and_checked():
    water = builder.get("protein_in_water")
    recipe = water.clean({"box_distance": 1.5, "production_ns": 250}, settings(), True)
    assert recipe["force_field"] == "amber99sb-ildn" and recipe["water"] == "tip3p" and recipe["box_distance"] == 1.5
    assert recipe["neutralize"] is True and recipe["salt"] == 0.15 and recipe["production_ns"] == 250
    for bad, message in [({"force_field": "amber99; rm -rf /"}, "force_field"), ({"water": "vodka"}, "water"),
                         ({"box_distance": 0.1}, "box_distance"), ({"box_distance": "1.2"}, "box_distance"),
                         ({"neutralize": "yes"}, "neutralize"), ({"temperature": True}, "temperature"), ({"salt": -1}, "salt")]:
        with pytest.raises(RecipeError, match=message):
            water.clean(bad, settings(), True)
    with pytest.raises(RecipeError, match="needs the structure"):
        water.clean({}, settings(), False)
    with pytest.raises(RecipeError, match="Unknown builder"):
        builder.get("nuclear_reactor")
    assert water.unknown_keys({"box_distance": 1, "colour": "blue"}, settings()) == {"colour"}


def test_a_martini_recipe_names_lipids_of_the_martini_files(martini_dir):
    membrane = builder.get("martini_membrane")
    assert membrane.available(settings()) == (False, "The administrator has not said where the Martini 3 files are ([builder] martini_dir).")
    with pytest.raises(RecipeError, match="martini_dir"):
        membrane.clean(MARTINI, settings(), False)
    conf = settings(martini_dir)
    assert membrane.lipids(conf) == ["POPC", "POPS", "XYPC"]                           # read from the file of the lab
    assert "DOPC" in membrane.lipids(settings(Path("/nonexistent")))                   # else the common ones
    recipe = membrane.clean(MARTINI, conf, True)
    assert recipe["lipids_lower"] == recipe["lipids_upper"] and recipe["protein"] is True and recipe["box_z"] == 10.0
    assert membrane.clean({**MARTINI, "lipids_lower": [{"name": "xypc", "ratio": 1}]}, conf, False)["lipids_lower"] == [{"name": "XYPC", "ratio": 1.0}]
    assert membrane.clean({}, conf, False)["lipids_upper"] == [{"name": "POPC", "ratio": 1.0}]     # the default of the field
    for bad, message in [({"lipids_upper": []}, "at least one lipid"), ({"lipids_upper": [{"name": "CHOL", "ratio": 1}]}, "not a lipid"),
                         ({"lipids_upper": [{"name": "POPC", "ratio": 0}]}, "ratio"), ({"lipids_upper": "POPC"}, "list"),
                         ({"lipids_upper": [{"name": "POPC", "ratio": 1}, {"name": "POPC", "ratio": 2}]}, "twice"),
                         ({"lipids_upper": [{"name": "POPC; echo x", "ratio": 1}]}, "not a lipid"),
                         ({**MARTINI, "box_x": 1}, "box_x")]:
        with pytest.raises(RecipeError, match=message):
            membrane.clean(bad, conf, False)


def test_the_settings_of_a_martini_system_reach_its_tools_and_its_protocol(martini_dir):
    membrane = builder.get("martini_membrane")
    conf = settings(martini_dir)
    usual = membrane.clean(MARTINI, conf, True)
    script = membrane.script(usual, conf, "gmx")
    # the elastic network of the recipe replaces the one the line of the administrator holds
    assert "martinize2 -f ../input.pdb -x protein_cg.pdb -o protein.top -ff martini3001 -p backbone -cys auto -dssp -ignh -elastic -ef 700 -el 0.5 -eu 0.9\n" in script
    assert " -a 0.6 " in script
    chosen = membrane.clean({**MARTINI, "elastic_force": 1000, "elastic_upper": 1.0, "neutral_termini": True, "area_per_lipid": 0.55,
                             "time_step": "10", "trajectory_ps": 50, "seed": 3}, conf, True)
    script = membrane.script(chosen, conf, "gmx")
    assert "-cys auto -dssp -ignh -elastic -ef 1000 -el 0.5 -eu 1 -nt\n" in script and " -a 0.55 " in script
    loose = membrane.script(membrane.clean({**MARTINI, "elastic_network": False}, conf, True), conf, "gmx")
    assert "-elastic" not in loose and "-ef" not in loose and "-cys auto -dssp -ignh\n" in loose
    production = jobscript.read_mdp(membrane.protocol(chosen)["step6_production.mdp"])
    assert production["dt"] == "0.01" and production["nstxout_compressed"] == "5000"            # a frame every 50 ps at 10 fs
    assert jobscript.read_mdp(membrane.protocol(chosen)["step2_equilibration.mdp"])["gen_seed"] == "3"
    assert jobscript.read_mdp(membrane.protocol(usual)["step6_production.mdp"])["dt"] == "0.02"
    assert jobscript.read_mdp(membrane.protocol(usual)["step5_equilibration.mdp"])["nstxout_compressed"] == "5000"
    with pytest.raises(RecipeError, match="elastic_lower must be under elastic_upper"):
        membrane.clean({**MARTINI, "elastic_lower": 0.9, "elastic_upper": 0.6}, conf, True)
    # every field of every builder says what it is for
    for maker in builder.BUILDERS.values():
        for entry in maker.fields(BuilderSettings(martini_dir=str(martini_dir), ambertools=True)):
            assert entry.get("help"), f"{maker.name}.{entry['name']} has no description"
            assert set(entry.get("labels") or {}) <= set(entry.get("choices") or []), entry["name"]


def test_the_production_of_a_protein_in_water_takes_the_settings_asked():
    water = builder.get("protein_in_water")
    recipe = water.clean({"thermostat": "nose-hoover", "barostat": "parrinello-rahman", "trajectory_ps": 2, "seed": 11}, settings(), True)
    files = {name: jobscript.read_mdp(text) for name, text in water.protocol(recipe).items()}
    production = files["step4_production.mdp"]
    assert production["tcoupl"] == "nose-hoover" and production["pcoupl"] == "Parrinello-Rahman" and production["tau_p"] == "5.0"
    assert production["nstxout_compressed"] == "1000" and production["nstenergy"] == "5000"
    # the equilibration keeps the couplings that settle a system, and the seed starts it
    assert files["step3_npt.mdp"]["tcoupl"] == "v-rescale" and files["step3_npt.mdp"]["pcoupl"] == "c-rescale"
    assert files["step2_nvt.mdp"]["gen_seed"] == "11" and files["step3_npt.mdp"]["nstxout_compressed"] == "5000"
    usual = {name: jobscript.read_mdp(text) for name, text in water.protocol(water.clean({}, settings(), True)).items()}
    assert usual["step4_production.mdp"]["tcoupl"] == "v-rescale" and usual["step4_production.mdp"]["pcoupl"] == "c-rescale"
    assert usual["step4_production.mdp"]["nstxout_compressed"] == "5000" and usual["step2_nvt.mdp"]["gen_seed"] == "-1"
    fast = jobscript.read_mdp(water.protocol(water.clean({"time_step": "4", "trajectory_ps": 10}, settings(), True))["step4_production.mdp"])
    assert fast["dt"] == "0.004" and fast["nstxout_compressed"] == "2500"


def test_the_protocol_follows_the_recipe(martini_dir):
    water = builder.get("protein_in_water")
    recipe = water.clean({"temperature": 310, "equilibration_ps": 50, "production_ns": 10}, settings(), True)
    protocol = water.protocol(recipe)
    assert list(protocol) == ["step1_minimization.mdp", "step2_nvt.mdp", "step3_npt.mdp", "step4_production.mdp"]
    described = [jobscript.describe_step(name[:-4], name, text) for name, text in protocol.items()]
    assert [(s["kind"], s["nsteps"], s.get("time_ps")) for s in described] == [
        ("minimization", 50000, None), ("md", 25000, 50.0), ("md", 25000, 50.0), ("md", 5_000_000, 10000.0)]
    nvt, production = jobscript.read_mdp(protocol["step2_nvt.mdp"]), jobscript.read_mdp(protocol["step4_production.mdp"])
    assert nvt["define"] == "-DPOSRES" and nvt["ref_t"] == "310 310" and nvt["tc_grps"] == "Protein non-Protein" and nvt["pcoupl"] == "no"
    assert "define" not in production and production["pcoupl"] == "c-rescale" and production["rvdw"] == "1.0" and production["dispcorr"] == "EnerPres"
    assert production["dt"] == "0.002"
    # at 4 fs: only the production takes the longer step (the hydrogens are made heavy in the topology itself)
    fast = water.protocol(water.clean({"temperature": 310, "equilibration_ps": 50, "production_ns": 10, "time_step": 4}, settings(), True))
    steps = [jobscript.describe_step(name[:-4], name, text) for name, text in fast.items()]
    assert [(s["nsteps"], s.get("dt_ps"), s.get("time_ps")) for s in steps] == [
        (50000, None, None), (25000, 0.002, 50.0), (25000, 0.002, 50.0), (2_500_000, 0.004, 10000.0)]
    read = [jobscript.read_mdp(text) for text in fast.values()]
    assert not any("mass_repartition_factor" in r for r in read)
    assert read[3]["nstxout_compressed"] == "2500" and read[2]["nstxout_compressed"] == "5000" and read[3]["constraints"] == "h-bonds"
    assert read[3]["lincs_order"] == "6" and read[3]["lincs_iter"] == "2" and "lincs_order" not in read[2]   # the constraints kept accurate at 4 fs
    with pytest.raises(RecipeError, match="time_step"):
        water.clean({"time_step": 3}, settings(), True)
    script = water.script(water.clean({"time_step": 4}, settings(), True), settings(), "gmx")
    assert "grompp -f step4_production.mdp" in script and "awk -v heavy=3.024 -f ../heavy_hydrogens.awk" in script and "-heavyh" not in script
    usual = water.script(water.clean({}, settings(), True), settings(), "gmx")
    assert "step4_production.mdp" not in usual and "awk" not in usual
    assert "heavy_hydrogens.awk" in water.helper_files(water.clean({"time_step": 4}, settings(), True))
    assert list(water.helper_files(water.clean({}, settings(), True))) == ["ions.mdp"]
    charmm = jobscript.read_mdp(water.protocol(water.clean({"force_field": "charmm27"}, settings(), True))["step4_production.mdp"])
    assert charmm["rvdw"] == "1.2" and charmm["vdw_modifier"] == "force-switch" and charmm["rvdw_switch"] == "1.0"

    membrane = builder.get("martini_membrane")
    conf = settings(martini_dir)
    alone = membrane.protocol(membrane.clean({**MARTINI, "production_ns": 500}, conf, False))
    steps = [jobscript.describe_step(name[:-4], name, text) for name, text in alone.items()]
    assert [s["name"] for s in steps] == ["step1_minimization", "step2_equilibration", "step3_equilibration", "step4_equilibration",
                                          "step5_equilibration", "step6_production"]
    assert [s.get("dt_ps") for s in steps[1:]] == [0.002, 0.005, 0.01, 0.02, 0.02] and steps[-1]["time_ps"] == 500_000.0
    production = jobscript.read_mdp(alone["step6_production.mdp"])
    assert production["tc_grps"] == "Membrane Solvent" and production["pcoupltype"] == "semiisotropic" and "define" not in production
    assert "define" not in jobscript.read_mdp(alone["step1_minimization.mdp"])
    with_protein = membrane.protocol(membrane.clean(MARTINI, conf, True))
    assert jobscript.read_mdp(with_protein["step1_minimization.mdp"])["define"] == "-DFLEXIBLE"
    equilibration = jobscript.read_mdp(with_protein["step3_equilibration.mdp"])
    assert equilibration["define"] == "-DPOSRES" and equilibration["tc_grps"] == "Protein Membrane Solvent" and equilibration["ref_t"] == "310 310 310"
    assert "define" not in jobscript.read_mdp(with_protein["step6_production.mdp"])


def test_the_script_of_a_build_is_valid_bash_and_holds_only_checked_values(martini_dir, tmp_path):
    conf = settings(martini_dir)
    for name, recipe, has_structure in [("protein_in_water", {"salt": 0.0, "neutralize": False}, True),
                                        ("protein_in_water", {"cation": "K", "box_type": "cubic"}, True),
                                        ("martini_membrane", MARTINI, True), ("martini_membrane", MARTINI, False)]:
        maker = builder.get(name)
        clean = maker.clean(recipe, conf, has_structure)
        functions = maker.script(clean, conf, "gmx")
        steps = [{"name": stage["name"]} for stage in maker.stages(clean)]
        for stage in steps:
            assert f"stage_{stage['name']}() {{" in functions
        sim = {"project_uid": "P1", "uid": "S1", "created_by": "alice", "spec": {"steps": steps}}
        for lane in ({"name": "local", "type": "local"}, {"name": "rfhpc6", "type": "slurm", "ssh": "nanoflipper@rfhpc6", "mem": "8G"}):
            cfg = parse_config({"lanes": [lane]}).lanes[0]
            script = jobscript.render_build(sim, tmp_path, cfg, {"num_cpus": 4, "num_gpus": 0}, functions, "export REGISTRY=1", "export BUILDER=1")
            path = tmp_path / "job.sh"
            path.write_text(script)
            assert subprocess.run(["bash", "-n", str(path)], capture_output=True).returncode == 0, script
            assert "$(" not in script.replace("$((", "") and "`" not in script        # see the job script: no command substitution
            assert "export REGISTRY=1\nexport BUILDER=1\nset -u" in script and "nf_stage check" in script
            assert ("#SBATCH --job-name=nf-alice-P1S1" in script) == (lane["type"] == "slurm") and "--gres" not in script
    assert "cp solvated.gro system.gro" in builder.get("protein_in_water").script(
        builder.get("protein_in_water").clean({"salt": 0.0, "neutralize": False}, conf, True), conf, "gmx")
    martini = builder.get("martini_membrane").script(builder.get("martini_membrane").clean(MARTINI, conf, True), conf, "gmx")
    assert "-u POPC:7 -u POPS:3 -l POPC:7 -l POPS:3 -sol W -salt 0.15 -f protein_cg.pdb -dm 0 -center" in martini
    assert f"cp {martini_dir}/martini_v3.0.0.itp" in martini and '"Protein" not resname POPC POPS W NA CL' in martini
    with pytest.raises(jobscript.SpecError):
        jobscript.render_build({"project_uid": "P1", "uid": "S1", "spec": {"steps": [{"name": "x; rm -rf /"}]}}, tmp_path,
                               parse_config({}).lanes[0], {"num_cpus": 1, "num_gpus": 0}, "")


def test_the_builder_section_of_the_configuration():
    conf = parse_config({"builder": {"martini_dir": "/srv/data/logiciels/martini/3.0.0", "registry": ["insane", "vermouth"],
                                     "force_fields": ["charmm36-jul2022", "amber99sb-ildn"], "setup": "module load martini\n"}})
    assert conf.builder.registry == ["insane", "vermouth"] and conf.builder.force_fields[0] == "charmm36-jul2022"
    assert conf.builder.setup == "module load martini" and parse_config({}).builder.martini_dir == ""
    for bad in ({"martini_dir": "relative/path"}, {"martini_dir": "/srv/$(reboot)"}, {"force_fields": []}, {"registry": "insane"},
                {"colour": "blue"}, {"force_fields": ["a b"]}):
        with pytest.raises(ConfigError):
            parse_config({"builder": bad})


# ------------------------------------------------------------ whole builds
def test_a_protein_is_built_then_simulated(make_app, tmp_path):
    client = make_app()
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Soluble"})
    offered = {b["name"]: b for b in client.get("/api/builders").json()}
    assert offered["protein_in_water"]["available"] and not offered["martini_membrane"]["available"]
    assert [f["name"] for f in offered["protein_in_water"]["fields"]][:4] == ["force_field", "water", "box_type", "box_distance"]
    seen = client.post("/api/builders/inspect", json={"structure": PDB}).json()
    assert seen["residues"] == 3 and seen["removed"] == {"ATP": 1, "HOH": 2}
    assert client.post("/api/builders/inspect", json={"structure": "nothing"}).status_code == 400
    created = client.post("/api/projects/P1/builds", json={"builder": "protein_in_water", "title": "Peptide in water", "structure": PDB,
                                                           "recipe": {"box_distance": 1.5, "production_ns": 5}, "queue": True})
    assert created.status_code == 200, created.text
    build = created.json()
    assert build["kind"] == "build" and build["status"] == "queued" and build["built"] is None and build["resources"]["num_gpus"] == 0
    assert [s["name"] for s in build["steps"]] == ["topology", "box", "solvate", "ions", "index", "check"]
    assert build["spec"]["molecule"]["residues"] == 3 and build["spec"]["recipe"]["box_distance"] == 1.5
    run_dir = Path(build["folder"])
    assert "HOH" not in (run_dir / "input.pdb").read_text()
    assert json.loads((run_dir / "system" / "recipe.json").read_text())["recipe"]["production_ns"] == 5
    done = run_until(manager, "P1", "S1", ("completed", "failed"))
    assert done["status"] == "completed", manager.log_tail("P1", "S1")["text"]
    build = client.get("/api/projects/P1/simulations/S1").json()
    assert build["progress"] == 1.0 and build["built"] == {"particles": 1, "box_nm": [3.0, 3.0, 3.0], "folder": str(run_dir / "system")}
    assert {"system.gro", "topol.top", "index.ndx", "posre.itp", "step1_minimization.mdp", "step4_production.mdp", "recipe.json"} <= {
        p.name for p in (run_dir / "system").iterdir()}
    top = (run_dir / "system" / "topol.top").read_text()
    assert "force field amber99sb-ildn, water tip3p" in top and "SOL 900" in top and top.rstrip().endswith("NA 3\nCL 3")
    assert client.get("/api/projects/P1").json()["simulations"][0]["kind"] == "build"
    # the inputs it made are found like any folder of inputs, and a simulation runs from them
    found = client.get("/api/fs", params={"path": build["built"]["folder"]}).json()["detected"]
    assert found["structure"] == "system.gro" and found["topology"] == "topol.top" and len(found["steps"]) == 4
    sim = client.post("/api/projects/P1/simulations", json={"title": "Run", "input_dir": build["built"]["folder"], "queue": True})
    assert sim.status_code == 200, sim.text
    assert run_until(manager, "P1", "S2", ("completed", "failed"))["status"] == "completed"
    assert client.get("/api/projects/P1/simulations/S2").json()["kind"] == "simulation"
    assert client.post("/api/projects/P1/simulations/S1/extend", json={"time_ns": 1}).status_code == 400    # a build is not extended
    assert [e["action"] for e in client.get("/api/audit").json()].count("create_build") == 1


def test_a_build_that_fails_says_where_and_continues_from_there(make_app, monkeypatch, tmp_path):
    client = make_app()
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Soluble"})
    monkeypatch.setenv("FAKE_GMX_BUILD_FAIL", "solvate")
    client.post("/api/projects/P1/builds", json={"builder": "protein_in_water", "title": "Peptide", "structure": PDB, "queue": True})
    failed = run_until(manager, "P1", "S1", ("completed", "failed"))
    assert failed["status"] == "failed" and "in step solvate" in failed["message"]
    assert [s["state"] for s in failed["steps"]] == ["completed", "completed", "failed", "pending", "pending", "pending"]
    assert "Residue 'XYZ' not found" in manager.log_tail("P1", "S1")["text"]
    monkeypatch.delenv("FAKE_GMX_BUILD_FAIL")
    client.post("/api/projects/P1/simulations/S1/queue")
    assert run_until(manager, "P1", "S1", ("completed", "failed"))["status"] == "completed"
    calls = [json.loads(line)["args"][0] for line in (tmp_path / "gmx_calls.jsonl").read_text().splitlines()]
    assert calls.count("pdb2gmx") == 1 and calls.count("editconf") == 1 and calls.count("solvate") == 2    # done stages are not run again


def test_a_martini_membrane_is_built_with_and_without_a_protein(make_app, martini_dir):
    client = make_app(builder={"martini_dir": str(martini_dir)})
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Membranes"})
    for uid, structure, stages in [("S1", PDB, ["protein", "membrane", "topology", "index", "check"]),
                                   ("S2", None, ["membrane", "topology", "index", "check"])]:
        body = {"builder": "martini_membrane", "title": "Bilayer", "recipe": MARTINI, "queue": True}
        if structure:
            body["structure"] = structure
        created = client.post("/api/projects/P1/builds", json=body)
        assert created.status_code == 200 and [s["name"] for s in created.json()["steps"]] == stages, created.text
        done = run_until(manager, "P1", uid, ("completed", "failed"))
        assert done["status"] == "completed", manager.log_tail("P1", uid)["text"]
        system = Path(created.json()["folder"]) / "system"
        top = (system / "topol.top").read_text()
        assert top.startswith('#include "martini_v3.0.0.itp"\n#include "martini_v3.0.0_phospholipids_v1.itp"')
        molecules = top.split("[ molecules ]\n")[1].split("\n")
        assert ("molecule_0    1" in molecules) == bool(structure) and "Protein 1" not in top and '#include "martini.itp"' not in top
        assert ('#include "molecule_0.itp"' in top) == bool(structure) and (system / "molecule_0.itp").exists() == bool(structure)
        assert "NA  30" in top.split("\n") and "CL  20" in top.split("\n") and "NA+" not in top     # the names Martini 3 gives the ions
        assert "NA+" not in (system / "system.gro").read_text() and {p.name for p in system.glob("martini_v3*.itp")} == set(builder.MARTINI_FILES)
        assert len(client.get("/api/fs", params={"path": str(system)}).json()["detected"]["steps"]) == 6


def test_what_a_build_request_must_get_right(make_app, cryoplug, martini_dir):
    client = make_app(cryoplug_auth(cryoplug))
    alice, bob = as_user(client, cryoplug, "alice"), as_user(client, cryoplug, "bob")
    token = {"Authorization": "Bearer cpt_token-of-alice"}
    client.post("/api/projects", json={"title": "Alice's"}, headers=alice)
    build = lambda body, headers=alice: client.post("/api/projects/P1/builds", json=body, headers=headers)  # noqa: E731
    base = {"builder": "protein_in_water", "title": "Peptide", "structure": PDB}
    assert build(base, bob).status_code == 404                                                # not his project
    assert build(base, token).status_code == 200                                              # an agent builds too
    for body, message in [({**base, "builder": "time_machine"}, "Unknown builder"), ({**base, "title": ""}, "title"),
                          ({**base, "recipe": {"colour": "blue"}}, "Unknown field"), ({**base, "recipe": ["a"]}, "recipe is an object"),
                          ({**base, "structure": "junk"}, "No protein"), ({"builder": "protein_in_water", "title": "x"}, "needs the structure"),
                          ({**base, "structure_path": "/etc/passwd", "structure": ""}, "outside the folders"),
                          ({**base, "lane": "moon"}, "Unknown lane"), ({**base, "colour": 1}, "Unknown field"),
                          ({"builder": "martini_membrane", "title": "x", "recipe": MARTINI}, "martini_dir")]:
        answer = build(body)
        assert answer.status_code in (400, 403) and message in answer.json()["detail"], (body, answer.text)
    assert len(client.get("/api/projects/P1", headers=alice).json()["simulations"]) == 1      # nothing is left of a refusal


def test_an_agent_builds_through_its_tools(make_app, tmp_path):
    from test_agent import call

    client = make_app()
    manager = client.app.state.manager
    shutil.copy(VILLIN, tmp_path / "inputs" / "villin.pdb") if (tmp_path / "inputs").exists() else None
    (tmp_path / "inputs").mkdir(exist_ok=True)
    shutil.copy(VILLIN, tmp_path / "inputs" / "villin.pdb")
    call(client, "create_project", {"title": "Soluble"})
    listed, error = call(client, "list_builders")
    assert not error and "protein_in_water — Protein in water" in listed and "box_distance: Distance to the box edge — number from 0.8 to 5 nm; default 1.2" in listed
    assert "martini_membrane — Martini 3 membrane (NOT AVAILABLE" in listed and 'default [{"name": "POPC", "ratio": 1}]' in listed
    created, error = call(client, "create_build", {"project": "P1", "builder": "protein_in_water", "title": "Villin",
                                                   "structure_path": str(tmp_path / "inputs" / "villin.pdb"), "recipe": '{"box_distance": 1.0}'})
    assert not error and "Created the build P1/S1" in created and "Molecule: 36 residues, 295 atoms" in created and "queued" in created
    run_until(manager, "P1", "S1", ("completed", "failed"))
    state, _ = call(client, "get_simulation", {"simulation": "P1/S1"})
    assert "Built: 1 particles" in state and 'create_simulation with input_dir="' in state and "Hydrogens and topology (pdb2gmx)" in state
    refused, error = call(client, "create_build", {"project": "P1", "builder": "protein_in_water", "title": "x", "recipe": "not json"})
    assert error and "'recipe' must be an object" in refused
    refused, error = call(client, "create_build", {"project": "P1", "builder": "protein_in_water", "title": "x"})
    assert error and "needs the structure" in refused


# ------------------------------------------------------ with the real tools
@pytest.fixture
def real_manager(tmp_path):
    lane = {"name": "local", "type": "local", "max_jobs": 1, "cpus": 2, "gmx": "gmx", "mdrun_flags": "-ntmpi 1"}
    section = {"martini_dir": os.environ["NANOFLIPPER_MARTINI_DIR"]} if os.environ.get("NANOFLIPPER_MARTINI_DIR") else {}
    manager = Manager(make_config(tmp_path, [lane], builder=section))
    yield manager
    for sim in manager.db.list_simulations(statuses=("launched", "running")):
        manager.lanes[sim["lane"]].kill(sim)
    manager.db.close()


def build_and_run(manager: Manager, uid_build: str, **short) -> dict:
    done = run_until(manager, "P1", uid_build, ("completed", "failed"), timeout=600)
    assert done["status"] == "completed", manager.log_tail("P1", uid_build, 6000)["text"]
    built = manager.describe(done)["built"]
    sim = new_simulation(manager, Path(built["folder"]), resources={"num_cpus": 2, "num_gpus": 0}, nsteps=short)
    manager.queue("P1", sim["uid"])
    ran = run_until(manager, "P1", sim["uid"], ("completed", "failed"), timeout=900)
    assert ran["status"] == "completed", manager.log_tail("P1", sim["uid"], 6000)["text"]
    return built


@pytest.mark.gromacs
def test_gromacs_builds_a_protein_in_water_that_runs(real_manager):
    manager = real_manager
    manager.create_project("Soluble", owner="alice")
    build = manager.create_build("P1", builder="protein_in_water", title="Villin", roots=[], structure=VILLIN.read_text(),
                                 recipe={"box_distance": 1.0, "equilibration_ps": 2}, resources={"num_cpus": 2})
    manager.queue("P1", build["uid"])
    built = build_and_run(manager, build["uid"], step4_production=1000)
    assert 8000 < built["particles"] < 12000 and built["box_nm"][0] > 4.5
    with pytest.raises(ManagerError):
        manager.extend("P1", build["uid"], 1)


@pytest.mark.gromacs
def test_gromacs_runs_a_protein_at_four_femtoseconds(real_manager):
    manager = real_manager
    manager.create_project("Soluble", owner="alice")
    build = manager.create_build("P1", builder="protein_in_water", title="Villin, 4 fs", roots=[], structure=VILLIN.read_text(),
                                 recipe={"box_distance": 1.0, "equilibration_ps": 2, "time_step": 4}, resources={"num_cpus": 2})
    manager.queue("P1", build["uid"])
    build_and_run(manager, build["uid"], step4_production=1000)                 # 4 ps of production at 4 fs
    job = manager.log_tail("P1", build["uid"], 200000)["text"]
    assert "check_production.tpr" in job and "hydrogens made 3.024 Da in topol.top" in job   # grompp took the 4 fs production at build time
    run = [sim for sim in manager.db.list_simulations("P1") if (sim["spec"].get("kind") or "simulation") == "simulation"][-1]
    assert run["status"] == "completed" and run["spec"]["steps"][-1]["dt_ps"] == 0.004 and run["spec"]["steps"][-1]["time_ps"] == 4.0
    folder = Path(manager.describe(run)["folder"])
    assert "LINCS WARNING" not in (folder / "step4_production.log").read_text()
    # the run file of the production holds hydrogens three times heavier in the protein, and water as its model has it
    dump = subprocess.run(["gmx", "dump", "-s", str(folder / "step4_production.tpr")], capture_output=True, text=True).stdout
    masses = [float(m) for m in re.findall(r"ptype=\s+Atom, m= ?([0-9.e+-]+), q=", dump)]
    assert masses.count(3.024) > 250 and masses.count(1.008) == 2 and not [m for m in masses if m < 1.0]
    # and the awk that makes them heavy keeps the mass of every molecule
    top = (folder / "topol.top").read_text()
    rows = [line.split() for line in top.split("[ atoms ]")[1].split("[ bonds ]")[0].splitlines() if line.strip() and line.split()[0].isdigit()]
    assert sum(float(row[7]) for row in rows) == pytest.approx(4191.94, abs=0.05)   # villin with its hydrogens, as pdb2gmx weighs it


@pytest.mark.gromacs
@pytest.mark.skipif(not (shutil.which("insane") and shutil.which("martinize2") and os.environ.get("NANOFLIPPER_MARTINI_DIR")),
                    reason="needs insane, martinize2 and NANOFLIPPER_MARTINI_DIR (the Martini 3 .itp files)")
@pytest.mark.parametrize("with_protein", [True, False], ids=["with a protein", "bilayer alone"])
def test_the_martini_tools_build_a_membrane_that_runs(real_manager, with_protein):
    manager = real_manager
    manager.create_project("Membranes", owner="alice")
    recipe = {"lipids_upper": [{"name": "POPC", "ratio": 7}, {"name": "POPS", "ratio": 3}], "lipids_lower": [{"name": "POPE", "ratio": 1}],
              "box_x": 7, "box_y": 7, "box_z": 9}
    build = manager.create_build("P1", builder="martini_membrane", title="Membrane", roots=[], recipe=recipe, resources={"num_cpus": 2},
                                 structure=VILLIN.read_text() if with_protein else None)
    manager.queue("P1", build["uid"])
    built = build_and_run(manager, build["uid"], step5_equilibration=2000, step6_production=2000)
    assert 2500 < built["particles"] < 6000 and built["box_nm"] == [7.0, 7.0, 9.0]
    top = (Path(built["folder"]) / "topol.top").read_text()
    assert ("molecule_0" in top) == with_protein and "POPE" in top and "POPS" in top and "NA+" not in top
