"""When a job fails, its page says why in words: the tool that is missing, what GROMACS or tleap wrote."""
from __future__ import annotations

from pathlib import Path

import pytest

from conftest import new_simulation, run_until
from nanoflipper import jobscript

VILLIN = Path(__file__).parent / "data" / "1vii.pdb"
GROMACS_ERROR = """Setting the LD random seed to 12

-------------------------------------------------------
Program:     gmx grompp, version 2026.3
Source file: src/gromacs/gmxpreprocess/grompp.cpp (line 2923)

Fatal error:
number of coordinates in coordinate file (conf.gro, 30317)
             does not match topology (topol.top, 30320)

For more information and tips for troubleshooting, please check the GROMACS
website at https://manual.gromacs.org/current/user-guide/run-time-errors.html
-------------------------------------------------------
"""
WARNED = """
WARNING 1 [file topol.top, line 12384]:
  The bond in molecule-type system2 between atoms 97 C19 and 99 C110 has an
  estimated oscillational period of 2.0e-02 ps, which is less than 5 times
  the time step of 4.0e-03 ps.

There was 1 WARNING

-------------------------------------------------------
Program:     gmx grompp, version 2026.3

Fatal error:
Too many warnings (1).
If you are sure all warnings are harmless, use the -maxwarn option.

For more information and tips for troubleshooting, please check the GROMACS
-------------------------------------------------------
"""


def test_the_log_of_a_failed_job_is_read_for_what_stopped_it():
    assert jobscript.diagnose(GROMACS_ERROR) == ("GROMACS: number of coordinates in coordinate file (conf.gro, 30317) does not match "
                                                  "topology (topol.top, 30320)")
    warned = jobscript.diagnose(WARNED)
    assert warned.startswith("GROMACS (grompp) warns: The bond in molecule-type system2 between atoms 97 C19 and 99 C110 has an estimated "
                             "oscillational period of 2.0e-02 ps") and "create the simulation again with a higher -maxwarn" in warned
    assert jobscript.diagnose("== stage molecules\n/data/P1/S1/job.sh: line 76: tleap: command not found\n") == (
        "tleap was not found on the machine that ran the job: it is not in the PATH of the jobs of this lane")
    assert jobscript.diagnose("Loading PDB file\nFATAL:  Atom .R<XYZ 5>.A<CD 9> does not have a type.\nFailed to generate parameters\n") == (
        "tleap: Atom .R<XYZ 5>.A<CD 9> does not have a type.")
    assert jobscript.diagnose('Traceback (most recent call last):\n  File "x.py", line 3, in <module>\nModuleNotFoundError: No module named \'parmed\'\n') == (
        "ModuleNotFoundError: No module named 'parmed'")
    assert jobscript.diagnose("slurmstepd: error: Detected 1 oom_kill event in StepId=42.batch. Some of the step tasks have been OOM Killed.\n").startswith(
        "Slurm: Detected 1 oom_kill event")
    # what the job said itself comes before anything a tool wrote
    assert jobscript.diagnose(GROMACS_ERROR + "!! tleap wrote no topology: its lines that start with FATAL name the residue\n") == (
        "tleap wrote no topology: its lines that start with FATAL name the residue")
    assert jobscript.diagnose("== step step1_em\nall is well\n") == "" and jobscript.diagnose("") == ""


def test_the_tools_of_a_job_are_looked_for_before_it_starts():
    lines = jobscript.need_lines([("gmx", "GROMACS", "put it in the PATH"), ("$GROMACS", "GROMACS", "x"), ("apptainer exec img gmx", "GROMACS", "x"),
                                  ("", "nothing", "x"), ("/opt/amber/bin/tleap", "tleap, of AmberTools", "it's needed; really")])
    assert lines.splitlines() == ["nf_need gmx GROMACS 'put it in the PATH'",
                                  "nf_need /opt/amber/bin/tleap 'tleap, of AmberTools' 'it'\"'\"'s needed; really'"]


