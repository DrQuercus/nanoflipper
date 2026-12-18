"""Shared fixtures: fake GROMACS / Slurm / ssh executables in the PATH, a folder of inputs, a manager."""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from fastapi.testclient import TestClient

from nanoflipper.config import parse_config
from nanoflipper.manager import Manager
from nanoflipper.scheduler import Scheduler
from nanoflipper.server.app import create_app

FAKES = Path(__file__).parent / "fakes" / "bin"

EM_MDP = "integrator = steep\nnsteps = 500\nemtol = 1000\n"
NVT_MDP = "; equilibration\nintegrator = md\ndt = 0.002\nnsteps = 5000 ; 10 ps\ntcoupl = v-rescale\n"
NPT_MDP = "integrator = md\ndt = 0.002\nnsteps = 50000\npcoupl = c-rescale\n"


def pytest_collection_modifyitems(config, items):
    real = shutil.which("gmx")
    if real and Path(real).parent != FAKES:
        return
    skip = pytest.mark.skip(reason="no real GROMACS (gmx) in the PATH")
    for item in items:
        if "gromacs" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def fakes(monkeypatch, tmp_path):
    """The fake executables first in the PATH; returns the folder where the fake Slurm keeps its jobs."""
    monkeypatch.setenv("PATH", f"{FAKES}{os.pathsep}{os.environ['PATH']}")
    slurm = tmp_path / "fake_slurm"
    monkeypatch.setenv("FAKE_SLURM_DIR", str(slurm))
    monkeypatch.setenv("FAKE_GMX_CALLS", str(tmp_path / "gmx_calls.jsonl"))
    monkeypatch.setenv("FAKE_SSH_LOG", str(tmp_path / "ssh.log"))
    return slurm


@pytest.fixture
def inputs(tmp_path) -> Path:
    """A folder of GROMACS inputs: a structure, a topology (with an included file) and three steps."""
    folder = tmp_path / "inputs" / "membrane"
    (folder / "toppar").mkdir(parents=True)
    (folder / "conf.gro").write_text("membrane protein\n0\n   5.0 5.0 8.0\n")
    (folder / "topol.top").write_text('#include "toppar/forcefield.itp"\n[ system ]\ntest\n')
    (folder / "toppar" / "forcefield.itp").write_text("[ defaults ]\n")
    (folder / "index.ndx").write_text("[ System ]\n1\n")
    (folder / "step1_em.mdp").write_text(EM_MDP)
    (folder / "step2_nvt.mdp").write_text(NVT_MDP)
    (folder / "step10_npt.mdp").write_text(NPT_MDP)
    return folder


def make_config(tmp_path: Path, lanes: list[dict[str, Any]] | None = None, **sections: Any):
    data: dict[str, Any] = {
        "server": {"data_dir": str(tmp_path / "data"), "projects_root": str(tmp_path / "projects"),
                   "import_roots": [str(tmp_path / "inputs")], **sections.pop("server", {})},
        "lanes": lanes or [{"name": "local", "type": "local", "max_jobs": 2}],
        **sections,
    }
    return parse_config(data)


@pytest.fixture
def make_manager(tmp_path, fakes):
    made = []

    def make(lanes: list[dict[str, Any]] | None = None, **sections: Any) -> Manager:
        manager = Manager(make_config(tmp_path, lanes, **sections))
        made.append(manager)
        return manager

    yield make
    for manager in made:  # no job outlives its test
        for sim in manager.db.list_simulations(statuses=("launched", "running")):
            lane = manager.lanes.get(sim["lane"])
            if lane is not None:
                lane.kill(sim)
        manager.db.close()


def run_until(manager: Manager, project: str, uid: str, statuses: tuple[str, ...], timeout: float = 20.0,
              scheduler: Scheduler | None = None) -> dict[str, Any]:
    """Tick the scheduler until the simulation reaches one of ``statuses``."""
    scheduler = scheduler or Scheduler(manager, interval=0.05)
    end = time.time() + timeout
    while time.time() < end:
        scheduler.tick()
        sim = manager.simulation(project, uid)
        if sim["status"] in statuses:
            return sim
        time.sleep(0.05)
    raise AssertionError(f"{project}/{uid} is still {manager.simulation(project, uid)['status']}: "
                         f"{manager.simulation(project, uid)['message']}\n{manager.log_tail(project, uid)['text']}")


