"""Benchmarks: short runs of a step under several settings of mdrun, and the best one kept for the simulation."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from conftest import make_config, new_simulation, run_until
from nanoflipper import benchmark, jobscript
from nanoflipper.manager import Manager, ManagerError
from test_agent import call

GPU_LANE = {"name": "local", "type": "local", "max_jobs": 2, "cpus": 8, "gpus": [0, 1], "mdrun_flags": "-ntmpi 1"}


def test_the_settings_tried_follow_what_the_job_has():
    gpu = benchmark.variants(8, 1, "-ntmpi 1")
    assert [one["name"] for one in gpu] == ["current", "gpu_all", "update_cpu", "bonded_cpu", "pme_cpu", "few_threads", "two_at_once", "four_at_once"]
    by_name = {one["name"]: one for one in gpu}
    assert by_name["gpu_all"]["flags"] == "-ntmpi 1 -nb gpu -pme gpu -bonded gpu -update gpu" and by_name["few_threads"]["threads"] == 2
    assert by_name["two_at_once"] == {"name": "two_at_once", "title": "2 simulations side by side on the GPU", "copies": 2, "threads": 4,
                                      "flags": "-ntmpi 1 -nb gpu -pme gpu -bonded gpu -update gpu -pin off"}
    cpu = benchmark.variants(8, 0, "")
    assert [one["name"] for one in cpu] == ["current", "one_rank", "two_ranks", "four_ranks", "two_at_once", "four_at_once"]
    assert [one["name"] for one in benchmark.variants(1, 0, "")] == ["current", "one_rank"]            # one thread: nothing to share
    assert [one["name"] for one in benchmark.variants(2, 1, "")] == ["current", "gpu_all", "update_cpu", "bonded_cpu", "pme_cpu", "two_at_once"]
    assert benchmark.variants(8, 1, "-nb gpu", 4)[0]["threads"] == 4                                    # what a benchmark gave it before
    assert all(benchmark.FLAGS_RE.fullmatch(one["flags"]) for one in gpu[1:] + cpu[1:])
    for bad in ("-nb gpu; rm -rf x", "-nb $(id)", "nb gpu", "-nb gpu ", "-nb `id`", "-nb\tgpu", ""):
        assert not benchmark.FLAGS_RE.fullmatch(bad)
    assert benchmark.seconds_needed(gpu, 60) == 120 + 8 * 105


def test_a_gain_within_the_noise_is_not_called_better(tmp_path):
    tried = benchmark.variants(4, 0, "-ntmpi 1")                                         # current, one_rank, two_ranks, two and four at once
    speeds = {"current": [29.055], "one_rank": [29.251], "two_ranks": [27.426], "two_at_once": [16.048, 15.925], "four_at_once": [7.6, 7.6, 7.6, 7.6]}
    for name, values in speeds.items():
        folder = tmp_path / "results" / name
        folder.mkdir(parents=True)
        for index, value in enumerate(values, 1):
            (folder / f"run{index}.log").write_text(f"                 (ns/day)    (hour/ns)\nPerformance:   {value:10.3f}        0.8\n")
    states = {one["name"]: "completed" for one in tried}
    data = benchmark.results(tmp_path, {"variants": tried}, states)
    assert data["best"] == "current"                                                     # one_rank is 0.7 % faster: the same
    assert data["best_together"] == "two_at_once" and {one["name"]: one["relative"] for one in data["variants"]}["two_at_once"] == 1.1
    (tmp_path / "results" / "two_at_once" / "run2.log").write_text("no speed here\n")     # one of the two did not finish
    data = benchmark.results(tmp_path, {"variants": tried}, states)
    assert data["best_together"] == "four_at_once" and {one["name"]: one["state"] for one in data["variants"]}["two_at_once"] == "failed"
    (tmp_path / "results" / "four_at_once" / "run1.log").write_text("Performance:   6.5\n")
    assert benchmark.results(tmp_path, {"variants": tried}, states)["best_together"] == "current"   # 29.3 in total: within the noise


def test_the_script_of_a_benchmark_is_valid_bash_without_substitution(tmp_path):
    spec = {"parent_dir": "/data/P1/S1", "step": "step7_production", "seconds": 60, "variants": benchmark.variants(8, 1, "-ntmpi 1 -pin on")}
    text = benchmark.script(spec, "gmx")
    assert "NF_TPR=/data/P1/S1/step7_production.tpr" in text and "-maxh 0.01684 -resethway -noconfout" in text
    assert "stage_current() { nf_bench current 8 1 -ntmpi 1 -pin on; }" in text
    assert "stage_four_at_once() { nf_bench four_at_once 2 4 -ntmpi 1 -nb gpu -pme gpu -bonded gpu -update gpu -pin off; }" in text
    assert "$(" not in text.replace("$((", "") and "`" not in text
    path = tmp_path / "bench.sh"
    path.write_text(text)
    assert subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True).returncode == 0
    with pytest.raises(ValueError, match="cannot be written"):
        benchmark.script({**spec, "variants": [{"name": "gpu_all", "flags": "-nb gpu; id", "threads": 1, "copies": 1}]}, "gmx")
    with pytest.raises(ValueError, match="not accepted"):
        benchmark.script({**spec, "variants": [{"name": "x y", "flags": "-nb gpu", "threads": 1, "copies": 1}]}, "gmx")


def test_a_benchmark_measures_each_setting_and_the_best_is_kept(make_manager, inputs, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_GMX_BENCH_FAIL", "-bonded cpu -update gpu")
    manager = make_manager([GPU_LANE])
    new_simulation(manager, inputs, resources={"num_cpus": 8, "num_gpus": 1})
    with pytest.raises(ManagerError, match="No dynamics step of this simulation has begun yet"):
        manager.create_benchmark("P1", "S1")
    manager.queue("P1", "S1")
    run_until(manager, "P1", "S1", ("completed", "failed"))
    made = manager.create_benchmark("P1", "S1", seconds=30, created_by="bob")
    assert made["uid"] == "S2" and made["title"] == "Benchmark of S1, step10_npt, on local" and made["spec"]["kind"] == "benchmark"
    assert made["resources"]["num_gpus"] == 1 and made["resources"]["num_cpus"] == 8 and made["resources"]["time"] == "00:13:00"
    assert [step["name"] for step in made["steps"]] == ["prepare", "current", "gpu_all", "update_cpu", "bonded_cpu", "pme_cpu", "few_threads",
                                                         "two_at_once", "four_at_once"]
    manager.queue("P1", "S2")
    done = run_until(manager, "P1", "S2", ("completed", "failed"))
    assert done["status"] == "completed", manager.log_tail("P1", "S2")["text"]
    folder = Path(manager.describe(done)["folder"])
    script = (folder / "job.sh").read_text()
    assert "$(" not in script.replace("$((", "") and "`" not in script
    assert (folder / "work" / "bench.tpr").is_file() and not (folder / "results" / "gpu_all" / "run1.xtc").exists()
    data = manager.benchmark_results("P1", "S2")
    by_name = {one["name"]: one for one in data["variants"]}
    assert data["reference"] == 100.0 and by_name["current"]["relative"] == 1.0
    assert by_name["gpu_all"]["ns_per_day"] == 130.0 and by_name["gpu_all"]["relative"] == 1.3 and by_name["pme_cpu"]["ns_per_day"] == 57.0
    assert by_name["few_threads"]["ns_per_day"] == 110.5 and by_name["few_threads"]["threads"] == 2
    # the setting this machine cannot take failed alone, with what GROMACS said of it
    assert by_name["bonded_cpu"]["state"] == "failed" and by_name["bonded_cpu"]["ns_per_day"] is None
    assert by_name["bonded_cpu"]["reason"].startswith("Update task on the GPU was required") and "Virtual sites are not supported" in by_name["bonded_cpu"]["reason"]
    # two side by side: each slower, more in total
    assert by_name["two_at_once"]["each"] == [81.9, 81.9] and by_name["two_at_once"]["ns_per_day"] == 163.8 and by_name["two_at_once"]["relative"] == 1.638
    assert data["best"] == "gpu_all" and data["best_together"] == "four_at_once" and data["applied"] is None
    # the best setting is kept for the simulation: its next script runs mdrun with it
    with pytest.raises(ManagerError, match="several simulations at once"):
        manager.apply_benchmark("P1", "S2", "two_at_once")
    with pytest.raises(ManagerError, match="gave no speed in this benchmark: Update task on the GPU"):
        manager.apply_benchmark("P1", "S2", "bonded_cpu")
    with pytest.raises(ManagerError, match="no setting named 'fastest'"):
        manager.apply_benchmark("P1", "S2", "fastest")
    applied = manager.apply_benchmark("P1", "S2", "few_threads")
    assert applied["applied_to"] == ["S1"] and applied["tuning"]["flags"] == "-ntmpi 1 -nb gpu -pme gpu -bonded gpu -update gpu" and applied["running"] == []
    assert manager.benchmark_results("P1", "S2")["applied"] == "few_threads"
    tuned = manager.simulation("P1", "S1")
    assert manager.describe(tuned)["tuning"]["ns_per_day"] == 110.5 and manager.describe(tuned)["benchmarks"][0]["uid"] == "S2"
    text = jobscript.render(tuned, Path(manager.describe(tuned)["folder"]), manager.config.lane("local"), tuned["resources"])
    assert "NF_MDRUN_FLAGS=(-cpt 5 -ntmpi 1 -nb gpu -pme gpu -bonded gpu -update gpu)" in text and "NF_THREADS=2\n" in text
    # its replicas on the same lane keep it; and "current" gives it back to its lane
    copy = manager.create_replicas("P1", "S1")["simulations"][0]
    assert copy["spec"]["tuning"]["variant"] == "few_threads"
    back = manager.apply_benchmark("P1", "S2", "current", family=True)
    assert back["applied_to"] == ["S1", "S3"] and back["tuning"] is None
    assert "tuning" not in manager.simulation("P1", "S3")["spec"]
    text = jobscript.render(manager.simulation("P1", "S1"), folder, manager.config.lane("local"), tuned["resources"])
    assert "NF_MDRUN_FLAGS=(-cpt 5 -ntmpi 1)" in text and "NF_THREADS=8\n" in text
    # a benchmark of what a benchmark gave: "current" is then that setting
    manager.apply_benchmark("P1", "S2", "pme_cpu")
    again = manager.create_benchmark("P1", "S1", step="step2_nvt")
    assert again["spec"]["variants"][0]["flags"] == "-ntmpi 1 -nb gpu -pme cpu -bonded cpu -update cpu" and again["spec"]["step"] == "step2_nvt"


def test_what_cannot_be_benchmarked_is_refused(make_manager, inputs):
    manager = make_manager([GPU_LANE, {"name": "other", "type": "local", "cpus": 4}])
    new_simulation(manager, inputs, lane="auto")
    manager.queue("P1", "S1")
    run_until(manager, "P1", "S1", ("completed", "failed"))
    for bad in (5, 601, "60", True, 30.5):
        with pytest.raises(ManagerError, match="seconds is how long each setting runs"):
            manager.create_benchmark("P1", "S1", seconds=bad)
    with pytest.raises(ManagerError, match="no dynamics step named 'step9'"):
        manager.create_benchmark("P1", "S1", step="step9")
    with pytest.raises(ManagerError, match="Name the lane: a benchmark measures one machine"):
        manager.create_benchmark("P1", "S1", lane="auto")
    with pytest.raises(ManagerError, match="one GPU"):
        manager.create_benchmark("P1", "S1", lane="local", resources={"num_gpus": 2})
    with pytest.raises(ManagerError, match="Unknown lane"):
        manager.create_benchmark("P1", "S1", lane="nowhere")
    made = manager.create_benchmark("P1", "S1", lane="other")                        # another machine: its own defaults, no GPU
    assert made["lane"] == "other" and made["resources"]["num_gpus"] == 0 and made["resources"]["num_cpus"] == 4
    assert [one["name"] for one in made["spec"]["variants"]] == ["current", "one_rank", "two_ranks", "two_at_once", "four_at_once"]
    with pytest.raises(ManagerError, match="a benchmark: a simulation is what is benchmarked"):
        manager.create_benchmark("P1", made["uid"])
    with pytest.raises(ManagerError, match="a benchmark: a simulation is what is analysed"):
        manager.create_analysis("P1", made["uid"])
    with pytest.raises(ManagerError, match="is not a benchmark"):
        manager.benchmark_results("P1", "S1")
    # settings that are not ones a benchmark gives never reach a script
    sim = manager.simulation("P1", "S1")
    for bad in ({"flags": "-nb gpu; id", "threads": 2}, {"flags": "-nb gpu", "threads": 0}, {"flags": "-nb gpu"}, "fast"):
        with pytest.raises(jobscript.SpecError, match="tuning"):
            jobscript.check_spec({**sim["spec"], "tuning": bad})


def test_benchmarks_through_the_api_and_by_an_agent(make_app, inputs):
    client = make_app(lanes=[GPU_LANE])
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Runs"})
    client.post("/api/projects/P1/simulations", json={"title": "Run", "input_dir": str(inputs), "queue": True, "resources": {"num_cpus": 8, "num_gpus": 1}})
    run_until(manager, "P1", "S1", ("completed", "failed"))
    asked = client.post("/api/projects/P1/simulations/S1/benchmarks", json={"seconds": 20})
    assert asked.status_code == 200 and asked.json()["kind"] == "benchmark" and asked.json()["status"] == "queued" and asked.json()["parent"] == "S1"
    assert client.post("/api/projects/P1/simulations/S1/benchmarks", json={"flags": "-nb gpu"}).status_code == 400
    run_until(manager, "P1", "S2", ("completed", "failed"))
    read = client.get("/api/projects/P1/simulations/S2/benchmark").json()
    assert read["best"] == "gpu_all" and read["lane"] == "local" and read["seconds"] == 20 and len(read["variants"]) == 8
    assert client.get("/api/projects/P1/simulations/S1/benchmark").status_code == 404
    assert client.post("/api/projects/P1/simulations/S2/apply", json={"variant": "gpu_all", "speed": 2}).status_code == 400
    kept = client.post("/api/projects/P1/simulations/S2/apply", json={"variant": "gpu_all"})
    assert kept.status_code == 200 and kept.json()["applied_to"] == ["S1"]
    assert client.get("/api/projects/P1/simulations/S1").json()["tuning"]["variant"] == "gpu_all"
    actions = [entry["action"] for entry in client.get("/api/audit").json()]
    assert "create_benchmark" in actions and "apply_benchmark" in actions
    started, error = call(client, "benchmark_simulation", {"simulation": "P1/S1", "seconds": 15})
    assert not error and "Created the benchmark P1/S3 of P1/S1, step step10_npt, on lane local: 8 settings of 15 s each" in started, started
    run_until(manager, "P1", "S3", ("completed", "failed"))
    told, error = call(client, "get_benchmark", {"simulation": "P1/S3"})
    assert not error and "Benchmark P1/S3 of P1/S1, step step10_npt, on lane local (8 CPU threads, 1 GPU): completed." in told, told
    assert "current        130 ns/day" in told                    # what it runs with now: the setting kept from the first benchmark
    assert "pme_cpu        57 ns/day, x0.438 of now" in told and "two_at_once    163.8 ns/day in total (81.9, 81.9 each), x1.26 of now" in told
    assert "Fastest for one simulation: current (130 ns/day). It is what the simulation runs with now." in told
    assert "Most in total: four_at_once" in told and "for its administrator" in told
    kept, error = call(client, "apply_benchmark", {"simulation": "P1/S3", "variant": "update_cpu", "family": True})
    assert not error and "P1/S1 will run mdrun with -ntmpi 1 -nb gpu -pme gpu -bonded gpu -update cpu -ntomp 8 (100 ns/day in the benchmark)." in kept, kept
    seen, error = call(client, "get_simulation", {"simulation": "P1/S1"})
    assert not error and "Benchmarks: S2 (step10_npt on local, completed), S3 (step10_npt on local, completed)" in seen
    assert "mdrun settings kept from the benchmark S3: -ntmpi 1 -nb gpu -pme gpu -bonded gpu -update cpu -ntomp 8 (100 ns/day measured)" in seen
    back, error = call(client, "apply_benchmark", {"simulation": "P1/S3", "variant": "current"})
    assert not error and "P1/S1 will run with the settings of the lane again." in back
    refused, error = call(client, "get_benchmark", {"simulation": "P1/S1"})
    assert error and "is not a benchmark" in refused


# ------------------------------------------------------ with the real GROMACS
@pytest.mark.gromacs
def test_gromacs_is_benchmarked_on_a_toy_bilayer(tmp_path):
    import toy_bilayer

    lane = {"name": "local", "type": "local", "max_jobs": 1, "cpus": 2, "gmx": "gmx", "mdrun_flags": "-ntmpi 1"}
    manager = Manager(make_config(tmp_path, [lane]))
    try:
        inputs = toy_bilayer.write(tmp_path / "inputs" / "bilayer", production_steps=2000)
        sim = new_simulation(manager, inputs, resources={"num_cpus": 2, "num_gpus": 0})
        manager.queue("P1", sim["uid"])
        assert run_until(manager, "P1", sim["uid"], ("completed", "failed"), timeout=300)["status"] == "completed"
        made = manager.create_benchmark("P1", sim["uid"], seconds=10)
        assert [one["name"] for one in made["spec"]["variants"]] == ["current", "one_rank", "two_at_once"]
        manager.queue("P1", made["uid"])
        done = run_until(manager, "P1", made["uid"], ("completed", "failed"), timeout=300)
        log = manager.log_tail("P1", made["uid"], 100000)["text"]
        assert done["status"] == "completed", log
        data = manager.benchmark_results("P1", made["uid"])
        by_name = {one["name"]: one for one in data["variants"]}
        assert all(one["ns_per_day"] and one["ns_per_day"] > 0 for one in data["variants"]), data
        assert len(by_name["two_at_once"]["each"]) == 2 and data["best"] in ("current", "one_rank")
        assert 0.5 < by_name["one_rank"]["relative"] < 2.0                               # the same setting as the lane's: about as fast
        # each timed run lasted about what was asked, and left its log but no trajectory
        folder = Path(manager.describe(done)["folder"])
        assert "Performance:" in (folder / "results" / "current" / "run1.log").read_text()
        assert not list((folder / "results").rglob("*.xtc")) and not list((folder / "results").rglob("*.cpt"))
        applied = manager.apply_benchmark("P1", made["uid"], "one_rank")
        assert applied["applied_to"] == [sim["uid"]]
    finally:
        for running in manager.db.list_simulations(statuses=("launched", "running")):
            manager.lanes[running["lane"]].kill(running)
        manager.db.close()


def test_a_simulation_is_created_with_a_setting_of_mdrun_chosen_by_hand(make_app, inputs):
    client = make_app()
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Runs"})
    # what a person may choose, for the resources asked: each setting says what it is for
    offered = client.get("/api/mdrun-settings", params={"num_gpus": 1, "num_cpus": 8}).json()
    assert [one["name"] for one in offered] == ["", "gpu_all", "update_cpu", "bonded_cpu", "pme_cpu", "few_threads"]
    assert offered[0]["title"] == "As the lane is set" and all(one["help"] for one in offered)
    assert offered[1]["flags"] == "-ntmpi 1 -nb gpu -pme gpu -bonded gpu -update gpu" and offered[5]["threads"] == 2
    assert [one["name"] for one in client.get("/api/mdrun-settings", params={"num_gpus": 0, "num_cpus": 8}).json()] == [
        "", "one_rank", "two_ranks", "four_ranks"]
    body = {"title": "All on the GPU", "input_dir": str(inputs), "resources": {"num_gpus": 1, "num_cpus": 8}, "mdrun": "gpu_all"}
    made = client.post("/api/projects/P1/simulations", json=body)
    assert made.status_code == 200, made.text
    assert made.json()["tuning"] == {"flags": "-ntmpi 1 -nb gpu -pme gpu -bonded gpu -update gpu", "threads": 8, "variant": "gpu_all",
                                     "chosen": True}
    script = jobscript.render(manager.simulation("P1", "S1"), manager.sim_dir(manager.project("P1"), "S1"),
                              manager.config.lane(made.json()["lane"]), made.json()["resources"])
    assert "NF_MDRUN_FLAGS=(-cpt 5 -ntmpi 1 -nb gpu -pme gpu -bonded gpu -update gpu)" in script and "NF_THREADS=8\n" in script
    # GROMACS refuses to integrate a minimization on the GPU: the steps that minimize run without that one option
    assert "NF_CPU_UPDATE_FLAGS=(-cpt 5 -ntmpi 1 -nb gpu -pme gpu -bonded gpu)\n" in script
    assert "NF_CPU_UPDATE=1 nf_step step1_em step1_em.mdp" in script and "\nnf_step step2_nvt step2_nvt.mdp" in script
    text, failed = call(client, "get_simulation", {"simulation": "P1/S1"})
    assert not failed and "mdrun settings chosen by hand (gpu_all)" in text and "not measured" in text
    # a setting that these resources do not have is refused, with the ones they have
    refused = client.post("/api/projects/P1/simulations", json={**body, "resources": {"num_gpus": 0, "num_cpus": 8}})
    assert refused.status_code == 400 and "'gpu_all' is not a setting for these resources" in refused.json()["detail"] and "one_rank" in refused.json()["detail"]
    plain = client.post("/api/projects/P1/simulations", json={**body, "mdrun": ""}).json()
    assert plain["tuning"] is None
    text, failed = call(client, "create_simulation", {"project": "P1", "title": "By an agent", "input_dir": str(inputs), "num_gpus": 1,
                                                      "num_cpus": 4, "mdrun": "pme_cpu"})
    assert not failed, text
    assert manager.simulation("P1", "S3")["spec"]["tuning"]["variant"] == "pme_cpu"
