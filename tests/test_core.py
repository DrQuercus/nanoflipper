"""The core without the web server: inputs, the job script, local and Slurm lanes, the scheduler."""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path

import pytest

from nanoflipper import jobscript
from nanoflipper import manager as manager_module
from nanoflipper.config import ConfigError, LaneConfig, parse_config
from nanoflipper.manager import ManagerError
from nanoflipper.scheduler import Scheduler

from conftest import NPT_MDP, NVT_MDP, new_simulation, run_until

SLURM_LANE = {"name": "rfhpc6", "type": "slurm", "ssh": "nanoflipper@rfhpc6", "partition": "gpu", "max_jobs": 2,
              "mem": "32G", "cpus": 8, "poll_seconds": 0, "setup": "export NF_TEST_SETUP=1"}


def gmx_calls(tmp_path: Path) -> list[dict]:
    path = tmp_path / "gmx_calls.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def wait_for_call(tmp_path: Path, wanted, timeout: float = 10.0) -> None:
    """Until the fake gmx has been called in the way ``wanted`` tells."""
    end = time.time() + timeout
    while time.time() < end:
        if any(wanted(call) for call in gmx_calls(tmp_path)):
            return
        time.sleep(0.05)
    raise AssertionError(f"gmx was not called as expected: {gmx_calls(tmp_path)}")


# ------------------------------------------------------------------ inputs
def test_steps_are_detected_in_natural_order(make_manager, inputs):
    manager = make_manager()
    sim = new_simulation(manager, inputs)
    steps = sim["spec"]["steps"]
    assert [s["name"] for s in steps] == ["step1_em", "step2_nvt", "step10_npt"]
    assert [s["kind"] for s in steps] == ["minimization", "md", "md"]
    assert steps[1]["time_ps"] == 10.0 and steps[2]["time_ps"] == 100.0
    assert sim["spec"]["structure"] == "conf.gro" and sim["spec"]["index"] == "index.ndx"
    run_dir = Path(manager.describe(sim)["folder"])
    assert (run_dir / "toppar" / "forcefield.itp").is_file()  # the whole folder is copied: topologies include files
    # a lane on the server without cpus takes the cores of the machine
    assert sim["status"] == "building" and sim["resources"] == {"num_gpus": 0, "num_cpus": os.cpu_count() or 8}


def test_inputs_outside_the_allowed_folders_are_refused(make_manager, inputs, tmp_path):
    manager = make_manager()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    with pytest.raises(ManagerError) as exc:
        new_simulation(manager, elsewhere)
    assert exc.value.status == 403
    with pytest.raises(ManagerError):
        new_simulation(manager, inputs / ".." / ".." / "elsewhere")