def test_a_simulation_without_gromacs_says_so_and_how_to_give_it(make_manager, inputs):
    manager = make_manager([{"name": "local", "type": "local", "gmx": "gmx-that-is-not-there"}])
    sim = new_simulation(manager, inputs)
    manager.queue("P1", sim["uid"])
    sim = run_until(manager, "P1", sim["uid"], ("completed", "failed"))
    assert sim["status"] == "failed" and sim["message"] == "Failed"
    assert sim["error"].startswith("The job failed: GROMACS (gmx-that-is-not-there) was not found on ")
    assert "GROMACS must be in the PATH of the jobs of this lane" in sim["error"] and "exit code" not in sim["error"]
    assert all(step["state"] == "pending" for step in sim["steps"])                 # nothing was started
    assert "!! GROMACS (gmx-that-is-not-there) was not found" in manager.log_tail("P1", sim["uid"])["text"]


@pytest.mark.parametrize("builder_settings, environment, expected", [
    ({"tleap": "tleap-that-is-not-there"}, {}, "The job failed: tleap, of AmberTools (tleap-that-is-not-there) was not found on "),
    ({"packmol_memgen": "packmol-memgen-that-is-not-there"}, {}, "packmol-memgen, of AmberTools, which packs the bilayer (packmol-memgen-that-is-not-there) was not found"),
    ({}, {"FAKE_AMBER_NO_PARMED": "1"}, "The job failed in step convert: The Python of the builds (amber-python) has no ParmEd: set [builder] amber_python"),
    ({}, {"FAKE_TLEAP_FAIL": "1"}, "The job failed in step topology: tleap wrote no topology: its lines that start with FATAL"),
], ids=["no tleap", "no packmol-memgen", "a Python without ParmEd", "tleap refuses a residue"])
def test_a_build_that_cannot_run_says_what_is_missing(make_app, amber_calls, monkeypatch, builder_settings, environment, expected):
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    client = make_app(builder={"ambertools": True, "amber_python": "amber-python", **builder_settings})
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Scenes"})
    made = client.post("/api/projects/P1/builds", json={"builder": "all_atom_scene", "title": "Scene", "queue": True,
                                                        "structures": {"villin": VILLIN.read_text()}, "recipe": {"objects": [{"structure": "villin"}]}})
    assert made.status_code == 200, made.text
    done = run_until(manager, "P1", "S1", ("completed", "failed"))
    assert done["status"] == "failed" and expected in done["error"], done["error"]
    if builder_settings:
        assert "AmberTools must be in the PATH of the build jobs" in done["error"] and "amber_setup" in done["error"]
        assert not (Path(made.json()["folder"]) / "work").exists()                  # stopped before any work
    assert client.get("/api/projects/P1/simulations/S1").json()["error"] == done["error"]


def test_the_tools_of_a_builder_are_looked_for_on_the_machine_of_a_lane(make_app, amber_calls, monkeypatch):
    client = make_app(builder={"ambertools": True, "amber_python": "amber-python", "packmol_memgen": "packmol-memgen-that-is-not-there"})
    seen = client.get("/api/builders/all_atom_scene/tools").json()
    assert seen["checked"] and seen["lane"] == "local" and seen["missing"] == ["packmol-memgen-that-is-not-there"]
    by_command = {tool["command"]: tool for tool in seen["tools"]}
    assert by_command["tleap"]["found"] is True and by_command["gmx"]["found"] is True and by_command["sqm"]["found"] is True
    missing = by_command["packmol-memgen-that-is-not-there"]
    assert missing["found"] is False and missing["what"] == "packmol-memgen, of AmberTools, which packs the bilayer" and "amber_setup" in missing["remedy"]
    # the other builders, each with its own programs
    water = client.get("/api/builders/protein_in_water/tools", params={"lane": "local"}).json()
    assert water["missing"] == [] and [tool["command"] for tool in water["tools"]] == ["gmx"]
    assert client.get("/api/builders/nothing/tools").status_code == 404
    assert client.get("/api/builders/protein_in_water/tools", params={"lane": "nowhere"}).status_code == 404
    # a Python that is there but has no ParmEd is told apart from a Python that is not there
    monkeypatch.setenv("FAKE_AMBER_NO_PARMED", "1")
    other = make_app(builder={"ambertools": True, "amber_python": "amber-python"})
    seen = other.get("/api/builders/all_atom_scene/tools").json()
    assert seen["missing"] == ["parmed"] and "the Python of AmberTools" in seen["tools"][-1]["remedy"]


