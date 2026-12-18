"""Replicas: a simulation repeated from its own inputs, each copy drawing its own velocities."""
from __future__ import annotations

from pathlib import Path

import pytest

from conftest import new_simulation, run_until
from nanoflipper import gmxfiles
from nanoflipper.manager import INPUTS, ManagerError
from test_agent import call

SEEDED = "integrator = md\ndt = 0.002\nnsteps = 5000\ntcoupl = v-rescale\ngen_vel = yes\ngen-seed = 2026 ; always the same start\n"


def folder_of(manager, uid: str) -> Path:
    return Path(manager.describe(manager.simulation("P1", uid))["folder"])


def test_replicas_start_from_the_inputs_and_draw_their_own_velocities(make_manager, inputs):
    (inputs / "step2_nvt.mdp").write_text(SEEDED)
    manager = make_manager()
    first = new_simulation(manager, inputs, nsteps={"step10_npt": 20000})
    manager.queue("P1", "S1")
    run_until(manager, "P1", "S1", ("completed", "failed"))
    made = manager.create_replicas("P1", "S1", count=2, created_by="bob")
    sims = made["simulations"]
    assert [sim["uid"] for sim in sims] == ["S2", "S3"] and [sim["title"] for sim in sims] == ["Membrane run · replica 2", "Membrane run · replica 3"]
    assert all(sim["status"] == "building" and sim["lane"] == first["lane"] and sim["created_by"] == "bob" for sim in sims)
    assert sims[0]["spec"]["replica_of"] == "S1" and [sim["spec"]["replica"] for sim in sims] == [2, 3]
    assert [step["nsteps"] for step in sims[0]["spec"]["steps"]] == [500, 5000, 20000]       # the length its parent was given
    parent, copy = folder_of(manager, "S1"), folder_of(manager, "S2")
    names = sorted(str(path.relative_to(copy)) for path in copy.rglob("*") if path.is_file())
    # what the parent was given, the seeded .mdp as it was, and nothing its job wrote
    assert names == [INPUTS, "conf.gro", "index.ndx", "step10_npt.mdp", "step1_em.mdp", "step2_nvt.mdp", "step2_nvt.mdp.orig",
                     "topol.top", "toppar/forcefield.itp"]
    assert (parent / "step2_nvt.gro").is_file() and (parent / "job.sh").is_file()
    text = (copy / "step2_nvt.mdp").read_text()
    assert gmxfiles.mdp_value(text, ("gen_seed",)) == "-1" and gmxfiles.mdp_value(text, ("gen_vel",)) == "yes"
    assert "gen-seed = 2026" in (copy / "step2_nvt.mdp.orig").read_text() and "gen-seed = 2026" in (parent / "step2_nvt.mdp").read_text()
    assert gmxfiles.mdp_value((copy / "step10_npt.mdp").read_text(), ("nsteps",)) == "20000"
    assert len(made["notes"]) == 1 and "step2_nvt.mdp: gen_seed = 2026 set to -1" in made["notes"][0]
    # a replica runs like any simulation
    manager.queue("P1", "S2")
    done = run_until(manager, "P1", "S2", ("completed", "failed"))
    assert done["status"] == "completed" and (copy / "step10_npt.gro").is_file()
    # the family is told on each of its members, and a replica of a replica joins the first run
    again = manager.create_replicas("P1", "S2")["simulations"][0]
    assert again["uid"] == "S4" and again["spec"]["replica_of"] == "S1" and again["spec"]["replica"] == 4 and again["title"] == "Membrane run · replica 4"
    assert gmxfiles.mdp_value((folder_of(manager, "S4") / "step2_nvt.mdp").read_text(), ("gen_seed",)) == "-1"
    told = manager.describe(manager.simulation("P1", "S1"))
    assert told["replica_of"] is None and [one["uid"] for one in told["replicas"]] == ["S2", "S3", "S4"]
    told = manager.describe(manager.simulation("P1", "S3"))
    assert told["replica_of"] == "S1" and [one["uid"] for one in told["replicas"]] == ["S1", "S2", "S4"]


