"""The whole chain with a real GROMACS (skipped when ``gmx`` is not in the PATH): a toy bilayer is minimized,
equilibrated and run through a local lane, stopped, then continued from its checkpoint."""
from __future__ import annotations

import subprocess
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
    # no mdrun_flags: the lane `nanoflipper init` writes, the one a workstation with a GPU failed with
    lane = {"name": "local", "type": "local", "max_jobs": 1, "cpus": 2, "gmx": "gmx"}
    manager = Manager(make_config(tmp_path, [lane]))
    yield manager
    for sim in manager.db.list_simulations(statuses=("launched", "running")):
        manager.lanes[sim["lane"]].kill(sim)
    manager.db.close()


def run_dir(manager: Manager, sim: dict) -> Path:
    return Path(manager.describe(sim)["folder"])


@pytest.fixture(scope="session")
def steps_for(tmp_path_factory):
    """Gives the number of steps the toy system needs to run for some seconds on this machine, measured on a run of
    two seconds. A test that needs a run to outlast a pause or a job sizes it with this: a fixed number of steps is
    over before the job is cut on a fast machine, and takes minutes on a slow one."""
    folder = toy_bilayer.write(tmp_path_factory.mktemp("speed") / "bilayer", production_steps=50_000_000)
    for args in (["grompp", "-f", "step3_npt.mdp", "-c", "conf.gro", "-p", "topol.top", "-n", "index.ndx", "-o", "speed.tpr", "-maxwarn", "1"],
                 ["mdrun", "-deffnm", "speed", "-ntmpi", "1", "-ntomp", "2", "-maxh", "0.0006"]):     # 0.0006 h: two seconds
        subprocess.run(["gmx", *args], cwd=folder, check=True, capture_output=True)
    per_second = max(1000.0, gmxfiles.read_log(folder / "speed.log")["step"] / 2.0)

    def steps(seconds: float, at_least: int) -> int:
        return max(at_least, round(per_second * seconds / 1000) * 1000)

    return steps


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
    # the real GROMACS said it is built with thread-MPI: mdrun ran with one rank
    assert "thread_mpi" in (folder / ".gmx-version").read_text()
    assert "-ntmpi 1" in (folder / "step2_nvt.log").read_text().split("Command line:", 1)[1].split("\n\n", 1)[0]
    for step in ("step1_em", "step2_nvt", "step3_npt"):
        assert (folder / f"{step}.gro").is_file() and (folder / f"{step}.tpr").is_file()
    # the last structure holds every bead, and the box of the NPT step (grompp read the groups of index.ndx: -n)
    final = (folder / "step3_npt.gro").read_text().splitlines()
    assert int(final[1]) == 600 and len(final[-1].split()) == 3
    assert "GROMACS" in manager.log_tail("P1", sim["uid"])["text"]
    # the 3D view: the topology grompp wrote whole, and a film of each step with a trajectory, without the water
    info = manager.view_info("P1", sim["uid"])
    assert info["topology"] == {"source": "grompp", "note": "", "dry_atoms": 216, "atoms": 600, "coarse": True}
    films = {film["step"]: film for film in info["films"] if film["kind"] == "film"}
    assert {"step2_nvt", "step3_npt"} <= set(films) and all(film["atoms"] == 216 for film in films.values())
    assert not list(folder.glob("*.live.xtc")) and not (folder / "view.atoms").exists()
    assert manager.view_frame("P1", sim["uid"], "step3_npt.gro", False)[4:8] == b"CORD"


def test_a_stopped_simulation_continues_from_its_checkpoint(manager, tmp_path, steps_for):
    inputs = toy_bilayer.write(tmp_path / "inputs" / "bilayer", production_steps=steps_for(8, 120_000))     # stopped after 1.5 s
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


def test_a_run_cut_by_the_time_limit_reaches_its_end_in_several_jobs(manager, tmp_path, monkeypatch, steps_for):
    monkeypatch.setattr(jobscript, "MIN_SLICE_SECONDS", 1)
    nsteps = steps_for(10, 100_000)                             # ten seconds of run, in jobs of five
    inputs = toy_bilayer.write(tmp_path / "inputs" / "bilayer", production_steps=nsteps)
    sim = new_simulation(manager, inputs, resources={"num_cpus": 2, "num_gpus": 0, "time": "0:05"})   # 5 s per job
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed", "killed"), timeout=600)
    assert sim["status"] == "completed" and sim["launches"] >= 2, manager.log_tail("P1", sim["uid"])["text"]
    folder = run_dir(manager, sim)
    log = (folder / "step3_npt.log").read_text(errors="replace")
    assert log.count("Restarting from checkpoint") >= 1 and (folder / "step3_npt.gro").is_file()
    assert gmxfiles.read_log(folder / "step3_npt.log")["step"] == nsteps
    # one continuous series of energies, whatever the number of jobs
    energies = manager.step_energies("P1", sim["uid"], "step3_npt", ["Temperature"])
    assert energies["frames"] == nsteps // 1000 + 1 and energies["times"][-1] == pytest.approx(nsteps * 0.02)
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