def test_the_check_command_lists_what_each_builder_misses(tmp_path, fakes, capsys, monkeypatch):
    from nanoflipper import cli

    config = tmp_path / "config.toml"
    config.write_text(f'[server]\ndata_dir = "{tmp_path}/data"\nprojects_root = "{tmp_path}/projects"\n'
                      '[builder]\nambertools = true\namber_python = "amber-python"\ntleap = "tleap-that-is-not-there"\n')
    with pytest.raises(SystemExit) as stopped:
        cli.main(["-c", str(config), "check"])
    out = capsys.readouterr().out
    assert stopped.value.code == 1
    assert "All-atom scene: available\n        on local: NOT FOUND: tleap-that-is-not-there\n            AmberTools must be in the PATH of the build jobs" in out
    assert "Protein in water: available\n        on local: its tools are there (gmx)" in out
    assert not (tmp_path / "projects").exists()                           # a check creates nothing


def test_a_minimization_that_cannot_start_stops_the_simulation_with_the_reason(make_manager, inputs, monkeypatch):
    """Seen with a real crowded bilayer packed in haste: an infinite force, a minimization that "converged" in 15
    steps without moving, and the crash of the step after it."""
    monkeypatch.setenv("FAKE_GMX_OVERLAP", "step1_em")
    manager = make_manager()
    sim = new_simulation(manager, inputs)
    manager.queue(sim["project_uid"], sim["uid"])
    done = run_until(manager, sim["project_uid"], sim["uid"], ("completed", "failed"))
    assert done["status"] == "failed"
    assert done["error"].startswith("The job failed in step step1_em: The minimization step1_em could not start: GROMACS finds an infinite force")
    assert [step["state"] for step in done["steps"]] == ["failed", "pending", "pending"]
    assert "Maximum force     =            inf on atom 21461" in manager.log_tail(sim["project_uid"], sim["uid"])["text"]


def test_a_build_whose_atoms_overlap_is_not_given_out(make_app, amber_calls, monkeypatch):
    client = make_app(builder={"ambertools": True, "amber_python": "amber-python"})
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Scenes"})
    recipe = {"objects": [], "box_x": 5, "box_y": 5}
    # the forces of the system are computed once at the end of a build
    assert client.post("/api/projects/P1/builds", json={"builder": "all_atom_scene", "title": "A bilayer", "queue": True, "recipe": recipe}).status_code == 200
    assert run_until(manager, "P1", "S1", ("completed", "failed"))["status"] == "completed"
    assert "Maximum force     =  1.2178031e+16 on atom 4396" in manager.log_tail("P1", "S1", 40_000)["text"]
    monkeypatch.setenv("FAKE_GMX_OVERLAP", "1")
    assert client.post("/api/projects/P1/builds", json={"builder": "all_atom_scene", "title": "A bilayer", "queue": True, "recipe": recipe}).status_code == 200
    done = run_until(manager, "P1", "S2", ("completed", "failed"))
    assert done["status"] == "failed" and done["error"].startswith(
        "The job failed in step check: Atoms are on top of each other in the system that was built: GROMACS finds an infinite force")
    assert "build again with the packing effort on standard or thorough" in done["error"]
    assert client.get("/api/projects/P1/simulations/S2").json()["built"] is None


def test_the_thread_count_is_given_to_packmol_memgen_only_when_it_knows_it(make_app, amber_calls, monkeypatch):
    """What a lab saw with AmberTools 25: "packmol-memgen: error: unrecognized arguments: --cpus 8" (version 2025.1.29;
    the option came with the versions of 2026)."""
    import json

    client = make_app(builder={"ambertools": True, "amber_python": "amber-python"})
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Scenes"})
    recipe = {"objects": [], "box_x": 5, "box_y": 5}

    def build(uid):
        assert client.post("/api/projects/P1/builds", json={"builder": "all_atom_scene", "title": "A bilayer", "queue": True,
                                                            "recipe": recipe, "resources": {"num_cpus": 3}}).status_code == 200
        done = run_until(manager, "P1", uid, ("completed", "failed"))
        packed = [json.loads(line)["args"] for line in amber_calls.read_text().splitlines() if json.loads(line)["tool"] == "packmol-memgen"]
        return done, packed[-1]

    monkeypatch.setenv("FAKE_PACKMOL_VERSION", "2025.1.29")
    done, args = build("S1")
    assert done["status"] == "completed", done["error"]
    assert "--cpus" not in args and args[args.index("--output") + 1] == "packed.pdb"
    monkeypatch.delenv("FAKE_PACKMOL_VERSION")
    done, args = build("S2")
    assert done["status"] == "completed" and args[args.index("--cpus") + 1] == "3"