def test_an_extended_simulation_is_repeated_at_its_new_length(make_manager, inputs):
    manager = make_manager()
    new_simulation(manager, inputs)
    manager.queue("P1", "S1")
    run_until(manager, "P1", "S1", ("completed", "failed"))
    manager.extend("P1", "S1", 0.1)                                     # 50000 steps of 2 fs more
    made = manager.create_replicas("P1", "S1", count=1)
    copy = made["simulations"][0]
    assert copy["spec"]["steps"][-1]["nsteps"] == 100000 and copy["spec"]["steps"][-1]["time_ps"] == 200.0
    folder = folder_of(manager, copy["uid"])
    assert gmxfiles.mdp_value((folder / "step10_npt.mdp").read_text(), ("nsteps",)) == "100000"
    assert "nsteps = 50000" in (folder / "step10_npt.mdp.orig").read_text()
    # these inputs draw no velocities at all: the replicas would not be independent, and that is said
    assert any("No step draws velocities" in note for note in made["notes"])
    assert not (folder / "step10_npt.extend").exists() and not (folder / "step10_npt.cpt").exists()


def test_what_cannot_be_repeated_is_refused(make_manager, inputs):
    manager = make_manager()
    new_simulation(manager, inputs)
    for bad in (0, 21, "2", True, None, 1.5):
        with pytest.raises(ManagerError, match="count is the number of replicas"):
            manager.create_replicas("P1", "S1", count=bad)
    with pytest.raises(ManagerError, match="Unknown lane"):
        manager.create_replicas("P1", "S1", lane="nowhere")
    with pytest.raises(ManagerError, match="not found"):
        manager.create_replicas("P1", "S9")
    manager.queue("P1", "S1")
    run_until(manager, "P1", "S1", ("completed", "failed"))
    analysis = manager.create_analysis("P1", "S1")
    with pytest.raises(ManagerError, match="an analysis: a simulation is what is repeated"):
        manager.create_replicas("P1", analysis["uid"])
    folder = folder_of(manager, "S1")
    (folder / "toppar" / "forcefield.itp").unlink()
    with pytest.raises(ManagerError, match="toppar/forcefield.itp, an input of this simulation, is no longer in its run folder"):
        manager.create_replicas("P1", "S1")
    assert [sim["uid"] for sim in manager.db.list_simulations("P1")] == ["S1", analysis["uid"]]   # nothing half made


def test_a_simulation_without_its_list_of_inputs_is_repeated_from_where_it_came(make_manager, inputs):
    manager = make_manager()
    new_simulation(manager, inputs)
    manager.queue("P1", "S1")
    run_until(manager, "P1", "S1", ("completed", "failed"))
    folder = folder_of(manager, "S1")
    (folder / INPUTS).unlink()                                          # as a simulation created before the list was kept
    copy = folder_of(manager, manager.create_replicas("P1", "S1")["simulations"][0]["uid"])
    assert (copy / "toppar" / "forcefield.itp").is_file() and not (copy / "step1_em.gro").exists() and not (copy / "job.log").exists()
    (folder_of(manager, "S2") / INPUTS).unlink()
    manager.db.update_simulation("P1", "S2", spec={**manager.simulation("P1", "S2")["spec"], "imported_from": "/gone/for/good"})
    with pytest.raises(ManagerError, match="was not kept and the folder it was imported from is gone"):
        manager.create_replicas("P1", "S2")


