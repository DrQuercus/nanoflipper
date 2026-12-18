"""The MCP server and its tools: over HTTP on the server (/mcp), and over stdio against a running server."""
from __future__ import annotations

import io
import json
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

import edrfile
from conftest import run_until
from nanoflipper.agent import tools as toolmod
from nanoflipper.agent.client import HttpClient
from nanoflipper.agent.mcp import PROTOCOL_VERSIONS, Server, serve_stdio
from test_server import as_user, cryoplug, cryoplug_auth, make_app  # noqa: F401 - fixtures


def rpc(client, method: str, params: dict | None = None, msg_id: int = 1, headers: dict | None = None):
    body = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        body["params"] = params
    return client.post("/mcp", json=body, headers=headers or {})


def call(client, name: str, arguments: dict | None = None, headers: dict | None = None) -> tuple[str, bool]:
    answer = rpc(client, "tools/call", {"name": name, "arguments": arguments or {}}, headers=headers)
    assert answer.status_code == 200, answer.text
    result = answer.json()["result"]
    return result["content"][0]["text"], bool(result.get("isError"))


def test_the_protocol_handshake_and_what_is_offered(make_app):
    client = make_app()
    hello = rpc(client, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}})
    result = hello.json()["result"]
    assert result["protocolVersion"] == "2025-06-18" and result["serverInfo"]["name"] == "nanoflipper"
    assert "tools" in result["capabilities"] and "read the skill" in result["instructions"]
    assert rpc(client, "initialize", {"protocolVersion": "1999-01-01"}).json()["result"]["protocolVersion"] == PROTOCOL_VERSIONS[0]
    assert client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    assert rpc(client, "ping").json()["result"] == {}
    tools = rpc(client, "tools/list").json()["result"]["tools"]
    names = [t["name"] for t in tools]
    assert names == list(toolmod.TOOLS) and {"server_status", "create_simulation", "get_energies", "wait_for_simulations"} <= set(names)
    for tool in tools:
        assert tool["inputSchema"]["type"] == "object" and tool["description"] and tool["annotations"]["openWorldHint"] is False
        assert set(tool["inputSchema"]["required"]) <= set(tool["inputSchema"]["properties"])
    assert not any("delete" in name or "remove" in name for name in names)
    stop = next(t for t in tools if t["name"] == "stop_simulation")
    assert stop["annotations"]["destructiveHint"] and not stop["annotations"]["readOnlyHint"]
    resources = rpc(client, "resources/list").json()["result"]["resources"]
    assert resources[0]["uri"] == "nanoflipper://skills/nanoflipper"
    skill = rpc(client, "resources/read", {"uri": "nanoflipper://skills/nanoflipper"}).json()["result"]["contents"][0]
    assert skill["mimeType"] == "text/markdown" and "Ask before queueing" in skill["text"]
    assert rpc(client, "resources/read", {"uri": "nanoflipper://skills/nothing"}).json()["error"]["code"] == -32002
    prompts = rpc(client, "prompts/list").json()["result"]["prompts"]
    assert [p["name"] for p in prompts] == ["run_inputs", "check_simulation"]
    prompt = rpc(client, "prompts/get", {"name": "check_simulation", "arguments": {"simulation": "P1/S3"}}).json()["result"]
    assert "P1/S3" in prompt["messages"][0]["content"]["text"]
    assert rpc(client, "prompts/get", {"name": "check_simulation"}).json()["error"]["code"] == -32602
    assert rpc(client, "no/such/method").json()["error"]["code"] == -32601
    assert rpc(client, "tools/call", {"name": "format_disk"}).json()["error"]["code"] == -32602


def test_the_transport_refuses_what_it_does_not_speak(make_app):
    client = make_app()
    assert client.get("/mcp").status_code == 405 and client.delete("/mcp").status_code == 405
    broken = client.post("/mcp", content=b"{not json", headers={"Content-Type": "application/json"})
    assert broken.status_code == 400 and broken.json()["error"]["code"] == -32700
    assert client.post("/mcp", json={"id": 1, "method": "ping"}).json()["error"]["code"] == -32600
    old = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"MCP-Protocol-Version": "1999-01-01"})
    assert old.status_code == 400
    batch = client.post("/mcp", json=[{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "method": "notifications/initialized"},
                                      {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]).json()
    assert [reply["id"] for reply in batch] == [1, 2]
    cross_site = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"Origin": "http://evil.example"})
    assert cross_site.status_code == 403


