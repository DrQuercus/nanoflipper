"""Compute lanes: run the job script on the server itself, or hand it to the Slurm of a machine (over SSH).

A lane never installs or copies anything on a machine: the script is already in the run folder, on the storage the
machines share with the server, at the same path.
"""
from __future__ import annotations

import os
import re
import shlex
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from nanoflipper.config import LaneConfig
from nanoflipper.jobscript import LOG, SCRIPT

# Slurm states of a job that is still coming or running; anything else is over.
SLURM_PENDING = {"PENDING", "CONFIGURING", "REQUEUED", "REQUEUE_HOLD", "REQUEUE_FED", "RESV_DEL_HOLD", "SPECIAL_EXIT"}
SLURM_RUNNING = {"RUNNING", "COMPLETING", "SUSPENDED", "STOPPED", "RESIZING", "SIGNALING", "STAGE_OUT"}
SSH_BASE = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]


# One command for the graphics cards of a machine: the cards, the processes on them, and whose processes they are.
GPU_QUERY = ("nvidia-smi --query-gpu=index,uuid,name,utilization.gpu,memory.used,memory.total,temperature.gpu "
             "--format=csv,noheader,nounits && echo --- && "
             "nvidia-smi --query-compute-apps=gpu_uuid,pid,used_memory --format=csv,noheader,nounits && echo --- && "
             "pids=$(nvidia-smi --query-compute-apps=pid --format=csv,noheader | paste -sd, -) && "
             "{ [ -z \"$pids\" ] || ps -o pid=,user=,comm= -p \"$pids\"; }")
GPU_MAX_AGE = 15.0
AUTO = "auto"   # the lane of a simulation that goes where there is room


class LaneError(RuntimeError):
    pass