def test_replicas_through_the_api_and_by_an_agent(make_app, inputs):
    (inputs / "step2_nvt.mdp").write_text(SEEDED)
    client = make_app()
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Runs"})
    client.post("/api/projects/P1/simulations", json={"title": "Run", "input_dir": str(inputs)})
    asked = client.post("/api/projects/P1/simulations/S1/replicas", json={"count": 2, "queue": True})
    assert asked.status_code == 200, asked.text
    made = asked.json()
    assert [sim["uid"] for sim in made["simulations"]] == ["S2", "S3"] and all(sim["status"] == "queued" for sim in made["simulations"])
    assert "gen_seed = 2026 set to -1" in made["notes"][0]
    assert client.post("/api/projects/P1/simulations/S1/replicas", json={"count": 2, "seed": 4}).status_code == 400
    assert client.post("/api/projects/P1/simulations/S1/replicas", json={"count": 50}).status_code == 400
    assert client.post("/api/projects/P1/simulations/S9/replicas", json={}).status_code == 404
    for uid in ("S2", "S3"):
        assert run_until(manager, "P1", uid, ("completed", "failed"))["status"] == "completed"
    read = client.get("/api/projects/P1/simulations/S2").json()
    assert read["replica_of"] == "S1" and [one["uid"] for one in read["replicas"]] == ["S1", "S3"]
    actions = [entry["action"] for entry in client.get("/api/audit").json()]
    assert "create_replicas" in actions and actions.count("queue_simulation") == 2
    told, error = call(client, "replicate_simulation", {"simulation": "P1/S1", "count": 1})
    assert not error and "Created 1 replica(s) of P1/S1" in told and "P1/S4 (building)" in told and "queue_simulation starts" in told, told
    assert "Note: step2_nvt.mdp: gen_seed = 2026 set to -1" in told
    told, error = call(client, "get_simulation", {"simulation": "P1/S4"})
    assert not error and "Replica of S1; the others: S1 (building), S2 (completed), S3 (completed)" in told, told
    told, error = call(client, "get_simulation", {"simulation": "P1/S1"})
    assert not error and "Replicas: S2 (completed), S3 (completed), S4 (building)" in told, told
    refused, error = call(client, "replicate_simulation", {"simulation": "P1/S1", "count": 40})
    assert error


# ------------------------------------------------------ with the real GROMACS
@pytest.mark.gromacs
def test_gromacs_replicas_of_a_seeded_run_part_from_each_other(tmp_path):
    import toy_bilayer
    from conftest import make_config
    from nanoflipper.manager import Manager

    lane = {"name": "local", "type": "local", "max_jobs": 2, "cpus": 2, "gmx": "gmx", "mdrun_flags": "-ntmpi 1"}
    manager = Manager(make_config(tmp_path, [lane]))
    try:
        inputs = toy_bilayer.write(tmp_path / "inputs" / "bilayer", production_steps=2000)
        assert gmxfiles.mdp_value((inputs / "step2_nvt.mdp").read_text(), ("gen_seed",)) == "2026"   # these inputs fix their seed
        sim = new_simulation(manager, inputs, resources={"num_cpus": 2, "num_gpus": 0})
        made = manager.create_replicas("P1", sim["uid"], count=2)
        assert any("gen_seed = 2026 set to -1" in note for note in made["notes"])
        uids = [one["uid"] for one in made["simulations"]]
        for uid in uids:
            manager.queue("P1", uid)
        for uid in uids:
            done = run_until(manager, "P1", uid, ("completed", "failed"), timeout=300)
            assert done["status"] == "completed", manager.log_tail("P1", uid, 100000)["text"]
        first, second = (folder_of(manager, uid) for uid in uids)
        # grompp drew a seed for each of them, and not the same
        seeds = [[line for line in (folder / "job.log").read_text().splitlines() if "gen_seed" in line or "gen-seed" in line]
                 for folder in (first, second)]
        assert seeds[0] and seeds[1] and seeds[0] != seeds[1], seeds
        # from the same atoms at the same places, the two runs end elsewhere
        start = manager.simulation("P1", uids[0])["spec"]["structure"]
        assert (first / start).read_bytes() == (second / start).read_bytes()
        assert (first / "step2_nvt.gro").read_text().splitlines()[2:50] != (second / "step2_nvt.gro").read_text().splitlines()[2:50]
    finally:
        for running in manager.db.list_simulations(statuses=("launched", "running")):
            manager.lanes[running["lane"]].kill(running)
        manager.db.close()


