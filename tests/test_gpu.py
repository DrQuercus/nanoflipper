"""What mdrun is asked on a machine with a GPU: what each build of GROMACS accepts, as its sources say (GROMACS 2026:
taskassignment/resourcedivision.cpp, taskassignment/decidegpuusage.cpp, gpu_utils/capabilities.h). The fake gmx of
the tests refuses what the real one refuses, in its words."""
from __future__ import annotations

import json
from pathlib import Path

from conftest import new_simulation, run_until

GPU_ALL = ["-nb", "gpu", "-pme", "gpu", "-bonded", "gpu", "-update", "gpu"]


def mdrun_calls(tmp_path: Path) -> dict[str, list[str]]:
    path = tmp_path / "gmx_calls.jsonl"
    calls = [json.loads(line)["args"] for line in path.read_text().splitlines()] if path.exists() else []
    return {call[call.index("-deffnm") + 1]: call for call in calls if call[0] == "mdrun"}


def run(manager, inputs, **kwargs):
    sim = new_simulation(manager, inputs, **kwargs)
    manager.queue(sim["project_uid"], sim["uid"])
    done = run_until(manager, sim["project_uid"], sim["uid"], ("completed", "failed"))
    return done, manager.log_tail(sim["project_uid"], sim["uid"], 40_000)["text"]


def test_a_lane_without_mdrun_options_runs_on_a_gpu(make_manager, inputs, tmp_path, monkeypatch):
    """What a lab saw on a workstation with a GPU, its lane written by `nanoflipper init` (no mdrun_flags): "When
    using GPUs, setting the number of OpenMP threads without specifying the number of ranks can lead to conflicting
    demands". A thread-MPI GROMACS is now given one rank."""
    monkeypatch.setenv("FAKE_GMX_GPU", "cuda")
    manager = make_manager([{"name": "local", "type": "local", "max_jobs": 1, "cpus": 8}])
    done, log = run(manager, inputs, resources={"num_cpus": 8, "num_gpus": 0})
    assert done["status"] == "completed", done["error"]
    for name, call in mdrun_calls(tmp_path).items():
        assert call[call.index("-ntmpi") + 1] == "1" and call[call.index("-ntomp") + 1] == "8", name
    assert "MPI library:        thread_mpi" in (manager.sim_dir(manager.project("P1"), done["uid"]) / ".gmx-version").read_text()


