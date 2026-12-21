"""The nanoflipper server: REST API and the static files of the web interface."""
from __future__ import annotations

import contextlib
import mimetypes
import time
import zipfile
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from nanoflipper import __version__, gmxfiles
from nanoflipper import builder as buildermod
from nanoflipper import lipids as lipidmod
from nanoflipper import membranes as membranemod
from nanoflipper.config import MOLSTAR_VERSION, Config, load_config
from nanoflipper.manager import ACTIVE, ARCHIVE_SUFFIXES, Manager, ManagerError
from nanoflipper.scheduler import Scheduler
from nanoflipper.server import auth as authmod
from nanoflipper.server.auth import current_user, is_admin, public, require_admin

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
# Shown in the browser; anything else of a run folder is downloaded.
MAX_STRUCTURE_BYTES = 400 * 1024**2   # a .gro of some five million atoms
TEXT_SUFFIXES = {".gro", ".pdb", ".top", ".itp", ".mdp", ".ndx", ".log", ".sh", ".tsv", ".txt", ".str", ".prm", ".rtf"}   # shown, not downloaded
# what is already compressed is stored as it is; everything else is deflated (topologies of AMBER, run files,
# energies: a list of text suffixes left a 17 MB .prmtop uncompressed)
COMPRESSED_SUFFIXES = {".xtc", ".gz", ".tgz", ".zip", ".bz2", ".xz", ".zst", ".png", ".jpg", ".jpeg", ".webm", ".mp4"}


class _Chunks:
    """What zipfile writes, handed over piece by piece: an archive is sent while it is made, never held whole."""

    def __init__(self) -> None:
        self.parts: list[bytes] = []

    def write(self, data: bytes) -> int:
        self.parts.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        data, self.parts = b"".join(self.parts), []
        return data


def zip_stream(files: list[tuple[Path, str]], texts: list[tuple[str, str]] | None = None):
    """The bytes of a zip archive of ``files`` (path, name in the archive), after ``texts`` (name, content) written
    as they are given. Text is compressed, the rest stored."""
    chunks = _Chunks()
    with zipfile.ZipFile(chunks, "w", allowZip64=True) as archive:
        for name, content in texts or []:
            archive.writestr(zipfile.ZipInfo(name, time.localtime()[:6]), content, compress_type=zipfile.ZIP_DEFLATED)
            yield chunks.take()
        for path, name in files:
            try:
                info = zipfile.ZipInfo.from_file(path, name)
                info.compress_type = zipfile.ZIP_STORED if path.suffix.lower() in COMPRESSED_SUFFIXES else zipfile.ZIP_DEFLATED
                with open(path, "rb") as source, archive.open(info, "w", force_zip64=True) as target:
                    while True:
                        block = source.read(1024 * 1024)
                        if not block:
                            break
                        target.write(block)
                        if chunks.parts:
                            yield chunks.take()
            except OSError:
                continue  # removed since it was listed
    yield chunks.take()


def can_access(user: dict[str, Any], project: dict[str, Any]) -> bool:
    """Owner, members and administrators work in a project."""
    name = user.get("username")
    return is_admin(user) or (bool(name) and (project.get("owner") == name or name in (project.get("members") or [])))


def can_manage(user: dict[str, Any], project: dict[str, Any]) -> bool:
    """Owner and administrators rename, share or remove a project."""
    return is_admin(user) or (bool(user.get("username")) and project.get("owner") == user["username"])


