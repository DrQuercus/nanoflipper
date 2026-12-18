"""Analyses of a trajectory: the job that runs the GROMACS tools, what is read of its files, and the whole chain."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

import toy_bilayer
from conftest import make_config, new_simulation, run_until
from nanoflipper import analysis, gmxfiles, jobscript
from nanoflipper.manager import Manager, ManagerError
from test_agent import call


def test_the_files_of_the_tools_are_read_as_curves(tmp_path):
    path = tmp_path / "rmsd.xvg"
    path.write_text('# made by gmx rms\n@    title "RMSD"\n@    xaxis  label "Time (ns)"\n@    yaxis  label "RMSD (nm)"\n@TYPE xy\n'
                    '@ s0 legend "Backbone"\n   0.0000000    0.0004974\n   0.1000000    0.1014196\n   0.2000000    0.1314196\n   broken line\n')
    data = analysis.read_xvg(path)
    assert data == {"xlabel": "Time (ns)", "ylabel": "RMSD (nm)", "legends": ["Backbone"], "x": [0.0, 0.1, 0.2],
                    "columns": [[0.0004974, 0.1014196, 0.1314196]], "points": 3}
    assert analysis.read_xvg(tmp_path / "missing.xvg") is None
    (tmp_path / "empty.xvg").write_text("# nothing\n@ title \"x\"\n")
    assert analysis.read_xvg(tmp_path / "empty.xvg") is None
    long = tmp_path / "long.xvg"
    long.write_text("\n".join(f"{i} {i * 2}" for i in range(10 * analysis.MAX_POINTS)) + "\n")
    thinned = analysis.read_xvg(long)
    assert thinned["points"] == 10 * analysis.MAX_POINTS and len(thinned["x"]) == analysis.MAX_POINTS and thinned["x"][1] == 10.0
    # the two layers of phosphates of a bilayer: the peaks on each side of its middle
    z = [i / 10 for i in range(-40, 41)]
    density = [300 if abs(abs(x) - 1.9) < 0.05 else 100 if abs(abs(x) - 1.7) < 0.05 else 0 for x in z]
    assert analysis.thickness(z, density) == pytest.approx(3.8)
    assert analysis.thickness(z, [0.0] * len(z)) is None and analysis.thickness([0.5, 1.0], [10, 20]) is None
    assert analysis.film_skip(None) == 1 and analysis.film_skip(250) == 1 and analysis.film_skip(251) == 2 and analysis.film_skip(100_001) == 401
    assert gmxfiles.mdp_value("dt = 0.002 ; fs\nnstxout_compressed = 5000\n", ("nstxout-compressed", "nstxtcout")) == "5000"
    assert gmxfiles.mdp_value("; nstxtcout = 1\nNstxtcOut=250", ("nstxout-compressed", "nstxtcout")) == "250" and gmxfiles.mdp_value("dt = 1", ("x",)) == ""


def test_the_script_of_an_analysis_is_valid_bash_and_reads_the_run_it_is_given(tmp_path):
    spec = {"kind": "analysis", "parent": "S1", "parent_dir": "/srv/data/nanoflipper/P1/S1", "step": "step4_production", "trajectory": "xtc",
            "skip": 7, "ligands": ["L01", "L02"], "steps": analysis.stages()}
    text = analysis.script(spec)
    assert "NF_TPR=/srv/data/nanoflipper/P1/S1/step4_production.tpr" in text and "NF_XTC=/srv/data/nanoflipper/P1/S1/step4_production.xtc" in text
    assert "-o ../results/film.xtc -skip 7" in text and "nf_group Ligands 'resname L01 L02' dry.tpr dry.ndx" in text
    assert "rmsd_ligands.xvg" in text and "printf 'Phosphates\\nPhosphates\\nWater\\nProtein\\n'" in text
    assert [s["name"] for s in analysis.stages()] == ["groups", "trajectory", "rmsd", "rmsf", "gyration", "density", "film"]
    assert all(f"stage_{stage['name']}()" in text for stage in analysis.stages())
    assert "Ligands" not in analysis.script({**spec, "ligands": []}).split("stage_rmsd")[0]
    sim = {"uid": "S2", "project_uid": "P1", "spec": spec}
    lane = make_config(tmp_path).lanes[0]
    job = jobscript.render_build(sim, tmp_path, lane, {"num_cpus": 2}, text, output="results", done="analysis written")
    path = tmp_path / "job.sh"
    path.write_text(job)
    assert subprocess.run(["bash", "-n", str(path)], capture_output=True).returncode == 0
    assert "$(" not in job and "`" not in job and "mkdir -p work results" in job and "(analysis)" in job


def completed_simulation(make_manager, inputs) -> tuple[Manager, dict]:
    manager = make_manager()
    sim = new_simulation(manager, inputs)
    manager.queue("P1", sim["uid"])
    done = run_until(manager, "P1", sim["uid"], ("completed", "failed"))
    assert done["status"] == "completed", manager.log_tail("P1", sim["uid"])["text"]
    return manager, done


def test_a_simulation_is_analysed_by_a_job(make_manager, inputs, tmp_path, monkeypatch):
    manager, sim = completed_simulation(make_manager, inputs)
    made = manager.create_analysis("P1", sim["uid"], created_by="alice")
    assert made["title"] == "Analysis of S1, step10_npt" and made["spec"]["step"] == "step10_npt" and made["spec"]["skip"] == 1
    assert made["resources"]["num_gpus"] == 0 and [s["name"] for s in made["steps"]][:2] == ["groups", "trajectory"]
    manager.queue("P1", made["uid"])
    done = run_until(manager, "P1", made["uid"], ("completed", "failed"))
    assert done["status"] == "completed", manager.log_tail("P1", made["uid"])["text"]
    found = manager.analysis_results("P1", made["uid"])
    results = found["results"]
    assert found["parent"] == "S1" and found["step"] == "step10_npt" and found["status"] == "completed"
    assert results["groups"]["Phosphates"] == 80 and results["groups"]["System"] == 1000
    assert results["rmsd"]["x"][-1] == 2.0 and results["rmsd"]["unit"] == "nm" and results["rmsd"]["last"] == pytest.approx(0.0894, abs=1e-3)
    assert results["rmsd"]["mean_second_half"] > results["rmsd"]["mean"] and results["gyration"]["first"] == pytest.approx(1.2)
    assert results["rmsf"]["max_at"] == 6 and len(results["rmsf"]["y"]) == 36
    assert set(results["density"]["series"]) == {"Phosphates", "Water", "Protein"} and results["density"]["thickness_nm"] == pytest.approx(3.8, abs=0.21)
    assert results["film"] == {"structure": "results/film.gro", "trajectory": "results/film.xtc", "size": results["film"]["size"]}
    folder = Path(manager.describe(done)["folder"])
    assert not (folder / "work" / "whole.xtc").exists() and (folder / "results" / "groups.tsv").read_text().startswith("System\t1000\n")
    # the simulation knows its analyses, an analysis its simulation
    assert manager.describe(manager.simulation("P1", "S1"))["analyses"] == [{"uid": made["uid"], "title": made["title"], "status": "completed", "step": "step10_npt"}]
    assert manager.describe(done)["parent"] == "S1" and manager.describe(done)["kind"] == "analysis"
    # a system without protein nor bilayer: the stages say so and the job still ends well, with the film alone
    monkeypatch.setenv("FAKE_GMX_NO_GROUPS", "Protein,Backbone,CAlpha,Phosphates")
    bare = manager.create_analysis("P1", "S1", step="step2_nvt", title="Only a film")
    manager.queue("P1", bare["uid"])
    done = run_until(manager, "P1", bare["uid"], ("completed", "failed"))
    log = manager.log_tail("P1", bare["uid"])["text"]
    assert done["status"] == "completed" and "no protein in this system: no RMSD" in log and "no lipid phosphate in this system" in log
    assert set(manager.analysis_results("P1", bare["uid"])["results"]) == {"groups", "film"}


def test_what_cannot_be_analysed_is_refused(make_manager, inputs, monkeypatch):
    manager = make_manager()
    sim = new_simulation(manager, inputs)
    with pytest.raises(ManagerError, match="No step of this simulation has written a trajectory yet"):
        manager.create_analysis("P1", sim["uid"])
    manager.queue("P1", sim["uid"])
    run_until(manager, "P1", sim["uid"], ("completed", "failed"))
    with pytest.raises(ManagerError, match="has no dynamics step named 'step9'"):
        manager.create_analysis("P1", sim["uid"], step="step9")
    with pytest.raises(ManagerError, match="has no dynamics step named 'step1_em'"):          # a minimization has no trajectory to analyse
        manager.create_analysis("P1", sim["uid"], step="step1_em")
    made = manager.create_analysis("P1", sim["uid"])
    with pytest.raises(ManagerError, match="is an analysis: a simulation is what is analysed"):
        manager.create_analysis("P1", made["uid"])
    with pytest.raises(ManagerError, match="is not an analysis"):
        manager.analysis_results("P1", sim["uid"])
    with pytest.raises(ManagerError):
        manager.extend("P1", made["uid"], 1)
    # a tool that fails stops the job at its stage, with what it said
    monkeypatch.setenv("FAKE_GMX_ANALYSIS_FAIL", "rmsf")
    manager.queue("P1", made["uid"])
    failed = run_until(manager, "P1", made["uid"], ("completed", "failed"))
    assert failed["status"] == "failed" and "in step rmsf" in failed["message"]
    assert "atom numbers below and above natoms" in manager.log_tail("P1", made["uid"])["text"]
    assert "rmsd" in manager.analysis_results("P1", made["uid"])["results"]                 # what was done before is there


def test_analyses_are_asked_and_read_through_the_api_and_by_an_agent(make_app, inputs):
    client = make_app()
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Runs"})
    client.post("/api/projects/P1/simulations", json={"title": "Run", "input_dir": str(inputs), "queue": True})
    run_until(manager, "P1", "S1", ("completed", "failed"))
    asked = client.post("/api/projects/P1/simulations/S1/analyses", json={})
    assert asked.status_code == 200 and asked.json()["kind"] == "analysis" and asked.json()["status"] == "queued", asked.text
    assert client.post("/api/projects/P1/simulations/S1/analyses", json={"speed": 2}).status_code == 400
    assert client.post("/api/projects/P1/simulations/S2/analyses", json={}).status_code == 400
    run_until(manager, "P1", "S2", ("completed", "failed"))
    read = client.get("/api/projects/P1/simulations/S2/results").json()
    assert read["results"]["rmsd"]["title"] == "RMSD of the backbone" and read["results"]["film"]["trajectory"] == "results/film.xtc"
    assert client.get("/api/projects/P1/simulations/S1/results").status_code == 404
    assert client.get("/api/projects/P1/simulations/S1").json()["analyses"][0]["uid"] == "S2"
    assert client.get("/api/projects/P1/simulations/S2/file", params={"path": "results/film.xtc"}).status_code == 200
    assert "create_analysis" in [entry["action"] for entry in client.get("/api/audit").json()]
    started, error = call(client, "analyze_simulation", {"simulation": "P1/S1", "step": "step2_nvt"})
    assert not error and "P1/S3" in started and "get_analysis" in started, started
    run_until(manager, "P1", "S3", ("completed", "failed"))
    told, error = call(client, "get_analysis", {"simulation": "P1/S3"})
    assert not error, told
    h = [0.02 * frame ** 0.5 for frame in range(10, 21)]                  # the second half of what the fake gmx rms writes
    assert "Analysis P1/S3 of P1/S1, step step2_nvt: completed" in told and f"RMSD of the backbone: {round(sum(h) / len(h), 4):g} nm over the second half of 2 ns" in told
    assert "bilayer: 3.8 nm between its two layers of phosphates" in told and "most mobile residue: 6" in told and "film" in told
    refused, error = call(client, "get_analysis", {"simulation": "P1/S1"})
    assert error and "is not an analysis" in refused


# ------------------------------------------------------ with the real tools
@pytest.mark.gromacs
def test_gromacs_analyses_a_toy_bilayer(tmp_path):
    lane = {"name": "local", "type": "local", "max_jobs": 1, "cpus": 2, "gmx": "gmx", "mdrun_flags": "-ntmpi 1"}
    manager = Manager(make_config(tmp_path, [lane]))
    try:
        inputs = toy_bilayer.write(tmp_path / "inputs" / "bilayer", production_steps=20_000)
        sim = new_simulation(manager, inputs, resources={"num_cpus": 2, "num_gpus": 0})
        manager.queue("P1", sim["uid"])
        assert run_until(manager, "P1", sim["uid"], ("completed", "failed"), timeout=300)["status"] == "completed"
        made = manager.create_analysis("P1", sim["uid"])
        manager.queue("P1", made["uid"])
        done = run_until(manager, "P1", made["uid"], ("completed", "failed"), timeout=300)
        log = manager.log_tail("P1", made["uid"], 100000)["text"]
        assert done["status"] == "completed", log
        results = manager.analysis_results("P1", made["uid"])["results"]
        # the toy bilayer: 72 lipids with a phosphate bead each, no protein
        assert results["groups"]["Phosphates"] == 72 and "Protein" not in results["groups"] and "no protein in this system" in log
        assert set(results) == {"groups", "density", "area", "film"}
        assert 1.5 < results["density"]["thickness_nm"] < 3.5 and set(results["density"]["series"]) == {"Phosphates", "Water"}
        assert results["area"]["lipids_per_leaflet"] == 36 and results["area"]["mean"] == pytest.approx(16 / 36, rel=0.25)
        folder = Path(manager.describe(done)["folder"])
        assert (folder / "results" / "film.xtc").stat().st_size > 1000 and (folder / "results" / "film.gro").read_text().count("\n") > 216
    finally:
        for running in manager.db.list_simulations(statuses=("launched", "running")):
            manager.lanes[running["lane"]].kill(running)
        manager.db.close()