def test_a_tool_that_refuses_its_options_says_which():
    log = """== stage membrane
usage: packmol-memgen [-h] [--help] [--available_lipids]
                      [--fflip {lipid21,lipid17}] [--tight_box] [--HMR]
packmol-memgen: error: unrecognized arguments: --cpus 8
"""
    assert jobscript.diagnose(log) == ("packmol-memgen refused the options it was given (unrecognized arguments: --cpus 8): the version "
                                       "installed on the machine does not know them. Tell the administrator which version it is (the first "
                                       "lines of the log)")


def test_a_tleap_that_stops_says_why():
    log = """Sourcing: ../leap_molecules.in
/opt/amber/bin/teLeap: Fatal Error!
Could not open file leaprc.lipid_ext: not found

Exiting LEaP: Errors = 1; Warnings = 0; Notes = 0.
"""
    assert jobscript.diagnose(log) == "tleap: Could not open file leaprc.lipid_ext: not found"


def test_packmol_is_given_to_packmol_memgen_and_looked_for_before_the_build(make_app, amber_calls, monkeypatch):
    """What a lab saw with AmberTools in its PATH but no AMBERHOME: "Packmol path defined but not found on", then a
    build without a system. packmol-memgen looks for packmol in $AMBERHOME/bin only: it is now given its path."""
    import json

    monkeypatch.delenv("AMBERHOME", raising=False)
    client = make_app(builder={"ambertools": True, "amber_python": "amber-python"})
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Scenes"})
    recipe = {"objects": [], "box_x": 5, "box_y": 5}
    assert client.post("/api/projects/P1/builds", json={"builder": "all_atom_scene", "title": "A bilayer", "queue": True, "recipe": recipe}).status_code == 200
    done = run_until(manager, "P1", "S1", ("completed", "failed"))
    assert done["status"] == "completed", done["error"]
    args = [json.loads(line)["args"] for line in amber_calls.read_text().splitlines() if json.loads(line)["tool"] == "packmol-memgen"][-1]
    assert Path(args[args.index("--packmol") + 1]).name == "packmol"
    assert "packmol: " in manager.log_tail("P1", "S1", 40_000)["text"]


def test_a_packmol_that_is_not_there_is_said_before_anything_runs(make_app, amber_calls):
    client = make_app(builder={"ambertools": True, "amber_python": "amber-python", "packmol": "/opt/nowhere/packmol"})
    manager = client.app.state.manager
    assert "/opt/nowhere/packmol" in client.get("/api/builders/all_atom_scene/tools").json()["missing"]
    client.post("/api/projects", json={"title": "Scenes"})
    made = client.post("/api/projects/P1/builds", json={"builder": "all_atom_scene", "title": "A bilayer", "queue": True,
                                                        "recipe": {"objects": [], "box_x": 5, "box_y": 5}}).json()
    done = run_until(manager, "P1", made["uid"], ("completed", "failed"))
    assert done["status"] == "failed" and (
        "packmol, of AmberTools, which packmol-memgen runs to place the lipids and the water (/opt/nowhere/packmol) was not found") in done["error"]
    assert not [line for line in amber_calls.read_text().splitlines()] if amber_calls.exists() else True       # nothing ran


def test_a_packmol_memgen_that_did_not_run_packmol_says_so(make_app, amber_calls, monkeypatch):
    monkeypatch.setenv("FAKE_PACKMOL_NOT_RUN", "1")
    client = make_app(builder={"ambertools": True, "amber_python": "amber-python"})
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Scenes"})
    made = client.post("/api/projects/P1/builds", json={"builder": "all_atom_scene", "title": "A bilayer", "queue": True,
                                                        "recipe": {"objects": [], "box_x": 5, "box_y": 5}}).json()
    done = run_until(manager, "P1", made["uid"], ("completed", "failed"))
    assert done["status"] == "failed" and done["error"].startswith(
        "The job failed in step membrane: packmol-memgen did not run packmol (it says: Packmol path not found) and wrote no system")
