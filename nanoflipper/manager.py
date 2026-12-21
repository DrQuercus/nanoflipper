"""Projects and simulations: creation from a folder of GROMACS inputs, queue, state read from the run folder."""
from __future__ import annotations

import os
import re
import secrets
import shlex
import shutil
import subprocess
import tarfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

import json

from nanoflipper import analysis as analysismod
from nanoflipper import benchmark as benchmod
from nanoflipper import builder as buildermod
from nanoflipper import ligands, structures
from nanoflipper import gmxfiles, jobscript, viewdata
from nanoflipper.config import Config, ConfigError
from nanoflipper.db import Database
from nanoflipper.jobscript import EVENTS, FILE_RE, LOG, SAFE_PATH_RE, SCRIPT, SpecError
from nanoflipper.lanes import AUTO, LaneError, LocalLane, Registry, SlurmLane, make_lane
from nanoflipper.notify import Notifier

ACTIVE = ("launched", "running")
TERMINAL = ("completed", "failed", "killed")
# The starting structure, when a folder holds several: the names CHARMM-GUI gives first (all-atom, then Martini).
STRUCTURE_NAMES = ("step5_input.gro", "step5_charmm2gmx.gro", "step5_charmm2gmx.pdb", "step5_input.pdb", "step3_input.gro",
                   "conf.gro", "system.gro", "input.gro")