def test_a_gromacs_built_with_mpi_is_not_given_a_number_of_thread_ranks(make_manager, inputs, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_GMX_MPI", "1")
    manager = make_manager([{"name": "local", "type": "local", "max_jobs": 1, "cpus": 4}])
    done, _ = run(manager, inputs)
    assert done["status"] == "completed", done["error"]
    assert all("-ntmpi" not in call for call in mdrun_calls(tmp_path).values())
    # and one whose lane asks for thread ranks says so in the words of GROMACS
    other = make_manager([{"name": "local", "type": "local", "max_jobs": 1, "cpus": 4, "mdrun_flags": "-ntmpi 1"}])
    failed, _ = run(other, inputs, title="With ranks")
    assert failed["status"] == "failed" and "Setting the number of thread-MPI ranks is only supported with thread-MPI" in failed["error"]


def test_the_options_of_mdrun_follow_the_gpu_backend_of_gromacs(make_manager, inputs, tmp_path, monkeypatch):
    """OpenCL runs neither bonded forces nor the integration on the GPU; a build without GPU support runs none of
    the GPU tasks. "Everything on the GPU", chosen by hand, runs with what the build can do."""
    manager = make_manager([{"name": "local", "type": "local", "max_jobs": 1, "cpus": 4, "gpus": [0]}])
    monkeypatch.setenv("FAKE_GMX_GPU", "opencl")
    done, log = run(manager, inputs, resources={"num_gpus": 1, "num_cpus": 4}, mdrun="gpu_all")
    assert done["status"] == "completed", done["error"]
    assert "== mdrun runs without -bonded gpu -update gpu: its GPU backend, OpenCL, runs neither bonded forces nor the integration" in log
    for call in mdrun_calls(tmp_path).values():
        assert "-nb" in call and "-pme" in call and "-bonded" not in call and "-update" not in call
    (tmp_path / "gmx_calls.jsonl").unlink()
    monkeypatch.setenv("FAKE_GMX_GPU", "none")
    done, log = run(manager, inputs, resources={"num_gpus": 1, "num_cpus": 4}, mdrun="gpu_all", title="No GPU support")
    assert done["status"] == "completed", done["error"]
    assert "== mdrun runs without -nb gpu -pme gpu -bonded gpu -update gpu: it was built without GPU support" in log
    assert all(not set(GPU_ALL) & set(call) - {"-ntmpi"} for call in mdrun_calls(tmp_path).values())
    # with CUDA, everything goes to the GPU, as asked
    (tmp_path / "gmx_calls.jsonl").unlink()
    monkeypatch.setenv("FAKE_GMX_GPU", "cuda")
    done, log = run(manager, inputs, resources={"num_gpus": 1, "num_cpus": 4}, mdrun="gpu_all", title="CUDA")
    assert done["status"] == "completed", done["error"]
    assert "== mdrun runs without" not in log
    calls = mdrun_calls(tmp_path)
    assert " ".join(GPU_ALL) in " ".join(calls["step2_nvt"])
    assert "-update" not in calls["step1_em"]          # a minimization is never integrated on the GPU


def test_a_step_gromacs_cannot_integrate_on_the_gpu_runs_without_it(make_manager, inputs, tmp_path, monkeypatch):
    """GROMACS refuses -update gpu for a step with Nose-Hoover: that step alone runs without the option."""
    monkeypatch.setenv("FAKE_GMX_GPU", "cuda")
    (inputs / "step10_npt.mdp").write_text((inputs / "step10_npt.mdp").read_text() + "tcoupl = Nose_Hoover\n")
    manager = make_manager([{"name": "local", "type": "local", "max_jobs": 1, "cpus": 4, "gpus": [0]}])
    done, _ = run(manager, inputs, resources={"num_gpus": 1, "num_cpus": 4}, mdrun="gpu_all")
    assert done["status"] == "completed", done["error"]
    calls = mdrun_calls(tmp_path)
    assert "-update" not in calls["step10_npt"] and "-update" not in calls["step1_em"]
    assert calls["step2_nvt"][calls["step2_nvt"].index("-update") + 1] == "gpu"
    script = (manager.sim_dir(manager.project("P1"), done["uid"]) / "job.sh").read_text()
    assert "NF_CPU_UPDATE=1 nf_step step10_npt" in script and "NF_CPU_UPDATE=1 nf_step step1_em" in script


def test_a_benchmark_of_a_lane_without_mdrun_options_runs_on_a_gpu(make_manager, inputs, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_GMX_GPU", "cuda")
    manager = make_manager([{"name": "local", "type": "local", "max_jobs": 1, "cpus": 4, "gpus": [0]}])
    done, _ = run(manager, inputs, resources={"num_gpus": 1, "num_cpus": 4})
    assert done["status"] == "completed", done["error"]
    bench = manager.create_benchmark("P1", done["uid"], step="step2_nvt", seconds=30)
    manager.queue("P1", bench["uid"])
    measured = run_until(manager, "P1", bench["uid"], ("completed", "failed"), timeout=60)
    assert measured["status"] == "completed", measured["error"]
    results = {one["name"]: one for one in manager.benchmark_results("P1", bench["uid"])["variants"]}
    assert results["current"]["ns_per_day"] and results["gpu_all"]["ns_per_day"], results
    # the page shows what mdrun really ran with: the one rank the job added, not the bare setting of the lane
    assert results["current"]["ran"] == "mdrun -ntomp 4 -ntmpi 1" and results["current"]["flags"] == ""


def test_a_benchmark_does_not_try_what_the_gpu_backend_cannot_run(make_manager, inputs, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_GMX_GPU", "opencl")
    manager = make_manager([{"name": "local", "type": "local", "max_jobs": 1, "cpus": 4, "gpus": [0]}])
    done, _ = run(manager, inputs, resources={"num_gpus": 1, "num_cpus": 4})
    assert done["status"] == "completed", done["error"]
    bench = manager.create_benchmark("P1", done["uid"], step="step2_nvt", seconds=30)
    manager.queue("P1", bench["uid"])
    assert run_until(manager, "P1", bench["uid"], ("completed", "failed"), timeout=60)["status"] == "completed"
    results = {one["name"]: one for one in manager.benchmark_results("P1", bench["uid"])["variants"]}
    for name in ("gpu_all", "update_cpu", "bonded_cpu"):
        assert results[name]["ns_per_day"] is None and results[name]["reason"].startswith("this GROMACS uses its GPU through OpenCL"), results[name]
    assert results["pme_cpu"]["ns_per_day"] and results["current"]["ns_per_day"]
    tried = [call for call in mdrun_calls(tmp_path) if call.startswith("run")]
    assert tried and all("-bonded" not in mdrun_calls(tmp_path)[name] or "cpu" in mdrun_calls(tmp_path)[name] for name in tried)


def test_the_test_of_a_lane_tells_what_gromacs_is_built_for_and_which_gpus_it_leaves(make_manager, monkeypatch):
    monkeypatch.setenv("FAKE_GMX_GPU", "opencl")
    manager = make_manager([{"name": "local", "type": "local", "max_jobs": 1}])
    output = manager.lanes["local"].test()["output"]
    assert "MPI library: thread_mpi" in output and "GPU support: OpenCL" in output
    # the two cards of the (fake) machine are not handed out by a lane without gpus
    assert "NOTE: this lane does not manage the 2 graphics card(s) of the machine (0: NVIDIA RTX A5000, 1: NVIDIA RTX A5500)" in output
    assert "gpus = [0, 1] in the lane" in output and "NOTE: this GROMACS uses the GPU through OpenCL" in output
    managed = make_manager([{"name": "local", "type": "local", "max_jobs": 1, "gpus": [0, 1]}])
    monkeypatch.setenv("FAKE_GMX_GPU", "cuda")
    output = managed.lanes["local"].test()["output"]
    assert "GPU support: CUDA" in output and "NOTE" not in output


def test_init_hands_out_the_gpus_of_the_machine(tmp_path, fakes, monkeypatch):
    import argparse

    from nanoflipper.cli import cmd_init
    from nanoflipper.config import load_config

    path = tmp_path / "config.toml"
    cmd_init(argparse.Namespace(config=str(path), force=False))
    text = path.read_text()
    assert "gpus = [0, 1]" in text and "NVIDIA RTX A5000, NVIDIA RTX A5500" in text
    assert load_config(str(path)).lanes[0].gpus == [0, 1]
    monkeypatch.setenv("FAKE_NVIDIA_FAIL", "1")
    cmd_init(argparse.Namespace(config=str(path), force=True))
    assert "gpus = []" in path.read_text() and load_config(str(path)).lanes[0].gpus == []