def _number(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None  # "[N/A]", "[Not Supported]"


def parse_gpus(text: str) -> list[dict[str, Any]]:
    """What GPU_QUERY printed, as one entry per card with the processes that use it."""
    cards, apps, owners = (text.split("---") + ["", ""])[:3]
    who: dict[str, tuple[str, str]] = {}
    for line in owners.splitlines():
        fields = line.split(None, 2)
        if len(fields) == 3:
            who[fields[0]] = (fields[1], fields[2])
    by_uuid: dict[str, list[dict[str, Any]]] = {}
    for line in apps.splitlines():
        fields = [f.strip() for f in line.split(",")]
        if len(fields) >= 3:
            user, command = who.get(fields[1], ("", ""))
            by_uuid.setdefault(fields[0], []).append({"pid": fields[1], "memory_mb": _number(fields[2]), "user": user, "command": command})
    gpus = []
    for line in cards.splitlines():
        fields = [f.strip() for f in line.split(",")]
        if len(fields) < 7 or not fields[0].isdigit():
            continue
        gpus.append({"index": int(fields[0]), "name": fields[2], "utilization": _number(fields[3]), "memory_used_mb": _number(fields[4]),
                     "memory_total_mb": _number(fields[5]), "temperature": _number(fields[6]), "processes": by_uuid.get(fields[1], [])})
    return gpus


def read_gpus(lane: "LocalLane | SlurmLane") -> dict[str, Any]:
    try:
        proc = lane.run(f"bash -c {shlex.quote(GPU_QUERY)}", timeout=15)
    except subprocess.TimeoutExpired:
        return {"available": False, "gpus": [], "message": "nvidia-smi did not answer within 15 s."}
    except FileNotFoundError as exc:
        return {"available": False, "gpus": [], "message": str(exc)}
    gpus = parse_gpus(proc.stdout)
    if proc.returncode != 0 and not gpus:
        return {"available": False, "gpus": [], "message": _tail(proc.stderr or proc.stdout or "nvidia-smi failed", 300)}
    return {"available": True, "gpus": gpus, "message": ""}


class _GpuWatch:
    """The graphics cards of the machine of a lane, asked at most every few seconds."""

    _gpus: tuple[float, dict[str, Any]] | None = None

    def gpu_status(self, max_age: float = GPU_MAX_AGE) -> dict[str, Any]:
        if self._gpus and time.monotonic() - self._gpus[0] < max_age:
            return self._gpus[1]
        result = read_gpus(self)  # type: ignore[arg-type]
        self._gpus = (time.monotonic(), result)
        return result


def sim_key(sim: dict[str, Any]) -> str:
    return f"{sim['project_uid']}/{sim['uid']}"


def _tail(text: str, limit: int = 500) -> str:
    return text.strip()[-limit:]


class LocalLane(_GpuWatch):
    """Runs the script with bash on the server, one process group per job."""

    def __init__(self, cfg: LaneConfig):
        self.cfg = cfg
        self._procs: dict[int, subprocess.Popen] = {}

    def launch(self, sim: dict[str, Any], run_dir: Path, gpus: list[int]) -> dict[str, Any]:
        env = os.environ.copy()
        env.setdefault("CUDA_DEVICE_ORDER", "PCI_BUS_ID")  # GPU numbers as nvidia-smi shows them
        if gpus:
            env["CUDA_VISIBLE_DEVICES"] = ",".join(str(g) for g in gpus)
        with open(run_dir / LOG, "ab") as log:
            proc = subprocess.Popen(["bash", str(run_dir / SCRIPT)], cwd=str(run_dir), env=env, stdout=log,
                                    stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        self._procs[proc.pid] = proc
        return {"pid": proc.pid, "cluster_job_id": None}

    def _alive(self, pid: int | None) -> bool:
        if not pid:
            return False
        proc = self._procs.get(pid)
        if proc is not None:
            if proc.poll() is None:
                return True
            self._procs.pop(pid, None)
            return False
        try:  # started by a previous server instance
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        try:  # ended but not reaped yet by its new parent: no longer running
            return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except (OSError, IndexError):
            return True

    def states(self, sims: list[dict[str, Any]]) -> dict[str, str]:
        """"running" or "gone" for each simulation of this lane."""
        return {sim_key(sim): "running" if self._alive(sim.get("pid")) else "gone" for sim in sims}

    def kill(self, sim: dict[str, Any]) -> None:
        pid = sim.get("pid")
        if not pid:
            return
        try:
            os.killpg(pid, signal.SIGTERM)  # GROMACS stops at its next checkpointable step, then the script reports
        except (ProcessLookupError, PermissionError):
            return

        def hard_kill() -> None:
            try:
                os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

        timer = threading.Timer(60.0, hard_kill)
        timer.daemon = True
        timer.start()

    def end_reason(self, sim: dict[str, Any]) -> str:
        return ""

    def run(self, command: str, timeout: float = 30) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)

    def test(self) -> dict[str, Any]:
        result = _test_gmx(self, "bash on the server")
        cards = read_gpus(self)
        result["output"] += "".join(f"\n{line}" for line in gpu_notes(self.cfg, result.get("gpu_support", ""), cards))
        return result

    def overview(self) -> dict[str, Any]:
        return {"available": False, "message": "The queue of the machine is shown for Slurm lanes."}


class SlurmLane(_GpuWatch):
    """Hands the script to sbatch, on the server itself or on ``cfg.ssh`` (one Slurm cluster per machine)."""

    def __init__(self, cfg: LaneConfig):
        self.cfg = cfg
        self._overview: tuple[float, dict[str, Any]] | None = None

    def _tool(self, name: str) -> str:
        return shlex.quote(f"{self.cfg.slurm_bin}/{name}") if self.cfg.slurm_bin else name

    def run(self, command: str, timeout: float = 30) -> subprocess.CompletedProcess:
        """Run a command line where the Slurm of the lane is: here, or on the machine over SSH."""
        if self.cfg.ssh:
            argv = ["ssh", *SSH_BASE, *self.cfg.ssh_options, self.cfg.ssh, command]
        else:
            argv = ["bash", "-c", command]
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)

    def launch(self, sim: dict[str, Any], run_dir: Path, gpus: list[int]) -> dict[str, Any]:
        command = f"{self._tool('sbatch')} --parsable {shlex.quote(str(run_dir / SCRIPT))}"
        try:
            proc = self.run(command, timeout=60)
        except subprocess.TimeoutExpired as exc:
            raise LaneError(f"sbatch on lane '{self.cfg.name}' did not answer within 60 s") from exc
        out = (proc.stdout + proc.stderr).strip()
        (run_dir / "submit.log").write_text(f"$ {command}\n{out}\n")
        if proc.returncode != 0:
            raise LaneError(f"Submission to lane '{self.cfg.name}' failed: {_tail(out)}")
        match = re.match(r"\s*(\d+)", proc.stdout)  # --parsable: "<job id>" or "<job id>;<cluster>"
        if not match:
            raise LaneError(f"Could not read the Slurm job number from: {_tail(out, 300)}")
        return {"pid": None, "cluster_job_id": match.group(1)}

    def states(self, sims: list[dict[str, Any]]) -> dict[str, str]:
        """"pending", "running", "gone" (left the queue) or "unknown" (Slurm did not answer) for each simulation:
        one squeue call for all the jobs of the account that runs nanoflipper on this machine."""
        try:
            proc = self.run(f"{self._tool('squeue')} -h -u \"$(id -un)\" -o '%i|%T'", timeout=30)
        except subprocess.TimeoutExpired:
            return {sim_key(sim): "unknown" for sim in sims}
        if proc.returncode != 0:
            return {sim_key(sim): "unknown" for sim in sims}
        queue = {}
        for line in proc.stdout.splitlines():
            job_id, _, state = line.strip().partition("|")
            queue[job_id.split("_")[0]] = state.strip().upper()
        out = {}
        for sim in sims:
            state = queue.get(str(sim.get("cluster_job_id") or ""))
            out[sim_key(sim)] = "gone" if state is None else "pending" if state in SLURM_PENDING else \
                "running" if state in SLURM_RUNNING else "gone"
        return out

    def kill(self, sim: dict[str, Any]) -> None:
        job_id = str(sim.get("cluster_job_id") or "")
        if job_id.isdigit():
            try:
                self.run(f"{self._tool('scancel')} {job_id}", timeout=30)
            except subprocess.TimeoutExpired:
                pass

    def end_reason(self, sim: dict[str, Any]) -> str:
        """Why Slurm ended a job that did not report (TIMEOUT, OUT_OF_MEMORY, NODE_FAIL...), when sacct knows."""
        job_id = str(sim.get("cluster_job_id") or "")
        if not job_id.isdigit():
            return ""
        try:
            proc = self.run(f"{self._tool('sacct')} -j {job_id} -X -n -P -o State,ExitCode", timeout=20)
        except subprocess.TimeoutExpired:
            return ""
        line = proc.stdout.strip().splitlines()[0] if proc.returncode == 0 and proc.stdout.strip() else ""
        return line.replace("|", ", exit code ") if line else ""

    def test(self) -> dict[str, Any]:
        """Is Slurm reachable, does it know the partition, does GROMACS start with the lines of the lane?"""
        where = f"Slurm on {self.cfg.ssh}" if self.cfg.ssh else "Slurm on the server"
        try:
            version = self.run(f"{self._tool('sinfo')} --version", timeout=20)
            parts = self.run(f"{self._tool('sinfo')} -h -o '%P'", timeout=20)
        except subprocess.TimeoutExpired:
            return {"ok": False, "output": f"{where}: no answer within 20 s"}
        except FileNotFoundError as exc:
            return {"ok": False, "output": f"{where}: {exc}"}
        if version.returncode != 0:
            return {"ok": False, "output": f"{where}: {_tail(version.stderr or version.stdout or 'sinfo failed', 400)}"}
        names = list(dict.fromkeys(p.strip().rstrip("*") for p in parts.stdout.splitlines() if p.strip()))
        out = f"{where}: {version.stdout.strip()}" + (f"\nPartitions: {', '.join(names)}" if names else "")
        ok = True
        if self.cfg.partition and self.cfg.partition not in names:
            out += f"\nUnknown partition: {self.cfg.partition}"
            ok = False
        gmx = _test_gmx(self, where)
        return {"ok": ok and gmx["ok"], "output": out + "\n" + gmx["output"], "partitions": names}

    def overview(self, max_age: float = 20.0) -> dict[str, Any]:
        """Partitions and queue of the machine (sinfo / squeue), everybody's jobs included, cached ``max_age`` s."""
        if self._overview and time.monotonic() - self._overview[0] < max_age:
            return self._overview[1]
        result = self._read_overview()
        self._overview = (time.monotonic(), result)
        return result

    def _read_overview(self) -> dict[str, Any]:
        try:
            info = self.run(f"{self._tool('sinfo')} -h -o '%P|%a|%l|%D|%T|%C|%G|%m'", timeout=15)
            queue = self.run(f"{self._tool('squeue')} -h -o '%i|%u|%T|%j|%b|%M|%l|%P'", timeout=15)
        except subprocess.TimeoutExpired:
            return {"available": False, "message": "sinfo / squeue did not answer within 15 s."}
        except FileNotFoundError as exc:
            return {"available": False, "message": str(exc)}
        if info.returncode != 0:
            return {"available": False, "message": _tail(info.stderr or info.stdout or "sinfo failed", 400)}
        partitions: dict[str, dict[str, Any]] = {}
        for line in info.stdout.splitlines():
            fields = line.strip().split("|")
            if len(fields) < 8:
                continue
            name, avail, limit, nodes, node_state, cpus, gres, mem = fields[:8]
            part = partitions.setdefault(name.rstrip("*"), {
                "name": name.rstrip("*"), "default": name.endswith("*"), "available": avail, "time_limit": limit,
                "nodes": {}, "cpus": {"allocated": 0, "idle": 0, "other": 0, "total": 0}, "gres": [], "memory_mb": mem})
            try:
                part["nodes"][node_state] = part["nodes"].get(node_state, 0) + int(nodes)
                for key, value in zip(("allocated", "idle", "other", "total"), cpus.split("/"), strict=True):
                    part["cpus"][key] += int(value)
            except ValueError:
                pass
            if gres and gres != "(null)" and gres not in part["gres"]:
                part["gres"].append(gres)
        jobs = []
        if queue.returncode == 0:
            for line in queue.stdout.splitlines():
                fields = line.strip().split("|")
                if len(fields) >= 8:
                    jobs.append(dict(zip(("id", "user", "state", "name", "gres", "elapsed", "time_limit", "partition"),
                                         fields[:8], strict=True)))
        return {"available": True, "partitions": list(partitions.values()), "jobs": jobs}