def test_links_leading_outside_are_not_copied(make_manager, inputs, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("private")
    (inputs / "leak.txt").symlink_to(secret)
    (inputs / "linked_folder").symlink_to(tmp_path)
    manager = make_manager()
    sim = new_simulation(manager, inputs)
    run_dir = Path(manager.describe(sim)["folder"])
    assert not (run_dir / "leak.txt").exists() and not (run_dir / "linked_folder").exists()


@pytest.mark.parametrize("change, message", [
    ({"structure": "../conf.gro"}, "file names"),
    ({"steps": ["step1_em.mdp; rm -rf ~"]}, "file names"),
    ({"steps": ["missing.mdp"]}, "is not in"),
    ({"maxwarn": 99}, "maxwarn"),
    ({"lane": "nowhere"}, "Unknown lane"),
    ({"resources": {"num_gpus": -1}}, "num_gpus"),
    ({"resources": {"time": "1h; reboot"}}, "time"),
    ({"title": ""}, "title"),
])
def test_bad_requests_are_refused_with_a_reason(make_manager, inputs, change, message):
    manager = make_manager()
    with pytest.raises(ManagerError, match=message):
        new_simulation(manager, inputs, **change)


def test_a_step_that_would_be_skipped_is_refused(make_manager, inputs):
    (inputs / "step2_nvt.gro").write_text("left from an earlier run\n")
    with pytest.raises(ManagerError, match="already exists"):
        new_simulation(make_manager(), inputs, structure="conf.gro")


def test_endless_steps_are_refused(make_manager, inputs):
    (inputs / "step2_nvt.mdp").write_text("integrator = md\nnsteps = -1\n")
    with pytest.raises(ManagerError, match="never ends"):
        new_simulation(make_manager(), inputs)


# -------------------------------------------------------------- the script
def test_the_script_passes_bash_syntax_and_quotes_what_it_writes(make_manager, inputs):
    manager = make_manager([SLURM_LANE])
    sim = new_simulation(manager, inputs, resources={"num_gpus": 1, "time": "02:00:00"})
    run_dir = Path(manager.describe(sim)["folder"])
    manager.write_script(sim, run_dir)
    text = (run_dir / "job.sh").read_text()
    assert subprocess.run(["bash", "-n", str(run_dir / "job.sh")]).returncode == 0
    for line in ("#SBATCH --job-name=nf-alice-P1S1", "#SBATCH --partition=gpu", "#SBATCH --gres=gpu:1",
                 "#SBATCH --time=02:00:00", "#SBATCH --mem=32G", "#SBATCH --cpus-per-task=8",
                 f"#SBATCH --output={run_dir}/job.log", "export NF_TEST_SETUP=1",
                 "nf_step step1_em step1_em.mdp conf.gro", "nf_step step2_nvt step2_nvt.mdp step1_em.gro",
                 "nf_step step10_npt step10_npt.mdp step2_nvt.gro step2_nvt.cpt"):
        assert line in text, line
    assert text.index("export NF_TEST_SETUP=1") < text.index("set -u")  # the registry's lines run before `set -u`


def test_names_the_shell_would_read_never_reach_the_script():
    spec = {"structure": "conf.gro", "topology": "topol.top", "index": "", "maxwarn": 0,
            "steps": [{"name": "em", "mdp": "em.mdp", "kind": "minimization"}]}
    jobscript.check_spec(spec)
    for key, value in (("structure", "$(id).gro"), ("topology", "a b.top"), ("index", "x/../y.ndx")):
        with pytest.raises(jobscript.SpecError):
            jobscript.check_spec({**spec, key: value})
    for name in ("em; id", "../em", "", "-em"):
        with pytest.raises(jobscript.SpecError):
            jobscript.check_spec({**spec, "steps": [{"name": name, "mdp": "em.mdp"}]})
    with pytest.raises(jobscript.SpecError, match="overwrite"):
        jobscript.check_spec({**spec, "steps": [{"name": "conf", "mdp": "conf.mdp"}]})
    lane = LaneConfig(name="local")
    sim = {"project_uid": "P1", "uid": "S1", "spec": spec, "created_by": "alice"}
    with pytest.raises(jobscript.SpecError, match="run folder"):
        jobscript.render(sim, Path("/data/my runs/P1/S1"), lane, {"num_cpus": 1, "num_gpus": 0})


def test_a_step_runs_grompp_with_the_warnings_its_mdp_says_it_raises(make_manager, inputs):
    (inputs / "step10_npt.mdp").write_text(NPT_MDP + "; nanoflipper: maxwarn 1\n; the reason is written here\n")
    (inputs / "step2_nvt.mdp").write_text(NVT_MDP + "; in a sentence, nanoflipper: maxwarn 3 does nothing\nnsteps = 5000 ; nanoflipper: maxwarn 9\n")
    manager = make_manager()
    sim = new_simulation(manager, inputs)
    steps = {step["name"]: step for step in sim["spec"]["steps"]}
    assert steps["step10_npt"]["maxwarn"] == 1 and "maxwarn" not in steps["step2_nvt"] and "maxwarn" not in steps["step1_em"]
    run_dir = Path(manager.describe(sim)["folder"])
    manager.write_script(sim, run_dir)
    script = (run_dir / "job.sh").read_text()
    assert "\nNF_MAXWARN=1 nf_step step10_npt step10_npt.mdp step2_nvt.gro step2_nvt.cpt\n" in script
    assert "\nnf_step step2_nvt step2_nvt.mdp step1_em.gro\n" in script and "NF_MAXWARN=0\n" in script
    manager.queue("P1", sim["uid"])
    assert run_until(manager, "P1", sim["uid"], ("completed", "failed"))["status"] == "completed"
    calls = [call["args"] for call in gmx_calls(Path(run_dir).parents[2]) if call["args"][0] == "grompp"]
    assert [call[call.index("-maxwarn") + 1] for call in calls] == ["0", "0", "1"]
    # what the whole simulation accepts stays the floor, and a step cannot ask for more than grompp may be told
    again = new_simulation(manager, inputs, maxwarn=2)
    manager.write_script(again, Path(manager.describe(again)["folder"]))
    assert "NF_MAXWARN=1" not in (Path(manager.describe(again)["folder"]) / "job.sh").read_text()
    assert jobscript.describe_step("s", "s.mdp", "integrator = md\n; nanoflipper: maxwarn 99\n")["maxwarn"] == 20
    with pytest.raises(jobscript.SpecError, match="warnings it accepts"):
        jobscript.check_spec({**sim["spec"], "steps": [{**sim["spec"]["steps"][0], "maxwarn": "1; id"}]})


def test_mdp_reading():
    options = jobscript.read_mdp("; a comment\nIntegrator = SD ; stochastic\nref-t = 310 310\nnsteps=100\n\ndefine = -DPOSRES\n")
    assert options == {"integrator": "SD", "ref_t": "310 310", "nsteps": "100", "define": "-DPOSRES"}
    assert jobscript.describe_step("em", "em.mdp", "integrator = l-bfgs\nnsteps = 10")["kind"] == "minimization"


# ----------------------------------------------------------- the local lane
def test_a_simulation_runs_its_steps_in_order_on_the_local_lane(make_manager, inputs, tmp_path):
    manager = make_manager()
    sim = new_simulation(manager, inputs)
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed"))
    assert sim["status"] == "completed", manager.log_tail("P1", sim["uid"])["text"]
    assert [s["state"] for s in sim["steps"]] == ["completed"] * 3
    calls = [c["args"] for c in gmx_calls(tmp_path)]
    # GROMACS is first asked what it is built for: what mdrun may be asked depends on it
    assert calls[0] == ["--version"]
    main = [c for c in calls[1:] if c[0] in ("grompp", "mdrun")]
    assert [c[0] for c in main] == ["grompp", "mdrun"] * 3
    first, _, second, _, third, _ = main
    assert first[first.index("-c") + 1] == "conf.gro" and "-t" not in first       # nothing to continue from
    # the topology as grompp reads it is written once, for the 3D view; each step then leaves its film
    assert first[first.index("-pp") + 1] == "topol.processed.top" and "-pp" not in second and "-pp" not in third
    run_dir = Path(manager.describe(sim)["folder"])
    assert (run_dir / "topol.processed.top").is_file() and (run_dir / "view.ndx").is_file()
    assert all((run_dir / f"{step['name']}.film.xtc").is_file() for step in sim["steps"])
    films = [c for c in calls if c[0] == "trjconv" and c[c.index("-o") + 1].endswith("film.tmp.xtc")]
    assert len(films) == 3 and all({"-pbc", "-center", "-n"} <= set(c) for c in films)
    assert third[third.index("-c") + 1] == "step2_nvt.gro" and third[third.index("-t") + 1] == "step2_nvt.cpt"
    assert third[third.index("-r") + 1] == "conf.gro" and third[third.index("-n") + 1] == "index.ndx"
    log = manager.log_tail("P1", sim["uid"])["text"]
    assert "== step step10_npt" in log and "all steps completed" in log
    assert manager.describe(sim)["progress"] == 1.0
    with pytest.raises(ManagerError, match="completed"):
        manager.queue("P1", sim["uid"])


def test_a_failing_step_fails_the_simulation_and_names_the_step(make_manager, inputs, monkeypatch):
    monkeypatch.setenv("FAKE_GMX_FAIL", "step2_nvt")
    manager = make_manager()
    sim = new_simulation(manager, inputs)
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed"))
    assert sim["status"] == "failed" and sim["error"] == (
        "The job failed in step step2_nvt: GROMACS: 3 particles communicated to PME rank 0 are more than 2/3 times the cut-off "
        "out of the domain decomposition cell")                          # what GROMACS said, not an exit code
    assert [s["state"] for s in sim["steps"]] == ["completed", "failed", "pending"]
    assert "domain decomposition" in manager.log_tail("P1", sim["uid"])["text"]


def test_grompp_warnings_fail_the_step(make_manager, inputs, monkeypatch):
    monkeypatch.setenv("FAKE_GMX_GROMPP_FAIL", "step1_em")
    manager = make_manager()
    sim = new_simulation(manager, inputs)
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed"))
    assert sim["status"] == "failed" and [s["state"] for s in sim["steps"]] == ["failed", "pending", "pending"]


def step_calls(tmp_path: Path) -> list[tuple[str, str]]:
    """(command, step) of each grompp, mdrun and convert-tpr call, in order."""
    out = []
    for call in gmx_calls(tmp_path):
        args = call["args"]
        if args[0] == "mdrun":
            out.append(("mdrun", args[args.index("-deffnm") + 1]))
        elif args[0] in ("grompp", "convert-tpr"):
            out.append((args[0], args[args.index("-o") + 1][:-4]))
    return out


def test_a_step_stopped_early_continues_by_itself_in_a_new_job(make_manager, inputs, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_GMX_STOP", "step2_nvt")  # as at the time limit: checkpoint written, no final structure
    manager = make_manager()
    sim = new_simulation(manager, inputs)
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed"))
    assert sim["status"] == "completed" and sim["launches"] == 2 and not sim["error"]
    assert step_calls(tmp_path) == [
        ("grompp", "step1_em"), ("mdrun", "step1_em"), ("grompp", "step2_nvt"), ("mdrun", "step2_nvt"),
        ("mdrun", "step2_nvt"),                       # second job: step 1 skipped, step 2 continued without grompp
        ("grompp", "step10_npt"), ("mdrun", "step10_npt")]


def test_without_automatic_continuation_the_person_queues_it_again(make_manager, inputs, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_GMX_STOP", "step2_nvt")
    manager = make_manager(quotas={"max_launches": 0})
    sim = new_simulation(manager, inputs)
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed"))
    assert sim["status"] == "failed" and "queue it again to continue" in sim["message"]
    assert [s["state"] for s in sim["steps"]] == ["completed", "incomplete", "pending"]
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed"))
    assert sim["status"] == "completed" and sim["launches"] == 2


def test_a_long_step_is_cut_in_jobs_that_end_before_the_time_limit(make_manager, inputs, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_GMX_SLEEP", "4")
    monkeypatch.setattr(jobscript, "MIN_SLICE_SECONDS", 1)
    manager = make_manager()
    sim = new_simulation(manager, inputs, steps=["step2_nvt.mdp"], resources={"time": "0:02"})   # 2 s per job
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed", "killed"), timeout=40)
    assert sim["status"] == "completed" and sim["launches"] >= 2, manager.log_tail("P1", sim["uid"])["text"]
    runs = [call["args"] for call in gmx_calls(tmp_path) if call["args"][0] == "mdrun"]
    assert len(runs) == sim["launches"] and all("-maxh" in args for args in runs)
    assert all(0 < float(args[args.index("-maxh") + 1]) * 3600 <= 2.1 for args in runs)
    log = manager.log_tail("P1", sim["uid"])["text"]
    assert "it continues from step2_nvt.cpt in the next job" in log


def test_a_job_that_cannot_advance_is_not_launched_again_and_again(make_manager, inputs, monkeypatch, tmp_path):
    # the limit leaves no time for a step: nothing moves forward, so nothing is submitted a second time
    manager = make_manager()
    sim = new_simulation(manager, inputs, resources={"time": "0:30"})   # under the 60 s a step needs
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed", "killed"))
    assert sim["status"] == "failed" and sim["launches"] == 1 and "stopped before its end" in sim["message"]
    assert step_calls(tmp_path) == [("grompp", "step1_em")]      # no mdrun was started


@pytest.mark.parametrize("reason, continued", [("TIMEOUT|0:0", True), ("CANCELLED by 1000|0:15", False)],
                         ids=["time limit of Slurm", "cancelled by an administrator"])
def test_a_job_ended_by_slurm_continues_only_after_a_time_limit(make_manager, inputs, monkeypatch, fakes, tmp_path, reason, continued):
    monkeypatch.setenv("FAKE_GMX_SLEEP", "2")
    monkeypatch.setenv("FAKE_SACCT", reason)
    manager = make_manager([SLURM_LANE])
    sim = new_simulation(manager, inputs, steps=["step2_nvt.mdp"])
    manager.queue("P1", sim["uid"])
    scheduler = Scheduler(manager, interval=0.05)
    run_until(manager, "P1", sim["uid"], ("running",), scheduler=scheduler)
    wait_for_call(tmp_path, lambda call: call["args"][0] == "mdrun")
    time.sleep(0.4)
    os.killpg(json.loads((fakes / "1001.json").read_text())["pid"], signal.SIGTERM)   # what Slurm does to the job
    if continued:
        sim = run_until(manager, "P1", sim["uid"], ("completed", "failed", "killed"), scheduler=scheduler)
        assert sim["status"] == "completed" and sim["launches"] == 2 and sim["cluster_job_id"] == "1002"
    else:
        sim = run_until(manager, "P1", sim["uid"], ("killed", "failed", "completed"), scheduler=scheduler)
        assert sim["status"] == "killed" and sim["launches"] == 1 and "by its lane" in sim["message"]


def test_the_length_of_a_step_is_chosen_at_creation(make_manager, inputs):
    manager = make_manager()
    found = manager.detect_inputs(inputs)["step_details"]
    assert [(s["name"], s["kind"], s["nsteps"]) for s in found] == [("step1_em", "minimization", 500), ("step2_nvt", "md", 5000),
                                                                    ("step10_npt", "md", 50000)]
    sim = new_simulation(manager, inputs, nsteps={"step10_npt": 2500000})
    last = sim["steps"][-1]
    assert last["nsteps"] == 2500000 and last["time_ps"] == 5000.0
    run_dir = Path(manager.describe(sim)["folder"])
    assert "nsteps                   = 2500000" in (run_dir / "step10_npt.mdp").read_text()
    assert (run_dir / "step10_npt.mdp.orig").read_text() == (inputs / "step10_npt.mdp").read_text()
    assert not (run_dir / "step2_nvt.mdp.orig").exists()
    for bad in ({"step99": 10}, {"step10_npt": 0}, {"step10_npt": "long"}, {"step10_npt": True}, ["step10_npt"]):
        with pytest.raises(ManagerError):
            new_simulation(manager, inputs, nsteps=bad)


def test_a_completed_simulation_is_extended(make_manager, inputs, tmp_path):
    manager = make_manager()
    sim = new_simulation(manager, inputs)
    with pytest.raises(ManagerError, match="once it is completed"):
        manager.extend("P1", sim["uid"], 1)
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed"))
    for bad in (0, -1, "10", True, None):
        with pytest.raises(ManagerError, match="time_ns"):
            manager.extend("P1", sim["uid"], bad)
    sim = manager.extend("P1", sim["uid"], 0.1)       # 100 ps more: 50000 steps of 2 fs
    assert sim["status"] == "queued" and "extended to 0.2 ns" in sim["message"]
    assert sim["steps"][-1]["state"] == "pending" and sim["steps"][-1]["nsteps"] == 100000 and sim["spec"]["steps"][-1]["time_ps"] == 200.0
    assert manager.describe(sim)["progress"] < 1.0
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed"))
    assert sim["status"] == "completed" and sim["launches"] == 2 and manager.describe(sim)["progress"] == 1.0
    assert step_calls(tmp_path)[-2:] == [("convert-tpr", "step10_npt"), ("mdrun", "step10_npt")]
    convert = [c["args"] for c in gmx_calls(tmp_path) if c["args"][0] == "convert-tpr"][0]
    assert float(convert[convert.index("-until") + 1]) == 200.0
    run_dir = Path(manager.describe(sim)["folder"])
    assert (run_dir / "step10_npt.before-extension.gro").is_file() and (run_dir / "step10_npt.gro").is_file()
    assert not (run_dir / "step10_npt.extend").exists()
    assert "continued from the checkpoint" in (run_dir / "step10_npt.log").read_text()


def test_only_molecular_dynamics_is_extended(make_manager, inputs):
    manager = make_manager()
    sim = new_simulation(manager, inputs, steps=["step1_em.mdp"])
    manager.queue("P1", sim["uid"])
    run_until(manager, "P1", sim["uid"], ("completed", "failed"))
    with pytest.raises(ManagerError, match="not molecular dynamics"):
        manager.extend("P1", sim["uid"], 1)


def test_killing_a_running_simulation_stops_it_and_it_can_continue(make_manager, inputs, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_GMX_SLEEP", "30")
    manager = make_manager()
    sim = new_simulation(manager, inputs)
    manager.queue("P1", sim["uid"])
    scheduler = Scheduler(manager, interval=0.05)
    sim = run_until(manager, "P1", sim["uid"], ("running",), scheduler=scheduler)
    end = time.time() + 10  # the job reports that it runs, then its first step
    while time.time() < end and sim["message"] != "Running step1_em":
        scheduler.tick()
        sim = manager.simulation("P1", sim["uid"])
        time.sleep(0.02)
    assert sim["message"] == "Running step1_em" and sim["host"]
    wait_for_call(tmp_path, lambda call: call["args"][0] == "mdrun")
    time.sleep(0.3)  # mdrun is running, with its own handling of the signal
    manager.kill("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("killed", "failed", "completed"), scheduler=scheduler)
    assert sim["status"] == "killed" and sim["steps"][0]["state"] == "incomplete"
    # mdrun got the signal of the lane and the one the script passes on, not a third: it left its checkpoint
    assert (Path(manager.describe(sim)["folder"]) / "step1_em.cpt").exists()
    monkeypatch.setenv("FAKE_GMX_SLEEP", "0.05")
    manager.queue("P1", sim["uid"])
    assert run_until(manager, "P1", sim["uid"], ("completed", "failed"), scheduler=scheduler)["status"] == "completed"


def test_a_signal_received_by_the_script_alone_reaches_mdrun(make_manager, inputs, monkeypatch, tmp_path):
    """Slurm at a time limit, or a signal that arrives between two commands: bash passes it on and waits for mdrun."""
    monkeypatch.setenv("FAKE_GMX_SLEEP", "30")
    manager = make_manager()
    sim = new_simulation(manager, inputs)
    manager.queue("P1", sim["uid"])
    scheduler = Scheduler(manager, interval=0.05)
    sim = run_until(manager, "P1", sim["uid"], ("running",), scheduler=scheduler)
    wait_for_call(tmp_path, lambda call: call["args"][0] == "mdrun")
    time.sleep(0.3)  # mdrun has installed its own handler
    os.kill(sim["pid"], signal.SIGTERM)  # the script only, not its process group
    started = time.time()
    sim = run_until(manager, "P1", sim["uid"], ("killed", "failed", "completed"), scheduler=scheduler)
    assert sim["status"] == "killed" and time.time() - started < 10
    assert "by its lane" in sim["message"] and sim["steps"][0]["state"] == "incomplete"
    run_dir = Path(manager.describe(sim)["folder"])
    assert not (run_dir / "step1_em.gro").exists() and (run_dir / "step1_em.cpt").exists()


@pytest.mark.parametrize("lanes", [None, [SLURM_LANE]], ids=["local", "slurm"])
def test_a_restarted_server_finds_its_running_jobs_again(make_manager, inputs, monkeypatch, lanes):
    monkeypatch.setenv("FAKE_GMX_SLEEP", "1")
    manager = make_manager(lanes)
    sim = new_simulation(manager, inputs)
    manager.queue("P1", sim["uid"])
    run_until(manager, "P1", sim["uid"], ("running",))
    restarted = make_manager(lanes)  # a new server on the same database: it did not start the job itself
    assert restarted.simulation("P1", sim["uid"])["status"] == "running"
    sim = run_until(restarted, "P1", sim["uid"], ("completed", "failed", "killed"))
    assert sim["status"] == "completed" and sim["launches"] == 1
    assert [step["state"] for step in sim["steps"]] == ["completed"] * 3


def test_a_running_step_shows_its_latest_frame(make_manager, inputs, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_GMX_SLEEP", "2.5")
    monkeypatch.setattr(jobscript, "PREVIEW_SECONDS", 1)
    manager = make_manager()
    sim = new_simulation(manager, inputs, steps=["step2_nvt.mdp"])
    manager.queue("P1", sim["uid"])
    run_dir = Path(manager.describe(sim)["folder"])
    scheduler = Scheduler(manager, interval=0.05)
    end = time.time() + 10
    while time.time() < end and not (run_dir / "step2_nvt.preview.gro").exists():
        scheduler.tick()
        time.sleep(0.05)
    assert (run_dir / "step2_nvt.preview.gro").read_text() == "frame of step2_nvt.cpt\n"
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed"), scheduler=scheduler)
    assert sim["status"] == "completed"
    # the preview goes when the final structure is there, and the helper that wrote it reported nothing
    assert not (run_dir / "step2_nvt.preview.gro").exists() and (run_dir / "step2_nvt.gro").exists()
    assert (run_dir / "events.tsv").read_text().count("\tjob\t") == 2  # running, completed
    assert "-cpt 5" in (run_dir / "job.sh").read_text()


def test_progress_speed_and_time_left_are_followed(make_manager, inputs, monkeypatch):
    monkeypatch.setenv("FAKE_GMX_SLEEP", "2")
    monkeypatch.setattr(manager_module, "PROGRESS_SECONDS", 0.1)
    monkeypatch.setattr(manager_module, "RATE_MIN_SECONDS", 0.3)
    manager = make_manager()
    sim = new_simulation(manager, inputs, steps=["step2_nvt.mdp", "step10_npt.mdp"])   # 5000 then 50000 MD steps
    assert manager.describe(sim)["progress"] == 0.0 and manager.describe(sim)["current"] == {}
    manager.queue("P1", sim["uid"])
    scheduler = Scheduler(manager, interval=0.05)
    end = time.time() + 10
    while time.time() < end:
        scheduler.tick()
        sim = manager.simulation("P1", sim["uid"])
        if (sim.get("progress") or {}).get("eta_seconds") is not None:
            break
        time.sleep(0.05)
    seen = manager.describe(sim)
    now = seen["current"]
    assert now["step"] == "step2_nvt" and now["nsteps"] == 5000 and 0 < now["at_step"] <= 5000 and 0 < now["fraction"] <= 1
    assert now["ns_per_day"] > 0 and now["eta_seconds"] > 0          # the 50000 steps of the next step count
    assert 0 < seen["progress"] < 0.1                                # 5000 of 55000 steps at most
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed"), scheduler=scheduler)
    done = manager.describe(sim)
    assert done["status"] == "completed" and done["progress"] == 1.0 and done["current"] == {} and sim["progress"] == {}
    assert [step["ns_per_day"] for step in done["steps"]] == [123.456, 123.456]


def test_queued_simulations_wait_for_a_slot_and_a_gpu(make_manager, inputs, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_GMX_SLEEP", "30")
    manager = make_manager([{"name": "local", "type": "local", "max_jobs": 2, "gpus": [0, 1]}])
    sims = [new_simulation(manager, inputs, resources={"num_gpus": 2 if i == 0 else 1}) for i in range(2)]
    for sim in sims:
        manager.queue("P1", sim["uid"])
    scheduler = Scheduler(manager, interval=0.05)
    first = run_until(manager, "P1", "S1", ("running",), scheduler=scheduler)
    assert first["gpus"] == [0, 1]
    second = manager.simulation("P1", "S2")
    assert second["status"] == "queued" and "free GPU" in second["message"]
    wait_for_call(tmp_path, lambda call: call["gpus"] == "0,1")  # "running" is reported before the first call of gmx
    manager.kill("P1", "S1")
    run_until(manager, "P1", "S1", ("killed",), scheduler=scheduler)
    second = run_until(manager, "P1", "S2", ("running",), scheduler=scheduler)
    assert second["gpus"] == [0]
    wait_for_call(tmp_path, lambda call: call["gpus"] == "0")
    manager.kill("P1", "S2")
    run_until(manager, "P1", "S2", ("killed",), scheduler=scheduler)


def test_a_lane_that_shares_its_gpus_gives_each_to_several_jobs(make_manager, inputs, monkeypatch):
    monkeypatch.setenv("FAKE_GMX_SLEEP", "30")
    manager = make_manager([{"name": "shared", "type": "local", "max_jobs": 8, "gpus": [0, 1], "gpu_share": 2},
                            {"name": "alone", "type": "local", "max_jobs": 8, "gpus": [0, 1]}])
    assert manager.config.lane("shared").gpu_share == 2 and manager.config.lane("alone").gpu_share == 1
    assert manager.config.lane("shared").summary()["gpu_share"] == 2
    scheduler = Scheduler(manager, interval=0.05)
    for _ in range(5):
        manager.queue("P1", new_simulation(manager, inputs, lane="shared", resources={"num_gpus": 1})["uid"])
    for uid in ("S1", "S2", "S3", "S4"):
        run_until(manager, "P1", uid, ("running",), scheduler=scheduler)
    # the least used GPU first: two jobs on each, and the fifth waits
    assert [manager.simulation("P1", uid)["gpus"] for uid in ("S1", "S2", "S3", "S4")] == [[0], [1], [0], [1]]
    fifth = manager.simulation("P1", "S5")
    assert fifth["status"] == "queued" and "free GPU" in fifth["message"]
    # a job that does not share takes no GPU that others hold, and holds its own alone
    manager.queue("P1", new_simulation(manager, inputs, lane="alone", resources={"num_gpus": 1})["uid"])
    scheduler.tick()
    assert manager.simulation("P1", "S6")["status"] == "queued"
    for uid in ("S1", "S3"):                                             # GPU 0 is given back
        manager.kill("P1", uid)
        run_until(manager, "P1", uid, ("killed",), scheduler=scheduler)
    scheduler.tick()
    states = {uid: (manager.simulation("P1", uid)["status"], manager.simulation("P1", uid)["gpus"]) for uid in ("S5", "S6")}
    assert states["S5"][0] in ("launched", "running") and states["S5"][1] == [0]     # first come, first served: the fifth of the shared lane
    assert states["S6"][0] == "queued"                                               # GPU 0 is shared again, GPU 1 still is
    for uid in ("S2", "S4", "S5"):
        manager.kill("P1", uid)
        run_until(manager, "P1", uid, ("killed",), scheduler=scheduler)
    run_until(manager, "P1", "S6", ("running",), scheduler=scheduler)
    assert manager.simulation("P1", "S6")["gpus"] == [1]                             # the first GPU nobody held any more
    manager.queue("P1", new_simulation(manager, inputs, lane="shared", resources={"num_gpus": 2})["uid"])
    scheduler.tick()
    assert manager.simulation("P1", "S7")["status"] == "queued"                      # one GPU left to share, two asked
    manager.kill("P1", "S6")
    run_until(manager, "P1", "S6", ("killed",), scheduler=scheduler)
    for bad in (0, 17, "2", True):
        with pytest.raises(ConfigError, match="gpu_share"):
            make_manager([{"name": "local", "type": "local", "gpus": [0], "gpu_share": bad}])


def test_a_slurm_lane_asks_for_a_share_of_a_gpu_where_its_machine_offers_one():
    from nanoflipper.config import LaneConfig

    def header(gres: str, gpus: int) -> list[str]:
        lane = LaneConfig.from_dict({**SLURM_LANE, "gres": gres})
        return jobscript.slurm_header(lane, "nf-x", Path("/data/P1/S1"), {"num_cpus": 4, "num_gpus": gpus}, "c")

    assert "#SBATCH --gres=gpu:1" in header("gpu", 1) and "#SBATCH --gres=gpu:2" in header("gpu", 2)
    assert "#SBATCH --gres=shard:1" in header("shard", 1)                 # a slice of a GPU, where Slurm has them
    assert "#SBATCH --gres=mps:50" in header("mps:50", 1) and "#SBATCH --gres=mps:100" in header("mps:50", 2)
    assert "#SBATCH --gres=gpu:a40:1" in header("gpu:a40", 1)             # a kind of GPU, as before
    assert not [line for line in header("gpu", 0) if "--gres" in line] and not [line for line in header("", 1) if "--gres" in line]


def test_the_quota_holds_back_the_simulations_of_one_person(make_manager, inputs, monkeypatch):
    monkeypatch.setenv("FAKE_GMX_SLEEP", "30")
    manager = make_manager([{"name": "local", "type": "local", "max_jobs": 5}], quotas={"max_running_per_user": 1})
    for owner in ("alice", "alice", "bob"):
        manager.queue("P1", new_simulation(manager, inputs, created_by=owner)["uid"])
    scheduler = Scheduler(manager, interval=0.05)
    run_until(manager, "P1", "S3", ("running",), scheduler=scheduler)
    run_until(manager, "P1", "S1", ("running",), scheduler=scheduler)
    waiting = manager.simulation("P1", "S2")
    assert waiting["status"] == "queued" and "quota" in waiting["message"]
    for uid in ("S1", "S3"):
        manager.kill("P1", uid)
    manager.kill("P1", "S2")  # still queued: simply removed from the queue
    assert manager.simulation("P1", "S2")["status"] == "killed"
    for uid in ("S1", "S3"):
        run_until(manager, "P1", uid, ("killed",), scheduler=scheduler)


# ---------------------------------------------------------- the Slurm lane
def test_a_simulation_runs_through_slurm_over_ssh(make_manager, inputs, tmp_path, fakes):
    manager = make_manager([SLURM_LANE])
    sim = new_simulation(manager, inputs, resources={"num_gpus": 1})
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed"))
    assert sim["status"] == "completed", manager.log_tail("P1", sim["uid"])["text"]
    assert sim["cluster_job_id"] == "1001" and sim["pid"] is None
    submitted = json.loads((fakes / "1001.json").read_text())
    assert submitted["options"]["job-name"] == "nf-alice-P1S1" and submitted["options"]["gres"] == "gpu:1"
    assert submitted["options"]["comment"] == "nanoflipper:P1/S1:alice"
    ssh = (tmp_path / "ssh.log").read_text().splitlines()
    assert all(line.startswith("nanoflipper@rfhpc6\t") for line in ssh)
    assert any("sbatch --parsable" in line for line in ssh) and any("squeue" in line for line in ssh)


def test_a_pending_slurm_job_is_shown_as_waiting_then_cancelled(make_manager, inputs, monkeypatch):
    monkeypatch.setenv("FAKE_SLURM_PENDING", "30")
    manager = make_manager([SLURM_LANE])
    sim = new_simulation(manager, inputs)
    manager.queue("P1", sim["uid"])
    scheduler = Scheduler(manager, interval=0.05)
    deadline = time.time() + 10
    while time.time() < deadline and "Slurm queue" not in manager.simulation("P1", "S1")["message"]:
        scheduler.tick()
        time.sleep(0.05)
    sim = manager.simulation("P1", "S1")
    assert sim["status"] == "launched" and sim["message"] == "Waiting in the Slurm queue of rfhpc6 (job 1001)"
    manager.kill("P1", "S1")
    monkeypatch.setattr("nanoflipper.scheduler.LAUNCH_GRACE", 0.0)
    monkeypatch.setattr("nanoflipper.scheduler.REPORT_GRACE", 0.2)
    sim = run_until(manager, "P1", "S1", ("killed", "failed"), scheduler=scheduler)
    assert sim["status"] == "killed"


def test_a_job_slurm_ended_without_a_report_fails_with_slurm_reason(make_manager, inputs, monkeypatch, fakes):
    monkeypatch.setenv("FAKE_GMX_SLEEP", "30")
    monkeypatch.setenv("FAKE_SACCT", "OUT_OF_MEMORY|0:125")
    monkeypatch.setattr("nanoflipper.scheduler.LAUNCH_GRACE", 0.0)
    monkeypatch.setattr("nanoflipper.scheduler.REPORT_GRACE", 0.2)
    manager = make_manager([SLURM_LANE])
    sim = new_simulation(manager, inputs)
    manager.queue("P1", sim["uid"])
    scheduler = Scheduler(manager, interval=0.05)
    run_until(manager, "P1", "S1", ("running",), scheduler=scheduler)
    import os, signal
    os.killpg(json.loads((fakes / "1001.json").read_text())["pid"], signal.SIGKILL)  # no chance to report
    sim = run_until(manager, "P1", "S1", ("failed", "killed", "completed"), scheduler=scheduler)
    assert sim["status"] == "failed" and "OUT_OF_MEMORY, exit code 0:125" in sim["error"]


def test_slurm_not_answering_does_not_fail_the_running_jobs(make_manager, inputs, monkeypatch):
    monkeypatch.setenv("FAKE_GMX_SLEEP", "1.0")
    monkeypatch.setattr("nanoflipper.scheduler.LAUNCH_GRACE", 0.0)
    monkeypatch.setattr("nanoflipper.scheduler.REPORT_GRACE", 0.0)
    manager = make_manager([SLURM_LANE])
    sim = new_simulation(manager, inputs)
    manager.queue("P1", sim["uid"])
    scheduler = Scheduler(manager, interval=0.05)
    run_until(manager, "P1", "S1", ("running",), scheduler=scheduler)
    monkeypatch.setenv("FAKE_SQUEUE_FAIL", "1")
    assert run_until(manager, "P1", "S1", ("completed", "failed"), scheduler=scheduler)["status"] == "completed"


def test_a_refused_submission_fails_with_what_sbatch_said(make_manager, inputs, monkeypatch):
    monkeypatch.setenv("FAKE_SBATCH_FAIL", "1")
    manager = make_manager([SLURM_LANE])
    sim = new_simulation(manager, inputs)
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("failed", "completed"))
    assert "Invalid partition name" in sim["error"]


def test_lane_test_and_overview(make_manager):
    manager = make_manager([SLURM_LANE, {"name": "local", "type": "local"}])
    result = manager.lanes["rfhpc6"].test()
    assert result["ok"] and "slurm 99.0-fake" in result["output"] and "2099.1-fake" in result["output"]
    overview = manager.lanes["rfhpc6"].overview()
    assert overview["available"] and overview["partitions"][0]["gres"] == ["gpu:a40:4"]
    assert manager.lanes["local"].test()["ok"]


# ------------------------------------------------------------ the registry
def test_the_registry_lines_are_read_at_launch_and_written_before_the_setup(make_manager, inputs, tmp_path):
    registry = tmp_path / "registre-labo"
    registry.write_text("#!/bin/bash\necho \"export GROMACS=gmx  # $1 $2 $3\"\n")
    registry.chmod(0o755)
    lane = {**SLURM_LANE, "registry": ["gromacs"], "gmx": "$GROMACS", "machine": "rfhpc6"}
    manager = make_manager([lane], registry={"command": f"{registry} env {{machine}} {{tools}}"})
    sim = new_simulation(manager, inputs)
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed"))
    assert sim["status"] == "completed", manager.log_tail("P1", sim["uid"])["text"]
    script = (Path(manager.describe(sim)["folder"]) / "job.sh").read_text()
    assert "export GROMACS=gmx  # env rfhpc6 gromacs" in script and 'nf_gmx() { $GROMACS "$@"; }' in script


def test_a_silent_registry_fails_the_launch(make_manager, inputs):
    lane = {**SLURM_LANE, "registry": ["gromacs"]}
    manager = make_manager([lane], registry={"command": "false {machine} {tools}"})
    sim = new_simulation(manager, inputs)
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("failed", "completed"))
    assert sim["status"] == "failed" and "registry gave no lines" in sim["error"]


# ------------------------------------------------------------------ config
@pytest.mark.parametrize("lane, message", [
    ({"name": "bad name"}, "name"),
    ({"name": "a", "type": "pbs"}, "type"),
    ({"name": "a", "type": "slurm", "ssh": "-oProxyCommand=id host"}, "ssh"),
    ({"name": "a", "type": "slurm", "partition": "gpu; id"}, "partition"),
    ({"name": "a", "type": "slurm", "time_limit": "forever"}, "time_limit"),
    ({"name": "a", "type": "slurm", "extra_sbatch": ["wrap=id"]}, "extra_sbatch"),
    ({"name": "a", "gmx": "gmx\nid"}, "single line"),
    ({"name": "a", "unknown": 1}, "unknown key"),
    ({"name": "a", "registry": ["gromacs"]}, r"\[registry\] command"),
])
def test_lane_settings_are_checked(lane, message):
    with pytest.raises(ConfigError, match=message):
        parse_config({"lanes": [lane]})


def test_projects_root_must_be_safe_to_write_in_scripts(tmp_path, fakes):
    from nanoflipper.manager import Manager

    from conftest import make_config

    with pytest.raises(ConfigError, match="projects_root"):
        Manager(make_config(tmp_path, server={"projects_root": str(tmp_path / "my projects")}))


# ------------------------------------------------- graphics cards, placement
def test_the_graphics_cards_of_a_machine_are_read(make_manager, monkeypatch):
    manager = make_manager([SLURM_LANE, {"name": "local", "type": "local"}])
    for name in ("rfhpc6", "local"):
        status = manager.lanes[name].gpu_status()
        assert status["available"] and [g["index"] for g in status["gpus"]] == [0, 1]
        first, second = status["gpus"]
        assert first["name"] == "NVIDIA RTX A5000" and first["utilization"] == 87 and first["memory_used_mb"] == 5321
        assert first["memory_total_mb"] == 24564 and first["temperature"] == 71
        assert len(first["processes"]) == 1 and first["processes"][0]["memory_mb"] == 5300 and first["processes"][0]["user"]
        assert second["temperature"] is None and second["processes"] == []
    assert manager.lanes["rfhpc6"].gpu_status() is manager.lanes["rfhpc6"].gpu_status()        # asked once, kept a moment
    monkeypatch.setenv("FAKE_NVIDIA_FAIL", "1")
    failed = manager.lanes["local"].gpu_status(max_age=0)
    assert not failed["available"] and failed["gpus"] == [] and "NVIDIA driver" in failed["message"]


def test_a_simulation_without_a_lane_goes_where_there_is_room(make_manager, inputs, monkeypatch, fakes):
    monkeypatch.setenv("FAKE_GMX_SLEEP", "30")
    lanes = [{"name": "first", "type": "local", "max_jobs": 1, "cpus": 4}, {"name": "second", "type": "local", "max_jobs": 1, "cpus": 12}]
    manager = make_manager(lanes)
    sims = [new_simulation(manager, inputs, lane="auto", resources={"num_gpus": 0}) for _ in range(3)]
    assert sims[0]["lane"] == "auto" and "num_cpus" not in sims[0]["resources"]
    for sim in sims:
        manager.queue("P1", sim["uid"])
    scheduler = Scheduler(manager, interval=0.05)
    run_until(manager, "P1", "S2", ("running",), scheduler=scheduler)
    one, two, three = (manager.simulation("P1", uid) for uid in ("S1", "S2", "S3"))
    assert (one["lane"], two["lane"]) == ("first", "second")            # the emptier lane each time
    assert one["resources"]["num_cpus"] == 4 and two["resources"]["num_cpus"] == 12     # the threads of its lane
    assert three["status"] == "queued" and three["lane"] == "auto" and three["message"] == "Waiting for room on a lane"
    manager.kill("P1", "S1")
    run_until(manager, "P1", "S1", ("killed",), scheduler=scheduler)
    three = run_until(manager, "P1", "S3", ("running",), scheduler=scheduler)
    assert three["lane"] == "first"
    manager.queue("P1", "S1")                                             # continued where it ran, not elsewhere
    assert manager.simulation("P1", "S1")["lane"] == "first"
    for uid in ("S2", "S3"):
        manager.kill("P1", uid)
    manager.kill("P1", "S1")
    for uid in ("S2", "S3"):
        run_until(manager, "P1", uid, ("killed",), scheduler=scheduler)


def test_placement_prefers_the_machine_nobody_waits_on(make_manager, inputs, monkeypatch, fakes):
    # two Slurm lanes; on the first machine a job of someone else is waiting in the queue
    busy = {**SLURM_LANE, "name": "busy", "slurm_bin": ""}
    free = {**SLURM_LANE, "name": "free"}
    manager = make_manager([busy, free])
    waiting = {"available": True, "partitions": [], "jobs": [{"id": "77", "user": "elsa", "state": "PENDING"}]}
    monkeypatch.setattr(manager.lanes["busy"], "overview", lambda max_age=20.0: waiting)
    sim = new_simulation(manager, inputs, lane="auto")
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed"))
    assert sim["status"] == "completed" and sim["lane"] == "free"


def test_the_automatic_lane_is_checked_like_the_others(make_manager, inputs):
    manager = make_manager()
    assert manager.check_resources("AUTO", {"num_cpus": 6, "time": "12:00:00"}) == ("auto", {"num_gpus": 1, "num_cpus": 6, "time": "12:00:00"})
    with pytest.raises(ManagerError, match="or auto"):
        manager.check_resources("automatic", {})
    with pytest.raises(ManagerError, match="num_gpus"):
        manager.check_resources("auto", {"num_gpus": 99})


# ------------------------------------------- only the script itself reports
def test_a_subshell_that_runs_the_handlers_of_the_script_reports_nothing(make_manager, inputs, tmp_path):
    """bash copies the traps of a script into its subshells; a signal at the wrong moment makes one run them."""
    manager = make_manager()
    sim = new_simulation(manager, inputs)
    run_dir = Path(manager.describe(sim)["folder"])
    manager.write_script(sim, run_dir)
    script = (run_dir / "job.sh").read_text()
    prologue = script.split("\nset -u\n")[0]
    handlers = prologue[prologue.index("nf_event()"):prologue.index("trap nf_end EXIT")]
    assert "$(" not in handlers and "`" not in handlers           # nothing bash would have to parse inside a trap
    # and no command substitution anywhere: a signal that arrives while bash evaluates one can end the script
    # on a syntax error instead of running the trap (seen with bash 5.2)
    assert "$(" not in script.replace("$((", "") and "`" not in script
    probe = tmp_path / "probe.sh"
    probe.write_text(prologue + "\nset -u\n"
                     "( nf_end )\n"                               # a subshell ends: it is not the end of the job
                     "( nf_stop ) || echo \"subshell stopped: $?\"\n"
                     "x=$(nf_end; echo unreachable)\n"
                     "sleep 30 &\n"
                     "( nf_stop ) || true\n"                      # nor does it stop the commands of the script
                     "kill -0 $! && echo 'sleep still runs'\n"
                     "kill $!\n"
                     "echo 'the script goes on'\n")
    done = subprocess.run(["bash", str(probe)], capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[-3:] == ["subshell stopped: 143", "sleep still runs", "the script goes on"]
    events = [line.split("\t")[1:3] for line in (run_dir / "events.tsv").read_text().splitlines()]
    assert events == [["job", "running"], ["job", "completed"]]
    assert all(line.split("\t")[0].isdigit() for line in (run_dir / "events.tsv").read_text().splitlines())   # the time, without `date`


def test_a_job_that_ends_on_an_error_after_a_stop_was_asked_counts_as_stopped(make_manager, inputs):
    manager = make_manager()
    sim = new_simulation(manager, inputs)
    run_dir = Path(manager.describe(sim)["folder"])
    jobscript.mark_launch(run_dir, 1, "local")
    with open(run_dir / "events.tsv", "a") as events:
        events.write(f"{int(time.time())}\tjob\trunning\tvm\n{int(time.time())}\tstep\trunning\tstep1_em\n{int(time.time())}\tjob\tfailed\t2\n")
    manager.db.update_simulation("P1", sim["uid"], status="running", launches=1, launched_at=time.time(), kill_requested_at=time.time())
    stopped = manager.sync(manager.simulation("P1", sim["uid"]))
    assert stopped["status"] == "killed" and stopped["message"].startswith("Stopped during step1_em") and not stopped["error"]
    # the same end without a stop asked is a failure
    other = new_simulation(manager, inputs)
    other_dir = Path(manager.describe(other)["folder"])
    jobscript.mark_launch(other_dir, 1, "local")
    with open(other_dir / "events.tsv", "a") as events:
        events.write(f"{int(time.time())}\tjob\trunning\tvm\n{int(time.time())}\tstep\trunning\tstep1_em\n{int(time.time())}\tjob\tfailed\t2\n")
    manager.db.update_simulation("P1", other["uid"], status="running", launches=1, launched_at=time.time())
    failed = manager.sync(manager.simulation("P1", other["uid"]))
    assert failed["status"] == "failed" and "exit code 2" in failed["error"]


def test_a_stop_signals_each_process_once(make_manager, inputs, tmp_path):
    """mdrun stops with a checkpoint at a first or second signal and without one at a third: besides the signal of
    the lane, the script passes on one, not two."""
    manager = make_manager()
    sim = new_simulation(manager, inputs)
    run_dir = Path(manager.describe(sim)["folder"])
    manager.write_script(sim, run_dir)
    prologue = (run_dir / "job.sh").read_text().split("\nset -u\n")[0]
    probe = tmp_path / "probe.sh"
    probe.write_text(prologue + "\nset -u\n"
                     f"kill() {{ echo \"$*\" >> {tmp_path}/signals; }}\n"     # what the script would signal
                     "sleep 0.2 &\n"
                     "NF_HELPER=$!\n"
                     "sleep 0.2 &\n"
                     "NF_MDRUN=$!\n"
                     f"echo \"$NF_HELPER $NF_MDRUN\" > {tmp_path}/pids\n"
                     "nf_stop\n")
    done = subprocess.run(["bash", str(probe)], capture_output=True, text=True, timeout=20)
    assert done.returncode == 143, done.stderr
    helper, mdrun = (tmp_path / "pids").read_text().split()
    assert sorted((tmp_path / "signals").read_text().splitlines()) == sorted([f"-TERM {mdrun}", f"-TERM {helper}"])
    assert (run_dir / "events.tsv").read_text().splitlines()[-1].split("\t")[1:3] == ["job", "killed"]
    # a command started in the background that the script has not noted yet is signalled too, once
    (tmp_path / "signals").unlink()
    probe.write_text(prologue + "\nset -u\n"
                     f"kill() {{ echo \"$*\" >> {tmp_path}/signals; }}\n"
                     "sleep 0.2 &\n"
                     f"echo $! > {tmp_path}/pids\n"
                     "nf_stop\n")
    subprocess.run(["bash", str(probe)], capture_output=True, text=True, timeout=20)
    assert (tmp_path / "signals").read_text().split() == ["-TERM", (tmp_path / "pids").read_text().strip()]


def test_a_stop_ends_after_mdrun_even_when_bash_has_lost_track_of_it(make_manager, inputs, tmp_path):
    """Seen once on a machine of the CI: the "wait" of bash, given no process, turned for ever on a job it believed
    running ("pid … is not a child of this shell"), and the stopped job never ended. The script now waits for each
    process by its number, then looks in /proc whether mdrun is over: it ends, and after mdrun."""
    manager = make_manager()
    sim = new_simulation(manager, inputs)
    run_dir = Path(manager.describe(sim)["folder"])
    manager.write_script(sim, run_dir)
    text = (run_dir / "job.sh").read_text()
    stop = text.split("nf_stop() {")[1].split("\n}\n")[0]
    assert "wait \"$pid\"" in stop and not re.search(r"(?m)^\s*wait\s*(\|\||;|$)", stop)       # no "wait" without a process
    prologue = text.split("\nset -u\n")[0]
    # a process that is not a child of the script stands for the mdrun bash has lost track of: "wait" refuses it at once
    stray = subprocess.Popen(["sleep", "1.5"])
    probe = tmp_path / "probe.sh"
    probe.write_text(prologue + "\nset -u\n"
                     "kill() { :; }\n"                       # the signal is not passed on: this mdrun ends when it wants
                     f"NF_MDRUN={stray.pid}\n"
                     "nf_stop\n")
    start = time.time()
    done = subprocess.run(["bash", str(probe)], capture_output=True, text=True, timeout=30)
    waited = time.time() - start
    ended = stray.poll() is not None
    stray.wait()
    assert done.returncode == 143 and "not a child" not in done.stderr, done.stderr
    if Path(f"/proc/{os.getpid()}/stat").exists():          # where the script can see processes, it ends after mdrun
        assert waited > 1.0 and ended, waited
    assert (run_dir / "events.tsv").read_text().splitlines()[-1].split("\t")[1:3] == ["job", "killed"]
    # the same with a mdrun that has ended and that nobody collects: it is over, the script does not wait for it
    zombie = subprocess.Popen(["true"])
    time.sleep(0.3)
    probe.write_text(prologue + f"\nset -u\nkill() {{ :; }}\nNF_MDRUN={zombie.pid}\nnf_stop\n")
    start = time.time()
    done = subprocess.run(["bash", str(probe)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 143 and time.time() - start < 5
    zombie.wait()


def test_a_project_number_is_never_given_twice(make_manager, inputs):
    """Seen at the lab: the last project deleted, the next one took its number, and with it its folder, kept on the
    disk with the simulations of the old one: the first simulation of the new project could not be written."""
    manager = make_manager()
    first = manager.create_project("First", owner="alice")
    old = manager.create_project("Old one", owner="alice")
    assert old["uid"] == "P2"
    old_run = manager.create_simulation(old["uid"], title="Old run", input_dir=str(inputs), roots=manager.import_roots([old]))
    old_folder = manager.sim_dir(old, old_run["uid"])
    assert old_folder.is_dir()
    assert manager.delete_project(old["uid"])["folder_kept"] == old["dir"]
    # the next project takes a new number and a new folder: nothing of the old one is reached
    new = manager.create_project("New one", owner="alice")
    assert new["uid"] == "P3" and new["dir"] != old["dir"]
    run = manager.create_simulation(new["uid"], title="New run", input_dir=str(inputs), roots=manager.import_roots([new]))
    assert run["uid"] == "S1" and manager.sim_dir(new, "S1").is_dir() and (old_folder / "conf.gro").is_file()
    # and so after a restart, and after the deletion of the project with the highest number
    manager.delete_project(new["uid"])
    assert manager.create_project("Again", owner="alice")["uid"] == "P4"
    assert first["uid"] == "P1"


def test_a_folder_left_on_the_disk_is_never_written_into(make_manager, inputs):
    """A database made before the counter of projects (or a folder put there by hand): a number whose folder exists
    is skipped, for projects and for simulations."""
    manager = make_manager()
    project = manager.create_project("Runs", owner="alice")
    root = Path(project["dir"]).parent
    (root / "P2").mkdir()
    (root / "P2" / "S1").mkdir()
    assert manager.create_project("Next", owner="alice")["uid"] == "P3"
    (Path(project["dir"]) / "S1").mkdir()
    (Path(project["dir"]) / "S1" / "kept.txt").write_text("results of a deleted project\n")
    run = manager.create_simulation(project["uid"], title="Run", input_dir=str(inputs), roots=manager.import_roots([project]))
    assert run["uid"] == "S2" and (Path(project["dir"]) / "S1" / "kept.txt").read_text() == "results of a deleted project\n"


def test_a_lane_on_the_server_takes_its_cores_when_it_says_nothing():
    """The lane written by init gives no cpus: 8 threads on a 4-core workstation would run slower than 4."""
    import os as _os

    from nanoflipper.config import parse_config

    lanes = parse_config({"lanes": [{"name": "local", "type": "local"}, {"name": "big", "type": "local", "cpus": 16},
                                    {"name": "hpc", "type": "slurm", "partition": "gpu", "time_limit": "24:00:00"}]}).lanes
    assert lanes[0].cpus == (_os.cpu_count() or 8) and lanes[1].cpus == 16 and lanes[2].cpus == 8
