"""Projects and simulations: creation from a folder of GROMACS inputs, queue, state read from the run folder."""
from __future__ import annotations

import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from nanoflipper import jobscript
from nanoflipper.config import Config, ConfigError
from nanoflipper.db import Database
from nanoflipper.jobscript import EVENTS, FILE_RE, LOG, SAFE_PATH_RE, SCRIPT, SpecError
from nanoflipper.lanes import LaneError, LocalLane, Registry, SlurmLane, make_lane

ACTIVE = ("launched", "running")
TERMINAL = ("completed", "failed", "killed")
STRUCTURE_NAMES = ("step5_input.gro", "step3_input.gro", "conf.gro", "system.gro", "input.gro")
MAX_IMPORT_FILES = 20_000
TEXT_LIMIT = 200


class ManagerError(ValueError):
    """A request that cannot be done; the message is for the person (or the AI agent) who asked."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def clean_text(value: Any, what: str, limit: int = TEXT_LIMIT, required: bool = False) -> str:
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(value if value is not None else "")).strip()
    if required and not text:
        raise ManagerError(f"{what} is empty")
    if len(text) > limit:
        raise ManagerError(f"{what} is longer than {limit} characters")
    return text


def is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


class Manager:
    def __init__(self, config: Config):
        self.config = config
        root = config.projects_root.expanduser().resolve()
        if not SAFE_PATH_RE.fullmatch(str(root)):
            raise ConfigError(f"[server] projects_root ({root}) may only hold letters, digits and . _ + - / : its path is "
                              "written into the job scripts")
        self.projects_root = root
        root.mkdir(parents=True, exist_ok=True)
        config.data_dir.mkdir(parents=True, exist_ok=True)
        self.db = Database(config.db_path)
        self.lock = threading.RLock()
        self.lanes: dict[str, LocalLane | SlurmLane] = {lane.name: make_lane(lane) for lane in config.lanes}
        self.registry = Registry(config.registry_command, config.registry_cache_seconds)

    # ------------------------------------------------------------ projects
    def create_project(self, title: Any, description: Any = "", owner: str = "") -> dict[str, Any]:
        title = clean_text(title, "The title", required=True)
        description = clean_text(description, "The description", 2000)
        with self.lock:
            project = self.db.create_project(title, description, self.projects_root, owner)
            Path(project["dir"]).mkdir(parents=True, exist_ok=True)
        return project

    def project(self, uid: str) -> dict[str, Any]:
        project = self.db.get_project(uid)
        if project is None:
            raise ManagerError(f"Project {uid} not found", 404)
        return project

    def update_project(self, uid: str, **fields: Any) -> dict[str, Any]:
        changes: dict[str, Any] = {}
        if "title" in fields:
            changes["title"] = clean_text(fields["title"], "The title", required=True)
        if "description" in fields:
            changes["description"] = clean_text(fields["description"], "The description", 2000)
        if "members" in fields:
            members = fields["members"]
            if not isinstance(members, list) or not all(isinstance(m, str) for m in members):
                raise ManagerError("members is a list of user names")
            names = [m.strip().lower() for m in members if m.strip()]
            if any(not re.fullmatch(r"[a-z0-9][a-z0-9._@-]{0,63}", n) for n in names):
                raise ManagerError("A member is a CryoPlug user name: lower-case letters, digits, '.', '_', '@' and '-'")
            changes["members"] = sorted(set(names))
        self.project(uid)
        self.db.update_project(uid, **changes)
        return self.project(uid)

    def delete_project(self, uid: str) -> dict[str, Any]:
        """Forget a project. Its folder stays on the disk: removing data is done by hand, knowingly."""
        with self.lock:
            project = self.project(uid)
            if self.db.list_simulations(uid, statuses=("queued", *ACTIVE)):
                raise ManagerError("Stop the simulations of the project first", 409)
            self.db.delete_project(uid)
        return {"deleted": uid, "folder_kept": project["dir"]}

    # ------------------------------------------------------------- folders
    def import_roots(self, projects: list[dict[str, Any]]) -> list[Path]:
        """Where GROMACS inputs may be read from: the folders of the configuration and the person's projects."""
        roots = [r.expanduser().resolve() for r in self.config.import_roots]
        roots += [Path(p["dir"]).resolve() for p in projects]
        return list(dict.fromkeys(roots))

    def resolve_allowed(self, value: Any, roots: list[Path]) -> Path:
        text = str(value or "").strip()
        if not text or "\0" in text:
            raise ManagerError("Give the folder of the GROMACS inputs")
        path = Path(text).expanduser()
        if not path.is_absolute():
            raise ManagerError("The folder must be an absolute path on the server")
        path = path.resolve()
        if not any(is_within(path, root) for root in roots):
            raise ManagerError("This folder is outside the folders you may import from "
                               f"({', '.join(str(r) for r in roots) or 'none is configured: [server] import_roots'})", 403)
        return path

    def browse(self, value: Any, roots: list[Path]) -> dict[str, Any]:
        """Folders and input files of an allowed folder (the roots themselves for an empty path)."""
        if not str(value or "").strip():
            return {"path": "", "parent": None, "folders": [{"name": str(r), "path": str(r)} for r in roots if r.is_dir()], "files": []}
        path = self.resolve_allowed(value, roots)
        if not path.is_dir():
            raise ManagerError("Not a folder", 404)
        folders, files = [], []
        try:
            entries = sorted(path.iterdir(), key=lambda p: jobscript.natural_key(p.name))
        except OSError as exc:
            raise ManagerError(f"Cannot read this folder: {exc.strerror}", 403) from exc
        for entry in entries[:2000]:
            if entry.name.startswith("."):
                continue
            if entry.is_dir():
                folders.append({"name": entry.name, "path": str(entry)})
            elif entry.is_file():
                files.append({"name": entry.name, "size": entry.stat().st_size})
        parent = path.parent if any(is_within(path.parent, root) for root in roots) else None
        return {"path": str(path), "parent": str(parent) if parent else "", "folders": folders, "files": files,
                "detected": self.detect_inputs(path)}

    # ------------------------------------------------------ GROMACS inputs
    def detect_inputs(self, folder: Path) -> dict[str, Any]:
        """Guess the starting structure, the topology, the index and the ordered steps of a folder of inputs."""
        names = sorted((p.name for p in folder.iterdir() if p.is_file()), key=jobscript.natural_key)
        gros = [n for n in names if n.endswith(".gro")]
        tops = [n for n in names if n.endswith(".top")]
        mdps = [n for n in names if n.endswith(".mdp") and not n.endswith("mdout.mdp")]
        structure = next((n for n in STRUCTURE_NAMES if n in gros), gros[0] if len(gros) == 1 else "")
        topology = "topol.top" if "topol.top" in tops else tops[0] if len(tops) == 1 else ""
        return {"structure": structure, "topology": topology, "index": "index.ndx" if "index.ndx" in names else "",
                "steps": mdps, "structures": gros, "topologies": tops}

    def _plan_copy(self, source: Path) -> list[tuple[Path, Path]]:
        """The regular files of ``source`` (relative path, real path): links leading outside are left out."""
        plan, total = [], 0
        for folder, dirs, files in os.walk(source, followlinks=False):
            dirs[:] = [d for d in dirs if not d.startswith(".") and not (Path(folder) / d).is_symlink()]
            for name in files:
                path = Path(folder) / name
                real = path.resolve()
                if name.startswith(".") or not real.is_file() or not is_within(real, source):
                    continue
                total += real.stat().st_size
                plan.append((path.relative_to(source), real))
                if len(plan) > MAX_IMPORT_FILES:
                    raise ManagerError(f"More than {MAX_IMPORT_FILES} files in this folder: import the inputs only")
                if total > self.config.max_import_bytes:
                    raise ManagerError(f"This folder is larger than {self.config.max_import_bytes / 1024**3:.0f} GB "
                                       "([server] max_import_gb): import the inputs only, not earlier trajectories")
        return plan

    # --------------------------------------------------------- simulations
    def sim_dir(self, project: dict[str, Any], uid: str) -> Path:
        return Path(project["dir"]) / uid

    def simulation(self, project_uid: str, uid: str) -> dict[str, Any]:
        sim = self.db.get_simulation(project_uid, uid)
        if sim is None:
            raise ManagerError(f"Simulation {project_uid}/{uid} not found", 404)
        return sim

    def check_resources(self, lane_name: Any, resources: Any) -> tuple[str, dict[str, Any]]:
        try:
            lane = self.config.lane(str(lane_name) if lane_name else None)
        except KeyError:
            raise ManagerError(f"Unknown lane '{lane_name}' (lanes: {', '.join(l.name for l in self.config.lanes)})") from None
        resources = resources if isinstance(resources, dict) else {}
        unknown = set(resources) - {"num_gpus", "num_cpus", "time", "mem", "partition"}
        if unknown:
            raise ManagerError(f"Unknown resource(s): {', '.join(sorted(unknown))}")

        def number(key: str, default: int, low: int, high: int) -> int:
            value = resources.get(key, default)
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise ManagerError(f"{key} must be an integer between {low} and {high}")
            return value

        out: dict[str, Any] = {"num_gpus": number("num_gpus", 1 if lane.type == "slurm" or lane.gpus else 0, 0, 16),
                               "num_cpus": number("num_cpus", lane.cpus, 1, 1024)}
        if lane.type == "local" and lane.gpus and out["num_gpus"] > len(lane.gpus):
            raise ManagerError(f"Lane '{lane.name}' has {len(lane.gpus)} GPU(s)")
        from nanoflipper.config import MEM_RE, TIME_RE, WORD_RE

        for key, pattern in (("time", TIME_RE), ("mem", MEM_RE), ("partition", WORD_RE)):
            value = str(resources.get(key) or "").strip()
            if value and not pattern.fullmatch(value):
                raise ManagerError(f"{key}: {value!r} is not accepted")
            if value:
                out[key] = value
        return lane.name, out

    def create_simulation(self, project_uid: str, *, title: Any, input_dir: Any, roots: list[Path], structure: Any = "",
                          topology: Any = "", index: Any = None, steps: Any = None, maxwarn: Any = 0, lane: Any = None,
                          resources: Any = None, created_by: str = "") -> dict[str, Any]:
        """A simulation from a folder of GROMACS inputs: the folder is copied into the run folder, the steps are its
        .mdp files in order (or the ones named)."""
        project = self.project(project_uid)
        title = clean_text(title, "The title", required=True)
        source = self.resolve_allowed(input_dir, roots)
        if not source.is_dir():
            raise ManagerError("The folder of the GROMACS inputs does not exist", 404)
        found = self.detect_inputs(source)
        structure = str(structure or found["structure"])
        topology = str(topology or found["topology"])
        index = found["index"] if index is None else str(index or "")
        if not structure:
            raise ManagerError("Several .gro files (or none) in this folder: name the starting structure "
                               f"({', '.join(found['structures']) or 'no .gro file'})")
        if not topology:
            raise ManagerError(f"Name the topology ({', '.join(found['topologies']) or 'no .top file in this folder'})")
        mdps = steps if steps else found["steps"]
        if not isinstance(mdps, list) or not all(isinstance(m, str) for m in mdps):
            raise ManagerError("steps is the ordered list of the .mdp files to run")
        for name in [structure, topology, *([index] if index else []), *mdps]:
            if not FILE_RE.fullmatch(name):
                raise ManagerError(f"{name!r}: file names hold letters, digits, '.', '_', '+' and '-' only, and no folder")
            if not (source / name).is_file():
                raise ManagerError(f"{name} is not in {source}")
        described = []
        for mdp in mdps:
            if not mdp.endswith(".mdp"):
                raise ManagerError(f"{mdp}: a step is a .mdp file")
            step = jobscript.describe_step(mdp[:-4], mdp, (source / mdp).read_text(errors="replace"))
            if step["nsteps"] < 0:
                raise ManagerError(f"{mdp}: nsteps = -1 never ends; give a number of steps")
            if (source / f"{step['name']}.gro").exists():
                raise ManagerError(f"{step['name']}.gro already exists in the inputs: step {step['name']} would be skipped")
            described.append(step)
        spec = {"structure": structure, "topology": topology, "index": index, "maxwarn": maxwarn, "steps": described,
                "imported_from": str(source)}
        try:
            jobscript.check_spec(spec)
        except SpecError as exc:
            raise ManagerError(str(exc)) from exc
        lane_name, resources = self.check_resources(lane, resources)
        plan = self._plan_copy(source)
        with self.lock:
            sim = self.db.create_simulation(project_uid, title=title, lane=lane_name, spec=spec, resources=resources,
                                            steps=[{**s, "state": "pending"} for s in described], created_by=created_by,
                                            message="Ready to queue")
            run_dir = self.sim_dir(project, sim["uid"])
            try:
                run_dir.mkdir(parents=True, exist_ok=False)
                for relative, real in plan:
                    target = run_dir / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(real, target)
            except OSError as exc:
                self.db.delete_simulation(project_uid, sim["uid"])
                shutil.rmtree(run_dir, ignore_errors=True)
                raise ManagerError(f"Could not copy the inputs: {exc}", 500) from exc
        return sim

    def queue(self, project_uid: str, uid: str) -> dict[str, Any]:
        """Queue a new simulation, or continue one that stopped (failed, killed): finished steps are not run again."""
        with self.lock:
            sim = self.simulation(project_uid, uid)
            if sim["status"] in ("queued", *ACTIVE):
                raise ManagerError(f"{project_uid}/{uid} is already {sim['status']}", 409)
            if sim["status"] == "completed":
                raise ManagerError(f"{project_uid}/{uid} is completed", 409)
            if sim["lane"] not in self.lanes:
                raise ManagerError(f"Lane '{sim['lane']}' no longer exists", 409)
            self.db.update_simulation(project_uid, uid, status="queued", queued_at=time.time(), ended_at=None, error="",
                                      message="Queued", kill_requested_at=None, pid=None, cluster_job_id=None, gpus=[])
            return self.simulation(project_uid, uid)

    def kill(self, project_uid: str, uid: str) -> dict[str, Any]:
        with self.lock:
            sim = self.simulation(project_uid, uid)
            if sim["status"] == "queued":
                self.db.update_simulation(project_uid, uid, status="killed", ended_at=time.time(), message="Removed from the queue")
            elif sim["status"] in ACTIVE:
                if sim.get("kill_requested_at"):
                    return sim  # already asked: a repeated signal would make mdrun abort without a checkpoint
                lane = self.lanes.get(sim["lane"])
                if lane is not None:
                    lane.kill(sim)
                self.db.update_simulation(project_uid, uid, kill_requested_at=time.time(), message="Stopping…")
            else:
                raise ManagerError(f"{project_uid}/{uid} is not running ({sim['status']})", 409)
            return self.simulation(project_uid, uid)

    def delete_simulation(self, project_uid: str, uid: str) -> dict[str, Any]:
        """Forget a simulation that is not running. Its run folder stays on the disk."""
        with self.lock:
            sim = self.simulation(project_uid, uid)
            if sim["status"] in ("queued", *ACTIVE):
                raise ManagerError("Stop the simulation first", 409)
            self.db.delete_simulation(project_uid, uid)
        return {"deleted": f"{project_uid}/{uid}", "folder_kept": str(self.sim_dir(self.project(project_uid), uid))}

    # ----------------------------------------------------------- the state
    def sync(self, sim: dict[str, Any]) -> dict[str, Any]:
        """Bring a launched simulation up to date with what its job wrote in the run folder."""
        if sim["status"] not in ACTIVE:
            return sim
        project = self.db.get_project(sim["project_uid"])
        if project is None:
            return sim
        summary = jobscript.summarize(jobscript.read_events(self.sim_dir(project, sim["uid"])), sim["spec"]["steps"])
        job = summary["job"]
        changes: dict[str, Any] = {"steps": summary["steps"]}
        if job["state"] == "running" and sim["status"] == "launched":
            changes.update(status="running", host=job["host"], started_at=job["started_at"] or time.time())
        if job["state"] == "running":
            changes["message"] = f"Running {summary['current']}" if summary["current"] else "Running"
        elif job["state"] in TERMINAL:
            changes.update(status=job["state"], ended_at=job["ended_at"] or time.time(), gpus=[])
            if job["state"] == "completed":
                changes["message"] = "Completed"
            elif job["state"] == "killed":
                who = "" if sim.get("kill_requested_at") else " by its lane (time limit, or cancelled outside nanoflipper)"
                changes["message"] = "Stopped" + who + (f" during {summary['stopped_at']}" if summary["stopped_at"] else "") \
                    + ": queue it again to continue"
            elif job["exit_code"] == jobscript.EXIT_INCOMPLETE:
                changes.update(message=f"Step {summary['stopped_at']} stopped before its end: queue it again to continue",
                               error=f"Step {summary['stopped_at']} stopped before its end (see the log)")
            else:
                where = f" in step {summary['stopped_at']}" if summary["stopped_at"] else ""
                changes.update(message="Failed" + where, error=f"The job failed{where} (exit code {job['exit_code']}): see the log")
        changes = {k: v for k, v in changes.items() if sim.get(k) != v}
        if changes:
            self.db.update_simulation(sim["project_uid"], sim["uid"], **changes)
            sim = {**sim, **changes}
        return sim

    def lost(self, sim: dict[str, Any], reason: str = "") -> None:
        """The job left its lane without reporting its end."""
        if sim.get("kill_requested_at"):
            self.db.update_simulation(sim["project_uid"], sim["uid"], status="killed", ended_at=time.time(), gpus=[],
                                      message="Stopped: queue it again to continue")
            return
        detail = f" ({reason})" if reason else ""
        self.db.update_simulation(sim["project_uid"], sim["uid"], status="failed", ended_at=time.time(), gpus=[],
                                  message="Job lost", error=f"The job ended without reporting{detail}: see the log")

    # ----------------------------------------------------------- the files
    def describe(self, sim: dict[str, Any], detail: bool = True) -> dict[str, Any]:
        out = {k: sim.get(k) for k in ("project_uid", "uid", "num", "title", "status", "lane", "resources", "steps", "gpus",
                                        "host", "message", "error", "created_by", "created_at", "queued_at", "launched_at", "started_at",
                                        "ended_at", "cluster_job_id", "launches")}
        steps = out["steps"] or []
        out["progress"] = sum(1 for s in steps if s.get("state") == "completed") / len(steps) if steps else 0.0
        if detail:
            out["spec"] = sim.get("spec")
            project = self.db.get_project(sim["project_uid"])
            out["folder"] = str(self.sim_dir(project, sim["uid"])) if project else ""
        return out

    def run_file(self, project_uid: str, uid: str, relative: Any) -> Path:
        """A file of the run folder, by its relative path (nothing outside the folder, through links either)."""
        run_dir = self.sim_dir(self.project(project_uid), uid).resolve()
        self.simulation(project_uid, uid)
        text = str(relative or "")
        if not text or "\0" in text or Path(text).is_absolute():
            raise ManagerError("Give the path of a file of the run folder")
        path = (run_dir / text).resolve()
        if not is_within(path, run_dir) or not path.is_file():
            raise ManagerError("File not found", 404)
        return path

    def list_files(self, project_uid: str, uid: str) -> list[dict[str, Any]]:
        run_dir = self.sim_dir(self.project(project_uid), uid)
        self.simulation(project_uid, uid)
        files = []
        if run_dir.is_dir():
            for folder, dirs, names in os.walk(run_dir):
                dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                for name in sorted(names, key=jobscript.natural_key):
                    path = Path(folder) / name
                    if path.is_file() and not path.is_symlink():
                        files.append({"path": str(path.relative_to(run_dir)), "size": path.stat().st_size,
                                      "modified_at": path.stat().st_mtime})
                    if len(files) >= 5000:
                        return files
        return files

    def log_tail(self, project_uid: str, uid: str, max_bytes: int = 60_000) -> dict[str, Any]:
        """The end of job.log (what the script, grompp and mdrun printed)."""
        run_dir = self.sim_dir(self.project(project_uid), uid)
        self.simulation(project_uid, uid)
        path = run_dir / LOG
        try:
            size = path.stat().st_size
            with open(path, "rb") as fh:
                fh.seek(max(0, size - max_bytes))
                text = fh.read().decode(errors="replace")
        except (FileNotFoundError, OSError):
            return {"text": "", "size": 0, "truncated": False}
        if size > max_bytes:
            text = text.split("\n", 1)[-1]
        return {"text": text, "size": size, "truncated": size > max_bytes}

    # ----------------------------------------------------------- the queue
    def lane_load(self) -> dict[str, dict[str, int]]:
        load = {name: {"running": 0, "queued": 0} for name in self.lanes}
        for sim in self.db.list_simulations(statuses=("queued", *ACTIVE)):
            if sim["lane"] in load:
                load[sim["lane"]]["queued" if sim["status"] == "queued" else "running"] += 1
        return load

    def write_script(self, sim: dict[str, Any], run_dir: Path) -> None:
        cfg = self.lanes[sim["lane"]].cfg
        try:
            lines = self.registry.lines(cfg.registry_machine, cfg.registry)
            text = jobscript.render(sim, run_dir, cfg, sim["resources"], lines)
        except SpecError as exc:
            raise LaneError(str(exc)) from exc
        script = run_dir / SCRIPT
        script.write_text(text)
        script.chmod(0o755)


__all__ = ["ACTIVE", "EVENTS", "Manager", "ManagerError", "TERMINAL"]