def test_an_agent_goes_from_the_inputs_to_the_results(make_app, inputs, monkeypatch):
    client = make_app()
    manager = client.app.state.manager
    status, error = call(client, "server_status")
    assert not error and "Lanes:" in status and "local (default)" in status and "Nothing waits or runs" in status
    assert "No project yet" in call(client, "list_projects")[0]
    assert "Created project P1" in call(client, "create_project", {"title": "Membranes", "description": "Tests"})[0]
    assert 'P1  "Membranes"' in call(client, "list_projects")[0]
    roots, _ = call(client, "browse_inputs")
    assert str(inputs.parent.parent) in roots
    above, _ = call(client, "browse_inputs", {"path": str(inputs.parent)})
    assert "Inputs found below" in above and str(inputs) in above
    found, _ = call(client, "browse_inputs", {"path": str(inputs)})
    assert "starting structure: conf.gro" in found and "step10_npt: 100 ps of molecular dynamics (time step 2 fs)" in found
    assert f'input_dir="{inputs}"' in found
    created, error = call(client, "create_simulation", {"project": "p1", "title": "First", "input_dir": str(inputs),
                                                         "production_ns": 0.5, "num_cpus": "4", "maxwarn": 1})
    assert not error and "Created P1/S1" in created and "building" in created and "not queued yet" in created
    assert "step10_npt: 500 ps of molecular dynamics" in created
    assert manager.simulation("P1", "S1")["resources"]["num_cpus"] == 4 and manager.simulation("P1", "S1")["spec"]["maxwarn"] == 1
    assert "Not queued yet" in call(client, "get_simulation", {"simulation": "P1/S1"})[0]
    assert "P1/S1 is queued" in call(client, "queue_simulation", {"project": "P1", "simulation": "S1"})[0]
    run_until(manager, "P1", "S1", ("completed", "failed"))     # the scheduler does not run by itself in the tests
    waited, error = call(client, "wait_for_simulations", {"simulations": ["P1/S1"], "timeout_minutes": 1})
    assert not error and waited.startswith("All ended") and "completed" in waited
    state, _ = call(client, "get_simulation", {"project": "1", "simulation": "1"})
    assert "— completed" in state and "step2_nvt" in state and "123.456 ns/day" in state and "Folder:" in state
    project, _ = call(client, "get_project", {"project": "P1"})
    assert "P1/S1  completed  3/3 steps  lane local" in project
    log, _ = call(client, "get_simulation_log", {"simulation": "P1/S1", "lines": 5})
    assert "all steps completed" in log and len(log.splitlines()) == 6
    assert "hold \"grompp\"" in call(client, "get_simulation_log", {"simulation": "P1/S1", "search": "GROMPP"})[0]
    assert "No line" in call(client, "get_simulation_log", {"simulation": "P1/S1", "search": "fatal error"})[0]
    files, _ = call(client, "list_simulation_files", {"simulation": "P1/S1"})
    assert "step10_npt.gro" in files and "job.sh" in files
    mdp, _ = call(client, "read_simulation_file", {"simulation": "P1/S1", "path": "step10_npt.mdp"})
    assert "nsteps                   = 250000" in mdp
    refused, error = call(client, "read_simulation_file", {"simulation": "P1/S1", "path": "step10_npt.xtc"})
    assert error and "not a text file" in refused
    escape, error = call(client, "read_simulation_file", {"simulation": "P1/S1", "path": "../../../data/session_secret.txt"})
    assert error
    # energies: the fake GROMACS writes none, a file is put in its place
    folder = Path(manager.describe(manager.simulation("P1", "S1"))["folder"])
    edrfile.write(folder / "step10_npt.edr", [("Temperature", "K"), ("Density", "kg/m^3")],
                  [(i * 10.0, i * 5000, [300.0 + (i % 2), 900.0 + 10 * i]) for i in range(10)])
    energies, error = call(client, "get_energies", {"simulation": "P1/S1"})
    assert not error and "step10_npt (completed): 10 frames, 0 ps to 90 ps" in energies
    density = next(line for line in energies.splitlines() if line.startswith("Density"))
    assert density.split()[1:6] == ["990", "945", "28.7228", "920", "970"] and density.endswith("kg/m^3")
    assert "Not in this file: Pressure, Potential" in energies and "Terms of this file: Temperature, Density" in energies
    # the fake GROMACS leaves a text file in place of the energies of the other steps
    assert "cannot be read" in call(client, "get_energies", {"simulation": "P1/S1", "step": "step2_nvt"})[0]
    (folder / "step2_nvt.edr").unlink()
    assert "has not written any energy" in call(client, "get_energies", {"simulation": "P1/S1", "step": "step2_nvt.mdp"})[0]
    extended, error = call(client, "extend_simulation", {"simulation": "P1/S1", "time_ns": 0.5})
    assert not error and "step10_npt now runs to 1 ns" in extended
    run_until(manager, "P1", "S1", ("completed", "failed"))
    assert "Read \"nanoflipper\"" in call(client, "list_skills")[0] or "nanoflipper:" in call(client, "list_skills")[0]
    assert "# nanoflipper" in call(client, "read_skill")[0]