def create_app(config: Config | None = None, start_scheduler: bool = True) -> FastAPI:
    config = config or load_config()
    manager = Manager(config)
    scheduler = Scheduler(manager)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        if start_scheduler:
            scheduler.start()
        yield
        scheduler.stop()  # the jobs keep running: they are found again at the next start

    app = FastAPI(title="nanoflipper", version=__version__, docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.manager, app.state.scheduler, app.state.config = manager, scheduler, config
    auth = authmod.install(app, config)
    app.state.auth = auth

    @app.exception_handler(ManagerError)
    async def manager_error(request: Request, exc: ManagerError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    # ------------------------------------------------------------ helpers
    def audit(request: Request, action: str, target: str = "", detail: str = "") -> None:
        user = current_user(request)
        manager.db.audit(user.get("username") or "local", user.get("via") or "", action, target, detail)

    def visible_projects(user: dict[str, Any]) -> list[dict[str, Any]]:
        return [p for p in manager.db.list_projects() if can_access(user, p)]

    def project_for(request: Request, uid: str, manage: bool = False) -> dict[str, Any]:
        """The project, for someone who works in it (answered 404 to the others, as if it did not exist)."""
        project = manager.db.get_project(uid)
        user = current_user(request)
        if project is None or not can_access(user, project):
            raise HTTPException(404, f"Project {uid} not found")
        if manage and not can_manage(user, project):
            raise HTTPException(403, "Only the owner of the project or an administrator can do this")
        return project

    def roots_for(user: dict[str, Any]) -> list[Path]:
        return manager.import_roots(visible_projects(user))

    def describe_project(project: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
        sims = manager.db.list_simulations(project["uid"])
        counts: dict[str, int] = {}
        for sim in sims:
            counts[sim["status"]] = counts.get(sim["status"], 0) + 1
        return {**{k: project[k] for k in ("uid", "num", "title", "description", "owner", "members", "created_at",
                                           "updated_at", "dir")},
                "num_simulations": len(sims), "status_counts": counts, "can_manage": can_manage(user, project)}

    def molstar_urls() -> dict[str, Any]:
        if (config.molstar_dir / "molstar.js").is_file():
            return {"js": "/viewer-assets/molstar.js", "css": "/viewer-assets/molstar.css", "local": True}
        cdn = f"https://cdn.jsdelivr.net/npm/molstar@{MOLSTAR_VERSION}/build/viewer"
        return {"js": f"{cdn}/molstar.js", "css": f"{cdn}/molstar.css", "local": False}

    def three_urls() -> dict[str, Any]:
        """The 3D library of the scene editor, when `nanoflipper fetch-viewer` installed it."""
        base = "/viewer-assets/three"
        return {"module": f"{base}/three.module.js", "orbit": f"{base}/OrbitControls.js", "transform": f"{base}/TransformControls.js",
                "local": (config.molstar_dir / "three" / "three.module.js").is_file()}

    def lanes_info(user: dict[str, Any]) -> list[dict[str, Any]]:
        load = manager.lane_load()
        out = []
        for i, lane in enumerate(config.lanes):
            info = {**lane.summary(), **load[lane.name], "default": i == 0}
            if is_admin(user):  # how the lane reaches its machine is the administrators' business
                info.update(ssh=lane.ssh, registry=lane.registry, setup=lane.setup, gmx=lane.gmx, mdrun_flags=lane.mdrun_flags)
            out.append(info)
        return out

    # ---------------------------------------------------------------- info
    @app.get("/api/info")
    def info(request: Request) -> dict[str, Any]:
        user = current_user(request)
        return {"version": __version__, "auth": auth.mode, "user": public(user), "lanes": lanes_info(user),
                "molstar": molstar_urls(), "three": three_urls(), "public_url": config.public_url,
                "quotas": {"max_running_per_user": config.max_running_per_user},
                "cryoplug_url": config.auth.cryoplug_login_url, "projects_root": str(manager.projects_root)}

    @app.get("/api/me")
    def me(request: Request) -> dict[str, Any]:
        return public(current_user(request))

    # ------------------------------------------------------------ projects
    @app.get("/api/projects")
    def list_projects(request: Request) -> list[dict[str, Any]]:
        user = current_user(request)
        return [describe_project(p, user) for p in visible_projects(user)]

    @app.post("/api/projects")
    def create_project(request: Request, body: dict = Body(...)) -> dict[str, Any]:
        user = current_user(request)
        project = manager.create_project(body.get("title"), body.get("description", ""), owner=user.get("username") or "")
        audit(request, "create_project", project["uid"], project["title"])
        return describe_project(project, user)

    @app.get("/api/projects/{puid}")
    def get_project(request: Request, puid: str) -> dict[str, Any]:
        project = project_for(request, puid)
        sims = [manager.describe(sim, detail=False) for sim in manager.db.list_simulations(puid)]
        return {**describe_project(project, current_user(request)), "simulations": sims}

    @app.patch("/api/projects/{puid}")
    def update_project(request: Request, puid: str, body: dict = Body(...)) -> dict[str, Any]:
        project_for(request, puid, manage=True)
        unknown = set(body) - {"title", "description", "members"}
        if unknown:
            raise HTTPException(400, f"Unknown field(s): {', '.join(sorted(unknown))}")
        project = manager.update_project(puid, **body)
        audit(request, "update_project", puid, ", ".join(sorted(body)))
        return describe_project(project, current_user(request))

    @app.delete("/api/projects/{puid}")
    def delete_project(request: Request, puid: str) -> dict[str, Any]:
        project_for(request, puid, manage=True)
        result = manager.delete_project(puid)
        audit(request, "delete_project", puid)
        return result

    # -------------------------------------------------------- input folders
    @app.get("/api/fs")
    def browse(request: Request, path: str = "") -> dict[str, Any]:
        """Folders of GROMACS inputs the person may import from."""
        listing = manager.browse(path, roots_for(current_user(request)))
        if path and not (listing.get("detected") or {}).get("steps"):
            # no input here: where the inputs are below, to go there in one click (an unpacked archive, a project)
            listing["inputs"] = manager.find_inputs(Path(listing["path"]))[:5]
        return listing

    @app.post("/api/projects/{puid}/uploads")
    async def upload_archive(request: Request, puid: str, name: str) -> dict[str, Any]:
        """Receive an archive of GROMACS inputs (a CHARMM-GUI .tgz…) as the body of the request and unpack it in
        the project. Answers where its inputs are, ready for a new simulation."""
        project_for(request, puid)
        if not name.lower().endswith(ARCHIVE_SUFFIXES):
            raise HTTPException(400, f"An archive is a {', '.join(ARCHIVE_SUFFIXES)} file")
        limit = config.max_import_bytes
        too_large = HTTPException(413, f"Larger than {limit / 1024**3:.0f} GB ([server] max_import_gb): upload the inputs only")
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > limit:
            raise too_large
        incoming = manager.incoming_file(puid)
        received = 0
        try:
            with open(incoming, "wb") as out:
                async for chunk in request.stream():
                    received += len(chunk)
                    if received > limit:
                        raise too_large
                    await run_in_threadpool(out.write, chunk)
            if not received:
                raise HTTPException(400, "The archive is empty")
            result = await run_in_threadpool(manager.import_archive, puid, name, incoming)
        finally:
            incoming.unlink(missing_ok=True)
        audit(request, "upload_archive", puid, f"{name}: {result['files']} files")
        return result

    # -------------------------------------------------------------- builds
    @app.get("/api/builders")
    def builders(request: Request) -> list[dict[str, Any]]:
        """The builders of systems, each with the fields of its recipe."""
        current_user(request)
        return [maker.describe(config.builder) for maker in buildermod.BUILDERS.values()]

    @app.get("/api/builders/{name}/lipids")
    def builder_lipids(request: Request, name: str) -> dict[str, Any]:
        """The lipids a builder places, each with what it is: full name, head group, chains, net charge, area per
        lipid where the tool gives one, and whether its parameters are experimental. ``source`` names the table of
        the tool they come from."""
        current_user(request)
        if name == "all_atom_scene":
            return lipidmod.amber_catalog(config.builder)
        if name == "martini_membrane":
            return lipidmod.martini_catalog(config.builder.martini_dir, buildermod.MARTINI_FILES[1])
        raise HTTPException(404, f"The builder {name} places no lipid")

    @app.get("/api/builders/{name}/membranes")
    def builder_membranes(request: Request, name: str) -> dict[str, Any]:
        """The known membranes a builder can place: for each, the composition that was measured with the article it
        was read in, the lipids of the model for each leaflet with what each stands for, and what the model replaces
        or leaves out. ``not_offered``: the membranes that are not there, and why."""
        current_user(request)
        maker = buildermod.BUILDERS.get(name)
        if maker is None or name not in ("all_atom_scene", "martini_membrane"):
            raise HTTPException(404, f"The builder {name} places no membrane")
        allowed = lipidmod.amber_allowed(config.builder) if name == "all_atom_scene" else maker.lipids(config.builder)
        return {"membranes": membranemod.for_builder(name, allowed), "not_offered": membranemod.not_offered()}

    @app.post("/api/builders/{name}/check")
    def check_build(request: Request, name: str, body: dict = Body(...)) -> dict[str, Any]:
        """What a build would be, without creating anything: the recipe as the builder reads it (defaults filled in,
        a known membrane turned into its lipids), its stages, what was measured of the molecules, and ``advice``:
        what to know before launching, each {level: warning or note, text}. A recipe the builder refuses answers 400
        with the reason, as the creation of the build would."""
        user = current_user(request)
        unknown = set(body) - {"recipe", "structure", "structure_path", "structures"}
        if unknown:
            raise HTTPException(400, f"Unknown field(s): {', '.join(sorted(unknown))}")
        return manager.check_build(builder=name, recipe=body.get("recipe") or {}, roots=roots_for(user),
                                   structure=body.get("structure"), structure_path=body.get("structure_path"),
                                   given=body.get("structures"))

    @app.get("/api/builders/{name}/tools")
    def builder_tools(request: Request, name: str, lane: str = "") -> dict[str, Any]:
        """Whether the programs a builder runs are on the machine of a lane (the first lane when none is named): asked
        of the machine, as a build job would find them. ``missing`` lists the commands that are not there, each tool
        comes with what to do about it."""
        current_user(request)
        return manager.builder_tools(name, lane)

    @app.post("/api/builders/inspect")
    def inspect_structure(request: Request, body: dict = Body(...)) -> dict[str, Any]:
        """What a builder would keep of a PDB file: chains, residues, size, and what is left out. The file is given as
        ``structure`` (its text), ``structure_path`` (a file of the server) or ``source`` and ``id`` (an entry of the
        PDB, ``rcsb``, or of OPM, ``opm``). With ``scene``, the answer is the molecule as an all-atom scene places it:
        its middle, its disulfide bridges, where its chains are cut, and its text. ``caps`` closes the ends missing
        residues left open (ACE, NME); ``ph`` names the residues by the state PROPKA gives them at that pH."""
        user = current_user(request)
        unknown = set(body) - {"structure", "structure_path", "source", "id", "scene", "caps", "ph"}
        if unknown:
            raise HTTPException(400, f"Unknown field(s): {', '.join(sorted(unknown))}")
        given = {"text": body.get("structure"), "path": body.get("structure_path"), "source": body.get("source"), "id": body.get("id")}
        given = {key: value for key, value in given.items() if value}
        if body.get("caps") is not None:
            given["caps"] = body["caps"]
        if body.get("ph") is not None:
            given["ph"] = body["ph"]
        return manager.inspect_structure(given, roots_for(user), scene=bool(body.get("scene")))

    @app.post("/api/projects/{puid}/builds")
    def create_build(request: Request, puid: str, body: dict = Body(...)) -> dict[str, Any]:
        """Build a system from a recipe. The build is a job: once completed, its folder ``system`` holds the
        GROMACS inputs a simulation is created from. A scene takes its structures by name in ``structures``: each the
        text of a PDB file, or {path} of a file of the server, or {source, id} of a public database."""
        project_for(request, puid)
        user = current_user(request)
        unknown = set(body) - {"builder", "title", "recipe", "structure", "structure_path", "structures", "lane", "resources", "queue"}
        if unknown:
            raise HTTPException(400, f"Unknown field(s): {', '.join(sorted(unknown))}")
        sim = manager.create_build(puid, builder=body.get("builder"), title=body.get("title"), recipe=body.get("recipe") or {},
                                   roots=roots_for(user), structure=body.get("structure"), structure_path=body.get("structure_path"),
                                   given=body.get("structures"), lane=body.get("lane"), resources=body.get("resources"),
                                   created_by=user.get("username") or "")
        audit(request, "create_build", f"{puid}/{sim['uid']}", f"{sim['title']} ({sim['spec']['builder']})")
        if body.get("queue"):
            sim = manager.queue(puid, sim["uid"])
            audit(request, "queue_simulation", f"{puid}/{sim['uid']}", sim["lane"])
            scheduler.wake()
        return manager.describe(sim)

    # --------------------------------------------------------- simulations
    @app.get("/api/mdrun-settings")
    def mdrun_settings(request: Request, lane: str = "", num_gpus: int | None = None, num_cpus: int | None = None) -> list[dict[str, Any]]:
        """The settings of mdrun a simulation may be created with on a lane, for these resources: what runs on the
        GPU and how the CPU threads are shared, each with what it is for. The first, with an empty name, leaves the
        flags of the lane. Give the name of another as ``mdrun`` when creating the simulation; a benchmark measures
        which one is fastest for a system."""
        current_user(request)
        resources = {key: value for key, value in (("num_gpus", num_gpus), ("num_cpus", num_cpus)) if value is not None}
        return manager.mdrun_settings(lane or None, resources)

    @app.post("/api/projects/{puid}/simulations")
    def create_simulation(request: Request, puid: str, body: dict = Body(...)) -> dict[str, Any]:
        project_for(request, puid)
        user = current_user(request)
        unknown = set(body) - {"title", "input_dir", "structure", "topology", "index", "steps", "maxwarn", "lane",
                               "resources", "queue", "nsteps", "mdrun"}
        if unknown:
            raise HTTPException(400, f"Unknown field(s): {', '.join(sorted(unknown))}")
        sim = manager.create_simulation(
            puid, title=body.get("title"), input_dir=body.get("input_dir"), roots=roots_for(user),
            structure=body.get("structure") or "", topology=body.get("topology") or "", index=body.get("index"),
            steps=body.get("steps"), maxwarn=body.get("maxwarn", 0), lane=body.get("lane"),
            resources=body.get("resources"), created_by=user.get("username") or "", nsteps=body.get("nsteps"),
            mdrun=body.get("mdrun"))
        audit(request, "create_simulation", f"{puid}/{sim['uid']}", f"{sim['title']} from {sim['spec']['imported_from']}")
        if body.get("queue"):
            sim = manager.queue(puid, sim["uid"])
            audit(request, "queue_simulation", f"{puid}/{sim['uid']}", sim["lane"])
            scheduler.wake()
        return manager.describe(sim)

    @app.get("/api/projects/{puid}/simulations/{suid}")
    def get_simulation(request: Request, puid: str, suid: str) -> dict[str, Any]:
        project_for(request, puid)
        return manager.describe(manager.simulation(puid, suid))

    @app.post("/api/projects/{puid}/simulations/{suid}/queue")
    def queue_simulation(request: Request, puid: str, suid: str) -> dict[str, Any]:
        project_for(request, puid)
        sim = manager.queue(puid, suid)
        audit(request, "queue_simulation", f"{puid}/{suid}", sim["lane"])
        scheduler.wake()
        return manager.describe(sim)

    @app.post("/api/projects/{puid}/simulations/{suid}/extend")
    def extend_simulation(request: Request, puid: str, suid: str, body: dict = Body(...)) -> dict[str, Any]:
        """Run the last step of a completed simulation ``time_ns`` longer."""
        project_for(request, puid)
        sim = manager.extend(puid, suid, body.get("time_ns"))
        audit(request, "extend_simulation", f"{puid}/{suid}", f"+{body.get('time_ns')} ns")
        scheduler.wake()
        return manager.describe(sim)

    @app.post("/api/projects/{puid}/simulations/{suid}/analyses")
    def create_analysis(request: Request, puid: str, suid: str, body: dict = Body(default={})) -> dict[str, Any]:
        """Analyse a step of a simulation with the GROMACS tools: a job without GPU. Its results are curves (RMSD,
        fluctuations, radius of gyration, density across the bilayer, area per lipid) and a film for the 3D viewer."""
        project_for(request, puid)
        user = current_user(request)
        unknown = set(body) - {"step", "title", "lane", "resources", "queue"}
        if unknown:
            raise HTTPException(400, f"Unknown field(s): {', '.join(sorted(unknown))}")
        sim = manager.create_analysis(puid, suid, step=body.get("step"), title=body.get("title"), lane=body.get("lane"),
                                      resources=body.get("resources"), created_by=user.get("username") or "")
        audit(request, "create_analysis", f"{puid}/{sim['uid']}", f"{sim['title']}")
        if body.get("queue", True):
            sim = manager.queue(puid, sim["uid"])
            audit(request, "queue_simulation", f"{puid}/{sim['uid']}", sim["lane"])
            scheduler.wake()
        return manager.describe(sim)

    @app.post("/api/projects/{puid}/simulations/{suid}/replicas")
    def create_replicas(request: Request, puid: str, suid: str, body: dict = Body(default={})) -> dict[str, Any]:
        """Repeat a simulation: ``count`` new simulations from its inputs, each drawing its own velocities."""
        project_for(request, puid)
        user = current_user(request)
        unknown = set(body) - {"count", "lane", "resources", "queue"}
        if unknown:
            raise HTTPException(400, f"Unknown field(s): {', '.join(sorted(unknown))}")
        made = manager.create_replicas(puid, suid, count=body.get("count", 1), lane=body.get("lane"),
                                       resources=body.get("resources"), created_by=user.get("username") or "")
        sims = made["simulations"]
        audit(request, "create_replicas", f"{puid}/{suid}", ", ".join(sim["uid"] for sim in sims))
        if body.get("queue"):
            sims = [manager.queue(puid, sim["uid"]) for sim in sims]
            for sim in sims:
                audit(request, "queue_simulation", f"{puid}/{sim['uid']}", sim["lane"])
            scheduler.wake()
        return {"simulations": [manager.describe(sim, detail=False) for sim in sims], "notes": made["notes"]}

    @app.post("/api/projects/{puid}/simulations/{suid}/benchmarks")
    def create_benchmark(request: Request, puid: str, suid: str, body: dict = Body(default={})) -> dict[str, Any]:
        """Measure how fast a step of a simulation runs under several settings of mdrun, on the lane it runs on:
        a job of a few minutes with the CPU threads and the GPU of the simulation."""
        project_for(request, puid)
        user = current_user(request)
        unknown = set(body) - {"step", "seconds", "lane", "resources", "queue"}
        if unknown:
            raise HTTPException(400, f"Unknown field(s): {', '.join(sorted(unknown))}")
        sim = manager.create_benchmark(puid, suid, step=body.get("step"), seconds=body.get("seconds"), lane=body.get("lane"),
                                       resources=body.get("resources"), created_by=user.get("username") or "")
        audit(request, "create_benchmark", f"{puid}/{sim['uid']}", sim["title"])
        if body.get("queue", True):
            sim = manager.queue(puid, sim["uid"])
            audit(request, "queue_simulation", f"{puid}/{sim['uid']}", sim["lane"])
            scheduler.wake()
        return manager.describe(sim)

    @app.get("/api/projects/{puid}/simulations/{suid}/benchmark")
    def benchmark_results(request: Request, puid: str, suid: str) -> dict[str, Any]:
        """What a benchmark measured: nanoseconds per day of each setting, the best one, what its simulation uses."""
        project_for(request, puid)
        return manager.benchmark_results(puid, suid)

    @app.post("/api/projects/{puid}/simulations/{suid}/apply")
    def apply_benchmark(request: Request, puid: str, suid: str, body: dict = Body(...)) -> dict[str, Any]:
        """Keep a setting of a benchmark for its simulation (and its replicas on the same lane, with ``family``)."""
        project_for(request, puid)
        unknown = set(body) - {"variant", "family"}
        if unknown:
            raise HTTPException(400, f"Unknown field(s): {', '.join(sorted(unknown))}")
        done = manager.apply_benchmark(puid, suid, body.get("variant"), body.get("family", False))
        audit(request, "apply_benchmark", f"{puid}/{suid}", f"{body.get('variant')} to {', '.join(done['applied_to'])}")
        return done

    @app.get("/api/projects/{puid}/simulations/{suid}/family")
    def family_results(request: Request, puid: str, suid: str) -> dict[str, Any]:
        """A simulation and its replicas compared: state of each, curves of their analyses on one axis, and the mean
        and spread of each number between the replicas."""
        project_for(request, puid)
        return manager.family_results(puid, suid)

    @app.get("/api/projects/{puid}/simulations/{suid}/results")
    def analysis_results(request: Request, puid: str, suid: str) -> dict[str, Any]:
        """What an analysis found: curves ready to draw and the numbers that sum them up."""
        project_for(request, puid)
        return manager.analysis_results(puid, suid)

    @app.post("/api/projects/{puid}/simulations/{suid}/kill")
    def kill_simulation(request: Request, puid: str, suid: str) -> dict[str, Any]:
        project_for(request, puid)
        sim = manager.kill(puid, suid)
        audit(request, "kill_simulation", f"{puid}/{suid}")
        scheduler.wake()
        return manager.describe(sim)

    @app.delete("/api/projects/{puid}/simulations/{suid}")
    def delete_simulation(request: Request, puid: str, suid: str) -> dict[str, Any]:
        project_for(request, puid)
        result = manager.delete_simulation(puid, suid)
        audit(request, "delete_simulation", f"{puid}/{suid}")
        return result

    @app.get("/api/projects/{puid}/simulations/{suid}/log")
    def simulation_log(request: Request, puid: str, suid: str, max_bytes: int = 60_000) -> dict[str, Any]:
        project_for(request, puid)
        return manager.log_tail(puid, suid, max(1000, min(max_bytes, 2_000_000)))

    @app.get("/api/projects/{puid}/simulations/{suid}/structure")
    def simulation_structure(request: Request, puid: str, suid: str, path: str, water: bool = True) -> Response:
        """A structure of the run folder for the 3D view, with or without its water."""
        project_for(request, puid)
        target = manager.run_file(puid, suid, path)
        suffix = target.suffix.lower()
        if suffix not in (".gro", ".pdb"):
            raise HTTPException(400, "The 3D view shows .gro and .pdb files")
        if target.stat().st_size > MAX_STRUCTURE_BYTES:
            raise HTTPException(413, f"{target.name} is larger than {MAX_STRUCTURE_BYTES // 1024**2} MB: download it instead")
        text = target.read_text(errors="replace")
        if not water:
            text = gmxfiles.without_water(text, suffix)
        return Response(text, media_type="text/plain; charset=utf-8", headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/api/projects/{puid}/simulations/{suid}/view")
    def simulation_view(request: Request, puid: str, suid: str) -> dict[str, Any]:
        """What the 3D view can show: structures, films of the steps, live film, topology (bonds and charges)."""
        project_for(request, puid)
        return manager.view_info(puid, suid)

    @app.get("/api/projects/{puid}/simulations/{suid}/view/topology")
    def simulation_view_topology(request: Request, puid: str, suid: str, water: bool = True) -> Response:
        """The topology of the system reduced to its molecules, atoms and bonds, in the GROMACS format Mol* reads."""
        project_for(request, puid)
        return Response(manager.view_topology(puid, suid, water), media_type="text/plain; charset=utf-8",
                        headers={"Cache-Control": "private, max-age=60"})

    @app.get("/api/projects/{puid}/simulations/{suid}/view/frame")
    def simulation_view_frame(request: Request, puid: str, suid: str, path: str, water: bool = True) -> Response:
        """A .gro file of the run as one frame of a DCD file, to read beside the topology."""
        project_for(request, puid)
        return Response(manager.view_frame(puid, suid, path, water), media_type="application/octet-stream",
                        headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/api/projects/{puid}/simulations/{suid}/energies")
    def simulation_energies(request: Request, puid: str, suid: str, step: str, terms: str = "") -> dict[str, Any]:
        """Energy terms of a step over time (``terms``: names separated by commas; all of them when empty)."""
        project_for(request, puid)
        wanted = [name.strip() for name in terms.split(",") if name.strip()] or None
        return manager.step_energies(puid, suid, step, wanted)

    @app.get("/api/projects/{puid}/simulations/{suid}/files")
    def simulation_files(request: Request, puid: str, suid: str) -> list[dict[str, Any]]:
        project_for(request, puid)
        return manager.list_files(puid, suid)

    @app.get("/api/projects/{puid}/archive")
    def project_archive(request: Request, puid: str) -> StreamingResponse:
        """The whole project as a zip file: every run folder without trajectories and checkpoints, and project.json,
        which tells what each simulation is (recipe of a build, steps, replicas, what an analysis read)."""
        project_for(request, puid)
        files, manifest = manager.project_archive(puid)
        audit(request, "export_project", puid, f"{len(files)} files")
        return StreamingResponse(zip_stream(files, [(f"{puid}/project.json", manifest)]), media_type="application/zip",
                                 headers={"Content-Disposition": f'attachment; filename="{puid}.zip"'})

    @app.get("/api/projects/{puid}/simulations/{suid}/archive")
    def simulation_archive(request: Request, puid: str, suid: str, trajectories: bool = False) -> StreamingResponse:
        """The run folder as a zip file; the trajectories and checkpoints only when asked for."""
        project_for(request, puid)
        files = manager.archive_files(puid, suid, trajectories)
        if not files:
            raise HTTPException(404, "Nothing to download in this run folder")
        return StreamingResponse(zip_stream(files), media_type="application/zip",
                                 headers={"Content-Disposition": f'attachment; filename="{puid}-{suid}.zip"'})

    @app.get("/api/projects/{puid}/simulations/{suid}/file")
    def simulation_file(request: Request, puid: str, suid: str, path: str, download: bool = False) -> FileResponse:
        project_for(request, puid)
        target = manager.run_file(puid, suid, path)
        if download or target.suffix.lower() not in TEXT_SUFFIXES:
            return FileResponse(target, filename=target.name, media_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        return FileResponse(target, media_type="text/plain; charset=utf-8")  # never as a page: uploads cannot script

    # ----------------------------------------------------- lanes and queue
    @app.get("/api/lanes")
    def lanes(request: Request) -> list[dict[str, Any]]:
        return lanes_info(current_user(request))

    def lane_named(name: str):
        lane = manager.lanes.get(name)
        if lane is None:
            raise HTTPException(404, f"Lane {name} not found")
        return lane

    @app.post("/api/lanes/{name}/test")
    def test_lane(request: Request, name: str) -> dict[str, Any]:
        require_admin(request)
        return lane_named(name).test()

    @app.get("/api/lanes/{name}/overview")
    def lane_overview(request: Request, name: str) -> dict[str, Any]:
        """What the machine of a lane says: its Slurm (partitions, queue of everybody) and its graphics cards."""
        current_user(request)
        lane = lane_named(name)
        return {**lane.overview(), "gpus": lane.gpu_status()}

    @app.get("/api/queue")
    def queue(request: Request) -> list[dict[str, Any]]:
        """What waits and runs on the lanes: everybody sees the load, the details stay with the project's people."""
        user = current_user(request)
        projects = {p["uid"]: p for p in manager.db.list_projects()}
        out = []
        for sim in manager.db.list_simulations(statuses=("queued", *ACTIVE)):
            project = projects.get(sim["project_uid"])
            mine = project is not None and can_access(user, project)
            entry = {k: sim.get(k) for k in ("status", "lane", "created_by", "queued_at", "started_at", "gpus")}
            entry["num_gpus"] = (sim.get("resources") or {}).get("num_gpus", 0)
            if mine:
                entry.update(project_uid=sim["project_uid"], uid=sim["uid"], title=sim["title"], message=sim["message"],
                             project_title=project["title"])
            out.append(entry)
        return out

    @app.get("/api/audit")
    def audit_log(request: Request, limit: int = 200) -> list[dict[str, Any]]:
        require_admin(request)
        return manager.db.list_audit(limit)

    # ------------------------------------------------------ for AI agents
    from nanoflipper.agent import http as agent_http

    agent_http.install(app)

    # ------------------------------------------------------- static files
    # always served: the libraries may be installed while the server runs (nanoflipper start fetches them when missing)
    try:
        config.molstar_dir.mkdir(parents=True, exist_ok=True)
        app.mount("/viewer-assets", StaticFiles(directory=str(config.molstar_dir)), name="viewer-assets")
    except OSError:
        pass
    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")
    return app