def _test_gmx(lane: LocalLane | SlurmLane, where: str) -> dict[str, Any]:
    """Does GROMACS start once the setup lines of the lane have run? (The registry's lines are read at launch.)"""
    cfg = lane.cfg
    # its version, and what it is built for: thread-MPI or MPI, and its GPU backend (what mdrun may be asked depends on it)
    script = "set -e\n" + (cfg.setup + "\n" if cfg.setup.strip() else "") + \
        f"{cfg.gmx} --version 2>&1 | grep -i -e '^gromacs version' -e '^MPI library' -e '^GPU support'"
    try:
        proc = lane.run(f"bash -c {shlex.quote(script)}", timeout=30)
    except subprocess.TimeoutExpired:
        return {"ok": False, "output": f"GROMACS ({cfg.gmx}): no answer within 30 s"}
    except FileNotFoundError as exc:
        return {"ok": False, "output": f"{where}: {exc}"}
    if proc.returncode != 0 or not proc.stdout.strip():
        hint = " (its lines come from the registry at launch: test with a real job)" if cfg.registry else ""
        return {"ok": bool(cfg.registry), "output": f"GROMACS ({cfg.gmx}) did not start{hint}: {_tail(proc.stderr or proc.stdout, 300)}"}
    lines = [line.strip() for line in proc.stdout.strip().splitlines() if line.strip()]
    backend = next((line.split(":", 1)[1].strip() for line in lines if line.lower().startswith("gpu support")), "")
    return {"ok": True, "output": "\n".join(" ".join(line.split()) for line in lines), "gpu_support": backend}