def test_mistakes_are_answered_with_what_to_do(make_app, inputs):
    client = make_app()
    call(client, "create_project", {"title": "Membranes"})
    for name, arguments, expected in [
        ("get_project", {"project": "membranes"}, "not a project id"),
        ("get_project", {"project": "P7"}, "Project P7 not found"),
        ("get_simulation", {"simulation": "S1"}, "Give 'project'"),
        ("get_simulation", {"simulation": "P1/S9"}, "not found"),
        ("create_simulation", {"project": "P1", "title": "x"}, "Give 'input_dir'"),
        ("create_simulation", {"project": "P1", "title": "x", "input_dir": "/etc"}, "outside the folders"),
        ("create_simulation", {"project": "P1", "title": "x", "input_dir": str(inputs), "lane": "moon"}, "Unknown lane"),
        ("create_simulation", {"project": "P1", "title": "x", "input_dir": str(inputs), "maxwarn": "many"}, "must be a number"),
        ("create_simulation", {"project": "P1", "title": "x", "input_dir": str(inputs), "steps": ["step1_em"], "production_ns": 1},
         "has none"),
        ("extend_simulation", {"simulation": "P1/S1", "time_ns": 5}, "not found"),
        ("wait_for_simulations", {"simulations": ["S1"]}, "with its project"),
        ("lane_overview", {"lane": "moon"}, "Lane moon not found"),
        ("read_skill", {"name": "cooking"}, "No skill named"),
    ]:
        text, error = call(client, name, arguments)
        assert error and expected in text, (name, text)
    text, error = call(client, "list_projects", {"colour": "blue"})
    assert not error and "Ignored unknown argument: colour" in text
    local, _ = call(client, "lane_overview", {"lane": "local"})
    assert "The queue of the machine is shown for Slurm lanes" in local and "Graphics cards:" in local
    auto, error = call(client, "create_simulation", {"project": "P1", "title": "Anywhere", "input_dir": str(inputs), "lane": "auto"})
    assert not error and "on lane auto" in auto


def test_an_agent_has_the_rights_of_its_token_and_no_more(make_app, cryoplug, inputs, monkeypatch):
    monkeypatch.setenv("FAKE_GMX_SLEEP", "30")
    client = make_app(cryoplug_auth(cryoplug))
    alice = {"Authorization": "Bearer cpt_token-of-alice"}
    bob = {"Authorization": "Bearer cpt_token-of-bob"}
    assert rpc(client, "ping").status_code == 401                                    # no credential
    assert rpc(client, "ping", headers={"Authorization": "Bearer cpt_wrong-token"}).status_code == 401
    assert "You act as Alice" in call(client, "server_status", headers=alice)[0]
    call(client, "create_project", {"title": "Alice's"}, headers=alice)
    created, error = call(client, "create_simulation", {"project": "P1", "title": "Run", "input_dir": str(inputs), "queue": True}, headers=alice)
    assert not error and "It is queued" in created
    run_until(client.app.state.manager, "P1", "S1", ("running",))
    # someone else sees neither the project nor its simulation, and cannot stop it
    assert "No project yet" in call(client, "list_projects", headers=bob)[0]
    for name, arguments in [("get_project", {"project": "P1"}), ("get_simulation", {"simulation": "P1/S1"}),
                            ("stop_simulation", {"simulation": "P1/S1"}), ("get_simulation_log", {"simulation": "P1/S1"})]:
        text, error = call(client, name, arguments, headers=bob)
        assert error and "not found" in text, name
    status, _ = call(client, "server_status", headers=bob)
    assert "a simulation of someone else" in status and "Run" not in status
    stopped, error = call(client, "stop_simulation", {"simulation": "P1/S1"}, headers=alice)
    assert not error and "Stopping" in stopped
    audit = client.app.state.manager.db.list_audit()
    assert {entry["via"] for entry in audit} == {"token"} and audit[0]["action"] == "kill_simulation" and audit[0]["username"] == "alice"