def new_simulation(manager: Manager, inputs: Path, **kwargs: Any) -> dict[str, Any]:
    projects = manager.db.list_projects() or [manager.create_project("Test project", owner="alice")]
    project = projects[0]
    kwargs.setdefault("title", "Membrane run")
    kwargs.setdefault("created_by", "alice")
    return manager.create_simulation(project["uid"], input_dir=str(inputs), roots=manager.import_roots([project]), **kwargs)


# ------------------------------------------- a server, and a CryoPlug to ask who people are
ACCOUNTS = {  # what the fake CryoPlug knows: session cookies and API tokens -> accounts
    "cookie:session-of-alice": {"username": "alice", "full_name": "Alice A.", "email": "alice@lab.example", "role": "user"},
    "cookie:session-of-bob": {"username": "bob", "full_name": "Bob B.", "email": "", "role": "user"},
    "cookie:session-of-root": {"username": "remi", "full_name": "", "email": "", "role": "admin"},
    "bearer:cpt_token-of-alice": {"username": "alice", "full_name": "Alice A.", "email": "", "role": "user"},
    "bearer:cpt_token-of-bob": {"username": "bob", "full_name": "Bob B.", "email": "", "role": "user"},
    "cookie:session-must-change": {"username": "carol", "role": "user", "must_change_password": True},
    "cookie:session-builtin": {"username": "", "role": "admin", "builtin": True},
}


class FakeCryoPlug(BaseHTTPRequestHandler):
    """Answers GET /api/me as CryoPlug does: the account of the session cookie or of the API token, else 401."""
    calls: list[str] = []

    def do_GET(self):  # noqa: N802
        type(self).calls.append(self.path)
        key = ""
        cookie = self.headers.get("Cookie", "")
        if cookie.startswith(f"cryoplug_session_{self.server.server_port}="):
            key = "cookie:" + cookie.split("=", 1)[1]
        elif self.headers.get("Authorization", "").startswith("Bearer "):
            key = "bearer:" + self.headers["Authorization"][7:]
        account = ACCOUNTS.get(key) if self.path == "/api/me" else None
        body = json.dumps(account if account else {"detail": "Authentication required"}).encode()
        self.send_response(200 if account else 401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def cryoplug():
    FakeCryoPlug.calls = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeCryoPlug)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def make_app(tmp_path, fakes):
    apps = []

    def make(auth: dict | None = None, lanes=None, **sections) -> TestClient:
        config = make_config(tmp_path, lanes, **({"auth": auth} if auth else {}), **sections)
        app = create_app(config, start_scheduler=False)
        apps.append(app)
        return TestClient(app, base_url="http://localhost")

    yield make
    for app in apps:
        manager = app.state.manager
        for sim in manager.db.list_simulations(statuses=("launched", "running")):
            manager.lanes[sim["lane"]].kill(sim)
        manager.db.close()


def cryoplug_auth(server, **more) -> dict:
    return {"mode": "cryoplug", "cryoplug": {"url": f"http://127.0.0.1:{server.server_port}", "cache_seconds": 60,
                                             "login_url": "http://nrrf-hpc:39500/"}, **more}


def as_user(client: TestClient, server, name: str) -> dict:
    return {"Cookie": f"cryoplug_session_{server.server_port}=session-of-{name}"}


@pytest.fixture
def amber_calls(monkeypatch, tmp_path) -> Path:
    path = tmp_path / "amber_calls.jsonl"
    monkeypatch.setenv("FAKE_AMBER_CALLS", str(path))
    return path


@pytest.fixture
def amber_manager(tmp_path):
    lane = {"name": "local", "type": "local", "max_jobs": 1, "cpus": 2, "gmx": "gmx", "mdrun_flags": "-ntmpi 1"}
    section = {"ambertools": True, "amber_python": os.environ.get("NANOFLIPPER_AMBER_PYTHON", "python3"),
               "packmol_memgen_options": "--nloop 5 --nloop_all 10 --writeout 4"}       # a quick packing: the test is of the chain, not of the bilayer
    manager = Manager(make_config(tmp_path, [lane], builder=section))
    yield manager
    for sim in manager.db.list_simulations(statuses=("launched", "running")):
        manager.lanes[sim["lane"]].kill(sim)
    manager.db.close()
