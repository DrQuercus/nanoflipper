"""The whole chain with a real GROMACS (skipped when ``gmx`` is not in the PATH): a toy bilayer is minimized,
equilibrated and run through a local lane, stopped, then continued from its checkpoint."""
from __future__ import annotations

import time
from pathlib import Path

import pytest

import toy_bilayer
from conftest import make_config, new_simulation, run_until
from nanoflipper import gmxfiles, jobscript
from nanoflipper.manager import Manager
from nanoflipper.scheduler import Scheduler

pytestmark = pytest.mark.gromacs


@pytest.fixture
def manager(tmp_path):
    lane = {"name": "local", "type": "local", "max_jobs": 1, "cpus": 2, "gmx": "gmx", "mdrun_flags": "-ntmpi 1"}
    manager = Manager(make_config(tmp_path, [lane]))
    yield manager
    for sim in manager.db.list_simulations(statuses=("launched", "running")):
        manager.lanes[sim["lane"]].kill(sim)
    manager.db.close()


def run_dir(manager: Manager, sim: dict) -> Path:
    return Path(manager.describe(sim)["folder"])


def test_a_toy_bilayer_runs_from_minimization_to_npt(manager, tmp_path):
    inputs = toy_bilayer.write(tmp_path / "inputs" / "bilayer", production_steps=2000)
    sim = new_simulation(manager, inputs, resources={"num_cpus": 2, "num_gpus": 0})
    assert [(s["name"], s["kind"]) for s in sim["steps"]] == [("step1_em", "minimization"), ("step2_nvt", "md"), ("step3_npt", "md")]
    assert sim["spec"]["index"] == "index.ndx" and sim["steps"][2]["time_ps"] == 40.0
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed"), timeout=180)
    assert sim["status"] == "completed", manager.log_tail("P1", sim["uid"])["text"]
    assert [s["state"] for s in sim["steps"]] == ["completed"] * 3
    folder = run_dir(manager, sim)
    for step in ("step1_em", "step2_nvt", "step3_npt"):
        assert (folder / f"{step}.gro").is_file() and (folder / f"{step}.tpr").is_file()
    # the last structure holds every bead, and the box of the NPT step (grompp read the groups of index.ndx: -n)
    final = (folder / "step3_npt.gro").read_text().splitlines()
    assert int(final[1]) == 600 and len(final[-1].split()) == 3
    assert "GROMACS" in manager.log_tail("P1", sim["uid"])["text"]


def test_a_stopped_simulation_continues_from_its_checkpoint(manager, tmp_path):
    inputs = toy_bilayer.write(tmp_path / "inputs" / "bilayer", production_steps=120_000)
    sim = new_simulation(manager, inputs, resources={"num_cpus": 2, "num_gpus": 0})
    manager.queue("P1", sim["uid"])
    scheduler = Scheduler(manager, interval=0.05)
    end = time.time() + 120
    while time.time() < end:
        scheduler.tick()
        sim = manager.simulation("P1", sim["uid"])
        if sim["status"] != "running" and sim["status"] not in ("queued", "launched"):
            break
        if sim["steps"][2]["state"] == "running":
            break
        time.sleep(0.05)
    assert sim["status"] == "running" and sim["steps"][2]["state"] == "running", manager.log_tail("P1", sim["uid"])["text"]
    time.sleep(1.5)  # mdrun of the long step is well under way
    manager.kill("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("killed", "failed", "completed"), timeout=60, scheduler=scheduler)
    folder = run_dir(manager, sim)
    assert sim["status"] == "killed", manager.log_tail("P1", sim["uid"])["text"]
    assert [s["state"] for s in sim["steps"]] == ["completed", "completed", "incomplete"]
    # what the job script relies on: a stopped mdrun leaves a checkpoint and no final structure
    assert (folder / "step3_npt.cpt").is_file() and not (folder / "step3_npt.gro").exists()

    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed", "killed"), timeout=300, scheduler=scheduler)
    assert sim["status"] == "completed" and sim["launches"] == 2, manager.log_tail("P1", sim["uid"])["text"]
    assert (folder / "step3_npt.gro").is_file()
    assert "Restarting from checkpoint" in (folder / "step3_npt.log").read_text(errors="replace")
    events = (folder / "events.tsv").read_text()
    assert events.count("step\tskipped\tstep1_em") == 1 and events.count("step\tskipped\tstep2_nvt") == 1


def test_an_error_of_grompp_fails_the_step_and_shows_in_the_log(manager, tmp_path):
    inputs = toy_bilayer.write(tmp_path / "inputs" / "bilayer", production_steps=1000)
    topology = inputs / "topol.top"
    topology.write_text(topology.read_text().replace("W 384", "W 383"))  # one water less than in conf.gro
    sim = new_simulation(manager, inputs, resources={"num_cpus": 2, "num_gpus": 0})
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed"), timeout=120)
    assert sim["status"] == "failed" and sim["steps"][0]["state"] == "failed" and "step1_em" in sim["error"]
    assert "does not match" in manager.log_tail("P1", sim["uid"])["text"]


def test_a_run_cut_by_the_time_limit_reaches_its_end_in_several_jobs(manager, tmp_path, monkeypatch):
    monkeypatch.setattr(jobscript, "MIN_SLICE_SECONDS", 1)
    inputs = toy_bilayer.write(tmp_path / "inputs" / "bilayer", production_steps=100_000)
    sim = new_simulation(manager, inputs, resources={"num_cpus": 2, "num_gpus": 0, "time": "0:05"})   # 5 s per job
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed", "killed"), timeout=600)
    assert sim["status"] == "completed" and sim["launches"] >= 2, manager.log_tail("P1", sim["uid"])["text"]
    folder = run_dir(manager, sim)
    log = (folder / "step3_npt.log").read_text(errors="replace")
    assert log.count("Restarting from checkpoint") >= 1 and (folder / "step3_npt.gro").is_file()
    assert gmxfiles.read_log(folder / "step3_npt.log")["step"] == 100_000
    # one continuous series of energies, whatever the number of jobs
    energies = manager.step_energies("P1", sim["uid"], "step3_npt", ["Temperature"])
    assert energies["frames"] == 101 and energies["times"][-1] == 2000.0
    assert energies["times"] == sorted(set(energies["times"]))


def test_a_completed_run_is_extended_with_the_real_tools(manager, tmp_path):
    inputs = toy_bilayer.write(tmp_path / "inputs" / "bilayer", production_steps=2000)   # 40 ps
    sim = new_simulation(manager, inputs, resources={"num_cpus": 2, "num_gpus": 0})
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed"), timeout=180)
    assert sim["status"] == "completed", manager.log_tail("P1", sim["uid"])["text"]
    sim = manager.extend("P1", sim["uid"], 0.06)                                         # 60 ps more
    assert sim["steps"][-1]["nsteps"] == 5000
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed"), timeout=180)
    assert sim["status"] == "completed" and sim["launches"] == 2, manager.log_tail("P1", sim["uid"])["text"]
    folder = run_dir(manager, sim)
    assert gmxfiles.read_log(folder / "step3_npt.log")["step"] == 5000
    assert "Restarting from checkpoint" in (folder / "step3_npt.log").read_text(errors="replace")
    assert (folder / "step3_npt.gro").is_file() and (folder / "step3_npt.before-extension.gro").is_file()
    assert manager.step_energies("P1", sim["uid"], "step3_npt", ["Temperature"])["last_time"] == 100.0
