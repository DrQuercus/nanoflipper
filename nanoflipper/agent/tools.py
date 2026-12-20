"""The tools an AI agent calls to drive nanoflipper, offered by the MCP server (:mod:`nanoflipper.agent.mcp`).

Each tool is a function of a client of the REST API and of its arguments, answering compact text written for
language models: one line per simulation, the numbers with their units, and what can be done next. Arguments are
read leniently ("P1", "p1" or "1"; numbers and booleans given as text), and a mistake is answered with the valid
choices, so that the agent corrects itself.

Everything goes through the REST API with the rights of the agent's credential: the server checks them as for a
person. Nothing can be deleted and no command can be run from here.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from nanoflipper.agent.client import AgentError, ApiError

ACTIVE = ("queued", "launched", "running")
DONE = ("completed", "failed", "killed")
SKILLS_DIR = Path(__file__).resolve().parent / "skills"
TEXT_SUFFIXES = (".mdp", ".top", ".itp", ".ndx", ".log", ".sh", ".tsv", ".txt", ".gro", ".pdb", ".str", ".prm", ".orig")
DEFAULT_TERMS = ("Temperature", "Pressure", "Potential", "Density", "Box-X", "Box-Y", "Box-Z")


class ToolError(AgentError):
    """A mistake in the call: the message says how to put it right."""


@dataclass
class Reply:
    text: str
    error: bool = False


@dataclass
class Tool:
    name: str
    title: str
    description: str
    properties: dict[str, dict[str, Any]]
    required: list[str]
    run: Callable[[Any, "Args"], Any]
    read_only: bool = True
    destructive: bool = False

    def definition(self) -> dict[str, Any]:
        return {"name": self.name, "title": self.title, "description": self.description,
                "inputSchema": {"type": "object", "properties": self.properties, "required": self.required,
                                "additionalProperties": False},
                "annotations": {"title": self.title, "readOnlyHint": self.read_only,
                                "destructiveHint": self.destructive, "idempotentHint": self.read_only,
                                "openWorldHint": False}}


TOOLS: dict[str, Tool] = {}


def tool(name: str, title: str, description: str, properties: dict[str, dict[str, Any]] | None = None,
         required: list[str] | None = None, read_only: bool = True, destructive: bool = False) -> Callable:
    def register(fn: Callable) -> Callable:
        TOOLS[name] = Tool(name, title, " ".join(description.split()), properties or {}, required or [], fn, read_only, destructive)
        return fn
    return register


def _string(description: str) -> dict[str, Any]:
    return {"type": "string", "description": description}


def _integer(description: str) -> dict[str, Any]:
    return {"type": "integer", "description": description}


def _number(description: str) -> dict[str, Any]:
    return {"type": "number", "description": description}


def _boolean(description: str) -> dict[str, Any]:
    return {"type": "boolean", "description": description}


def _strings(description: str) -> dict[str, Any]:
    return {"type": "array", "items": {"type": "string"}, "description": description}


PROJECT = _string("Project id, e.g. P1")
SIMULATION = _string("Simulation id, e.g. S3 (or P1/S3, which also gives the project)")


class Args:
    """The arguments of a call, read leniently; the ones a tool did not read are reported as ignored."""

    def __init__(self, raw: dict[str, Any] | None = None, progress: Callable[[float, float | None, str], None] | None = None,
                 cancelled: Callable[[], bool] | None = None):
        self.raw = raw or {}
        self.used: set[str] = set()
        self._progress, self._cancelled = progress, cancelled

    def _get(self, name: str) -> Any:
        self.used.add(name)
        return self.raw.get(name)

    def given(self, name: str) -> bool:
        return self.raw.get(name) not in (None, "")

    def str(self, name: str, default: str = "") -> str:
        value = self._get(name)
        return default if value is None else str(value).strip()

    def need(self, name: str) -> str:
        value = self.str(name)
        if not value:
            raise ToolError(f"Give '{name}'")
        return value

    def number(self, name: str, default: float | None = None, lo: float | None = None, hi: float | None = None) -> float | None:
        value = self._get(name)
        if value is None or value == "":
            return default
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ToolError(f"'{name}' must be a number, not {value!r}") from None
        if isinstance(value, bool) or (lo is not None and number < lo) or (hi is not None and number > hi):
            raise ToolError(f"'{name}' must be between {lo} and {hi}")
        return number

    def int(self, name: str, default: int | None = None, lo: int | None = None, hi: int | None = None) -> int | None:
        number = self.number(name, default, lo, hi)
        if number is None:
            return None
        if number != int(number):
            raise ToolError(f"'{name}' must be a whole number")
        return int(number)

    def bool(self, name: str, default: bool = False) -> bool:
        value = self._get(name)
        if value is None or value == "":
            return default
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("true", "yes", "1", "on"):
            return True
        if text in ("false", "no", "0", "off"):
            return False
        raise ToolError(f"'{name}' must be true or false")

    def list(self, name: str) -> list[str]:
        value = self._get(name)
        if value is None or value == "":
            return []
        if isinstance(value, (list, tuple)):
            return [str(v).strip() for v in value if str(v).strip()]
        return [part for part in re.split(r"[,\s]+", str(value).strip()) if part]

    def progress(self, done: float, total: float | None = None, message: str = "") -> None:
        if self._progress:
            self._progress(done, total, message)

    def cancelled(self) -> bool:
        return bool(self._cancelled and self._cancelled())


# -------------------------------------------------------------------- helpers
def project_uid(value: str) -> str:
    match = re.fullmatch(r"[Pp]?(\d+)", value.strip())
    if not match:
        raise ToolError(f"{value!r} is not a project id (like P1): list_projects gives them")
    return f"P{match.group(1)}"


def simulation_ref(args: Args) -> tuple[str, str]:
    """(project, simulation) from 'simulation' given as S3 or P1/S3, and 'project'."""
    text = args.need("simulation")
    match = re.fullmatch(r"(?:[Pp]?(\d+)\s*/\s*)?[Ss]?(\d+)", text)
    if not match:
        raise ToolError(f"{text!r} is not a simulation id (like S3 or P1/S3)")
    project = f"P{match.group(1)}" if match.group(1) else project_uid(args.need("project"))
    args.used.add("project")
    return project, f"S{match.group(2)}"


def sim_path(project: str, simulation: str) -> str:
    return f"/api/projects/{project}/simulations/{simulation}"


def when(ts: Any) -> str:
    return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M") if ts else ""


def duration(seconds: Any) -> str:
    seconds = max(0, round(float(seconds)))
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min"
    if seconds < 86400:
        return f"{seconds // 3600} h {seconds % 3600 // 60:02d} min"
    return f"{seconds // 86400} d {seconds % 86400 // 3600} h"


def size(n: Any) -> str:
    n = float(n)
    for unit in ("B", "kB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def sim_time(ps: Any) -> str:
    ps = float(ps)
    if ps >= 1e6:
        return f"{ps / 1e6:g} µs"
    if ps >= 1e3:
        return f"{ps / 1e3:g} ns"
    return f"{ps:g} ps"


def num(value: Any) -> str:
    return "–" if value is None else f"{float(value):.6g}"


def step_text(step: dict[str, Any]) -> str:
    if step.get("kind") in ("build", "analysis", "benchmark"):
        return step.get("title") or "stage"
    if step.get("kind") == "minimization":
        return f"minimization ({step.get('integrator')}), up to {step.get('nsteps')} steps"
    length = sim_time(step["time_ps"]) if step.get("time_ps") else f"{step.get('nsteps')} steps"
    return f"{length} of molecular dynamics (time step {float(step.get('dt_ps') or 0) * 1000:g} fs)"


def progress_text(sim: dict[str, Any]) -> str:
    now = sim.get("current") or {}
    parts = [f"{sim.get('progress', 0) * 100:.0f} % of the whole simulation"]
    if now.get("step"):
        parts.append(f"{now['step']} at {now.get('fraction', 0) * 100:.0f} %")
    if now.get("ns_per_day"):
        parts.append(f"{now['ns_per_day']:g} ns/day")
    if now.get("eta_seconds") is not None:
        parts.append(f"about {duration(now['eta_seconds'])} left")
    return ", ".join(parts)


def sim_line(sim: dict[str, Any]) -> str:
    steps = sim.get("steps") or []
    done = sum(1 for s in steps if s.get("state") == "completed")
    line = f"{sim['project_uid']}/{sim['uid']}  {sim['status']:<9}  {done}/{len(steps)} steps  lane {sim.get('lane')}  \"{sim.get('title')}\""
    if sim["status"] in ("launched", "running"):
        line += f"  [{progress_text(sim)}]"
    elif sim.get("message") and sim["status"] != "completed":
        line += f"  [{sim['message']}]"
    return line


# ---------------------------------------------------------------------- tools
@tool("server_status", "Server status",
      """What this nanoflipper server offers: who you act as, the lanes (machines) with their load and limits, the quota
      per person and what waits or runs. Call it first.""")
def server_status(client: Any, args: Args) -> str:
    info = client.request("GET", "/api/info")
    queue = client.request("GET", "/api/queue")
    user = info.get("user") or {}
    who = user.get("full_name") or user.get("username") or "the local owner (no login on this server)"
    lines = [f"nanoflipper {info['version']}. You act as {who}{' (administrator)' if user.get('role') == 'admin' else ''}.",
             f"Simulations are stored under {info['projects_root']}.", "Lanes:"]
    for lane in info["lanes"]:
        where = f"Slurm on {lane['machine'] or 'the server'}, partition {lane['partition'] or 'default'}, time limit {lane['time_limit']}" \
            if lane["type"] == "slurm" else "on the server itself"
        lines.append(f"  {lane['name']}{' (default)' if lane.get('default') else ''}: {where}; runs {lane['running']} of "
                     f"{lane['max_jobs']} simulations, {lane['queued']} queued; {lane['cpus']} CPU threads by default")
    quota = info["quotas"]["max_running_per_user"]
    lines.append(f"Quota: {quota} simulation{'s' if quota != 1 else ''} running per person." if quota else "No quota per person.")
    if queue:
        lines.append(f"{len(queue)} simulation{'s' if len(queue) != 1 else ''} waiting or running:")
        for entry in queue[:30]:
            what = f"{entry['project_uid']}/{entry['uid']} \"{entry['title']}\"" if entry.get("uid") else "a simulation of someone else"
            lines.append(f"  {entry['status']:<9} {what} on {entry['lane']} ({entry.get('created_by') or 'local'})")
    else:
        lines.append("Nothing waits or runs.")
    return "\n".join(lines)


@tool("list_projects", "List projects", "The projects you work in, with the number of simulations of each by status.")
def list_projects(client: Any, args: Args) -> str:
    projects = client.request("GET", "/api/projects")
    if not projects:
        return "No project yet. create_project makes one."
    lines = []
    for p in projects:
        counts = ", ".join(f"{n} {status}" for status, n in sorted(p["status_counts"].items())) or "no simulation"
        lines.append(f"{p['uid']}  \"{p['title']}\"  owner {p['owner'] or 'local'}  ({counts})")
    return "\n".join(lines)


@tool("get_project", "Get a project", "A project and its simulations, one line each (status, steps done, lane, title).",
      {"project": PROJECT}, ["project"])
def get_project(client: Any, args: Args) -> str:
    p = client.request("GET", f"/api/projects/{project_uid(args.need('project'))}")
    lines = [f"{p['uid']} \"{p['title']}\" — owner {p['owner'] or 'local'}"
             + (f", shared with {', '.join(p['members'])}" if p.get("members") else ""),
             f"Folder: {p['dir']}"]
    if p.get("description"):
        lines.append(f"Description: {p['description']}")
    sims = p.get("simulations") or []
    lines.append(f"{len(sims)} simulation{'s' if len(sims) != 1 else ''}:" if sims else "No simulation yet: browse_inputs, then create_simulation.")
    lines += ["  " + sim_line(sim) for sim in sims]
    return "\n".join(lines)


@tool("create_project", "Create a project", "Create a project (a folder of simulations). Only when the person asks for one.",
      {"title": _string("Title of the project"), "description": _string("What the project is about")}, ["title"], read_only=False)
def create_project(client: Any, args: Args) -> str:
    p = client.request("POST", "/api/projects", body={"title": args.need("title"), "description": args.str("description")})
    return f"Created project {p['uid']} \"{p['title']}\" in {p['dir']}."


@tool("browse_inputs", "Browse input folders",
      """Look for GROMACS inputs on the server. Without a path: the folders you may import from. With a path: its
      sub-folders and files, and what was recognized there (starting structure, topology, index, steps, the -maxwarn
      a CHARMM-GUI README uses), or where inputs are below.""",
      {"path": _string("Absolute path of a folder on the server; leave it out to list the allowed folders")})
def browse_inputs(client: Any, args: Args) -> str:
    path = args.str("path")
    listing = client.request("GET", "/api/fs", params={"path": path})
    if not listing["path"]:
        roots = [f["path"] for f in listing["folders"]]
        return "Folders you may import from:\n" + "\n".join(f"  {r}" for r in roots) if roots else \
            "No folder to import from: the administrator sets [server] import_roots, and each project folder is allowed."
    lines = [f"{listing['path']}:"]
    lines += [f"  {f['name']}/" for f in listing["folders"][:60]]
    lines += [f"  {f['name']}  ({size(f['size'])})" for f in listing["files"][:80]]
    if len(listing["folders"]) > 60 or len(listing["files"]) > 80:
        lines.append("  … (more entries not shown)")
    found = listing.get("detected") or {}
    if found.get("steps"):
        lines.append(f"GROMACS inputs recognized here{' (' + found['source'] + ')' if found.get('source') else ''}:")
        lines.append(f"  starting structure: {found['structure'] or 'several candidates: ' + ', '.join(found['structures'])}")
        lines.append(f"  topology: {found['topology'] or 'several candidates: ' + ', '.join(found['topologies'])}")
        lines.append(f"  index file: {found['index'] or 'none'}")
        if found.get("maxwarn"):
            lines.append(f"  its README lets grompp accept {found['maxwarn']} warning(s): pass maxwarn={found['maxwarn']}")
        lines.append("  steps, in order:")
        lines += [f"    {s['name']}: {step_text(s)}" for s in found.get("step_details") or []]
        lines.append(f"Use create_simulation with input_dir=\"{listing['path']}\".")
    elif listing.get("inputs"):
        lines.append("No .mdp file here. Inputs found below:")
        lines += [f"  {i['path']}  ({i['steps']} steps{', ' + i['source'] if i.get('source') else ''})" for i in listing["inputs"]]
    else:
        lines.append("No GROMACS input (.mdp) here.")
    return "\n".join(lines)


@tool("create_simulation", "Create a simulation",
      """Create a simulation in a project from a folder of GROMACS inputs (see browse_inputs): the folder is copied
      into the project and its steps (.mdp files) are run in order. What is left out is taken from what was
      recognized. The simulation is queued only when queue is true: ask the person before queueing a long run.""",
      {"project": PROJECT, "title": _string("Title of the simulation"),
       "input_dir": _string("Absolute path of the folder of GROMACS inputs on the server"),
       "lane": _string("Where it runs (see server_status); \"auto\" for the lane with room, the default lane when left out"),
       "structure": _string("Starting structure (.gro or .pdb file of the folder)"),
       "topology": _string("Topology (.top file of the folder)"),
       "index": _string("Index file (.ndx); an empty text for none"),
       "steps": _strings("The .mdp files to run, in order; all of them when left out"),
       "maxwarn": _integer("Warnings grompp accepts (0 to 20)"),
       "production_ns": _number("Simulated time of the last molecular dynamics step, in nanoseconds"),
       "num_gpus": _integer("GPUs asked for"), "num_cpus": _integer("CPU threads"),
       "time": _string("Time limit of each job, as Slurm writes it (24:00:00, 2-00:00:00)"),
       "mdrun": _string("How mdrun uses the machine, in place of the flags of the lane: gpu_all (everything on the GPU), "
                        "update_cpu, bonded_cpu, pme_cpu, few_threads; without a GPU one_rank, two_ranks, four_ranks. "
                        "Leave it out unless the person asks: benchmark_simulation measures which is fastest"),
       "queue": _boolean("Queue it right away (default false)")},
      ["project", "title", "input_dir"], read_only=False)
def create_simulation(client: Any, args: Args) -> str:
    project = project_uid(args.need("project"))
    input_dir = args.need("input_dir")
    body: dict[str, Any] = {"title": args.need("title"), "input_dir": input_dir, "queue": args.bool("queue")}
    for key in ("lane", "structure", "topology", "mdrun"):
        if args.given(key):
            body[key] = args.str(key)
    if "index" in args.raw and args.raw["index"] is not None:
        body["index"] = args.str("index")
    if args.given("steps"):
        body["steps"] = [s if s.endswith(".mdp") else f"{s}.mdp" for s in args.list("steps")]
    if args.given("maxwarn"):
        body["maxwarn"] = args.int("maxwarn", lo=0, hi=20)
    resources = {key: args.int(key, lo=0, hi=1024) for key in ("num_gpus", "num_cpus") if args.given(key)}
    if args.given("time"):
        resources["time"] = args.str("time")
    if resources:
        body["resources"] = resources
    wanted = args.number("production_ns", lo=1e-6, hi=1e6)
    if wanted is not None:
        found = (client.request("GET", "/api/fs", params={"path": input_dir}).get("detected") or {}).get("step_details") or []
        chosen = set(body.get("steps") or [s["mdp"] for s in found])
        last = next((s for s in reversed(found) if s["kind"] == "md" and s.get("dt_ps") and s["mdp"] in chosen), None)
        if last is None:
            raise ToolError("production_ns sets the length of the last molecular dynamics step, and this folder has none")
        body["nsteps"] = {last["name"]: max(1, round(wanted * 1000 / last["dt_ps"]))}
    sim = client.request("POST", f"/api/projects/{project}/simulations", body=body)
    lines = [f"Created {project}/{sim['uid']} \"{sim['title']}\" on lane {sim['lane']}: {sim['status']}.",
             f"Inputs: {sim['spec']['structure']}, {sim['spec']['topology']}" + (f", {sim['spec']['index']}" if sim["spec"].get("index") else ""),
             "Steps:"]
    lines += [f"  {s['name']}: {step_text(s)}" for s in sim["steps"]]
    lines.append(f"Folder: {sim['folder']}")
    lines.append("It is queued: follow it with get_simulation or wait_for_simulations." if sim["status"] == "queued"
                 else "It is not queued yet: queue_simulation starts it.")
    return "\n".join(lines)


@tool("list_builders", "List the builders",
      """The builders of systems and the fields of their recipes (choices, defaults, units, ranges): an all-atom scene
      (proteins placed freely, with or without a lipid bilayer); a protein in water, all-atom; a Martini 3 membrane
      with or without a protein. Read it before create_build.""")
def list_builders(client: Any, args: Args) -> str:
    lines = []
    for b in client.request("GET", "/api/builders"):
        lines.append(f"{b['name']} — {b['title']}{'' if b['available'] else ' (NOT AVAILABLE: ' + b['unavailable_reason'] + ')'}")
        lines.append(f"  {b['description']}")
        lines.append("  structures: several, by name, each placed by the objects of the recipe (create_build: structures)" if b["structure"] == "scene"
                     else f"  structure of the molecule (PDB file): {b['structure']}")
        for f in b["fields"]:
            if f["type"] == "choice":
                what = "one of " + ", ".join(f["choices"])
            elif f["type"] == "lipids":
                shown = ", ".join(f["choices"][:14]) + ("…" if len(f["choices"]) > 14 else "")
                what = f"list of {{\"name\": lipid, \"ratio\": number}}; lipids: {shown}"
            elif f["type"] == "boolean":
                what = "true or false"
            elif f["type"] == "objects":
                what = "list of placed molecules. " + f["help"]
            elif f["type"] == "charges":
                what = "object. " + f["help"]
            else:
                what = f"number from {f['min']:g} to {f['max']:g}" + (f" {f['unit']}" if f.get("unit") else "")
            lines.append(f"    {f['name']}: {f['label']} — {what}; default {json.dumps(f['default'])}")
            if f.get("help") and f["type"] not in ("objects", "charges"):
                lines.append(f"      {f['help']}")
    lines.append("create_build takes the builder, a recipe (only the fields to change) and the structures: structure_path for the "
                 "builders of one protein, structures for a scene. inspect_structure tells what a file holds and where its molecule is.")
    return "\n".join(lines)


@tool("list_membranes", "List the known membranes",
      """The membranes of known organisms (and usual model membranes) a builder can place: what was measured and in
      which article, the lipids of the model for each leaflet, and what the model replaces or leaves out because
      the force field does not hold every lipid of a cell. Give its name as membrane_preset in the recipe of
      create_build (without lipids_upper: the preset fills the leaflets), and tell the person the approximations.""",
      {"builder": _string("all_atom_scene (default) or martini_membrane")}, [])
def list_membranes(client: Any, args: Args) -> str:
    builder = args.str("builder", "all_atom_scene") or "all_atom_scene"
    data = client.request("GET", f"/api/builders/{builder}/membranes")
    lines = []
    for entry in data["membranes"]:
        lines.append(f"{entry['name']} — {entry['title']}" + ("" if entry["available"] else f" (NOT AVAILABLE: {entry['reason']})"))
        lines.append(f"  {entry['summary']}")
        for item in entry["measured"]:
            values = ", ".join(f"{name} {value}" for name, value in item["values"])
            lines.append(f"  measured ({item['citation']}, {item['where']}; {item['sample']}; {item['unit']}): {values}")
        for side, rows in (("upper leaflet", entry["lipids_upper"]), ("lower leaflet", entry["lipids_lower"])):
            if rows:
                lines.append(f"  {side}: " + ", ".join(f"{row['name']} {row['ratio']:g}" for row in rows))
                lines += [f"    {row['name']}: {row['stands_for']}" for row in rows if row["stands_for"]]
        if entry["available"] and not entry["lipids_lower"]:
            lines.append("  lower leaflet: the same as the upper one")
        lines += [f"  approximation: {text}" for text in entry["approximations"]]
        lines += [f"  source: {ref['text']} PMID {ref['pmid']}, {ref['url']}" + (f" Note: {ref['note']}" if ref.get("note") else "")
                  for ref in entry["references"]]
    lines.append("Not offered, and why:")
    lines += [f"  {item['membrane']}: {item['why']}" for item in data["not_offered"]]
    return "\n".join(lines)


def _structure(value: Any, what: str) -> Any:
    if isinstance(value, str):
        value = value.strip()
        if value.startswith("{"):
            try:
                value = json.loads(value)
            except ValueError:
                raise ToolError(f"{what}: not a JSON object") from None
        else:
            return {"path": value}
    if not isinstance(value, dict) or set(value) - {"path", "source", "id", "caps", "ph"} or not set(value) & {"path", "source", "id"}:
        raise ToolError(f"{what} is {{\"path\": a file of the server}} or {{\"source\": \"rcsb\" or \"opm\", \"id\": a PDB code}}, "
                        "with \"caps\": true or \"ph\": 7 for a protein if wanted")
    return value


def _molecule_lines(report: dict[str, Any], indent: str = "") -> list[str]:
    if report.get("kind") == "ligand":
        charge = "not given by the file (taken as 0 unless ligand_charges says otherwise)" if report["charge"] is None else f"{report['charge']:+d} from the file"
        return [f"{indent}a small molecule: {report['formula']} ({report['atoms']} atoms with its hydrogens, {report['mass']} g/mol), net charge {charge}",
                f"{indent}middle at {report['center_nm']} nm in the file, all within {report['radius_nm']} nm of the middle"]
    chains = ", ".join(f"{chain}: {n}" for chain, n in report["chains"].items())
    lines = [f"{indent}{report['residues']} residues in {len(report['chains'])} chain(s) ({chains}), {report['atoms']} atoms without hydrogens, "
             f"net charge {report['charge']:+d}",
             f"{indent}middle at {report['center_nm']} nm in the file, size {report['size_nm']} nm along x, y, z, "
             f"all within {report['radius_nm']} nm of the middle"]
    if report["disulfides"]:
        lines.append(f"{indent}disulfide bridges: " + ", ".join(f"{a} with {b}" for a, b in report["disulfides"]))
    if report["gaps"]:
        lines.append(f"{indent}residues are missing, the chain is cut there (the ends become chain ends): "
                     + ", ".join(f"chain {g['chain']} between {g['after']} and {g['before']}" for g in report["gaps"]))
    left = ", ".join(f"{n} {name}" for name, n in report["removed"].items())
    if left:
        lines.append(f"{indent}left out (not standard amino acids): {left}")
    if report["residues_removed"]:
        lines.append(f"{indent}left out: {report['residues_removed']} residue(s) without their backbone")
    if report.get("caps"):
        lines.append(f"{indent}{report['caps']} end(s) closed with ACE or NME" + (f" ({report['caps_added']} added now)" if report.get("caps_added") else ""))
    if report.get("pka"):
        changes = ", ".join(f"{c['from']} {c['residue']} to {c['to']} (pKa {c['pka']})" for c in report["pka"]["changes"]) or "none"
        lines.append(f"{indent}states by pKa at pH {report['pka']['ph']:g} (PROPKA), where they differ from the usual ones: {changes}")
    elif report.get("protonation"):
        lines.append(f"{indent}residues named in a state that is not the usual one: " + ", ".join(f"{c['state']} {c['residue']}" for c in report["protonation"]))
    return lines


@tool("inspect_structure", "Look at a structure",
      """What an all-atom scene keeps of a file, before placing it. For a protein (PDB): chains, size, where the
      middle of the molecule is in the file (the point a position of the scene moves), disulfide bridges, missing
      residues, what is left out. For a small molecule with its hydrogens (SDF, MOL2 or PDB): formula, net charge. The file is on the server, or is downloaded from the PDB (source rcsb) or from OPM (source opm), where
      membrane proteins are already oriented: the bilayer in the plane z = 0.""",
      {"path": _string("A file of the server (in a folder browse_inputs allows): .pdb, or .sdf or .mol2 for a small molecule"),
       "source": _string("\"rcsb\" (the Protein Data Bank) or \"opm\" (membrane proteins, oriented)"), "id": _string("PDB code, as 1vii"),
       "ph": {"type": "number", "description": "For a protein: name its residues by the state PROPKA gives them at this pH (ASH, GLH, HIP, LYN, CYM)"},
       "caps": _boolean("For a protein: close the ends left by missing residues with ACE and NME, instead of charged ends")})
def inspect_structure(client: Any, args: Args) -> str:
    body: dict[str, Any] = {"scene": True}
    if args.given("path"):
        body["structure_path"] = args.str("path")
    for key in ("source", "id"):
        if args.given(key):
            body[key] = args.str(key)
    if len(body) == 1:
        raise ToolError("Give 'path', or 'source' and 'id'")
    if args.given("ph"):
        body["ph"] = args._get("ph")
    if args.given("caps"):
        body["caps"] = args.bool("caps", False)
    report = client.request("POST", "/api/builders/inspect", body=body)
    lines = _molecule_lines(report)
    lines.append("In a scene (builder all_atom_scene), an object without position leaves the molecule where the file puts it; "
                 "with a bilayer, the plane z = 0 is its middle. To build with these states or caps, give the same \"ph\" or \"caps\" "
                 "with the structure in create_build.")
    return "\n".join(lines)


@tool("create_build", "Build a system",
      """Build a system from a recipe (see list_builders). The build is a job without GPU; follow it with
      wait_for_simulations. Once completed, get_simulation gives the folder of the GROMACS inputs it made:
      create_simulation takes that folder as input_dir. An all-atom scene (builder all_atom_scene) takes its
      structures by name and places them with the objects of its recipe, for example structures {"gpcr": {"source":
      "opm", "id": "6cm4"}} and recipe {"objects": [{"structure": "gpcr"}], "lipids_upper": [{"name": "POPC",
      "ratio": 1}]}; packing a bilayer takes from minutes to more than an hour. The answer ends with what the server
      advises about the recipe (a choice science advises against, a consequence to keep in mind): tell the person.
      With check_only, nothing is created: the recipe is read and the same advice is given, to decide before
      building.""",
      {"project": PROJECT, "builder": _string("Name of the builder (list_builders)"), "title": _string("Title of the build"),
       "recipe": {"type": "object", "description": "Values of the builder's fields, by name; the ones left out keep their defaults"},
       "structure_path": _string("For the builders of one protein: its PDB file on the server (in a folder browse_inputs allows)"),
       "structures": {"type": "object", "description": "For a scene: its structures by name, each {\"path\": a .pdb file of the server} "
                                                       "or {\"source\": \"rcsb\" or \"opm\", \"id\": a PDB code}"},
       "lane": _string("Where the build runs; \"auto\" for the lane with room, the default lane when left out"),
       "num_cpus": _integer("CPU threads"), "queue": _boolean("Queue it right away (default true)"),
       "check_only": _boolean("Only read the recipe: what the build would be and what to know before it; nothing is created")},
      ["project", "builder", "title"], read_only=False)
def create_build(client: Any, args: Args) -> str:
    project = project_uid(args.need("project"))
    recipe = args._get("recipe") or {}
    if isinstance(recipe, str):
        try:
            recipe = json.loads(recipe)
        except ValueError:
            raise ToolError("'recipe' must be an object, e.g. {\"box_distance\": 1.2}") from None
    if not isinstance(recipe, dict):
        raise ToolError("'recipe' must be an object, e.g. {\"box_distance\": 1.2}")
    body: dict[str, Any] = {"builder": args.need("builder"), "title": args.need("title"), "recipe": recipe, "queue": args.bool("queue", True)}
    if args.given("structure_path"):
        body["structure_path"] = args.str("structure_path")
    given = args._get("structures")
    if isinstance(given, str) and given.strip():
        try:
            given = json.loads(given)
        except ValueError:
            raise ToolError("'structures' must be an object, e.g. {\"protein\": {\"path\": \"/data/protein.pdb\"}}") from None
    if given:
        if not isinstance(given, dict):
            raise ToolError("'structures' must be an object, e.g. {\"protein\": {\"path\": \"/data/protein.pdb\"}}")
        body["structures"] = {str(name): _structure(value, f"structures.{name}") for name, value in given.items()}
    # the server reads the recipe first: what it advises is part of the answer, whether the build is created or not
    read = client.request("POST", f"/api/builders/{body['builder']}/check",
                          body={key: body[key] for key in ("recipe", "structure_path", "structures") if key in body})
    advice = [f"  {item['level'].upper()}: {item['text']}" for item in read["advice"]]
    if read.get("preset"):
        advice += [f"  The membrane is the model \"{read['preset']['title']}\" (list_membranes gives its sources). It replaces or leaves out:"]
        advice += [f"    - {text}" for text in read["preset"]["approximations"]]
    advice = ["What to know of this recipe:", *advice] if advice else ["The server has no warning for this recipe."]
    if args.bool("check_only"):
        args.int("num_cpus", lo=1, hi=1024)
        args.str("lane")
        return "\n".join([f"Nothing was created. The build would run {len(read['stages'])} stages:",
                          *[f"  {stage['name']}: {stage['title']}" for stage in read["stages"]], *advice])
    if args.given("lane"):
        body["lane"] = args.str("lane")
    if args.given("num_cpus"):
        body["resources"] = {"num_cpus": args.int("num_cpus", lo=1, hi=1024)}
    sim = client.request("POST", f"/api/projects/{project}/builds", body=body)
    lines = [f"Created the build {project}/{sim['uid']} \"{sim['title']}\" ({sim['spec']['builder']}) on lane {sim['lane']}: {sim['status']}.", "Stages:"]
    lines += [f"  {s['name']}: {s['title']}" for s in sim["steps"]]
    molecule = sim["spec"].get("molecule")
    if molecule and "structures" in molecule:   # a scene
        for name, report in molecule["structures"].items():
            lines.append(f"Structure {name}:")
            lines += _molecule_lines(report, "  ")
        box = " × ".join(f"{v:g}" for v in molecule["box_nm"])
        lines.append(f"Scene: {len(sim['spec']['recipe']['objects'])} object(s), {molecule['atoms']} protein atoms without hydrogens"
                     + (f", {len(molecule['ligands'])} kind(s) of small molecule" if molecule.get("ligands") else "") + "; "
                     f"box about {box} nm before water and lipids settle.")
    elif molecule:
        left = ", ".join(f"{n} {name}" for name, n in molecule["removed"].items())
        lines.append(f"Molecule: {molecule['residues']} residues, {molecule['atoms']} atoms" + (f"; left out: {left}" if left else ""))
    lines += advice
    lines.append(f"Follow it with wait_for_simulations [\"{project}/{sim['uid']}\"], then get_simulation for the folder of its inputs.")
    return "\n".join(lines)


@tool("get_simulation", "Get a simulation",
      """The state of a simulation: status, progress, speed (ns/day) and time left, each step with its state, where
      it runs, the message of the last event and the error if it failed.""",
      {"project": PROJECT, "simulation": SIMULATION}, ["simulation"])
def get_simulation(client: Any, args: Args) -> str:
    project, uid = simulation_ref(args)
    sim = client.request("GET", sim_path(project, uid))
    where = f"lane {sim['lane']}" + (f", Slurm job {sim['cluster_job_id']}" if sim.get("cluster_job_id") else "") \
        + (f", on {sim['host']}" if sim.get("host") else "")
    lines = [f"{project}/{uid} \"{sim['title']}\" — {sim['status']} ({where}; launch {sim.get('launches') or 0})"]
    if sim["status"] in ("launched", "running"):
        lines.append(f"Progress: {progress_text(sim)}")
    if sim.get("message"):
        lines.append(f"Message: {sim['message']}")
    if sim.get("error"):
        lines.append(f"Error: {sim['error']}")
    lines.append("Steps:")
    for step in sim.get("steps") or []:
        extra = f", {step['ns_per_day']:g} ns/day" if step.get("ns_per_day") else ""
        took = f", took {duration(step['ended_at'] - step['started_at'])}" if step.get("started_at") and step.get("ended_at") else ""
        lines.append(f"  {step['name']:<28} {step.get('state', ''):<10} {step_text(step)}{took}{extra}")
    r = sim.get("resources") or {}
    lines.append(f"Resources: {r.get('num_cpus')} CPU threads, {r.get('num_gpus')} GPU(s)" + (f", time limit {r['time']}" if r.get("time") else ""))
    times = [f"created {when(sim.get('created_at'))}" + (f" by {sim['created_by']}" if sim.get("created_by") else "")]
    if sim.get("started_at"):
        times.append(f"started {when(sim['started_at'])}")
    if sim.get("ended_at"):
        times.append(f"ended {when(sim['ended_at'])}")
    lines.append("Times: " + ", ".join(times))
    lines.append(f"Folder: {sim['folder']}")
    if sim.get("kind") == "analysis":
        lines.append(f"Analysis of {sim['project_uid']}/{sim.get('parent')}, step {sim['spec'].get('step')}: get_analysis reads its results.")
    if sim.get("analyses"):
        lines.append("Analyses: " + ", ".join(f"{one['uid']} ({one['step']}, {one['status']})" for one in sim["analyses"]))
    for warning in sim.get("warnings") or []:
        lines.append(f"Warning of the job: {warning}")
    if sim.get("kind") == "benchmark":
        lines.append(f"Benchmark of {sim['project_uid']}/{sim.get('parent')}, step {sim['spec'].get('step')}: get_benchmark reads its results.")
    if sim.get("benchmarks"):
        lines.append("Benchmarks: " + ", ".join(f"{one['uid']} ({one['step']} on {one['lane']}, {one['status']})" for one in sim["benchmarks"]))
    if sim.get("tuning"):
        tuning = sim["tuning"]
        lines.append(f"mdrun settings chosen by hand ({tuning.get('variant')}): {tuning['flags']} -ntomp {tuning['threads']} (not measured: "
                     "benchmark_simulation tells whether another is faster)" if tuning.get("chosen") else
                     f"mdrun settings kept from the benchmark {tuning['benchmark']}: {tuning['flags']} -ntomp {tuning['threads']} "
                     f"({tuning['ns_per_day']:g} ns/day measured)")
    if sim.get("replicas"):
        lines.append(("Replica of " + sim["replica_of"] + "; the others: " if sim.get("replica_of") else "Replicas: ")
                     + ", ".join(f"{one['uid']} ({one['status']})" for one in sim["replicas"]))
    if sim.get("kind") == "build":
        built = sim.get("built")
        box = (f"a box that is not rectangular, {built['image_nm']:g} nm between periodic images" if built and built.get("shape") == "triclinic"
               else f"a box of {' x '.join(f'{v:g}' for v in built['box_nm'])} nm" if built else "")
        lines.append(f"Built: {built['particles']} particles in {box}. "
                     f"Its inputs are in {built['folder']}: create_simulation with input_dir=\"{built['folder']}\"." if built
                     else "This is a build: once completed, a simulation is created from its folder system/.")
    if sim["status"] in ("failed", "killed"):
        lines.append("queue_simulation continues it: finished steps are skipped, the interrupted one resumes from its checkpoint.")
    elif sim["status"] == "building":
        lines.append("Not queued yet: queue_simulation starts it.")
    return "\n".join(lines)


@tool("queue_simulation", "Queue or continue a simulation",
      """Put a simulation in the queue of its lane: a new one starts, a failed or stopped one continues (finished
      steps are skipped, the interrupted step resumes from its checkpoint). Ask before queueing long runs.""",
      {"project": PROJECT, "simulation": SIMULATION}, ["simulation"], read_only=False)
def queue_simulation(client: Any, args: Args) -> str:
    project, uid = simulation_ref(args)
    sim = client.request("POST", sim_path(project, uid) + "/queue")
    return f"{project}/{uid} is {sim['status']} on lane {sim['lane']}. Follow it with get_simulation or wait_for_simulations."


@tool("stop_simulation", "Stop a simulation",
      """Stop a waiting or running simulation. GROMACS writes a checkpoint, so queue_simulation continues it later.
      Ask the person first: it interrupts their run.""",
      {"project": PROJECT, "simulation": SIMULATION}, ["simulation"], read_only=False, destructive=True)
def stop_simulation(client: Any, args: Args) -> str:
    project, uid = simulation_ref(args)
    sim = client.request("POST", sim_path(project, uid) + "/kill")
    return f"{project}/{uid}: {sim['message'] or sim['status']} (status {sim['status']})."


@tool("extend_simulation", "Extend a simulation",
      """Make the last molecular dynamics step of a completed simulation run longer, and queue it: it continues
      from its last checkpoint and its files grow, nothing is run again.""",
      {"project": PROJECT, "simulation": SIMULATION, "time_ns": _number("Simulated time to add, in nanoseconds")},
      ["simulation", "time_ns"], read_only=False)
def extend_simulation(client: Any, args: Args) -> str:
    project, uid = simulation_ref(args)
    sim = client.request("POST", sim_path(project, uid) + "/extend", body={"time_ns": args.number("time_ns", lo=1e-6, hi=1e6)})
    last = sim["steps"][-1]
    return f"{project}/{uid}: {last['name']} now runs to {sim_time(last['time_ps'])}; the simulation is {sim['status']}."


@tool("replicate_simulation", "Repeat a simulation as replicas",
      """Create replicas of a simulation: new simulations from the same inputs and protocol, each in its own run
      folder and drawing its own starting velocities, to tell what is reproducible from what one run happened to do.
      Random seeds the .mdp files fix are set to -1 in the copies. The replicas go to the lane of the simulation
      unless another is named. Any simulation can be repeated, whatever its state.""",
      {"project": PROJECT, "simulation": SIMULATION,
       "count": _integer("Number of replicas to create (1 to 20, default 2)"),
       "lane": _string("Where they run; \"auto\" for the lane with room; the lane of the simulation when left out"),
       "queue": _boolean("Queue them right away (default false)")},
      ["simulation"], read_only=False)
def replicate_simulation(client: Any, args: Args) -> str:
    project, uid = simulation_ref(args)
    body: dict[str, Any] = {"count": args.int("count", 2, lo=1, hi=20), "queue": args.bool("queue")}
    if args.given("lane"):
        body["lane"] = args.str("lane")
    made = client.request("POST", sim_path(project, uid) + "/replicas", body=body)
    sims = made["simulations"]
    lines = [f"Created {len(sims)} replica(s) of {project}/{uid} on lane {sims[0]['lane']}: "
             + ", ".join(f"{project}/{sim['uid']} ({sim['status']})" for sim in sims) + "."]
    lines += [f"Note: {note}." for note in made.get("notes") or []]
    refs = ", ".join(f'"{project}/{sim["uid"]}"' for sim in sims)
    lines.append(f"Follow them with wait_for_simulations [{refs}]." if body["queue"]
                 else "They are not queued: queue_simulation starts each of them.")
    return "\n".join(lines)


@tool("benchmark_simulation", "Benchmark a simulation",
      """Measure how fast a simulation can run on its lane: a job of a few minutes that runs one of its dynamics steps
      under several settings of mdrun (which forces go to the GPU, how many CPU threads, several simulations side by
      side on one GPU) with the CPU threads and the GPU the simulation has. The step must have begun (its run file
      exists). Follow it with wait_for_simulations, then get_benchmark; apply_benchmark keeps a setting.""",
      {"project": PROJECT, "simulation": SIMULATION,
       "step": _string("Dynamics step to run (default: the last one that has begun, usually the production)"),
       "seconds": _integer("How long each setting runs (10 to 600, default 60)"),
       "lane": _string("The lane to measure (default: the lane of the simulation)")},
      ["simulation"], read_only=False)
def benchmark_simulation(client: Any, args: Args) -> str:
    project, uid = simulation_ref(args)
    body: dict[str, Any] = {"queue": True}
    for key in ("step", "lane"):
        if args.given(key):
            body[key] = args.str(key)
    if args.given("seconds"):
        body["seconds"] = args.int("seconds", lo=10, hi=600)
    made = client.request("POST", sim_path(project, uid) + "/benchmarks", body=body)
    tried = made["spec"]["variants"]
    return (f"Created the benchmark {project}/{made['uid']} of {project}/{uid}, step {made['spec']['step']}, on lane {made['lane']}: "
            f"{len(tried)} settings of {made['spec']['seconds']} s each, {made['status']}.\n"
            f"Follow it with wait_for_simulations [\"{project}/{made['uid']}\"], then get_benchmark {project}/{made['uid']}.")


@tool("get_benchmark", "Read the results of a benchmark",
      """The speed each setting of a benchmark reached, in ns/day, against the setting the simulation runs with now;
      the fastest for one simulation, and what several simulations side by side yield in total. Give the id of the
      benchmark (get_simulation lists the benchmarks of a simulation).""",
      {"project": PROJECT, "simulation": _string("Id of the benchmark, e.g. S7 (or P1/S7)")}, ["simulation"])
def get_benchmark(client: Any, args: Args) -> str:
    project, uid = simulation_ref(args)
    data = client.request("GET", sim_path(project, uid) + "/benchmark")
    r = data["resources"]
    lines = [f"Benchmark {project}/{uid} of {project}/{data['parent']}, step {data['step']}, on lane {data['lane']} "
             f"({r.get('num_cpus')} CPU threads, {r.get('num_gpus')} GPU): {data['status']}."]
    for one in data["variants"]:
        what = f"mdrun {one['flags']} -ntomp {one['threads']}".replace("  ", " ") + (f", {one['copies']} at once" if one["copies"] > 1 else "")
        if one["ns_per_day"]:
            against = f", x{one['relative']:g} of now" if one["relative"] and one["name"] != "current" else ""
            each = f" in total ({', '.join(f'{v:g}' for v in one['each'])} each)" if one["copies"] > 1 else ""
            lines.append(f"  {one['name']:<14} {one['ns_per_day']:g} ns/day{each}{against}   [{what}]")
        elif one["state"] == "failed":
            lines.append(f"  {one['name']:<14} did not run: {one['reason'] or 'see its log'}   [{what}]")
        else:
            lines.append(f"  {one['name']:<14} {one['state']}   [{what}]")
    if data["best"]:
        best = next(one for one in data["variants"] if one["name"] == data["best"])
        lines.append(f"Fastest for one simulation: {best['name']} ({best['ns_per_day']:g} ns/day). "
                     + ("It is what the simulation runs with now." if best["name"] == "current" or data["applied"] == best["name"]
                        else f"apply_benchmark {project}/{uid} with variant \"{best['name']}\" keeps it for {project}/{data['parent']}."))
    if data["best_together"] and data["best_together"] != data["best"]:
        together = next(one for one in data["variants"] if one["name"] == data["best_together"])
        lines.append(f"Most in total: {together['name']} ({together['ns_per_day']:g} ns/day over {together['copies']} simulations): "
                     "simulations run side by side, as replicas, would yield more than one after the other. Sharing is a setting "
                     "of the lane, for its administrator.")
    if data["applied"]:
        lines.append(f"{project}/{data['parent']} runs with the setting {data['applied']} of this benchmark.")
    return "\n".join(lines)


@tool("apply_benchmark", "Keep a setting of a benchmark for its simulation",
      """Make a simulation run mdrun with a setting its benchmark measured, from its next job on (a running job keeps
      the setting it started with). With family, its replicas on the same lane get it too. The variant "current"
      gives the simulation back the settings of its lane.""",
      {"project": PROJECT, "simulation": _string("Id of the benchmark, e.g. S7 (or P1/S7)"),
       "variant": _string("Name of the setting, as get_benchmark lists it (gpu_all, update_cpu…)"),
       "family": _boolean("Also for the replicas of the simulation that run on the same lane (default false)")},
      ["simulation", "variant"], read_only=False)
def apply_benchmark(client: Any, args: Args) -> str:
    project, uid = simulation_ref(args)
    done = client.request("POST", sim_path(project, uid) + "/apply", body={"variant": args.need("variant"), "family": args.bool("family")})
    who = ", ".join(f"{project}/{one}" for one in done["applied_to"])
    if not done["tuning"]:
        return f"{who} will run with the settings of the lane again."
    tuning = done["tuning"]
    text = f"{who} will run mdrun with {tuning['flags']} -ntomp {tuning['threads']} ({tuning['ns_per_day']:g} ns/day in the benchmark)."
    if done["running"]:
        text += f" Running now with the earlier settings: {', '.join(done['running'])}; the new ones hold from their next job."
    return text


@tool("compare_replicas", "Compare a simulation with its replicas",
      """A simulation and its replicas side by side: the state of each, what the latest completed analysis of each
      found (RMSD, radius of gyration, thickness of the bilayer, area per lipid), and for each number its mean between
      the replicas with its standard deviation and standard error. A difference smaller than that spread is not an
      effect. The step compared is the last dynamics step of the protocol (the production). Replicas without a
      completed analysis of it are listed without numbers: analyze_simulation, with that step, runs one.""",
      {"project": PROJECT, "simulation": _string("Id of the simulation or of any of its replicas, e.g. S3 (or P1/S3)")},
      ["simulation"])
def compare_replicas(client: Any, args: Args) -> str:
    project, uid = simulation_ref(args)
    data = client.request("GET", sim_path(project, uid) + "/family")
    members = data["members"]
    if len(members) < 2:
        return f"{project}/{uid} has no replica: replicate_simulation creates some."
    lines = [f"{len(members)} runs of the same system and protocol (first run: {project}/{data['first']}), compared on {data['step']}."]
    for member in members:
        numbers = ", ".join(f"{n['key']} {n['values'][member['uid']]:g} {n['unit']}" for n in data["numbers"] if member["uid"] in n["values"])
        analysis = f"analysis {member['analysis']}: {numbers}" if member["analysis"] else (
            "an analysis is running" if member["analysing"] else "no completed analysis" + ("" if member["has_trajectory"] else " (this step has not begun)"))
        lines.append(f"  {project}/{member['uid']} {member['status']}, {member['progress'] * 100:.0f} % done; {analysis}")
    for n in data["numbers"]:
        if n["n"] < 2:     # one value is that replica, not a mean between replicas
            lines.append(f"{n['title']}: {n['mean']:g} {n['unit']} for the one analysed replica; no mean between replicas before two are analysed")
            continue
        spread = f" ± {n['sem']:g} (standard error; standard deviation {n['sd']:g}, {n['n']} replicas)" if n["sd"] is not None else ""
        lines.append(f"{n['title']}: mean {n['mean']:g} {n['unit']}{spread}")
    if not data["numbers"]:
        lines.append("No replica has a completed analysis yet.")
    return "\n".join(lines)


@tool("analyze_simulation", "Analyse a simulation",
      """Run the analyses of a trajectory as a job without GPU: backbone RMSD, fluctuation of each residue, radius of
      gyration, density across the bilayer with its thickness, area per lipid, and a film for the 3D viewer. It reads
      what the step has written so far, so a running simulation can be analysed. Follow it with
      wait_for_simulations, then read the numbers with get_analysis.""",
      {"project": PROJECT, "simulation": SIMULATION,
       "step": _string("Dynamics step to analyse (default: the last one that has a trajectory, usually the production)"),
       "lane": _string("Where it runs; \"auto\" for the lane with room, the default lane when left out")},
      ["simulation"], read_only=False)
def analyze_simulation(client: Any, args: Args) -> str:
    project, uid = simulation_ref(args)
    body: dict[str, Any] = {"queue": True}
    for key in ("step", "lane"):
        if args.given(key):
            body[key] = args.str(key)
    made = client.request("POST", sim_path(project, uid) + "/analyses", body=body)
    return (f"Created the analysis {project}/{made['uid']} of {project}/{uid}, step {made['spec']['step']}, on lane {made['lane']}: {made['status']}.\n"
            f"Follow it with wait_for_simulations [\"{project}/{made['uid']}\"], then get_analysis {project}/{made['uid']}.")


@tool("get_analysis", "Read the results of an analysis",
      """The numbers an analysis found: RMSD and radius of gyration (mean, mean over the second half of the run, last
      value), the most mobile residues, the thickness of the bilayer and the area per lipid. Give the id of the
      analysis (get_simulation lists the analyses of a simulation). Curves and the film are in the web interface.""",
      {"project": PROJECT, "simulation": _string("Id of the analysis, e.g. S7 (or P1/S7)")}, ["simulation"])
def get_analysis(client: Any, args: Args) -> str:
    project, uid = simulation_ref(args)
    data = client.request("GET", sim_path(project, uid) + "/results")
    results = data["results"]
    lines = [f"Analysis {project}/{uid} of {project}/{data['parent']}, step {data['step']}: {data['status']}."]
    if not results:
        lines.append("No result yet." if data["status"] != "failed" else "It failed before any result: see get_simulation_log.")
    if "groups" in results:
        lines.append("System: " + ", ".join(f"{name} {count} atoms" for name, count in results["groups"].items() if name != "NoWater"))
    for key in ("rmsd", "rmsd_ligands", "gyration"):
        if key in results:
            r = results[key]
            lines.append(f"{r['title']}: {r['mean_second_half']:g} {r['unit']} over the second half of {r['x'][-1]:g} ns "
                         f"(mean {r['mean']:g}, last {r['last']:g}, highest {r['max']:g})")
    if "rmsf" in results:
        r = results["rmsf"]
        ranked = sorted(zip(r["y"], r["x"]), reverse=True)[:5]
        lines.append(f"Fluctuation per residue: mean {r['mean']:g} nm, highest {r['max']:g} nm; most mobile residue: {r['max_at']} "
                     f"(the five most mobile: {', '.join(str(int(x)) for _, x in ranked)})")
    if "density" in results:
        thick = results["density"]["thickness_nm"]
        lines.append(f"Density across the bilayer: {', '.join(results['density']['series'])}; bilayer: "
                     + (f"{thick:g} nm between its two layers of phosphates" if thick else "its two layers of phosphates are not told apart"))
    if "area" in results:
        r = results["area"]
        lines.append(f"{r['title']}: {r['mean_second_half']:g} nm² over the second half (mean {r['mean']:g}), for {r['lipids_per_leaflet']:g} "
                     "phospholipids per leaflet if both hold as many. It is the area of the box over them: a protein or sterols in the "
                     "bilayer share it, so it is the area of a lipid only for a bilayer of phospholipids alone.")
    if "film" in results:
        lines.append(f"A film of the trajectory is ready for the 3D viewer of the web interface ({results['film']['size'] // 1024} kB).")
    missing = [name for name in ("rmsd", "rmsf", "gyration") if name not in results]
    if results and missing and data["status"] == "completed":
        lines.append("No protein was found in this system: no " + ", ".join(missing) + ".")
    return "\n".join(lines)


@tool("get_simulation_log", "Read the log of a simulation",
      """The end of the job log (what the script, grompp and mdrun printed), or only its lines matching a search.
      The place to look when a simulation failed: GROMACS says "Fatal error" and names the file and the cause.""",
      {"project": PROJECT, "simulation": SIMULATION, "lines": _integer("Lines from the end (default 60, at most 400)"),
       "search": _string("Keep only the lines holding this text (case ignored), e.g. error")}, ["simulation"])
def get_simulation_log(client: Any, args: Args) -> str:
    project, uid = simulation_ref(args)
    count = args.int("lines", 60, 1, 400)
    search = args.str("search").lower()
    data = client.request("GET", sim_path(project, uid) + "/log", params={"max_bytes": 400_000})
    lines = data["text"].splitlines()
    if not lines:
        return f"The log of {project}/{uid} is empty: the job has not started writing."
    if search:
        kept = [f"{i + 1}: {line}" for i, line in enumerate(lines) if search in line.lower()]
        head = f"{len(kept)} line(s) of the log of {project}/{uid} hold \"{search}\"" + (", the last ones:" if len(kept) > count else ":")
        return head + "\n" + "\n".join(kept[-count:]) if kept else f"No line of the log of {project}/{uid} holds \"{search}\"."
    shown = lines[-count:]
    head = f"Last {len(shown)} lines of the log of {project}/{uid}" + (" (the log is longer)" if len(lines) > count or data["truncated"] else "") + ":"
    return head + "\n" + "\n".join(shown)


@tool("get_energies", "Energies of a step",
      """Temperature, pressure, potential energy, density and box of a step, read from its energy file: last value,
      mean and standard deviation over the frames written, and the mean of the first and second half to see a drift.
      Other terms can be asked by name; the answer lists the ones the file holds.""",
      {"project": PROJECT, "simulation": SIMULATION,
       "step": _string("Step name; the running step, else the last one that started, when left out"),
       "terms": _strings("Names of energy terms as GROMACS writes them (Temperature, Pressure, Potential, Density, Box-X…)")},
      ["simulation"])
def get_energies(client: Any, args: Args) -> str:
    project, uid = simulation_ref(args)
    sim = client.request("GET", sim_path(project, uid))
    steps = sim.get("steps") or []
    step = args.str("step")
    if not step:
        started = [s for s in steps if s.get("state") != "pending"]
        chosen = next((s for s in steps if s.get("state") == "running"), started[-1] if started else None)
        if chosen is None:
            return f"No step of {project}/{uid} has started: there is no energy yet."
        step = chosen["name"]
    step = step[:-4] if step.endswith(".mdp") else step
    terms = args.list("terms") or list(DEFAULT_TERMS)
    data = client.request("GET", sim_path(project, uid) + "/energies", params={"step": step, "terms": ",".join(terms)})
    if data.get("error"):
        return f"The energy file of {step} cannot be read: {data['error']}"
    if not data["frames"]:
        return f"{step} ({data.get('state')}) has not written any energy yet."
    span = f"{sim_time(data['times'][0] if data['times'] else 0)} to {sim_time(data['last_time'])}"
    lines = [f"Energies of {project}/{uid} {step} ({data.get('state')}): {data['frames']} frames, {span}.",
             f"{'term':<16}{'last':>14}{'mean':>14}{'sd':>12}{'first half':>14}{'second half':>14}  unit"]
    for term in data["terms"]:
        values = [v for v in term["values"] if v is not None]
        half = len(values) // 2
        first = sum(values[:half]) / half if half else None
        second = sum(values[half:]) / (len(values) - half) if len(values) - half > 0 and half else None
        lines.append(f"{term['name']:<16}{num(term['last']):>14}{num(term['mean']):>14}{num(term['sd']):>12}"
                     f"{num(first):>14}{num(second):>14}  {term['unit']}")
    missing = [t for t in terms if t not in {term["name"] for term in data["terms"]}]
    if missing:
        lines.append(f"Not in this file: {', '.join(missing)}.")
    if args.given("terms") is False or missing:
        lines.append("Terms of this file: " + ", ".join(t["name"] for t in data["available"]))
    return "\n".join(lines)


@tool("list_simulation_files", "List the files of a simulation",
      "The files of the run folder of a simulation, with their sizes.",
      {"project": PROJECT, "simulation": SIMULATION}, ["simulation"])
def list_simulation_files(client: Any, args: Args) -> str:
    project, uid = simulation_ref(args)
    files = client.request("GET", sim_path(project, uid) + "/files")
    if not files:
        return f"The run folder of {project}/{uid} is empty."
    lines = [f"{len(files)} files in the run folder of {project}/{uid} ({size(sum(f['size'] for f in files))} in all):"]
    lines += [f"  {f['path']}  ({size(f['size'])}, {when(f['modified_at'])})" for f in files[:300]]
    if len(files) > 300:
        lines.append("  … (more files not shown)")
    return "\n".join(lines)


@tool("read_simulation_file", "Read a text file of a simulation",
      """The text of a file of the run folder: a .mdp, the topology, the job script, the GROMACS log of a step
      (step.log)… Binary files (trajectories, checkpoints, energy files) are not read: get_energies reads energies.""",
      {"project": PROJECT, "simulation": SIMULATION, "path": _string("Path of the file in the run folder, e.g. step7_production.mdp"),
       "max_chars": _integer("Characters returned at most (default 6000, at most 30000)"),
       "tail": _boolean("Read the end of the file instead of its start (for logs)")}, ["simulation", "path"])
def read_simulation_file(client: Any, args: Args) -> str:
    project, uid = simulation_ref(args)
    path = args.need("path")
    limit = args.int("max_chars", 6000, 100, 30_000)
    tail = args.bool("tail")
    if not path.lower().endswith(TEXT_SUFFIXES):
        raise ToolError(f"{path} is not a text file this tool reads ({', '.join(TEXT_SUFFIXES)})")
    content, _ = client.request("GET", sim_path(project, uid) + "/file", params={"path": path}, raw=True,
                                max_bytes=None if tail else limit * 4)
    text = content.decode(errors="replace")
    shown = text[-limit:] if tail else text[:limit]
    note = "" if len(text) <= limit else f" (the {'last' if tail else 'first'} {limit} characters)"
    return f"{project}/{uid} {path}{note}:\n{shown}"


@tool("wait_for_simulations", "Wait for simulations",
      """Wait until the simulations given have ended (completed, failed or stopped) or the time is up, then give the
      state of each. For runs of minutes; for long productions, come back later with get_simulation instead.""",
      {"simulations": _strings("Simulation ids with their project, e.g. P1/S3"),
       "timeout_minutes": _number("How long to wait at most (default 10, at most 60)")}, ["simulations"])
def wait_for_simulations(client: Any, args: Args) -> str:
    refs = []
    for text in args.list("simulations"):
        match = re.fullmatch(r"[Pp]?(\d+)\s*/\s*[Ss]?(\d+)", text)
        if not match:
            raise ToolError(f"{text!r}: give each simulation with its project, like P1/S3")
        refs.append((f"P{match.group(1)}", f"S{match.group(2)}"))
    if not refs:
        raise ToolError("Give 'simulations', e.g. [\"P1/S3\"]")
    deadline = time.time() + (args.number("timeout_minutes", 10, 0.01, 60) or 10) * 60
    started = time.time()
    while True:
        sims = [client.request("GET", sim_path(project, uid)) for project, uid in refs]
        ended = [sim for sim in sims if sim["status"] in DONE or sim["status"] == "building"]
        args.progress(len(ended), len(sims), ", ".join(f"{s['project_uid']}/{s['uid']} {s['status']}" for s in sims))
        if len(ended) == len(sims) or time.time() >= deadline or args.cancelled():
            break
        time.sleep(min(10.0, max(1.0, (time.time() - started) / 10)))
    head = "All ended" if len(ended) == len(sims) else f"Still running after {duration(time.time() - started)}"
    return head + ":\n" + "\n".join("  " + sim_line(sim) + (f"  error: {sim['error']}" if sim.get("error") else "") for sim in sims)


@tool("lane_overview", "Queue of a machine",
      """What the machine of a lane says: the partitions of its Slurm (state, time limit, CPUs used, GPUs), every job
      in its queue, the ones of other people and programs included, and each graphics card with its load, its memory
      and who uses it. To choose where to run, or see why a run waits.""",
      {"lane": _string("Name of the lane (see server_status)")}, ["lane"])
def lane_overview(client: Any, args: Args) -> str:
    lane = args.need("lane")
    data = client.request("GET", f"/api/lanes/{quote(lane, safe='')}/overview")
    if not data.get("available"):
        return "\n".join([f"Lane {lane}: {data.get('message') or 'no overview'}", *gpu_lines(data.get("gpus"))])
    lines = [f"Slurm of lane {lane}:"]
    for part in data["partitions"]:
        nodes = ", ".join(f"{n} {state}" for state, n in part["nodes"].items())
        lines.append(f"  partition {part['name']}{' (default)' if part['default'] else ''}: {part['available']}, time limit {part['time_limit']}, "
                     f"nodes {nodes}, CPUs {part['cpus']['allocated']}/{part['cpus']['total']} used, GPUs {', '.join(part['gres']) or 'none'}")
    jobs = data["jobs"]
    lines.append(f"{len(jobs)} job{'s' if len(jobs) != 1 else ''} in its queue:" if jobs else "No job in its queue.")
    lines += [f"  {j['id']}  {j['state'].lower():<9} {j['user']:<12} {j['name']}  {'' if j['gres'] == 'N/A' else j['gres']}  "
              f"{j['elapsed']} of {j['time_limit']}" for j in jobs[:60]]
    lines += gpu_lines(data.get("gpus"))
    return "\n".join(lines)


def gpu_lines(status: Any) -> list[str]:
    if not isinstance(status, dict) or not status.get("available"):
        return []
    lines = ["Graphics cards:" if status["gpus"] else "No graphics card on this machine."]
    for gpu in status["gpus"]:
        memory = f"{(gpu['memory_used_mb'] or 0) / 1024:.1f} of {(gpu['memory_total_mb'] or 0) / 1024:.1f} GB"
        users = ", ".join(sorted({p["user"] or f"pid {p['pid']}" for p in gpu["processes"]})) or "free"
        load = "–" if gpu["utilization"] is None else f"{gpu['utilization']:.0f} %"
        lines.append(f"  GPU {gpu['index']} {gpu['name']}: load {load}, memory {memory}, used by: {users}")
    return lines


def skill_names() -> list[str]:
    return sorted(p.name for p in SKILLS_DIR.iterdir() if (p / "SKILL.md").is_file()) if SKILLS_DIR.is_dir() else []


def skill_text(name: str) -> str:
    if name not in skill_names():
        raise KeyError(f"No skill named {name!r}. Skills: {', '.join(skill_names())}")
    return (SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")


def skill_description(name: str) -> str:
    match = re.search(r"^description:\s*(.+)$", skill_text(name), re.M)
    return match.group(1).strip() if match else ""


@tool("list_skills", "List skills", "The skills (how-to guides for agents) this server ships. Read \"nanoflipper\" before planning.")
def list_skills(client: Any, args: Args) -> str:
    return "\n".join(f"{name}: {skill_description(name)}" for name in skill_names()) or "No skill."


@tool("read_skill", "Read a skill", "The text of a skill: how nanoflipper is organised, the usual path, the rules to follow.",
      {"name": _string("Name of the skill (default: nanoflipper)")})
def read_skill(client: Any, args: Args) -> str:
    try:
        return skill_text(args.str("name") or "nanoflipper")
    except KeyError as exc:
        raise ToolError(str(exc).strip("'\"")) from None


def call(client: Any, name: str, arguments: dict[str, Any] | None = None, **hooks: Any) -> Reply:
    """Run a tool; mistakes and refusals of the server become error replies the agent can read."""
    found = TOOLS.get(name)
    if found is None:
        return Reply(f"Unknown tool '{name}'. Tools: {', '.join(TOOLS)}", error=True)
    args = Args(arguments if isinstance(arguments, dict) else {}, **hooks)
    try:
        result = found.run(client, args)
    except ApiError as exc:
        if exc.status == 401:
            return Reply(str(exc), error=True)
        return Reply(f"nanoflipper refused: {exc}" if exc.status < 500 else f"nanoflipper server error: {exc}", error=True)
    except AgentError as exc:
        return Reply(str(exc), error=True)
    reply = result if isinstance(result, Reply) else Reply(str(result))
    unknown = [key for key in args.raw if key not in args.used]
    if unknown:
        reply.text += f"\n(Ignored unknown argument{'s' if len(unknown) > 1 else ''}: {', '.join(unknown)}.)"
    return reply