def gpu_notes(cfg: LaneConfig, backend: str, cards: dict[str, Any]) -> list[str]:
    """What an administrator should know of the GPUs of a local lane: cards the lane does not hand out, and a GPU
    backend of GROMACS that leaves work on the CPU."""
    notes = []
    found = cards.get("gpus") or []
    if found and not cfg.gpus:
        names = ", ".join(f"{gpu['index']}: {gpu['name']}" for gpu in found)
        notes.append(f"NOTE: this lane does not manage the {len(found)} graphics card(s) of the machine ({names}): every simulation "
                     "of the lane uses them, whatever number of GPUs it asks for, and the scheduler does not count them. "
                     f"To hand them out one simulation at a time: gpus = [{', '.join(str(gpu['index']) for gpu in found)}] in the lane.")
    if found and backend.lower() == "opencl":
        notes.append("NOTE: this GROMACS uses the GPU through OpenCL, which runs neither bonded forces nor the integration on the "
                     "GPU: they stay on the CPU (nanoflipper leaves those options out). A CUDA build of GROMACS runs them on an "
                     "NVIDIA card; a benchmark measures what it changes.")
    if found and backend.lower() == "disabled":
        notes.append("NOTE: this GROMACS was built without GPU support: the graphics cards of the machine are not used.")
    return notes


def make_lane(cfg: LaneConfig) -> LocalLane | SlurmLane:
    return SlurmLane(cfg) if cfg.type == "slurm" else LocalLane(cfg)


class Registry:
    """The lab's software registry: the shell lines that activate tools on a machine, read with the configured
    command (e.g. ``registre-labo env <machine> <tools>``) and kept ``cache_seconds``."""

    def __init__(self, command: str, cache_seconds: float = 600.0):
        self.command = command
        self.cache_seconds = cache_seconds
        self._cache: dict[tuple[str, tuple[str, ...]], tuple[float, str]] = {}
        self._lock = threading.Lock()

    def lines(self, machine: str, tools: list[str]) -> str:
        if not tools:
            return ""
        if not self.command:
            raise LaneError("No [registry] command is configured")
        key = (machine, tuple(tools))
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(key)
            if hit and hit[0] > now:
                return hit[1]
        command = self.command.replace("{machine}", shlex.quote(machine)).replace("{tools}", " ".join(shlex.quote(t) for t in tools))
        try:
            proc = subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=40, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as exc:
            raise LaneError("The software registry did not answer within 40 s") from exc
        if proc.returncode != 0 or not proc.stdout.strip():
            raise LaneError(f"The software registry gave no lines for {', '.join(tools)} on {machine}: "
                            f"{_tail(proc.stderr or proc.stdout, 300) or 'empty answer'}")
        text = proc.stdout.strip("\n")
        with self._lock:
            self._cache[key] = (now + self.cache_seconds, text)
        return text