def test_the_slurm_queue_of_a_lane(make_app):
    client = make_app(lanes=[{"name": "rfhpc6", "type": "slurm", "ssh": "nanoflipper@rfhpc6", "partition": "gpu"}])
    text, error = call(client, "lane_overview", {"lane": "rfhpc6"})
    assert not error and "partition gpu (default): up" in text and "GPUs gpu:a40:4" in text
    assert "GPU 0 NVIDIA RTX A5000: load 87 %, memory 5.2 of 24.0 GB, used by: root" in text and "GPU 1" in text and "used by: free" in text
    assert "Slurm on rfhpc6, partition gpu, time limit 24:00:00" in call(client, "server_status")[0]


# ------------------------------------------------------------------- stdio
@pytest.fixture
def live_server(make_app):
    """A real nanoflipper server on a port of the machine, for the clients that speak HTTP."""
    client = make_app()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(client.app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}", client
    server.should_exit = True
    thread.join(timeout=5)


def test_the_stdio_server_speaks_to_a_running_server(live_server, inputs):
    url, client = live_server
    lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {}}},
             {"jsonrpc": "2.0", "method": "notifications/initialized"},
             {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "create_project", "arguments": {"title": "From stdio"}}},
             {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}]
    stdin = io.StringIO("\n".join(json.dumps(line) for line in lines) + "\nnot json\n")
    stdout = io.StringIO()
    serve_stdio(Server(lambda: HttpClient(url)), stdin, stdout)
    replies = {reply.get("id"): reply for reply in map(json.loads, stdout.getvalue().splitlines())}
    assert replies[1]["result"]["protocolVersion"] == "2025-11-25" and len(replies[3]["result"]["tools"]) == len(toolmod.TOOLS)
    assert "Created project P1" in replies[2]["result"]["content"][0]["text"] and replies[None]["error"]["code"] == -32700
    assert client.get("/api/projects").json()[0]["title"] == "From stdio"


def test_waiting_reports_progress_and_can_be_cancelled(live_server, inputs, monkeypatch):
    monkeypatch.setenv("FAKE_GMX_SLEEP", "30")
    url, client = live_server
    client.post("/api/projects", json={"title": "Membranes"})
    client.post("/api/projects/P1/simulations", json={"title": "Long", "input_dir": str(inputs), "queue": True})
    scheduler = client.app.state.scheduler
    server = Server(lambda: HttpClient(url))
    notes: list[dict] = []
    answer: list = []
    request = {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
               "params": {"name": "wait_for_simulations", "arguments": {"simulations": ["P1/S1"], "timeout_minutes": 5},
                          "_meta": {"progressToken": "tok"}}}
    thread = threading.Thread(target=lambda: answer.append(server.handle(request, notify=notes.append)))
    thread.start()
    deadline = time.time() + 10
    while not notes and time.time() < deadline:
        scheduler.tick()
        time.sleep(0.05)
    assert notes and notes[0]["method"] == "notifications/progress" and notes[0]["params"]["progressToken"] == "tok"
    assert notes[0]["params"]["total"] == 1 and "P1/S1" in notes[0]["params"]["message"]
    server.handle({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}})
    thread.join(timeout=15)
    assert not thread.is_alive() and answer == [None]            # a cancelled request is not answered
    client.post("/api/projects/P1/simulations/S1/kill")


def test_a_server_that_does_not_answer_is_said_so():
    server = Server(lambda: HttpClient("http://127.0.0.1:9"))
    reply = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "server_status"}})
    assert reply["result"]["isError"] and "does not answer" in reply["result"]["content"][0]["text"]


def test_the_page_for_agents_has_what_it_shows(make_app):
    client = make_app()
    info = client.get("/api/agent").json()
    assert info["mcp_path"] == "/mcp" and info["auth"] == "none" and len(info["tools"]) == len(toolmod.TOOLS)
    assert {tool["kind"] for tool in info["tools"]} == {"read", "write", "destructive"}
    assert info["skills"][0]["name"] == "nanoflipper" and info["skills"][0]["description"].startswith("Run and follow GROMACS")
    skill = client.get("/api/agent/skills/nanoflipper")
    assert skill.headers["content-type"].startswith("text/markdown") and "# nanoflipper" in skill.text
    assert client.get("/api/agent/skills/nothing").status_code == 404
    assert "AI agents" in client.get("/").text and client.get("/js/views/agents.js").status_code == 200
