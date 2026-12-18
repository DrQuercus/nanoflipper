"""The web server: who is let in (CryoPlug's sessions and tokens, the rescue account), who sees what, the API."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nanoflipper.config import ConfigError
from nanoflipper.server import auth as authmod
from nanoflipper.server.app import create_app

import edrfile
from conftest import make_config, run_until

ACCOUNTS = {  # what the fake CryoPlug knows: session cookies and API tokens -> accounts
    "cookie:session-of-alice": {"username": "alice", "full_name": "Alice A.", "email": "alice@lab.example", "role": "user"},
    "cookie:session-of-bob": {"username": "bob", "full_name": "Bob B.", "email": "", "role": "user"},
    "cookie:session-of-root": {"username": "remi", "full_name": "", "email": "", "role": "admin"},
    "bearer:cpt_token-of-alice": {"username": "alice", "full_name": "Alice A.", "email": "", "role": "user"},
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


# ------------------------------------------------------------ who is let in
def test_without_login_nanoflipper_answers_on_localhost_only(make_app):
    client = make_app()
    assert client.get("/api/me").json() == {"username": "", "full_name": "", "email": "", "role": "admin", "via": "local", "builtin": True}
    assert client.get("/api/me", headers={"Host": "evil.example"}).status_code == 403  # DNS rebinding
    assert client.post("/api/projects", json={"title": "x"}, headers={"Origin": "http://evil.example"}).status_code == 403


def test_mode_none_refuses_to_listen_on_the_network(tmp_path, fakes):
    with pytest.raises(ConfigError, match="mode"):
        create_app(make_config(tmp_path, server={"host": "0.0.0.0"}))


def test_a_cryoplug_session_opens_the_same_account(make_app, cryoplug):
    client = make_app(cryoplug_auth(cryoplug))
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/me").json()["auth"] == "cryoplug"
    me = client.get("/api/me", headers=as_user(client, cryoplug, "alice")).json()
    assert me == {"username": "alice", "full_name": "Alice A.", "email": "alice@lab.example", "role": "user",
                  "via": "session", "builtin": None}
    assert client.get("/api/me", headers=as_user(client, cryoplug, "root")).json()["role"] == "admin"
    assert client.get("/api/me", headers={"Cookie": f"cryoplug_session_{cryoplug.server_port}=not-a-session"}).status_code == 401


def test_a_cryoplug_api_token_acts_for_its_account_with_fewer_rights(make_app, cryoplug):
    client = make_app(cryoplug_auth(cryoplug))
    token = {"Authorization": "Bearer cpt_token-of-alice"}
    assert client.get("/api/me", headers=token).json()["via"] == "token"
    project = client.post("/api/projects", json={"title": "Membranes"}, headers=token)
    assert project.status_code == 200 and project.json()["owner"] == "alice"
    assert client.delete("/api/projects/P1", headers=token).status_code == 403          # an agent deletes nothing
    assert client.post("/api/lanes/local/test", headers=token).status_code == 403       # nor touches the lanes
    assert client.delete("/api/projects/P1", headers=as_user(client, cryoplug, "alice")).status_code == 200
    assert client.get("/api/me", headers={"Authorization": "Bearer cpt_wrong-token"}).status_code == 401


def test_cryoplug_answers_are_cached_and_refusals_too(make_app, cryoplug):
    client = make_app(cryoplug_auth(cryoplug))
    for _ in range(5):
        assert client.get("/api/me", headers=as_user(client, cryoplug, "alice")).status_code == 200
        assert client.get("/api/me", headers=as_user(client, cryoplug, "nobody")).status_code == 401
    assert len(FakeCryoPlug.calls) == 2


def test_accounts_cryoplug_would_not_let_work_are_refused(make_app, cryoplug):
    client = make_app(cryoplug_auth(cryoplug))
    port = cryoplug.server_port
    # CryoPlug without accounts answers "the owner" to anybody: that must never open nanoflipper.
    assert client.get("/api/me", headers={"Cookie": f"cryoplug_session_{port}=session-builtin"}).status_code == 401
    assert client.get("/api/me", headers={"Cookie": f"cryoplug_session_{port}=session-must-change"}).status_code == 401
    assert "no user accounts" in client.app.state.auth.cryoplug.last_error


def test_admins_can_be_named_in_the_configuration(make_app, cryoplug):
    client = make_app(cryoplug_auth(cryoplug, admins=["Bob"]))
    assert client.get("/api/me", headers=as_user(client, cryoplug, "bob")).json()["role"] == "admin"
    assert client.get("/api/me", headers=as_user(client, cryoplug, "alice")).json()["role"] == "user"


def test_cryoplug_down_means_nobody_in_but_the_rescue_account(make_app, cryoplug):
    rescue = {"username": "admin", "password_hash": authmod.hash_password("correct horse battery")}
    client = make_app({"mode": "cryoplug", "cryoplug": {"url": "http://127.0.0.1:9", "timeout": 0.5}, "rescue": rescue})
    assert client.get("/api/me", headers=as_user(client, cryoplug, "alice")).status_code == 401
    page = client.get("/", headers={"Accept": "text/html"}, follow_redirects=False)
    assert page.status_code == 303 and page.headers["location"] == "/login?next=%2F"
    assert "Rescue administrator" in client.get("/login").text
    wrong = client.post("/login", data={"username": "admin", "password": "guess", "next": "/"}, follow_redirects=False)
    assert wrong.status_code == 401 and "Wrong user name or password" in wrong.text
    ok = client.post("/login", data={"username": "Admin", "password": "correct horse battery", "next": "//evil.example"},
                     follow_redirects=False)
    assert ok.status_code == 303 and ok.headers["location"] == "/"       # no open redirection
    assert "HttpOnly" in ok.headers["set-cookie"] and "SameSite=lax" in ok.headers["set-cookie"]
    assert client.get("/api/me").json() == {"username": "admin", "full_name": "Rescue administrator", "email": "",
                                            "role": "admin", "via": "rescue", "builtin": None}
    client.get("/logout", follow_redirects=False)
    assert client.get("/api/me").status_code == 401


def test_wrong_rescue_passwords_lock_the_address_out(make_app):
    rescue = {"username": "admin", "password_hash": authmod.hash_password("correct horse battery")}
    client = make_app({"mode": "local", "rescue": rescue})
    for _ in range(5):
        assert client.post("/login", data={"username": "admin", "password": "guess"}).status_code == 401
    locked = client.post("/login", data={"username": "admin", "password": "correct horse battery"}, follow_redirects=False)
    assert locked.status_code == 429


def test_the_login_page_sends_people_to_cryoplug(make_app, cryoplug):
    client = make_app(cryoplug_auth(cryoplug))
    page = client.get("/login?next=/%23/projects/P1").text
    assert 'href="http://nrrf-hpc:39500/"' in page and "Rescue administrator" not in page
    logged_in = client.get("/login", headers=as_user(client, cryoplug, "alice"), follow_redirects=False)
    assert logged_in.status_code == 303 and logged_in.headers["location"] == "/"
    assert client.get("/css/app.css").status_code == 200 and client.get("/favicon.svg").status_code == 200


def test_the_session_is_sent_to_cryoplug_only_and_no_redirection_is_followed(make_app):
    class Redirecting(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:9/elsewhere")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Redirecting)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = make_app({"mode": "cryoplug", "cryoplug": {"url": f"http://127.0.0.1:{server.server_port}"}})
        assert client.get("/api/me", headers={"Cookie": f"cryoplug_session_{server.server_port}=session-of-alice"}).status_code == 401
    finally:
        server.shutdown()
        server.server_close()


# ------------------------------------------------------------ who sees what
def test_projects_belong_to_their_owner_and_members(make_app, cryoplug):
    client = make_app(cryoplug_auth(cryoplug))
    alice, bob, root = (as_user(client, cryoplug, n) for n in ("alice", "bob", "root"))
    assert client.post("/api/projects", json={"title": "KcsA in POPC"}, headers=alice).json()["uid"] == "P1"
    assert [p["uid"] for p in client.get("/api/projects", headers=alice).json()] == ["P1"]
    assert client.get("/api/projects", headers=bob).json() == []
    assert client.get("/api/projects/P1", headers=bob).status_code == 404        # as if it did not exist
    assert client.get("/api/projects/P1", headers=root).status_code == 200       # administrators see everything
    shared = client.patch("/api/projects/P1", json={"members": ["Bob"]}, headers=alice)
    assert shared.json()["members"] == ["bob"]
    assert client.get("/api/projects/P1", headers=bob).json()["can_manage"] is False
    assert client.patch("/api/projects/P1", json={"title": "mine now"}, headers=bob).status_code == 403
    assert client.delete("/api/projects/P1", headers=bob).status_code == 403
    assert client.post("/api/projects", json={"title": ""}, headers=bob).status_code == 400
    actions = [(e["username"], e["action"]) for e in client.get("/api/audit", headers=root).json()]
    assert ("alice", "create_project") in actions and ("alice", "update_project") in actions
    assert client.get("/api/audit", headers=alice).status_code == 403


def test_import_folders_are_limited_to_the_allowed_roots(make_app, cryoplug, inputs, tmp_path):
    client = make_app(cryoplug_auth(cryoplug))
    alice, bob = as_user(client, cryoplug, "alice"), as_user(client, cryoplug, "bob")
    client.post("/api/projects", json={"title": "A"}, headers=alice)
    roots = client.get("/api/fs", headers=alice).json()
    assert str(tmp_path / "inputs") in [f["path"] for f in roots["folders"]]
    listing = client.get("/api/fs", params={"path": str(inputs)}, headers=alice).json()
    assert listing["detected"]["structure"] == "conf.gro" and listing["detected"]["steps"][-1] == "step10_npt.mdp"
    assert client.get("/api/fs", params={"path": "/etc"}, headers=alice).status_code == 403
    project_dir = client.get("/api/projects/P1", headers=alice).json()["dir"]
    assert client.get("/api/fs", params={"path": project_dir}, headers=alice).status_code == 200
    assert client.get("/api/fs", params={"path": project_dir}, headers=bob).status_code == 403   # not his project


# ---------------------------------------------------------- the simulations
def test_a_simulation_from_creation_to_its_files(make_app, inputs):
    client = make_app()
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Membranes"})
    created = client.post("/api/projects/P1/simulations", json={"title": "First run", "input_dir": str(inputs), "queue": True})
    assert created.status_code == 200, created.text
    sim = created.json()
    assert sim["status"] == "queued" and sim["folder"].endswith("/P1/S1") and len(sim["steps"]) == 3
    assert client.get("/api/queue").json()[0]["uid"] == "S1"
    run_until(manager, "P1", "S1", ("completed", "failed"))
    sim = client.get("/api/projects/P1/simulations/S1").json()
    assert sim["status"] == "completed" and sim["progress"] == 1.0
    assert "all steps completed" in client.get("/api/projects/P1/simulations/S1/log").json()["text"]
    files = {f["path"] for f in client.get("/api/projects/P1/simulations/S1/files").json()}
    assert {"conf.gro", "job.sh", "events.tsv", "step10_npt.gro", "toppar/forcefield.itp"} <= files
    final = client.get("/api/projects/P1/simulations/S1/file", params={"path": "step10_npt.gro"})
    assert final.text == "final structure of step10_npt\n" and final.headers["content-type"].startswith("text/plain")
    assert "attachment" in client.get("/api/projects/P1/simulations/S1/file", params={"path": "step10_npt.edr"}).headers["content-disposition"]
    for escape in ("../../../data/nanoflipper.sqlite", "/etc/passwd", "toppar/../../S1/../../../data/session_secret"):
        assert client.get("/api/projects/P1/simulations/S1/file", params={"path": escape}).status_code in (400, 404)
    assert client.get("/api/projects/P1").json()["status_counts"] == {"completed": 1}
    assert client.post("/api/projects/P1/simulations/S1/queue").status_code == 409
    deleted = client.delete("/api/projects/P1/simulations/S1").json()
    assert deleted["folder_kept"].endswith("/P1/S1") and Path(deleted["folder_kept"]).is_dir()   # data is never removed


def test_curves_and_structures_of_a_simulation(make_app, inputs):
    client = make_app()
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Membranes"})
    client.post("/api/projects/P1/simulations", json={"title": "Run", "input_dir": str(inputs), "queue": True})
    run_until(manager, "P1", "S1", ("completed", "failed"))
    sim = client.get("/api/projects/P1/simulations/S1").json()
    assert sim["current"] == {} and sim["steps"][1]["ns_per_day"] == 123.456 and "ns_per_day" not in sim["steps"][0]
    folder = Path(sim["folder"])
    base = "/api/projects/P1/simulations/S1"
    # the energy file of a step (the fake GROMACS writes none)
    edrfile.write(folder / "step2_nvt.edr", [("Potential", "kJ/mol"), ("Temperature", "K")],
                  [(i * 10.0, i * 5000, [-5000.0 - i, 300.0 + i]) for i in range(4)])
    energies = client.get(f"{base}/energies", params={"step": "step2_nvt", "terms": "Temperature"}).json()
    assert energies["frames"] == 4 and energies["times"] == [0.0, 10.0, 20.0, 30.0] and energies["kind"] == "md"
    assert [t["name"] for t in energies["terms"]] == ["Temperature"] and energies["terms"][0]["values"] == [300.0, 301.0, 302.0, 303.0]
    assert [t["name"] for t in energies["available"]] == ["Potential", "Temperature"]
    assert len(client.get(f"{base}/energies", params={"step": "step2_nvt"}).json()["terms"]) == 2
    assert client.get(f"{base}/energies", params={"step": "step10_npt"}).json()["frames"] == 0      # nothing written
    assert client.get(f"{base}/energies", params={"step": "../../secret"}).status_code == 404
    # a structure for the 3D view, with and without its water
    (folder / "solvated.gro").write_text(
        "Lipid in water\n    3\n    1POPC   PO4    1   1.000   1.000   1.000\n    2W        W    2   2.000   2.000   2.000\n"
        "    3SOL     OW    3   3.000   3.000   3.000\n   4.00000   4.00000   4.00000\n")
    wet = client.get(f"{base}/structure", params={"path": "solvated.gro"})
    dry = client.get(f"{base}/structure", params={"path": "solvated.gro", "water": "false"})
    assert wet.text.splitlines()[1].strip() == "3" and dry.text.splitlines()[1].strip() == "1" and "POPC" in dry.text
    assert dry.headers["content-type"].startswith("text/plain")
    assert client.get(f"{base}/structure", params={"path": "topol.top"}).status_code == 400
    (folder.parent / "outside.gro").write_text("a structure of another folder\n")
    assert client.get(f"{base}/structure", params={"path": "../outside.gro"}).status_code in (400, 404)


def test_a_running_simulation_blocks_deletion_until_it_is_stopped(make_app, inputs, monkeypatch):
    monkeypatch.setenv("FAKE_GMX_SLEEP", "30")
    client = make_app()
    manager = client.app.state.manager
    client.post("/api/projects", json={"title": "Membranes"})
    client.post("/api/projects/P1/simulations", json={"title": "Long", "input_dir": str(inputs), "queue": True})
    run_until(manager, "P1", "S1", ("running",))
    assert client.delete("/api/projects/P1/simulations/S1").status_code == 409
    assert client.delete("/api/projects/P1").status_code == 409
    assert client.post("/api/projects/P1/simulations/S1/kill").json()["message"] == "Stopping…"
    run_until(manager, "P1", "S1", ("killed",))
    assert client.post("/api/projects/P1/simulations/S1/kill").status_code == 409


def test_bad_simulation_requests_say_what_to_fix(make_app, inputs):
    client = make_app()
    client.post("/api/projects", json={"title": "Membranes"})
    for body, message in (({"title": "x", "input_dir": "/etc"}, "outside the folders"),
                          ({"title": "x", "input_dir": str(inputs), "lane": "rfws"}, "Unknown lane 'rfws' (lanes: local)"),
                          ({"title": "x", "input_dir": str(inputs), "command": "id"}, "Unknown field(s): command"),
                          ({"title": "x", "input_dir": str(inputs), "steps": ["nope.mdp"]}, "nope.mdp is not in")):
        answer = client.post("/api/projects/P1/simulations", json=body)
        assert answer.status_code in (400, 403) and message in answer.json()["detail"], answer.text
    assert client.get("/api/projects/P1/simulations/S9").status_code == 404


def test_lanes_show_their_load_and_only_administrators_their_wiring(make_app, cryoplug):
    lanes = [{"name": "rfhpc6", "type": "slurm", "ssh": "nanoflipper@rfhpc6", "partition": "gpu", "setup": "export X=1"},
             {"name": "local", "type": "local"}]
    client = make_app(cryoplug_auth(cryoplug), lanes=lanes)
    alice, root = as_user(client, cryoplug, "alice"), as_user(client, cryoplug, "root")
    seen = client.get("/api/lanes", headers=alice).json()
    assert [lane["name"] for lane in seen] == ["rfhpc6", "local"] and seen[0]["default"] and seen[0]["machine"] == "rfhpc6"
    assert "setup" not in seen[0] and "ssh" not in seen[0]
    assert client.get("/api/lanes", headers=root).json()[0]["ssh"] == "nanoflipper@rfhpc6"
    assert client.post("/api/lanes/rfhpc6/test", headers=alice).status_code == 403
    assert client.post("/api/lanes/rfhpc6/test", headers=root).json()["ok"] is True
    overview = client.get("/api/lanes/rfhpc6/overview", headers=alice).json()
    assert overview["available"] and overview["partitions"][0]["name"] == "gpu"
    assert client.get("/api/lanes/nowhere/overview", headers=alice).status_code == 404


def test_the_queue_shows_the_load_without_the_details_of_other_projects(make_app, cryoplug, inputs):
    client = make_app(cryoplug_auth(cryoplug))
    alice, bob = as_user(client, cryoplug, "alice"), as_user(client, cryoplug, "bob")
    client.post("/api/projects", json={"title": "Secret target"}, headers=alice)
    client.post("/api/projects/P1/simulations", json={"title": "Confidential", "input_dir": str(inputs), "queue": True}, headers=alice)
    mine, theirs = client.get("/api/queue", headers=alice).json()[0], client.get("/api/queue", headers=bob).json()[0]
    assert mine["title"] == "Confidential" and mine["project_title"] == "Secret target"
    assert theirs["lane"] == "local" and theirs["created_by"] == "alice" and "title" not in theirs and "uid" not in theirs


def test_the_interface_and_its_modules_are_served(make_app):
    client = make_app()
    page = client.get("/")
    assert page.status_code == 200 and "nanoflipper" in page.text
    assert page.headers["x-frame-options"] == "SAMEORIGIN" and page.headers["x-content-type-options"] == "nosniff"
    info = client.get("/api/info").json()
    assert info["auth"] == "none" and info["lanes"][0]["name"] == "local" and info["molstar"]["local"] is False
