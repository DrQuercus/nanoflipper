"""Background scheduler: launches the queued simulations when their lane has room, follows the running ones."""
from __future__ import annotations

import logging
import threading
import time
import traceback
from typing import Any

from nanoflipper import jobscript
from nanoflipper.lanes import AUTO, sim_key
from nanoflipper.manager import ACTIVE, Manager

log = logging.getLogger("nanoflipper.scheduler")

LAUNCH_GRACE = 20.0   # seconds a job has to appear on its lane and write its first event
STARTING_INTERVAL = 0.5
PLACEMENT_MAX_AGE = 60.0   # how old what a machine said of its queue may be, to choose where a simulation goes
REPORT_GRACE = 10.0   # seconds a job that left its lane has to show its last event (shared storage can lag)


class Scheduler:
    def __init__(self, manager: Manager, interval: float | None = None):
        self.manager = manager
        self.interval = manager.config.scheduler_interval if interval is None else interval
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._polled: dict[str, tuple[float, dict[str, str]]] = {}   # lane -> (when, states)
        self._gone_since: dict[str, float] = {}

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="nanoflipper-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=5)

    def wake(self) -> None:
        """Something was queued or stopped: do not wait for the next round."""
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # pragma: no cover - keep the loop alive
                log.error("Scheduler error:\n%s", traceback.format_exc())
            # a job that was just launched reports within a moment: looked at sooner, to show it running
            starting = bool(self.manager.db.list_simulations(statuses=("launched",)))
            self._wake.wait(min(self.interval, STARTING_INTERVAL) if starting else self.interval)
            self._wake.clear()

    def tick(self) -> None:
        with self.manager.lock:
            self.sync_active()
            self.launch_ready()

    # ------------------------------------------------------------- follow
    def _lane_states(self, name: str, sims: list[dict[str, Any]]) -> dict[str, str]:
        """What the lane says of its jobs, asked at most every ``poll_seconds`` (one command for all of them)."""
        lane = self.manager.lanes[name]
        now = time.monotonic()
        cached = self._polled.get(name)
        if cached and now - cached[0] < lane.cfg.poll_seconds and all(sim_key(s) in cached[1] for s in sims):
            return cached[1]
        states = lane.states(sims)
        self._polled[name] = (now, states)
        return states

    def sync_active(self) -> None:
        m = self.manager
        active = [m.sync(sim) for sim in m.db.list_simulations(statuses=ACTIVE)]
        by_lane: dict[str, list[dict[str, Any]]] = {}
        for sim in active:
            if sim["status"] in ACTIVE:
                by_lane.setdefault(sim["lane"], []).append(sim)
        now = time.time()
        for name, sims in by_lane.items():
            if name not in m.lanes:
                for sim in sims:
                    m.db.update_simulation(sim["project_uid"], sim["uid"], status="failed", ended_at=now, gpus=[],
                                           error=f"Lane '{name}' no longer exists", message="Lane removed")
                continue
            states = self._lane_states(name, sims)
            for sim in sims:
                key = sim_key(sim)
                state = states.get(key, "unknown")
                if state != "gone":
                    self._gone_since.pop(key, None)
                    if state == "pending" and sim["status"] == "launched":
                        self._message(sim, f"Waiting in the Slurm queue of {name} (job {sim['cluster_job_id']})")
                    continue
                if now - (sim.get("launched_at") or 0) < LAUNCH_GRACE and sim["status"] == "launched":
                    continue
                # The job left its lane: its last event may still be on its way to this side of the shared storage.
                since = self._gone_since.setdefault(key, now)
                sim = m.sync(sim)
                if sim["status"] not in ACTIVE:
                    self._gone_since.pop(key, None)
                elif now - since >= REPORT_GRACE:
                    self._gone_since.pop(key, None)
                    m.lost(sim, m.lanes[name].end_reason(sim))

    # ------------------------------------------------------------- launch
    def launch_ready(self) -> None:
        m = self.manager
        queued = m.db.list_simulations(statuses=["queued"])
        if not queued:
            return
        active = m.db.list_simulations(statuses=ACTIVE)
        quota = m.config.max_running_per_user
        for sim in queued:
            owner = sim.get("created_by") or ""
            over_quota = bool(quota and owner and sum(1 for s in active if s.get("created_by") == owner) >= quota)
            if sim["lane"] == AUTO and not over_quota:
                chosen = self._place(sim, active)
                if chosen is None:
                    self._message(sim, "Waiting for room on a lane")
                    continue
                resources = {**sim["resources"]}
                resources.setdefault("num_cpus", m.lanes[chosen].cfg.cpus)
                m.db.update_simulation(sim["project_uid"], sim["uid"], lane=chosen, resources=resources)
                sim = {**sim, "lane": chosen, "resources": resources}
            lane = m.lanes.get(sim["lane"])
            if lane is None and sim["lane"] != AUTO:
                self._message(sim, f"Unknown lane '{sim['lane']}'")
                continue
            if over_quota:
                self._message(sim, f"Waiting: {owner} already runs {quota} simulation{'s' if quota > 1 else ''} (quota)")
                continue
            cfg = lane.cfg
            if sum(1 for s in active if s["lane"] == cfg.name) >= cfg.max_jobs:
                self._message(sim, f"Waiting for a free slot on lane '{cfg.name}'")
                continue
            need = int(sim["resources"].get("num_gpus", 0))
            gpus: list[int] = []
            if cfg.type == "local" and cfg.gpus and need > 0:
                free = self._free_gpus(cfg, active)
                if len(free) < need:
                    self._message(sim, f"Waiting for {need} free GPU{'s' if need > 1 else ''} on lane '{cfg.name}'")
                    continue
                gpus = free[:need]
            launched = self._launch(sim, gpus)
            if launched is not None:
                active.append(launched)

    def _free_gpus(self, cfg: Any, active: list[dict[str, Any]]) -> list[int]:
        """The GPUs of a local lane a new job may take, the least used first. A GPU is for one job, unless the lane
        lets several share it (gpu_share): it then takes jobs up to that number, and none from a lane that does not
        share; a GPU held by a job that does not share takes no other."""
        m = self.manager
        load: dict[int, int] = {}
        alone: set[int] = set()
        for other in active:
            lane = m.lanes.get(other["lane"])
            if lane is None or lane.cfg.type != "local":
                continue
            for gpu in other.get("gpus") or []:
                load[int(gpu)] = load.get(int(gpu), 0) + 1
                if lane.cfg.gpu_share <= 1:
                    alone.add(int(gpu))
        free = [g for g in cfg.gpus if g not in alone and load.get(g, 0) < cfg.gpu_share]
        if cfg.gpu_share <= 1:
            free = [g for g in free if not load.get(g)]
        return sorted(free, key=lambda g: (load.get(g, 0), cfg.gpus.index(g)))

    def _place(self, sim: dict[str, Any], active: list[dict[str, Any]]) -> str | None:
        """The lane for a simulation that goes where there is room, or None when every lane is full: the one whose
        machine has the fewest jobs waiting in its own queue, then the least used by nanoflipper."""
        m = self.manager
        need = int(sim["resources"].get("num_gpus", 0))
        best: tuple[int, float, int] | None = None
        chosen = None
        for order, (name, lane) in enumerate(m.lanes.items()):
            cfg = lane.cfg
            running = sum(1 for s in active if s["lane"] == name)
            if running >= cfg.max_jobs:
                continue
            if cfg.type == "local" and cfg.gpus and need > 0 and len(self._free_gpus(cfg, active)) < need:
                continue
            waiting = 0
            if cfg.type == "slurm":
                overview = lane.overview(max_age=PLACEMENT_MAX_AGE)
                if overview.get("available"):
                    waiting = sum(1 for job in overview["jobs"] if job["state"] == "PENDING")
            score = (waiting, running / max(1, cfg.max_jobs), order)
            if best is None or score < best:
                best, chosen = score, name
        return chosen

    def _message(self, sim: dict[str, Any], message: str) -> None:
        if sim.get("message") != message:
            self.manager.db.update_simulation(sim["project_uid"], sim["uid"], message=message)

    def _launch(self, sim: dict[str, Any], gpus: list[int]) -> dict[str, Any] | None:
        m = self.manager
        puid, uid = sim["project_uid"], sim["uid"]
        project = m.db.get_project(puid)
        try:
            if project is None:
                raise RuntimeError(f"Project {puid} no longer exists")
            run_dir = m.sim_dir(project, uid)
            if not run_dir.is_dir():
                raise RuntimeError(f"The run folder {run_dir} no longer exists")
            m.write_script(sim, run_dir)
            jobscript.mark_launch(run_dir, (sim.get("launches") or 0) + 1, sim["lane"])
            info = m.lanes[sim["lane"]].launch(sim, run_dir, gpus)
        except Exception as exc:
            log.error("Launch of %s/%s failed: %s", puid, uid, exc)
            m.db.update_simulation(puid, uid, status="failed", error=f"Launch failed: {exc}", message="Launch failed",
                                   ended_at=time.time())
            return None
        where = f"job {info['cluster_job_id']}" if info.get("cluster_job_id") else f"process {info.get('pid')}"
        m.db.update_simulation(puid, uid, status="launched", pid=info.get("pid"), cluster_job_id=info.get("cluster_job_id"),
                               gpus=gpus, launched_at=time.time(), launches=(sim.get("launches") or 0) + 1,
                               message=f"Launched on {sim['lane']} ({where})"
                               + (f", GPU {','.join(map(str, gpus))}" if gpus else ""))
        self._polled.pop(sim["lane"], None)
        return m.db.get_simulation(puid, uid)