ARCHIVE_SUFFIXES = (".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz", ".tar", ".zip")
MAX_INPUT_FOLDERS = 20
MAX_FOLDERS_SEARCHED = 3000
HEAVY_SUFFIXES = (".xtc", ".trr", ".cpt", ".tng")
MAX_IMPORT_FILES = 20_000
PROGRESS_SECONDS = 15.0     # the log of a running step is read again at most this often
RATE_WINDOW = 900.0         # the speed is measured over the last quarter of an hour
RATE_MIN_SECONDS = 5.0      # and not before the step has been watched this long
TEXT_LIMIT = 200
NOT_A_SIMULATION = {"build": "a build", "analysis": "an analysis", "benchmark": "a benchmark"}
INPUTS = ".inputs"          # the files a simulation was created from, one relative path a line: what a replica copies
MAX_REPLICAS = 20
# What a job writes for a step, beside its .mdp: none of it is an input of a replica.
STEP_PRODUCTS = ("tpr", "gro", "cpt", "edr", "log", "xtc", "trr", "tng", "mdout.mdp", "preview.gro", "preview.tmp.gro",
                 "before-extension.gro", "extend", "film.xtc", "film.tmp.xtc", "film.log", "live.xtc", "live.tmp.xtc",
                 "live.frame.xtc", "live.count")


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
        self.energies = gmxfiles.EdrCache()
        self.notifier = Notifier(config.notify, config.public_url)
        self._family_cache: dict[tuple[str, str, Any], dict[str, Any]] = {}   # the results of completed analyses, read once
        self._tools_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
        self._samples: dict[str, list[tuple[float, int]]] = {}   # running step -> (clock, MD step) read from its log
        self._sampled_at: dict[str, float] = {}
        self._progress_lock = threading.Lock()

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
        gros = [n for n in names if n.endswith(".gro")] + [n for n in names if n.endswith(".pdb")]
        tops = [n for n in names if n.endswith(".top")]
        mdps = [n for n in names if n.endswith(".mdp") and not n.endswith("mdout.mdp")]
        only_gro = [n for n in gros if n.endswith(".gro")]
        structure = next((n for n in STRUCTURE_NAMES if n in gros), only_gro[0] if len(only_gro) == 1 else gros[0] if len(gros) == 1 else "")
        topology = next((n for n in ("topol.top", "system.top") if n in tops), tops[0] if len(tops) == 1 else "")
        details = []
        for mdp in mdps[:jobscript.MAX_STEPS]:
            try:
                details.append(jobscript.describe_step(mdp[:-4], mdp, (folder / mdp).read_text(errors="replace")))
            except OSError:
                continue
        found = {"structure": structure, "topology": topology, "index": "index.ndx" if "index.ndx" in names else "",
                 "steps": mdps, "structures": gros, "topologies": tops, "step_details": details, "source": "", "maxwarn": 0}
        readme = folder / "README"
        if readme.is_file() and mdps:
            # CHARMM-GUI writes the commands of its protocol in a README: the warnings it lets grompp accept are kept
            try:
                text = readme.read_text(errors="replace")[:200_000]
            except OSError:
                text = ""
            if "charmm-gui" in text.lower() or "charmm-gui" in str(folder).lower():
                found["source"] = "CHARMM-GUI"
            allowed = [int(n) for n in re.findall(r"-maxwarn\s+(\d+)", text)]
            if allowed:
                found["maxwarn"] = min(max(allowed), 20)
        return found

    def find_inputs(self, root: Path) -> list[dict[str, Any]]:
        """The folders under ``root`` that hold GROMACS inputs (.mdp files), a folder named gromacs first."""
        out = []
        visited = 0
        for folder, dirs, files in os.walk(root):
            visited += 1
            if visited > MAX_FOLDERS_SEARCHED:   # a whole storage is not walked through to look for inputs
                break
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            depth = len(Path(folder).relative_to(root).parts)
            if depth >= 6:
                dirs[:] = []
            if any(name.endswith(".mdp") for name in files):
                found = self.detect_inputs(Path(folder))
                out.append({"path": folder, "depth": depth, "steps": len(found["steps"]), "structure": found["structure"],
                            "topology": found["topology"], "source": found["source"]})
            if len(out) >= MAX_INPUT_FOLDERS:
                break
        out.sort(key=lambda item: (Path(item["path"]).name.lower() != "gromacs", item["depth"], item["path"]))
        return out

    # ------------------------------------------------------------ archives
    def incoming_file(self, project_uid: str) -> Path:
        """Where an archive being uploaded is written before it is unpacked."""
        folder = Path(self.project(project_uid)["dir"]) / "imports"
        folder.mkdir(parents=True, exist_ok=True)
        return folder / f".incoming-{secrets.token_hex(8)}"

    def import_archive(self, project_uid: str, filename: Any, archive: Path) -> dict[str, Any]:
        """Unpack an uploaded archive (.tgz, .zip…) in the ``imports`` folder of the project and say where its
        GROMACS inputs are. Only plain files and folders are taken: no link, no path leading out of the folder."""
        project = self.project(project_uid)
        name = clean_text(filename, "The name of the archive", required=True).replace("\\", "/").rsplit("/", 1)[-1]
        suffix = next((s for s in ARCHIVE_SUFFIXES if name.lower().endswith(s)), "")
        if not suffix:
            raise ManagerError(f"{name}: an archive is a {', '.join(ARCHIVE_SUFFIXES)} file")
        stem = re.sub(r"[^A-Za-z0-9._+-]+", "_", name[:-len(suffix)]).strip("._")[:80] or "archive"
        base = Path(project["dir"]) / "imports"
        target, n = base / stem, 1
        while target.exists():
            n += 1
            target = base / f"{stem}-{n}"
        target.mkdir(parents=True)
        try:
            count, size, skipped = _unpack(archive, suffix, target, self.config.max_import_bytes)
        except ManagerError:
            shutil.rmtree(target, ignore_errors=True)
            raise
        except (tarfile.TarError, zipfile.BadZipFile, EOFError, OSError, ValueError) as exc:
            shutil.rmtree(target, ignore_errors=True)
            raise ManagerError(f"{name} could not be unpacked: {exc}") from exc
        return {"folder": str(target), "files": count, "bytes": size, "skipped": skipped, "inputs": self.find_inputs(target)}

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
        """The lane and the resources of a simulation, checked. The lane "auto" is chosen when the simulation is
        launched: what depends on the lane (its number of CPU threads) is then filled in at that moment."""
        from nanoflipper.config import MEM_RE, TIME_RE, WORD_RE

        auto = str(lane_name or "").strip().lower() == AUTO
        lane = None
        if not auto:
            try:
                lane = self.config.lane(str(lane_name) if lane_name else None)
            except KeyError:
                names = ", ".join(l.name for l in self.config.lanes)
                raise ManagerError(f"Unknown lane '{lane_name}' (lanes: {names}, or auto)") from None
        resources = resources if isinstance(resources, dict) else {}
        unknown = set(resources) - {"num_gpus", "num_cpus", "time", "mem", "partition"}
        if unknown:
            raise ManagerError(f"Unknown resource(s): {', '.join(sorted(unknown))}")

        def number(key: str, default: int, low: int, high: int) -> int:
            value = resources.get(key, default)
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise ManagerError(f"{key} must be an integer between {low} and {high}")
            return value

        out: dict[str, Any] = {"num_gpus": number("num_gpus", 1 if lane is None or lane.type == "slurm" or lane.gpus else 0, 0, 16)}
        if lane is not None or "num_cpus" in resources:
            out["num_cpus"] = number("num_cpus", lane.cpus if lane else 1, 1, 1024)
        if lane is not None and lane.type == "local" and lane.gpus and out["num_gpus"] > len(lane.gpus):
            raise ManagerError(f"Lane '{lane.name}' has {len(lane.gpus)} GPU(s)")
        for key, pattern in (("time", TIME_RE), ("mem", MEM_RE), ("partition", WORD_RE)):
            value = str(resources.get(key) or "").strip()
            if value and not pattern.fullmatch(value):
                raise ManagerError(f"{key}: {value!r} is not accepted")
            if value:
                out[key] = value
        return (lane.name if lane else AUTO), out

    def create_simulation(self, project_uid: str, *, title: Any, input_dir: Any, roots: list[Path], structure: Any = "",
                          topology: Any = "", index: Any = None, steps: Any = None, maxwarn: Any = 0, lane: Any = None,
                          resources: Any = None, created_by: str = "", nsteps: Any = None, mdrun: Any = None) -> dict[str, Any]:
        """A simulation from a folder of GROMACS inputs: the folder is copied into the run folder, the steps are its
        .mdp files in order (or the ones named). ``nsteps`` gives another number of MD steps to some of them
        ({"step7_production": 50000000}): their .mdp is rewritten in the run folder, the original kept beside it.
        ``mdrun`` names one of the settings of mdrun_settings (what runs on the GPU, how the threads are shared), in
        place of the flags of the lane."""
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
        lengths = nsteps if nsteps is not None else {}
        if not isinstance(lengths, dict) or set(lengths) - {m[:-4] for m in mdps}:
            raise ManagerError("nsteps gives a number of MD steps to steps of this simulation, by their names")
        described, rewritten = [], {}
        for mdp in mdps:
            if not mdp.endswith(".mdp"):
                raise ManagerError(f"{mdp}: a step is a .mdp file")
            text = (source / mdp).read_text(errors="replace")
            if mdp[:-4] in lengths:
                wanted = lengths[mdp[:-4]]
                if isinstance(wanted, bool) or not isinstance(wanted, int) or not 1 <= wanted <= 10**12:
                    raise ManagerError(f"nsteps of {mdp[:-4]} must be a whole number of MD steps")
                rewritten[mdp] = (text, gmxfiles.set_mdp_option(text, "nsteps", str(wanted)))
                text = rewritten[mdp][1]
            step = jobscript.describe_step(mdp[:-4], mdp, text)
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
        if mdrun not in (None, ""):
            chosen = next((one for one in self.mdrun_settings(lane_name, resources) if one["name"] and one["name"] == mdrun), None)
            if chosen is None:
                names = ", ".join(one["name"] for one in self.mdrun_settings(lane_name, resources) if one["name"])
                raise ManagerError(f"mdrun: {mdrun!r} is not a setting for these resources on {lane_name} ({names})")
            # chosen by hand, not measured: a benchmark tells whether it is the fastest
            spec["tuning"] = {"flags": chosen["flags"], "threads": chosen["threads"], "variant": chosen["name"], "chosen": True}
        plan = self._plan_copy(source)
        with self.lock:
            sim = self.db.create_simulation(project_uid, title=title, lane=lane_name, spec=spec, resources=resources,
                                            steps=[{**s, "state": "pending"} for s in described], created_by=created_by,
                                            message="Ready to queue")
            run_dir = self.sim_dir(project, sim["uid"])
            try:
                self._write_inputs(run_dir, plan, rewritten)
            except OSError as exc:
                self.db.delete_simulation(project_uid, sim["uid"])
                shutil.rmtree(run_dir, ignore_errors=True)
                raise ManagerError(f"Could not copy the inputs: {exc}", 500) from exc
        return sim

    def mdrun_settings(self, lane: Any, resources: Any) -> list[dict[str, Any]]:
        """The settings of mdrun a simulation may be given on a lane with these resources (what runs on the GPU, how
        the threads are shared), each with what it is for. The first, without a name, is what the lane does."""
        lane_name, checked = self.check_resources(lane, resources)
        return benchmod.settings(checked["num_cpus"], checked["num_gpus"], self.config.lane(lane_name).mdrun_flags)

    @staticmethod
    def _write_inputs(run_dir: Path, plan: list[tuple[Path, Path]], rewritten: dict[str, tuple[str, str]]) -> None:
        """A new run folder with its inputs, the .mdp files that were changed for it (the originals kept beside
        them), and the list of what it was given."""
        run_dir.mkdir(parents=True, exist_ok=False)
        for relative, real in plan:
            target = run_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(real, target)
        for mdp, (original, changed) in rewritten.items():
            (run_dir / f"{mdp}.orig").write_text(original)
            (run_dir / mdp).write_text(changed)
        (run_dir / INPUTS).write_text("".join(f"{relative}\n" for relative, _ in plan))

    # ------------------------------------------------------------ replicas
    def _inputs(self, run_dir: Path, spec: dict[str, Any]) -> list[tuple[Path, Path]]:
        """The inputs a simulation was created from, as they stand in its run folder (relative path, real path)."""
        try:
            names = [line for line in (run_dir / INPUTS).read_text().splitlines() if line.strip()]
        except OSError:
            # a simulation created before the list was kept: the names of the folder it came from, if it is still there
            source = Path(spec.get("imported_from") or "")
            if not spec.get("imported_from") or not source.is_dir():
                raise ManagerError("The list of the inputs of this simulation was not kept and the folder it was imported from "
                                   "is gone: create the simulation again from its inputs") from None
            names = [str(relative) for relative, _ in self._plan_copy(source)]
        products = {SCRIPT, EVENTS, LOG, INPUTS}
        for step in spec["steps"]:
            products.update(f"{step['name']}.{suffix}" for suffix in STEP_PRODUCTS)
            products.add(f"{step['name']}_prev.cpt")
        root = run_dir.resolve()
        plan, total = [], 0
        for name in names:
            relative = Path(name)
            if relative.is_absolute() or ".." in relative.parts or name in products:
                continue
            real = (run_dir / relative).resolve()
            if not is_within(real, root) or not real.is_file():
                raise ManagerError(f"{name}, an input of this simulation, is no longer in its run folder")
            total += real.stat().st_size
            if total > self.config.max_import_bytes:
                raise ManagerError(f"The inputs are larger than {self.config.max_import_bytes / 1024**3:.0f} GB ([server] max_import_gb)")
            plan.append((relative, real))
        return plan

    def create_replicas(self, project_uid: str, uid: str, *, count: Any = 1, lane: Any = None, resources: Any = None,
                        created_by: str = "") -> dict[str, Any]:
        """New simulations from the inputs of one: the same system and protocol, each with its own run folder. What
        makes them independent is the velocities GROMACS draws (gen_vel = yes): random seeds an .mdp fixes are set
        free in the copies, or every replica would repeat the same run."""
        project = self.project(project_uid)
        parent = self.simulation(project_uid, uid)
        spec = parent["spec"]
        kind = spec.get("kind") or "simulation"
        if kind != "simulation":
            raise ManagerError(f"{uid} is {NOT_A_SIMULATION.get(kind, 'not a simulation')}: a simulation is what is repeated")
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= MAX_REPLICAS:
            raise ManagerError(f"count is the number of replicas to create, from 1 to {MAX_REPLICAS}")
        parent_dir = self.sim_dir(project, uid)
        plan = self._inputs(parent_dir, spec)
        notes: list[str] = []
        described, rewritten, draws = [], {}, False
        for step in spec["steps"]:
            mdp = step["mdp"]
            try:
                text = (parent_dir / mdp).read_text(errors="replace")
            except OSError:
                raise ManagerError(f"{mdp} is no longer in the run folder of {uid}") from None
            changed, freed = text, []
            for key in ("gen_seed", "ld_seed"):
                value = gmxfiles.mdp_value(changed, (key,))
                if value and value != "-1":
                    changed = gmxfiles.set_mdp_option(changed, key, "-1")
                    freed.append(f"{key} = {value}")
            if freed:
                notes.append(f"{mdp}: {' and '.join(freed)} set to -1, for each replica to draw its own random numbers "
                             f"(the file as it was is kept as {mdp}.orig)")
            draws = draws or gmxfiles.mdp_value(changed, ("gen_vel",)).lower() == "yes"
            one = jobscript.describe_step(step["name"], mdp, changed)
            if step.get("kind") == "md" and step.get("nsteps") and one["nsteps"] != step["nsteps"]:
                # the simulation was extended: its replicas run as long as it does now
                changed = gmxfiles.set_mdp_option(changed, "nsteps", str(int(step["nsteps"])))
                one = jobscript.describe_step(step["name"], mdp, changed)
            if changed != text:
                rewritten[mdp] = (text, changed)
            described.append(one)
        if not draws:
            notes.append("No step draws velocities (gen_vel = yes): every replica starts from the same positions and velocities, "
                         "so they are not independent starts")
        root = spec.get("replica_of") or uid
        family = [other for other in self.db.list_simulations(project_uid) if (other.get("spec") or {}).get("replica_of") == root]
        number = max([1, *(int(other["spec"].get("replica") or 1) for other in family)])
        first = self.db.get_simulation(project_uid, root) or parent
        base = re.sub(r" · replica \d+$", "", first["title"])[:TEXT_LIMIT - 16]
        if isinstance(resources, dict):
            wanted = resources
        else:   # as its parent, on the same lane; the defaults of another lane
            wanted = dict(parent.get("resources") or {}) if not lane or str(lane) == parent["lane"] else {}
        lane_name, checked = self.check_resources(lane or parent["lane"], wanted)
        new_spec = {"structure": spec["structure"], "topology": spec["topology"], "index": spec.get("index") or "",
                    "maxwarn": spec.get("maxwarn", 0), "steps": described, "imported_from": spec.get("imported_from") or "",
                    "replica_of": root}
        if spec.get("tuning") and lane_name == parent["lane"]:
            new_spec["tuning"] = spec["tuning"]         # measured on this lane: it holds for the copies that run there
        try:
            jobscript.check_spec(new_spec)
        except SpecError as exc:
            raise ManagerError(str(exc)) from exc
        created: list[dict[str, Any]] = []
        with self.lock:
            for index in range(count):
                n = number + 1 + index
                sim = self.db.create_simulation(project_uid, title=f"{base} · replica {n}", lane=lane_name,
                                                spec={**new_spec, "replica": n}, resources=checked,
                                                steps=[{**s, "state": "pending"} for s in described], created_by=created_by,
                                                message="Ready to queue")
                run_dir = self.sim_dir(project, sim["uid"])
                try:
                    self._write_inputs(run_dir, plan, rewritten)
                except OSError as exc:
                    self.db.delete_simulation(project_uid, sim["uid"])
                    shutil.rmtree(run_dir, ignore_errors=True)
                    before = f" ({', '.join(s['uid'] for s in created)} created before it)" if created else ""
                    raise ManagerError(f"Could not copy the inputs of replica {n}: {exc}{before}", 500) from exc
                created.append(sim)
        return {"simulations": created, "notes": notes}

    # -------------------------------------------------------------- builds
    def read_structure(self, text: Any, path: Any, roots: list[Path]) -> str:
        """The text of the structure given for a build: sent with the request, or a file of the server."""
        if text:
            if not isinstance(text, str) or len(text) > buildermod.MAX_STRUCTURE_BYTES:
                raise ManagerError(f"The structure is a PDB file of at most {buildermod.MAX_STRUCTURE_BYTES // 1024**2} MB")
            return text
        if path:
            source = self.resolve_allowed(path, roots)
            if not source.is_file() or source.suffix.lower() not in (".pdb", ".ent", ".sdf", ".mol", ".mol2"):
                raise ManagerError("structure_path is a file of the server: .pdb for a protein, .sdf, .mol2 or .pdb for a small molecule", 404)
            if source.stat().st_size > buildermod.MAX_STRUCTURE_BYTES:
                raise ManagerError(f"{source.name} is larger than {buildermod.MAX_STRUCTURE_BYTES // 1024**2} MB")
            return source.read_text(errors="replace")
        return ""

    def fetch_structure(self, source: Any, code: Any) -> str:
        """A structure downloaded from a public database: the PDB, or OPM where membrane proteins are oriented."""
        if not self.config.builder.fetch:
            raise ManagerError("The administrator has switched off downloads of structures ([builder] fetch)", 403)
        try:
            return structures.fetch(source, code)
        except buildermod.RecipeError as exc:
            raise ManagerError(str(exc)) from exc

    def given_structure(self, value: Any, roots: list[Path]) -> str:
        """One structure of a request: its text, or {text}, {path} of a file of the server, {source, id} of a database.
        With {caps: true} or {ph: 7}, a protein comes out with its cut ends closed, or its residues named by the state
        PROPKA gives them at that pH: what a scene then builds as it is."""
        if isinstance(value, str):
            return self.read_structure(value, None, roots)
        if isinstance(value, dict) and not set(value) - {"text", "path", "source", "id", "caps", "ph"}:
            if value.get("source") or value.get("id"):
                text = self.fetch_structure(value.get("source"), value.get("id"))
            elif value.get("text") or value.get("path"):
                text = self.read_structure(value.get("text"), value.get("path"), roots)
            else:
                text = None
            if text is not None:
                caps, ph = self._options(value)
                if (caps or ph is not None) and text and ligands.kind_of(text) == "protein":
                    try:
                        return structures.prepare_molecule(text, caps=caps, ph=ph).text()
                    except buildermod.RecipeError as exc:
                        raise ManagerError(str(exc)) from exc
                return text
        raise ManagerError("A structure is the text of a PDB file, or {path: a .pdb file of the server}, "
                           "or {source: 'rcsb' or 'opm', id: a PDB code}; with caps: true or ph: a number, for a protein")

    @staticmethod
    def _options(value: dict[str, Any]) -> tuple[bool, float | None]:
        caps, ph = value.get("caps", False), value.get("ph")
        if not isinstance(caps, bool):
            raise ManagerError("caps is true or false")
        if ph is not None and (isinstance(ph, bool) or not isinstance(ph, (int, float)) or not 0 <= ph <= 14):
            raise ManagerError("ph is a number between 0 and 14")
        return caps, ph

    def inspect_structure(self, value: Any, roots: list[Path], scene: bool = False) -> dict[str, Any]:
        """What a builder keeps of a structure. For a scene: the molecule as tleap will receive it, with its text."""
        options = value if isinstance(value, dict) else {}
        caps, ph = self._options(options)
        text = self.given_structure({key: item for key, item in options.items() if key not in ("caps", "ph")} if options else value, roots)
        if not text:
            raise ManagerError("Give a structure: the text of a PDB file, a path, or a code of the PDB or of OPM")
        try:
            if not scene:
                return buildermod.clean_pdb(text)[1]
            if ligands.kind_of(text) == "ligand":
                # "text" is what the editor draws; "original" what it gives back for the build
                small = ligands.read_ligand(text)
                return {**small.report, "text": small.view(), "original": text}
            molecule = structures.prepare_molecule(text, caps=caps, ph=ph)
        except buildermod.RecipeError as exc:
            raise ManagerError(str(exc)) from exc
        return {**molecule.report, "text": molecule.text()}

    def create_build(self, project_uid: str, *, builder: Any, title: Any, recipe: Any, roots: list[Path],
                     structure: Any = None, structure_path: Any = None, given: Any = None, lane: Any = None,
                     resources: Any = None, created_by: str = "") -> dict[str, Any]:
        """A build: a job that makes a system from a recipe and leaves GROMACS inputs in the folder ``system`` of
        its run folder. A simulation is then created from that folder. ``structure`` (or ``structure_path``) is the
        molecule of the builders that take one; ``given`` holds the structures of a scene, by name."""
        project = self.project(project_uid)
        title = clean_text(title, "The title", required=True)
        maker, clean, files, molecule = self._prepare_build(builder, recipe, roots, structure, structure_path, given)
        given_resources = resources if isinstance(resources, dict) else {}
        lane_name, checked = self.check_resources(lane, {**given_resources, "num_gpus": 0})
        steps = [{"name": stage["name"], "kind": "build", "title": stage["title"]} for stage in maker.stages(clean)]
        spec = {"kind": "build", "builder": maker.name, "recipe": clean, "molecule": molecule, "steps": steps,
                "structure": "system/system.gro", "topology": "system/topol.top", "index": "system/index.ndx",
                "maxwarn": 0, "imported_from": ""}
        with self.lock:
            sim = self.db.create_simulation(project_uid, title=title, lane=lane_name, spec=spec, resources=checked,
                                            steps=[{**s, "state": "pending"} for s in steps], created_by=created_by,
                                            message="Ready to queue")
            run_dir = self.sim_dir(project, sim["uid"])
            try:
                (run_dir / "system").mkdir(parents=True, exist_ok=False)
                for name, content in files.items():
                    (run_dir / name).parent.mkdir(parents=True, exist_ok=True)
                    (run_dir / name).write_text(content)
                for name, content in maker.protocol(clean).items():
                    (run_dir / "system" / name).write_text(content)
                (run_dir / "system" / "recipe.json").write_text(json.dumps(
                    {"builder": maker.name, "recipe": clean, "molecule": molecule}, indent=2) + "\n")
            except OSError as exc:
                self.db.delete_simulation(project_uid, sim["uid"])
                shutil.rmtree(run_dir, ignore_errors=True)
                raise ManagerError(f"Could not write the build: {exc}", 500) from exc
        return sim

    def check_build(self, *, builder: Any, recipe: Any, roots: list[Path], structure: Any = None, structure_path: Any = None,
                    given: Any = None) -> dict[str, Any]:
        """What a build would be, without creating anything: the recipe as the builder reads it, its stages, what it
        measured of the molecules, and what a person should know before launching it (``advice``). A recipe the
        builder refuses raises the same error as create_build."""
        maker, clean, _, molecule = self._prepare_build(builder, recipe, roots, structure, structure_path, given)
        settings = self.config.builder
        return {"builder": maker.name, "recipe": clean, "summary": molecule,
                "stages": [{"name": stage["name"], "title": stage["title"]} for stage in maker.stages(clean)],
                "advice": maker.advice(clean, settings), "preset": maker.preset(clean, settings)}

    def _prepare_build(self, builder: Any, recipe: Any, roots: list[Path], structure: Any, structure_path: Any,
                       given: Any) -> tuple[Any, dict[str, Any], dict[str, str], Any]:
        settings = self.config.builder
        try:
            maker = buildermod.get(builder)
            if not isinstance(recipe, dict):
                raise buildermod.RecipeError("recipe is an object: the values of the builder's fields, by name")
            unknown = maker.unknown_keys(recipe, settings)
            if unknown:
                known = ", ".join(f["name"] for f in maker.fields(settings))
                raise buildermod.RecipeError(f"Unknown field(s) in the recipe: {', '.join(sorted(unknown))} (fields: {known})")
            if given is not None and (not isinstance(given, dict) or len(given) > buildermod.MAX_OBJECTS):
                raise buildermod.RecipeError(f"structures is an object: at most {buildermod.MAX_OBJECTS} structures, by name")
            texts = {str(name): self.given_structure(value, roots) for name, value in (given or {}).items()}
            if any(not text for text in texts.values()):
                raise buildermod.RecipeError("A structure of the request is empty")
            if sum(len(text) for text in texts.values()) > 2 * buildermod.MAX_STRUCTURE_BYTES:
                raise buildermod.RecipeError(f"The structures of a scene hold at most {2 * buildermod.MAX_STRUCTURE_BYTES // 1024**2} MB in all")
            text = self.read_structure(structure, structure_path, roots)
            if text:
                if maker.structure == "scene":
                    raise buildermod.RecipeError(f"The builder {maker.name} takes its structures by name, in 'structures', "
                                                 "and its recipe places them (objects)")
                texts["structure"] = text
            clean, files, molecule = maker.prepare(recipe, settings, texts)
        except buildermod.RecipeError as exc:
            raise ManagerError(str(exc)) from exc
        return maker, clean, files, molecule

    # ------------------------------------------------------------ analyses
    def create_analysis(self, project_uid: str, uid: str, *, step: Any = None, title: Any = None, lane: Any = None,
                        resources: Any = None, created_by: str = "") -> dict[str, Any]:
        """An analysis of a step of a simulation: a job that runs the GROMACS tools on its trajectory, as far as it
        is written, and leaves curves and a film in the folder ``results`` of its own run folder."""
        project = self.project(project_uid)
        parent = self.simulation(project_uid, uid)
        kind = (parent["spec"].get("kind") or "simulation")
        if kind != "simulation":
            raise ManagerError(f"{uid} is {NOT_A_SIMULATION.get(kind, 'not a simulation')}: a simulation is what is analysed")
        parent_dir = self.sim_dir(project, uid)
        moving = [s for s in parent["steps"] if s.get("kind") == "md"]

        def trajectory(name: str) -> str:
            for suffix in ("xtc", "trr"):
                path = parent_dir / f"{name}.{suffix}"
                if path.is_file() and path.stat().st_size > 0 and (parent_dir / f"{name}.tpr").is_file():
                    return suffix
            return ""

        if step:
            chosen = next((s for s in moving if s["name"] == str(step)), None)
            if chosen is None:
                raise ManagerError(f"{uid} has no dynamics step named {step!r} (steps: {', '.join(s['name'] for s in moving) or 'none'})", 404)
            if not trajectory(chosen["name"]):
                raise ManagerError(f"The step {chosen['name']} has written no trajectory yet (no {chosen['name']}.xtc in the run folder)")
        else:
            chosen = next((s for s in reversed(moving) if trajectory(s["name"])), None)
            if chosen is None:
                raise ManagerError("No step of this simulation has written a trajectory yet: analyse it once its dynamics is under way")
        name = chosen["name"]
        # how many frames the trajectory will hold, for the film to keep a few hundred of them
        frames = None
        try:
            every = gmxfiles.mdp_value((parent_dir / chosen["mdp"]).read_text(errors="replace"), ("nstxout-compressed", "nstxtcout"))
            if every and int(float(every)) > 0 and chosen.get("nsteps"):
                frames = int(chosen["nsteps"]) // int(float(every)) + 1
        except (OSError, ValueError, KeyError):
            pass
        ligand_names: list[str] = []
        try:    # the small molecules of a system built here: their residues are named in the recipe it came with
            recipe = json.loads((parent_dir / "recipe.json").read_text())
            ligand_names = [str(entry["resname"]) for entry in recipe["recipe"]["scene"].get("ligands", [])
                            if re.fullmatch(r"[A-Z][A-Z0-9]{1,3}", str(entry.get("resname", "")))]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        given = resources if isinstance(resources, dict) else {}
        lane_name, checked = self.check_resources(lane, {**given, "num_gpus": 0})
        steps = analysismod.stages()
        spec = {"kind": "analysis", "parent": uid, "parent_dir": str(parent_dir), "step": name, "trajectory": trajectory(name),
                "skip": analysismod.film_skip(frames), "ligands": ligand_names, "steps": steps, "structure": "", "topology": "", "index": "",
                "maxwarn": 0, "imported_from": ""}
        title = clean_text(title, "The title") or f"Analysis of {uid}, {name}"
        with self.lock:
            sim = self.db.create_simulation(project_uid, title=title, lane=lane_name, spec=spec, resources=checked,
                                            steps=[{**s, "state": "pending"} for s in steps], created_by=created_by, message="Ready to queue")
            try:
                (self.sim_dir(project, sim["uid"]) / "results").mkdir(parents=True, exist_ok=False)
            except OSError as exc:
                self.db.delete_simulation(project_uid, sim["uid"])
                raise ManagerError(f"Could not write the analysis: {exc}", 500) from exc
        return sim

    def analysis_results(self, project_uid: str, uid: str) -> dict[str, Any]:
        """What an analysis found, as curves and the numbers that sum them up."""
        project = self.project(project_uid)
        sim = self.simulation(project_uid, uid)
        spec = sim["spec"]
        if spec.get("kind") != "analysis":
            raise ManagerError(f"{uid} is not an analysis", 404)
        out = analysismod.results(self.sim_dir(project, uid))
        phosphates = (out.get("groups") or {}).get("Phosphates")
        if phosphates:
            # the area of the bilayer comes from the box, written with the energies of the simulation
            try:
                data = self.step_energies(project_uid, spec["parent"], spec["step"], ["Box-X", "Box-Y"])
                terms = {term["name"]: term["values"] for term in data["terms"]}
                per_leaflet = phosphates / 2
                values = [x * y / per_leaflet for x, y in zip(terms["Box-X"], terms["Box-Y"]) if x is not None and y is not None]
                if values:
                    half = values[len(values) // 2:]
                    # the box over the phospholipids of a leaflet: what a protein or sterols take of the bilayer is counted with them
                    out["area"] = {"title": "Area of the bilayer per phospholipid", "x": [t / 1000 for t in data["times"][:len(values)]], "y": values,
                                   "xunit": "ns", "unit": "nm²", "mean": round(sum(values) / len(values), 4),
                                   "mean_second_half": round(sum(half) / len(half), 4), "lipids_per_leaflet": per_leaflet}
            except (ManagerError, KeyError, TypeError):
                pass
        return {"uid": uid, "parent": spec["parent"], "step": spec["step"], "status": sim["status"], "results": out}

    # ------------------------------------------------- the tools of a build
    def builder_tools(self, builder: Any, lane: Any = None) -> dict[str, Any]:
        """Are the programs a builder calls on the machine of a lane? Asked of the machine itself, with the lines
        its jobs start with (registry, setup): what a build would find. Kept for a few minutes."""
        try:
            maker = buildermod.get(str(builder or ""))
        except buildermod.RecipeError as exc:
            raise ManagerError(str(exc), 404) from exc
        name = str(lane or "").strip()
        try:
            cfg = self.config.lane(None if not name or name.lower() == AUTO else name)
        except KeyError:
            raise ManagerError(f"Unknown lane '{lane}'", 404) from None
        key = (maker.name, cfg.name)
        hit = self._tools_cache.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        out = tools_status(maker, self.config.builder, self.lanes[cfg.name], self.registry)
        if out["checked"]:
            self._tools_cache[key] = (time.monotonic() + 300, out)
        return out

    # ---------------------------------------------------------- benchmarks
    def create_benchmark(self, project_uid: str, uid: str, *, step: Any = None, seconds: Any = None, lane: Any = None,
                         resources: Any = None, created_by: str = "") -> dict[str, Any]:
        """A benchmark of a step of a simulation: a job that runs its run file for a short time under several
        settings of mdrun, with the CPU threads and the GPU the simulation has, and tells how fast each is."""
        project = self.project(project_uid)
        parent = self.simulation(project_uid, uid)
        kind = parent["spec"].get("kind") or "simulation"
        if kind != "simulation":
            raise ManagerError(f"{uid} is {NOT_A_SIMULATION.get(kind, 'not a simulation')}: a simulation is what is benchmarked")
        parent_dir = self.sim_dir(project, uid)
        moving = [s for s in parent["steps"] if s.get("kind") == "md"]
        if step:
            chosen = next((s for s in moving if s["name"] == str(step)), None)
            if chosen is None:
                raise ManagerError(f"{uid} has no dynamics step named {step!r} (steps: {', '.join(s['name'] for s in moving) or 'none'})", 404)
            if not (parent_dir / f"{chosen['name']}.tpr").is_file():
                raise ManagerError(f"The step {chosen['name']} has not begun: its run file ({chosen['name']}.tpr) is written when it starts")
        else:
            chosen = next((s for s in reversed(moving) if (parent_dir / f"{s['name']}.tpr").is_file()), None)
            if chosen is None:
                raise ManagerError("No dynamics step of this simulation has begun yet: a benchmark runs the run file (.tpr) of a step, "
                                   "written when the step starts. Queue the simulation, then benchmark it once its dynamics is under way")
        seconds = benchmod.DEFAULT_SECONDS if seconds is None else seconds
        if isinstance(seconds, bool) or not isinstance(seconds, int) or not benchmod.MIN_SECONDS <= seconds <= benchmod.MAX_SECONDS:
            raise ManagerError(f"seconds is how long each setting runs, from {benchmod.MIN_SECONDS} to {benchmod.MAX_SECONDS}")
        wanted_lane = str(lane or parent["lane"])
        if wanted_lane.strip().lower() == AUTO:
            raise ManagerError("Name the lane: a benchmark measures one machine" + (
                "" if lane else f" ({uid} has not been given one yet)"))
        if isinstance(resources, dict):
            given = dict(resources)
        else:   # what the simulation has, on its lane; the defaults of another lane
            given = {key: value for key, value in (parent.get("resources") or {}).items() if key in ("num_gpus", "num_cpus", "mem", "partition")} \
                if wanted_lane == parent["lane"] else {}
        lane_name, checked = self.check_resources(wanted_lane, given)
        if checked["num_gpus"] > 1:
            raise ManagerError("A benchmark measures one GPU: ask for one")
        cfg = self.config.lane(lane_name)
        tuning = parent["spec"].get("tuning") or {}
        tried = benchmod.variants(checked["num_cpus"], checked["num_gpus"], str(tuning.get("flags") or cfg.mdrun_flags) if tuning else cfg.mdrun_flags,
                                  tuning.get("threads"))
        if "time" not in checked:
            # no longer than it needs: a short job finds its place between the long ones
            need = benchmod.seconds_needed(tried, seconds)
            checked["time"] = f"{need // 3600:02d}:{need % 3600 // 60 + 1:02d}:00"
        steps = benchmod.stages(tried)
        spec = {"kind": "benchmark", "parent": uid, "parent_dir": str(parent_dir), "step": chosen["name"], "seconds": seconds,
                "variants": tried, "steps": steps, "structure": "", "topology": "", "index": "", "maxwarn": 0, "imported_from": ""}
        with self.lock:
            sim = self.db.create_simulation(project_uid, title=f"Benchmark of {uid}, {chosen['name']}, on {lane_name}", lane=lane_name,
                                            spec=spec, resources=checked, steps=[{**s, "state": "pending"} for s in steps],
                                            created_by=created_by, message="Ready to queue")
            try:
                (self.sim_dir(project, sim["uid"]) / "results").mkdir(parents=True, exist_ok=False)
            except OSError as exc:
                self.db.delete_simulation(project_uid, sim["uid"])
                raise ManagerError(f"Could not write the benchmark: {exc}", 500) from exc
        return sim

    def benchmark_results(self, project_uid: str, uid: str) -> dict[str, Any]:
        """What a benchmark measured: the speed of each setting, and which is best."""
        project = self.project(project_uid)
        sim = self.simulation(project_uid, uid)
        spec = sim["spec"]
        if spec.get("kind") != "benchmark":
            raise ManagerError(f"{uid} is not a benchmark", 404)
        states = {step["name"]: step.get("state") or "pending" for step in sim.get("steps") or []}
        out = benchmod.results(self.sim_dir(project, uid), spec, states)
        parent = self.db.get_simulation(project_uid, spec["parent"])
        applied = ((parent or {}).get("spec") or {}).get("tuning") or {}
        return {"uid": uid, "parent": spec["parent"], "step": spec["step"], "lane": sim["lane"], "seconds": spec["seconds"],
                "status": sim["status"], "resources": sim["resources"],
                "applied": applied.get("variant") if applied.get("benchmark") == uid else None, **out}

    def apply_benchmark(self, project_uid: str, uid: str, variant: Any, family: Any = False) -> dict[str, Any]:
        """Keep a setting a benchmark measured for its simulation (and, with ``family``, for its replicas on the same
        lane): their next jobs run mdrun with it. The setting "current" gives the simulation back to its lane's."""
        with self.lock:
            data = self.benchmark_results(project_uid, uid)
            if not isinstance(family, bool):
                raise ManagerError("family is true or false")
            chosen = next((one for one in data["variants"] if one["name"] == str(variant)), None)
            if chosen is None:
                raise ManagerError(f"This benchmark has no setting named {variant!r} ({', '.join(one['name'] for one in data['variants'])})", 404)
            if chosen["copies"] != 1:
                raise ManagerError(f"{chosen['name']} is several simulations at once: it tells what sharing a GPU yields, and is not a "
                                   "setting of one simulation. Sharing is a matter of the lane (see the guide)")
            if chosen["name"] != "current" and not chosen["ns_per_day"]:
                raise ManagerError(f"{chosen['name']} gave no speed in this benchmark" + (f": {chosen['reason']}" if chosen["reason"] else ""), 409)
            parent = self.simulation(project_uid, data["parent"])
            targets = [parent]
            if family:
                first = parent["spec"].get("replica_of") or parent["uid"]
                targets += [one for one in self.db.list_simulations(project_uid)
                            if one["uid"] != parent["uid"] and (one["spec"].get("kind") or "simulation") == "simulation"
                            and (one["uid"] == first or one["spec"].get("replica_of") == first) and one["lane"] == data["lane"]]
            tuning = None if chosen["name"] == "current" else {
                "flags": chosen["flags"], "threads": chosen["threads"], "benchmark": uid, "variant": chosen["name"],
                "title": chosen["title"], "ns_per_day": chosen["ns_per_day"], "lane": data["lane"]}
            for target in targets:
                spec = {key: value for key, value in target["spec"].items() if key != "tuning"}
                if tuning:
                    spec["tuning"] = tuning
                    try:
                        jobscript.check_spec(spec)
                    except SpecError as exc:
                        raise ManagerError(str(exc)) from exc
                self.db.update_simulation(project_uid, target["uid"], spec=spec)
            return {"applied_to": [target["uid"] for target in targets], "tuning": tuning,
                    "running": [target["uid"] for target in targets if target["status"] in ACTIVE]}

    def family_results(self, project_uid: str, uid: str) -> dict[str, Any]:
        """A simulation and its replicas side by side: where each one is, what the latest completed analysis of each
        found, the curves of all on one axis, and for each number its mean and spread between the replicas. What is
        compared is the last dynamics step of the protocol (the production): analyses of other steps are left out."""
        sim = self.simulation(project_uid, uid)
        if (sim["spec"].get("kind") or "simulation") != "simulation":
            raise ManagerError(f"{uid} is not a simulation: replicas are simulations")
        first = sim["spec"].get("replica_of") or uid
        sims = sorted(self.db.list_simulations(project_uid), key=lambda one: one["num"])
        family = [one for one in sims if (one["spec"].get("kind") or "simulation") == "simulation"
                  and (one["uid"] == first or one["spec"].get("replica_of") == first)]
        moving = [step["name"] for step in sim["spec"]["steps"] if step.get("kind") == "md"]
        step = moving[-1] if moving else None
        members, found = [], {}
        for one in family:
            mine = [other for other in sims if other["spec"].get("kind") == "analysis" and other["spec"].get("parent") == one["uid"]
                    and other["spec"].get("step") == step]
            done = [other for other in mine if other["status"] == "completed"]
            told = self.describe(one, detail=False)
            entry = {"uid": one["uid"], "title": one["title"], "status": one["status"], "progress": told["progress"],
                     "replica": one["spec"].get("replica") or 1, "analysis": done[-1]["uid"] if done else None,
                     "analysing": any(other["status"] in ("building", "queued", *ACTIVE) for other in mine),
                     "has_trajectory": any(s["name"] == step and s.get("state") not in (None, "pending") for s in one.get("steps") or [])}
            if done:
                key = (project_uid, done[-1]["uid"], done[-1].get("ended_at"))
                if key not in self._family_cache:
                    if len(self._family_cache) > 200:
                        self._family_cache.clear()
                    self._family_cache[key] = self.analysis_results(project_uid, done[-1]["uid"])["results"]
                found[one["uid"]] = self._family_cache[key]
            members.append(entry)
        curves = {}
        for key in ("rmsd", "rmsd_ligands", "gyration", "area"):
            have = [(member, found[member][key]) for member in found if key in found[member]]
            if not have:
                continue
            grid = max((result["x"] for _, result in have), key=len)       # the longest run gives the axis
            curves[key] = {"title": have[0][1]["title"], "unit": have[0][1]["unit"], "xunit": have[0][1]["xunit"], "x": grid,
                           "series": [{"uid": member, "y": _on_grid(result["x"], result["y"], grid)} for member, result in have]}
        numbers = []
        for key, title, unit, read in (
                ("rmsd", "RMSD of the backbone, second half of the run", "nm", lambda r: (r.get("rmsd") or {}).get("mean_second_half")),
                ("rmsd_ligands", "RMSD of the small molecules, second half", "nm", lambda r: (r.get("rmsd_ligands") or {}).get("mean_second_half")),
                ("gyration", "Radius of gyration, second half", "nm", lambda r: (r.get("gyration") or {}).get("mean_second_half")),
                ("thickness", "Thickness of the bilayer", "nm", lambda r: (r.get("density") or {}).get("thickness_nm")),
                ("area", "Area per phospholipid, second half", "nm²", lambda r: (r.get("area") or {}).get("mean_second_half"))):
            values = {member: read(results) for member, results in found.items() if read(results) is not None}
            if values:
                numbers.append({"key": key, "title": title, "unit": unit, "values": values, **_spread(list(values.values()))})
        return {"first": first, "step": step, "members": members, "curves": curves, "numbers": numbers}

    def queue(self, project_uid: str, uid: str) -> dict[str, Any]:
        """Queue a new simulation, or continue one that stopped (failed, killed): finished steps are not run again."""
        with self.lock:
            sim = self.simulation(project_uid, uid)
            if sim["status"] in ("queued", *ACTIVE):
                raise ManagerError(f"{project_uid}/{uid} is already {sim['status']}", 409)
            if sim["status"] == "completed":
                raise ManagerError(f"{project_uid}/{uid} is completed", 409)
            if sim["lane"] not in self.lanes and sim["lane"] != AUTO:
                raise ManagerError(f"Lane '{sim['lane']}' no longer exists", 409)
            self.db.update_simulation(project_uid, uid, status="queued", queued_at=time.time(), ended_at=None, error="",
                                      message="Queued", kill_requested_at=None, pid=None, cluster_job_id=None, gpus=[])
            return self.simulation(project_uid, uid)

    def extend(self, project_uid: str, uid: str, time_ns: Any) -> dict[str, Any]:
        """Make the last step of a completed simulation run ``time_ns`` longer, and queue it: mdrun continues from
        its last checkpoint and appends to its files."""
        with self.lock:
            sim = self.simulation(project_uid, uid)
            if sim["status"] != "completed":
                raise ManagerError(f"{project_uid}/{uid} is {sim['status']}: a simulation is extended once it is completed", 409)
            if isinstance(time_ns, bool) or not isinstance(time_ns, (int, float)) or not 0 < time_ns <= 1e6:
                raise ManagerError("time_ns is the simulated time to add, in nanoseconds")
            if sim["lane"] not in self.lanes:
                raise ManagerError(f"Lane '{sim['lane']}' no longer exists", 409)
            spec = sim["spec"]
            last = spec["steps"][-1]
            if last.get("kind") != "md" or not last.get("dt_ps"):
                raise ManagerError(f"The last step ({last['name']}) is not molecular dynamics: nothing to extend")
            run_dir = self.sim_dir(self.project(project_uid), uid)
            if not (run_dir / f"{last['name']}.tpr").is_file() or not (run_dir / f"{last['name']}.cpt").is_file():
                raise ManagerError(f"{last['name']}.tpr or {last['name']}.cpt is no longer in the run folder: it cannot continue")
            added = max(1, round(time_ns * 1000 / last["dt_ps"]))
            last["nsteps"] = int(last["nsteps"]) + added
            last["time_ps"] = round(last["nsteps"] * last["dt_ps"], 6)
            (run_dir / f"{last['name']}.extend").write_text(f"{last['time_ps']:.6f}\n")   # the new end, read by the job
            jobscript.mark_extended(run_dir, last["name"])
            steps = [{**step, **({"state": "pending"} if step["name"] == last["name"] else {})}
                     for step in jobscript.summarize(jobscript.read_events(run_dir), spec["steps"])["steps"]]
            self.db.update_simulation(project_uid, uid, spec=spec, steps=steps, status="queued", queued_at=time.time(),
                                      ended_at=None, error="", kill_requested_at=None, pid=None, cluster_job_id=None, gpus=[],
                                      message=f"Queued: {last['name']} extended to {last['time_ps'] / 1000:g} ns")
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
        run_dir = self.sim_dir(project, sim["uid"])
        steps = self._with_speeds(summary["steps"], sim.get("steps") or [], run_dir)
        changes: dict[str, Any] = {"steps": steps}
        progress = self._progress(sim, steps, run_dir, ended=job["state"] in TERMINAL)
        if progress is not None:
            changes["progress"] = progress
        if job["state"] == "running" and sim["status"] == "launched":
            changes.update(status="running", host=job["host"], started_at=job["started_at"] or time.time())
        if job["state"] == "running":
            changes["message"] = f"Running {summary['current']}" if summary["current"] else "Running"
        elif job["state"] in TERMINAL:
            if job["state"] == "failed" and sim.get("kill_requested_at"):
                job["state"] = "killed"   # stopped while a command was starting: it ended on an error, as asked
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
                # what went wrong, in words: what the job said itself, else what the tool that stopped it wrote in the log
                said = job.get("problem") or jobscript.diagnose(self.log_tail(sim["project_uid"], sim["uid"], 40_000)["text"])
                changes.update(message="Failed" + where, error=(
                    f"The job failed{where}: {said}" if said else f"The job failed{where} (exit code {job['exit_code']}): see the log"))
            if job["state"] != "completed" and self._continues(sim, job, summary, run_dir):
                changes.update(status="queued", queued_at=time.time(), ended_at=None, error="", pid=None, cluster_job_id=None,
                               message=f"Continuing {summary['stopped_at']} in a new job (launch {(sim.get('launches') or 0) + 1})")
        changes = {k: v for k, v in changes.items() if sim.get(k) != v}
        if changes:
            self.db.update_simulation(sim["project_uid"], sim["uid"], **changes)
            sim = {**sim, **changes}
            if changes.get("status") in TERMINAL:
                self.notifier.ended(sim)
        return sim

    def _continues(self, sim: dict[str, Any], job: dict[str, Any], summary: dict[str, Any], run_dir: Path) -> bool:
        """Does a simulation whose job just ended go on in a new job? Yes when the job stopped at its time limit
        (mdrun -maxh, or Slurm's own limit) and the simulation moved forward during it."""
        limit = self.config.max_launches
        if limit <= 0 or (sim.get("launches") or 0) >= limit or sim.get("kill_requested_at") or not summary["stopped_at"]:
            return False
        if job["exit_code"] != jobscript.EXIT_INCOMPLETE:
            lane = self.lanes.get(sim["lane"])
            # stopped by a signal nobody asked for here: only Slurm's time limit is a reason to go on
            if job["state"] != "killed" or lane is None or "TIMEOUT" not in lane.end_reason(sim):
                return False
        if summary["advanced"] > 0:
            return True
        try:  # the checkpoint of the interrupted step was written during this job
            return (run_dir / f"{summary['stopped_at']}.cpt").stat().st_mtime > (sim.get("launched_at") or 0)
        except OSError:
            return False

    def _with_speeds(self, steps: list[dict[str, Any]], before: list[dict[str, Any]], run_dir: Path) -> list[dict[str, Any]]:
        """The steps with the speed GROMACS reported at the end of each (read once from its log)."""
        known = {step["name"]: step.get("ns_per_day") for step in before}
        out = []
        for step in steps:
            speed = known.get(step["name"])
            if speed is None and step["state"] == "completed" and step.get("kind") == "md":
                speed = gmxfiles.read_log(run_dir / f"{step['name']}.log")["ns_per_day"]
            out.append({**step, "ns_per_day": speed} if speed is not None else step)
        return out

    def _progress(self, sim: dict[str, Any], steps: list[dict[str, Any]], run_dir: Path, ended: bool) -> dict[str, Any] | None:
        """Where the running step is (read from its GROMACS log), how fast it goes and when everything should end.
        ``None`` when it was looked at a moment ago."""
        with self._progress_lock:  # asked by the scheduler and by the pages that look at the simulation
            return self._progress_locked(sim, steps, run_dir, ended)

    def _progress_locked(self, sim: dict[str, Any], steps: list[dict[str, Any]], run_dir: Path, ended: bool) -> dict[str, Any] | None:
        key = f"{sim['project_uid']}/{sim['uid']}"
        now = time.time()
        current = next((step for step in steps if step["state"] == "running"), None)
        if ended or current is None:
            self._samples.pop(key, None)
            self._sampled_at.pop(key, None)
            return {} if sim.get("progress") else None
        if now - self._sampled_at.get(key, 0.0) < PROGRESS_SECONDS:
            return None
        self._sampled_at[key] = now
        log = gmxfiles.read_log(run_dir / f"{current['name']}.log")
        at_step = log["step"] or 0
        nsteps = max(1, int(current.get("nsteps") or 0))
        tag = f"{current['name']}#{sim.get('launches')}"
        samples = self._samples.get(key)
        if samples is None or getattr(samples, "tag", None) != tag:
            samples = _Samples(tag)
            self._samples[key] = samples
        if not samples or at_step > samples[-1][1]:
            samples.append((now, at_step))
        while len(samples) > 2 and now - samples[1][0] > RATE_WINDOW:
            samples.pop(0)
        rate = None  # MD steps per second
        if len(samples) >= 2 and samples[-1][0] - samples[0][0] >= RATE_MIN_SECONDS and samples[-1][1] > samples[0][1]:
            rate = (samples[-1][1] - samples[0][1]) / (samples[-1][0] - samples[0][0])
        progress: dict[str, Any] = {"step": current["name"], "at_step": min(at_step, nsteps), "nsteps": nsteps,
                                    "fraction": round(min(1.0, at_step / nsteps), 4), "time_ps": log["time_ps"]}
        if rate:
            if current.get("kind") == "md" and current.get("dt_ps"):
                progress["ns_per_day"] = round(rate * current["dt_ps"] * 86.4, 2)
            later = sum(int(step.get("nsteps") or 0) for step in steps if step["state"] == "pending")
            progress["eta_seconds"] = round((max(0, nsteps - at_step) + later) / rate)
        return progress

    def lost(self, sim: dict[str, Any], reason: str = "") -> None:
        """The job left its lane without reporting its end."""
        if sim.get("kill_requested_at"):
            self.db.update_simulation(sim["project_uid"], sim["uid"], status="killed", ended_at=time.time(), gpus=[],
                                      message="Stopped: queue it again to continue")
            return
        detail = f" ({reason})" if reason else ""
        changes = dict(status="failed", ended_at=time.time(), gpus=[], message="Job lost",
                       error=f"The job ended without reporting{detail}: see the log")
        self.db.update_simulation(sim["project_uid"], sim["uid"], **changes)
        self.notifier.ended({**sim, **changes})

    # ----------------------------------------------------------- the files
    def describe(self, sim: dict[str, Any], detail: bool = True) -> dict[str, Any]:
        out = {k: sim.get(k) for k in ("project_uid", "uid", "num", "title", "status", "lane", "resources", "steps", "gpus",
                                        "host", "message", "error", "created_by", "created_at", "queued_at", "launched_at", "started_at",
                                        "ended_at", "cluster_job_id", "launches")}
        steps = out["steps"] or []
        current = sim.get("progress") or {}
        total = sum(max(1, int(s.get("nsteps") or 0)) for s in steps)
        done = sum(max(1, int(s.get("nsteps") or 0)) for s in steps if s.get("state") == "completed")
        if current.get("step") and any(s["name"] == current["step"] and s.get("state") == "running" for s in steps):
            done += current.get("at_step") or 0
        out["progress"] = round(min(1.0, done / total), 4) if total else 0.0   # share of the MD steps done
        out["current"] = current if out["status"] in ACTIVE else {}
        out["kind"] = (sim.get("spec") or {}).get("kind") or "simulation"
        if detail:
            out["spec"] = sim.get("spec")
            project = self.db.get_project(sim["project_uid"])
            out["folder"] = str(self.sim_dir(project, sim["uid"])) if project else ""
            # what the job wanted a person to know without stopping (a packing that did not converge…)
            out["warnings"] = (jobscript.summarize(jobscript.read_events(Path(out["folder"])), [])["job"]["warnings"]
                               if project else [])
            if out["kind"] in ("analysis", "benchmark"):
                out["parent"] = sim["spec"].get("parent")
            elif out["kind"] == "simulation":
                others = sorted((other for other in self.db.list_simulations(sim["project_uid"]) if other["uid"] != sim["uid"]),
                                key=lambda other: other["num"])
                out["analyses"] = [{"uid": other["uid"], "title": other["title"], "status": other["status"], "step": other["spec"].get("step")}
                                   for other in others
                                   if (other.get("spec") or {}).get("kind") == "analysis" and other["spec"].get("parent") == sim["uid"]]
                out["benchmarks"] = [{"uid": other["uid"], "status": other["status"], "step": other["spec"].get("step"), "lane": other["lane"]}
                                     for other in others
                                     if (other.get("spec") or {}).get("kind") == "benchmark" and other["spec"].get("parent") == sim["uid"]]
                out["tuning"] = sim["spec"].get("tuning") or None
                # the simulation it repeats, and the other replicas of that one
                first = sim["spec"].get("replica_of") or sim["uid"]
                out["replica_of"] = sim["spec"].get("replica_of") or None
                out["replicas"] = [{"uid": other["uid"], "title": other["title"], "status": other["status"]} for other in others
                                   if other["uid"] == first or (other.get("spec") or {}).get("replica_of") == first]
            if out["kind"] == "build" and project:
                # what the build made, once it is there: the folder a simulation is created from
                built = buildermod.built_summary(self.sim_dir(project, sim["uid"]))
                out["built"] = {**built, "folder": f"{out['folder']}/system"} if built and sim["status"] == "completed" else None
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

    # ------------------------------------------------------------ the 3D view
    def _view_places(self, project_uid: str, uid: str) -> tuple[dict[str, Any], Path, list[Path], list[str], Path]:
        """The simulation, its run folder, the folders where a topology of its system may be, the topologies it was
        given (relative to the last item: the folder their includes are looked for in)."""
        sim = self.simulation(project_uid, uid)
        run_dir = self.sim_dir(self.project(project_uid), uid)
        spec = sim.get("spec") or {}
        kind = spec.get("kind") or "simulation"
        if kind in ("analysis", "benchmark") and spec.get("parent_dir"):
            parent = Path(str(spec["parent_dir"]))
            return sim, run_dir, [run_dir, parent], ["topol.top"], parent
        if kind == "build":
            return sim, run_dir, [run_dir], ["system/topol.top"], run_dir
        return sim, run_dir, [run_dir], [str(spec.get("topology") or "topol.top")], run_dir

    def _view_topology(self, project_uid: str, uid: str, water: bool) -> tuple[viewdata.ViewTopology | None, str, str]:
        """The reduced topology of the system, where it comes from ("grompp", "topology") and, without one, why."""
        _, _, folders, given, root = self._view_places(project_uid, uid)
        found = viewdata.find_topology(folders, given, root)
        if found is None:
            return None, "", "no topology in the run folder"
        path, source = found
        try:
            return viewdata.read_topology(path, source, root, water), source, ""
        except (viewdata.TopologyError, OSError, ValueError, UnicodeError) as exc:
            return None, source, f"{path.name}: {exc}"

    def view_info(self, project_uid: str, uid: str) -> dict[str, Any]:
        """What the 3D view can show of a simulation: its structures, the films of its steps (and the live film of
        the step that runs), the topology that gives bonds and charges, the names that tell its molecules apart."""
        sim, run_dir, _, _, _ = self._view_places(project_uid, uid)
        spec = sim.get("spec") or {}
        kind = spec.get("kind") or "simulation"
        steps = sim.get("steps") or []
        names = [step["name"] for step in steps]
        files = {entry["path"]: entry for entry in self.list_files(project_uid, uid)}
        active = sim["status"] in ACTIVE
        running = next((step["name"] for step in steps if step.get("state") == "running"), "") if active else ""
        start = str(spec.get("structure") or "")

        def entry(path: str, label: str, what: str, order: int) -> dict[str, Any]:
            item = files[path]
            out = {"path": path, "label": label, "kind": what, "order": order, "modified": item["modified_at"], "size": item["size"]}
            if path.endswith(".gro"):
                out["atoms"] = viewdata.gro_atoms(run_dir / path)
            return out

        structures = []
        for path in files:
            if not path.lower().endswith((".gro", ".pdb")) or path.endswith(".preview.tmp.gro"):
                continue
            stem = path[:-4]
            if stem in names:
                structures.append(entry(path, f"{stem}: end of the step", "step", 100 + names.index(stem)))
            elif path.endswith(".preview.gro") and path[:-12] in names:
                step = path[:-12]
                structures.append(entry(path, f"{step}: last checkpoint{' (running)' if step == running else ''}", "checkpoint",
                                        100 + names.index(step)))
            elif path == "system/system.gro" and kind == "build":
                structures.append(entry(path, "The built system", "built", 20))
            elif path == start:
                structures.append(entry(path, f"Starting structure ({path})", "input", 10))
            elif path == "results/film.gro":
                structures.append(entry(path, "First frame of the film", "film", 30))
            else:
                structures.append(entry(path, path, "file", 1000))
        structures.sort(key=lambda item: (item["order"], item["path"]))
        # a structure of the whole system, to read a film with when there is no topology: the film holds the same atoms
        # without the water
        model = next((item["path"] for item in structures if item["kind"] in ("input", "built", "step") and item["path"].endswith(".gro")), "")

        films = []
        for name in names:
            for suffix, what in (("film.xtc", "film"), ("live.xtc", "live")):
                path = f"{name}.{suffix}"
                if path in files:
                    films.append({"path": path, "step": name, "kind": what, "modified": files[path]["modified_at"], "size": files[path]["size"],
                                  "atoms": viewdata.xtc_atoms(run_dir / path), "model": model, "running": name == running,
                                  "label": f"{name}{': as it runs, one frame per checkpoint' if what == 'live' else ''}"})
        if kind == "analysis" and "results/film.xtc" in files:
            films.append({"path": "results/film.xtc", "step": spec.get("step") or "", "kind": "analysis", "model": "results/film.gro",
                          "modified": files["results/film.xtc"]["modified_at"], "size": files["results/film.xtc"]["size"],
                          "atoms": viewdata.xtc_atoms(run_dir / "results/film.xtc"), "running": False,
                          "label": f"{spec.get('step') or 'trajectory'}, from the analysis"})

        dry, source, note = self._view_topology(project_uid, uid, False)
        topology: dict[str, Any] = {"source": source if dry else None, "note": note}
        if dry:
            full = self._view_topology(project_uid, uid, True)[0]
            topology.update(dry_atoms=dry.atoms, atoms=full.atoms if full else dry.atoms, coarse=dry.coarse)

        # the structure that is the latest state of the run
        done = [step["name"] for step in steps if step.get("state") == "completed"]
        known = {item["path"] for item in structures}
        latest = next((path for path in (running and f"{running}.preview.gro", done and f"{done[-1]}.gro", start) if path and path in known),
                      structures[-1]["path"] if structures else "")
        return {"kind": kind, "status": sim["status"], "running": running, "latest": latest, "structures": structures, "films": films,
                "topology": topology, "names": viewdata.names()}

    def view_topology(self, project_uid: str, uid: str, water: bool) -> str:
        topology, _, note = self._view_topology(project_uid, uid, water)
        if topology is None:
            raise ManagerError(f"No topology to show this system with: {note}", 404)
        return topology.text

    def view_frame(self, project_uid: str, uid: str, path: Any, water: bool) -> bytes:
        """A .gro file of the run as one DCD frame, for the view that draws the system from its topology: only when
        the two hold the same atoms."""
        target = self.run_file(project_uid, uid, path)
        if target.suffix.lower() != ".gro":
            raise ManagerError("Only a .gro file is read with the topology")
        topology, _, note = self._view_topology(project_uid, uid, water)
        if topology is None:
            raise ManagerError(f"No topology to show this system with: {note}", 404)
        try:
            data, atoms = viewdata.gro_frame(target, water)
        except (OSError, ValueError, IndexError) as exc:
            raise ManagerError(f"{target.name} cannot be read: {exc}") from exc
        if atoms != topology.atoms:
            raise ManagerError(f"{target.name} holds {atoms} atoms{'' if water else ' without its water'}, the topology "
                               f"{topology.atoms}: not the same system", 409)
        return data

    def archive_files(self, project_uid: str, uid: str, trajectories: bool = False) -> list[tuple[Path, str]]:
        """The files of a run folder to download together, with their names in the archive. Without
        ``trajectories``: neither the trajectories nor the checkpoints, which are most of the bytes."""
        run_dir = self.sim_dir(self.project(project_uid), uid)
        out = []
        for entry in self.list_files(project_uid, uid):
            name = Path(entry["path"]).name
            if name.startswith("#") or name.endswith((".preview.gro", ".preview.tmp.gro")):
                continue  # backups GROMACS keeps of the files it rewrites, the frame of the 3D preview
            if not trajectories and name.endswith(HEAVY_SUFFIXES):
                continue
            out.append((run_dir / entry["path"], f"{project_uid}-{uid}/{entry['path']}"))
        return out

    def project_archive(self, project_uid: str) -> tuple[list[tuple[Path, str]], str]:
        """A whole project to take away: the files of every run folder but trajectories and checkpoints, and a
        description of the project (its simulations, their recipes, steps and family ties) as JSON text."""
        from nanoflipper import __version__

        project = self.project(project_uid)
        files: list[tuple[Path, str]] = []
        sims = []
        for sim in sorted(self.db.list_simulations(project_uid), key=lambda one: one["num"]):
            spec = sim.get("spec") or {}
            run_dir = self.sim_dir(project, sim["uid"])
            for entry in self.list_files(project_uid, sim["uid"]):
                name = Path(entry["path"]).name
                if name.startswith("#") or name.endswith((".preview.gro", ".preview.tmp.gro")) or name.endswith(HEAVY_SUFFIXES):
                    continue
                files.append((run_dir / entry["path"], f"{project_uid}/{sim['uid']}/{entry['path']}"))
            one = {key: sim.get(key) for key in ("uid", "title", "status", "lane", "resources", "created_by", "created_at", "started_at",
                                                 "ended_at", "launches", "message", "error")}
            one["kind"] = spec.get("kind") or "simulation"
            one["steps"] = [{key: step.get(key) for key in ("name", "kind", "state", "mdp", "nsteps", "dt_ps", "time_ps", "title") if key in step}
                            for step in sim.get("steps") or []]
            for key in ("structure", "topology", "index", "maxwarn", "imported_from", "replica_of", "replica", "parent", "step",
                        "builder", "recipe"):
                if spec.get(key) not in (None, ""):
                    one[key] = spec[key]
            sims.append(one)
        manifest = {"nanoflipper": __version__, "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "project": {key: project.get(key) for key in ("uid", "title", "description", "owner", "members", "created_at")},
                    "note": "Every simulation has its folder: inputs, job.sh (the script that ran), job.log, events.tsv, the files "
                            "GROMACS wrote. Trajectories (.xtc, .trr, .tng) and checkpoints (.cpt) are left out.",
                    "simulations": sims}
        return files, json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"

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
    def step_energies(self, project_uid: str, uid: str, step: Any, terms: list[str] | None = None) -> dict[str, Any]:
        """The energy terms of a step, read from its .edr as far as GROMACS wrote it (block averages over time)."""
        sim = self.simulation(project_uid, uid)
        known = {s["name"]: s for s in sim.get("steps") or []}
        if str(step) not in known:
            raise ManagerError(f"{project_uid}/{uid} has no step named {step!r} (steps: {', '.join(known)})", 404)
        path = self.sim_dir(self.project(project_uid), uid) / f"{step}.edr"
        data = self.energies.read(path, terms)
        return {"step": str(step), "state": known[str(step)].get("state"), "kind": known[str(step)].get("kind"), **data}

    def lane_load(self) -> dict[str, dict[str, int]]:
        load = {name: {"running": 0, "queued": 0} for name in self.lanes}
        for sim in self.db.list_simulations(statuses=("queued", *ACTIVE)):
            if sim["lane"] in load:
                load[sim["lane"]]["queued" if sim["status"] == "queued" else "running"] += 1
        return load

    def write_script(self, sim: dict[str, Any], run_dir: Path) -> None:
        cfg = self.lanes[sim["lane"]].cfg
        try:
            if sim["spec"].get("kind") == "build":
                settings = self.config.builder
                maker = buildermod.get(sim["spec"]["builder"])
                tools = list(dict.fromkeys([*cfg.registry, *maker.registry(settings)])) if cfg.registry else []
                lines = self.registry.lines(cfg.registry_machine, tools)
                text = jobscript.render_build(sim, run_dir, cfg, sim["resources"], maker.script(sim["spec"]["recipe"], settings, cfg.gmx),
                                              lines, maker.setup(settings), tools=maker.tools(settings, cfg.gmx, sim["spec"]["recipe"]))
            elif sim["spec"].get("kind") == "analysis":
                lines = self.registry.lines(cfg.registry_machine, cfg.registry)
                text = jobscript.render_build(sim, run_dir, cfg, sim["resources"], analysismod.script(sim["spec"]), lines,
                                              output="results", done="analysis written", tools=[(cfg.gmx, "GROMACS", jobscript.GMX_REMEDY)])
            elif sim["spec"].get("kind") == "benchmark":
                lines = self.registry.lines(cfg.registry_machine, cfg.registry)
                text = jobscript.render_build(sim, run_dir, cfg, sim["resources"], benchmod.script(sim["spec"], cfg.gmx), lines,
                                              output="results", done="benchmark written", gpus=True,
                                              tools=[(cfg.gmx, "GROMACS", jobscript.GMX_REMEDY)])
            else:
                lines = self.registry.lines(cfg.registry_machine, cfg.registry)
                text = jobscript.render(sim, run_dir, cfg, sim["resources"], lines)
        except (SpecError, buildermod.RecipeError, ValueError) as exc:
            raise LaneError(str(exc)) from exc
        script = run_dir / SCRIPT
        script.write_text(text)
        script.chmod(0o755)


__all__ = ["ACTIVE", "EVENTS", "Manager", "ManagerError", "TERMINAL"]


def tools_status(maker: Any, settings: Any, lane: Any, registry: Any) -> dict[str, Any]:
    """Whether each program a builder runs is found on the machine of a lane, once the lines its jobs start with
    have run. ``found`` is None for a command that cannot be looked for (a variable, a wrapper with options)."""
    cfg = lane.cfg
    wanted = maker.tools(settings, cfg.gmx, None)
    out: dict[str, Any] = {"builder": maker.name, "lane": cfg.name, "checked": False, "message": "", "missing": [],
                           "tools": [{"command": command, "what": what, "remedy": remedy, "found": None} for command, what, remedy in wanted]}
    plain = [command for command, _, _ in wanted if len(command.split()) == 1 and re.fullmatch(r"[A-Za-z0-9_./+-]+", command)]
    try:
        asked = list(dict.fromkeys([*cfg.registry, *maker.registry(settings)])) if cfg.registry else []
        lines = [registry.lines(cfg.registry_machine, asked), cfg.setup, maker.setup(settings)]
        lines += [f"if command -v {shlex.quote(command)} > /dev/null 2>&1; then echo 'nf-tool found {command}'; "
                  f"else echo 'nf-tool missing {command}'; fi" for command in plain]
        python = getattr(settings, "amber_python", "")
        if maker.name == "all_atom_scene" and python in plain:
            lines.append(f"if {shlex.quote(python)} -c 'import parmed' > /dev/null 2>&1; then echo 'nf-tool found parmed'; "
                         "else echo 'nf-tool missing parmed'; fi")
        script = "\n".join(line for line in lines if line.strip())
        proc = lane.run(f"bash -c {shlex.quote(script)}", timeout=40)
    except (LaneError, OSError, subprocess.SubprocessError) as exc:
        out["message"] = f"The machine of lane '{cfg.name}' could not be asked for its tools: {exc}"
        return out
    found = {fields[2]: fields[1] for fields in (line.split() for line in proc.stdout.splitlines()) if len(fields) == 3 and fields[0] == "nf-tool"}
    if not found:
        out["message"] = f"The machine of lane '{cfg.name}' gave no answer about its tools: {(proc.stderr or proc.stdout).strip()[-300:]}"
        return out
    for entry in out["tools"]:
        entry["found"] = {"found": True, "missing": False}.get(found.get(entry["command"], ""))
    if found.get("parmed") == "missing" and found.get(python) == "found":
        out["tools"].append({"command": "parmed", "what": f"ParmEd, in the Python of the builds ({python})", "found": False,
                             "remedy": "set [builder] amber_python to the Python of AmberTools (the one tleap comes with)"})
    out["missing"] = [entry["command"] for entry in out["tools"] if entry["found"] is False]
    out["checked"] = True
    return out


def _spread(values: list[float]) -> dict[str, Any]:
    """Mean of a number over replicas, with its standard deviation and the standard error of the mean (from two on)."""
    n = len(values)
    mean = sum(values) / n
    out: dict[str, Any] = {"n": n, "mean": round(mean, 4), "sd": None, "sem": None}
    if n > 1:
        sd = (sum((value - mean) ** 2 for value in values) / (n - 1)) ** 0.5
        out.update(sd=round(sd, 4), sem=round(sd / n ** 0.5, 4))
    return out


def _on_grid(x: list[float], y: list[float], grid: list[float]) -> list[float | None]:
    """A curve read at the points of another axis: as it is when it shares them (a shorter run of the same protocol),
    interpolated between its own points otherwise, and nothing outside what it covers."""
    if len(x) <= len(grid) and all(abs(a - b) <= 1e-6 * max(1.0, abs(b)) for a, b in zip(x, grid)):
        return [*y, *([None] * (len(grid) - len(y)))]
    out: list[float | None] = []
    at = 0
    for point in grid:
        if not x or point < x[0] or point > x[-1]:
            out.append(None)
            continue
        while at + 1 < len(x) and x[at + 1] < point:
            at += 1
        if at + 1 >= len(x) or x[at + 1] == x[at]:
            out.append(y[min(at, len(y) - 1)])
        else:
            share = (point - x[at]) / (x[at + 1] - x[at])
            out.append(round(y[at] + share * (y[at + 1] - y[at]), 6))
    return out


def _safe_member(name: str) -> Path | None:
    """The path of an archive member inside the folder it is unpacked in, or None when it would leave it."""
    parts = [part for part in name.replace("\\", "/").split("/") if part not in ("", ".")]
    if not parts or name.startswith("/") or ".." in parts or any("\0" in part or len(part) > 255 for part in parts):
        return None
    if re.match(r"^[A-Za-z]:", parts[0]):
        return None
    return Path(*parts)


def _unpack(archive: Path, suffix: str, target: Path, limit: int) -> tuple[int, int, int]:
    """Number of files written, their bytes, and the members left out (links, devices, unsafe paths)."""
    count = size = skipped = 0

    def write(relative: Path, source: Any) -> None:
        nonlocal count, size
        count += 1
        if count > MAX_IMPORT_FILES:
            raise ManagerError(f"More than {MAX_IMPORT_FILES} files in this archive: upload the inputs only")
        path = target / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as out:
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)   # what is really written: the sizes an archive announces are not trusted
                if size > limit:
                    raise ManagerError(f"This archive unpacks to more than {limit / 1024**3:.0f} GB ([server] max_import_gb): "
                                       "upload the inputs only, not earlier trajectories")
                out.write(chunk)

    if suffix == ".zip":
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                relative = _safe_member(info.filename)
                if info.is_dir():
                    continue
                if relative is None or (info.external_attr >> 16) & 0o170000 == 0o120000:   # unsafe path, or a link
                    skipped += 1
                    continue
                with zf.open(info) as source:
                    write(relative, source)
    else:
        with tarfile.open(archive) as tar:
            for member in tar:
                relative = _safe_member(member.name)
                if member.isdir():
                    continue
                if relative is None or not member.isreg():
                    skipped += 1
                    continue
                source = tar.extractfile(member)
                if source is None:
                    skipped += 1
                    continue
                write(relative, source)
    return count, size, skipped


class _Samples(list):
    """The (clock, MD step) pairs of one launch of one step."""

    def __init__(self, tag: str):
        super().__init__()
        self.tag = tag