# ------------------------------------------------------ replicas side by side
def test_the_numbers_of_replicas_are_set_side_by_side(make_app, inputs):
    from nanoflipper.manager import _on_grid, _spread

    assert _on_grid([0, 1, 2], [5, 6, 7], [0, 1, 2, 3]) == [5, 6, 7, None]              # a shorter run of the same protocol
    assert _on_grid([0, 2, 4], [0, 2, 4], [0, 1, 2, 3, 4, 5]) == [0, 1, 2, 3, 4, None]  # another spacing: read between its points
    assert _on_grid([0.5, 1.5], [1, 3], [0, 1, 2]) == [None, 2, None]
    assert _spread([2.0]) == {"n": 1, "mean": 2.0, "sd": None, "sem": None}
    assert _spread([1.0, 2.0, 3.0]) == {"n": 3, "mean": 2.0, "sd": 1.0, "sem": 0.5774}

    client = make_app()
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Runs"})
    client.post("/api/projects/P1/simulations", json={"title": "Run", "input_dir": str(inputs), "queue": True})
    client.post("/api/projects/P1/simulations/S1/replicas", json={"count": 2, "queue": True})
    for uid in ("S1", "S2", "S3"):
        run_until(manager, "P1", uid, ("completed", "failed"))
    alone = client.get("/api/projects/P1/simulations/S2/family").json()
    assert alone["first"] == "S1" and alone["step"] == "step10_npt" and [m["uid"] for m in alone["members"]] == ["S1", "S2", "S3"] and alone["curves"] == {} and alone["numbers"] == []
    assert all(m["analysis"] is None and m["has_trajectory"] and not m["analysing"] and m["progress"] == 1.0 for m in alone["members"])
    for uid in ("S1", "S3"):                                                            # S2 is left without analysis
        client.post(f"/api/projects/P1/simulations/{uid}/analyses", json={})
    assert client.get("/api/projects/P1/simulations/S1/family").json()["members"][0]["analysing"]
    for uid in ("S4", "S5"):
        run_until(manager, "P1", uid, ("completed", "failed"))
    data = client.get("/api/projects/P1/simulations/S3/family").json()
    assert [(m["uid"], m["analysis"], m["replica"]) for m in data["members"]] == [("S1", "S4", 1), ("S2", None, 2), ("S3", "S5", 3)]
    assert set(data["curves"]) == {"rmsd", "gyration"}            # the fake energies hold no box: no area
    rmsd = data["curves"]["rmsd"]
    assert [one["uid"] for one in rmsd["series"]] == ["S1", "S3"] and rmsd["xunit"] == "ns" and len(rmsd["series"][0]["y"]) == len(rmsd["x"])
    by_key = {n["key"]: n for n in data["numbers"]}
    assert set(by_key) == {"rmsd", "gyration", "thickness"}
    h = [0.02 * frame ** 0.5 for frame in range(10, 21)]                                # what the fake gmx rms writes, second half
    assert by_key["rmsd"]["values"] == {"S1": round(sum(h) / len(h), 4), "S3": round(sum(h) / len(h), 4)}
    assert by_key["rmsd"]["n"] == 2 and by_key["rmsd"]["sd"] == 0 and by_key["thickness"]["mean"] == 3.8
    assert client.get("/api/projects/P1/simulations/S4/family").status_code == 400     # an analysis has no replicas
    assert client.get("/api/projects/P1/simulations/S9/family").status_code == 404
    told, error = call(client, "compare_replicas", {"simulation": "P1/S2"})
    assert not error and told.startswith("3 runs of the same system and protocol (first run: P1/S1), compared on step10_npt.")
    assert "P1/S2 completed, 100 % done; no completed analysis" in told and "P1/S3 completed, 100 % done; analysis S5: rmsd" in told
    # an analysis of another step is not what is compared
    client.post("/api/projects/P1/simulations/S2/analyses", json={"step": "step2_nvt"})
    run_until(manager, "P1", "S6", ("completed", "failed"))
    assert client.get("/api/projects/P1/simulations/S2/family").json()["members"][1]["analysis"] is None
    assert "Thickness of the bilayer: mean 3.8 nm ± 0 (standard error; standard deviation 0, 2 replicas)" in told
    client.post("/api/projects/P1/simulations", json={"title": "Alone", "input_dir": str(inputs)})
    told, error = call(client, "compare_replicas", {"simulation": "P1/S7"})
    assert not error and "has no replica" in told
