"""Notifications: the webhook of [notify] is told when a job ends."""
from __future__ import annotations

import json
import logging
import os
import signal
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import new_simulation, run_until
from nanoflipper import cli, notify
from nanoflipper.config import ConfigError, parse_config
from nanoflipper.scheduler import Scheduler


class Hook(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.received.append({"path": self.path, "type": self.headers.get("Content-Type"), "agent": self.headers.get("User-Agent"),
                                     "body": json.loads(body)})
        self.send_response(self.server.answer)
        if self.server.answer in (301, 302, 307):
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_address[1]}/elsewhere")
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def webhook():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Hook)
    server.received, server.answer = [], 200
    server.url = f"http://127.0.0.1:{server.server_address[1]}/hooks/secret-token"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def told(server, count: int = 1, timeout: float = 5.0) -> list[dict]:
    """What the webhook received, once ``count`` notifications are there."""
    end = time.time() + timeout
    while time.time() < end and len(server.received) < count:
        time.sleep(0.02)
    return [entry["body"] for entry in server.received]


def test_the_end_of_a_job_is_told_to_the_webhook(make_manager, inputs, webhook):
    manager = make_manager(notify={"webhook_url": webhook.url}, server={"public_url": "https://nf.lab.example/"})
    new_simulation(manager, inputs)
    manager.queue("P1", "S1")
    sim = run_until(manager, "P1", "S1", ("completed", "failed"))
    assert sim["status"] == "completed"
    bodies = told(webhook)
    assert len(bodies) == 1 and webhook.received[0]["path"] == "/hooks/secret-token"
    assert webhook.received[0]["type"] == "application/json" and webhook.received[0]["agent"].startswith("nanoflipper/")
    body = bodies[0]
    first, link = body["text"].split("\n")
    assert first.startswith("Simulation P1/S1 “Membrane run” completed after ") and first.endswith(" (alice)")
    assert link == body["url"] == "https://nf.lab.example/#/projects/P1/S1"
    assert {key: body[key] for key in ("event", "project", "simulation", "kind", "status", "user", "lane")} == {
        "event": "completed", "project": "P1", "simulation": "S1", "kind": "simulation", "status": "completed", "user": "alice", "lane": "local"}
    assert body["seconds"] >= 0
    # an analysis is a job too, and is told as what it is
    manager.create_analysis("P1", "S1")
    manager.queue("P1", "S2")
    run_until(manager, "P1", "S2", ("completed", "failed"))
    assert told(webhook, 2)[1]["text"].startswith("Analysis P1/S2 “Analysis of S1, step10_npt” completed")
    time.sleep(0.3)
    assert len(webhook.received) == 2                                   # each end is told once


def test_a_failure_is_told_with_its_reason(make_manager, inputs, webhook, monkeypatch):
    monkeypatch.setenv("FAKE_GMX_FAIL", "step2_nvt")
    manager = make_manager(notify={"webhook_url": webhook.url, "min_minutes": 30})
    new_simulation(manager, inputs)
    manager.queue("P1", "S1")
    assert run_until(manager, "P1", "S1", ("completed", "failed"))["status"] == "failed"
    body = told(webhook)[0]
    assert body["event"] == "failed" and body["url"] == "" and "\n" not in body["text"]
    assert body["text"] == ("Simulation P1/S1 “Membrane run” failed: The job failed in step step2_nvt: GROMACS: 3 particles communicated "
                            "to PME rank 0 are more than 2/3 times the cut-off out of the domain decomposition cell (alice)")


def test_short_jobs_and_unwanted_events_are_not_told(make_manager, inputs, webhook, monkeypatch):
    manager = make_manager(notify={"webhook_url": webhook.url, "min_minutes": 30})
    new_simulation(manager, inputs)
    manager.queue("P1", "S1")
    run_until(manager, "P1", "S1", ("completed", "failed"))             # done in a second: under the half hour asked
    manager = make_manager(notify={"webhook_url": webhook.url, "events": ["completed"]})
    monkeypatch.setenv("FAKE_GMX_FAIL", "step2_nvt")
    new_simulation(manager, inputs)
    manager.queue("P1", "S2")
    assert run_until(manager, "P1", "S2", ("completed", "failed"))["status"] == "failed"
    time.sleep(0.4)
    assert webhook.received == []


def test_a_stop_is_told_when_the_lane_decided_it_not_its_owner(make_manager, inputs, webhook, monkeypatch):
    monkeypatch.setenv("FAKE_GMX_SLEEP", "30")
    manager = make_manager(notify={"webhook_url": webhook.url})
    scheduler = Scheduler(manager, interval=0.05)
    new_simulation(manager, inputs)
    manager.queue("P1", "S1")
    run_until(manager, "P1", "S1", ("running",), scheduler=scheduler)
    manager.kill("P1", "S1")                                            # its owner stops it: nothing to tell
    assert run_until(manager, "P1", "S1", ("killed", "failed", "completed"), scheduler=scheduler)["status"] == "killed"
    new_simulation(manager, inputs)
    manager.queue("P1", "S2")
    sim = run_until(manager, "P1", "S2", ("running",), scheduler=scheduler)
    time.sleep(0.5)
    os.kill(sim["pid"], signal.SIGTERM)                                 # as a lane does at a time limit
    assert run_until(manager, "P1", "S2", ("killed", "failed", "completed"), scheduler=scheduler)["status"] == "killed"
    bodies = told(webhook)
    assert len(bodies) == 1 and bodies[0]["event"] == "stopped" and bodies[0]["simulation"] == "S2"
    assert "was stopped by its lane: Stopped by its lane (time limit, or cancelled outside nanoflipper)" in bodies[0]["text"]


def test_a_job_lost_by_its_lane_is_told_as_failed(make_manager, inputs, webhook):
    manager = make_manager(notify={"webhook_url": webhook.url})
    sim = new_simulation(manager, inputs)
    manager.lost({**sim, "status": "running"}, "no such job")
    body = told(webhook)[0]
    assert body["event"] == "failed" and "The job ended without reporting (no such job)" in body["text"]


def test_a_webhook_that_fails_holds_nothing_back(make_manager, inputs, webhook, caplog):
    caplog.set_level(logging.WARNING, logger="nanoflipper.notify")
    webhook.answer = 500
    manager = make_manager(notify={"webhook_url": webhook.url})
    new_simulation(manager, inputs)
    manager.queue("P1", "S1")
    assert run_until(manager, "P1", "S1", ("completed", "failed"))["status"] == "completed"
    told(webhook)
    webhook.answer = 302                                                # a redirection is not followed: the secret stays where it was sent
    sim = manager.simulation("P1", "S1")
    manager.notifier.ended(sim).join(5)
    assert [entry["path"] for entry in webhook.received] == ["/hooks/secret-token"] * 2
    dead = notify.Notifier(parse_config({"notify": {"webhook_url": "http://127.0.0.1:9/hooks/secret-token"}}).notify)
    dead.settings.timeout = 2
    dead.ended(sim).join(10)
    lines = [record.getMessage() for record in caplog.records]
    assert "notification of P1/S1 refused by 127.0.0.1 (HTTP 500)" in lines and "notification of P1/S1 refused by 127.0.0.1 (HTTP 302)" in lines
    assert any(line.startswith("notification of P1/S1 not sent to 127.0.0.1:") for line in lines)
    assert not any("secret-token" in line for line in lines)            # the address of a webhook never reaches the logs


def test_the_notify_section_is_checked():
    assert parse_config({}).notify.webhook_url == "" and parse_config({}).notify.events == ("completed", "failed", "stopped")
    assert notify.Notifier(parse_config({}).notify).ended({"status": "completed", "project_uid": "P1", "uid": "S1"}) is None
    for bad, reason in (({"webhook_url": "ftp://chat.lab/hook"}, "http"), ({"webhook_url": "chat.lab/hook"}, "http"),
                        ({"webhook_url": "https://chat.lab/h", "events": ["done"]}, "events is a list among"),
                        ({"webhook_url": "https://chat.lab/h", "events": []}, "events is a list among"),
                        ({"webhook_url": "https://chat.lab/h", "min_minutes": -1}, "min_minutes"),
                        ({"url": "https://chat.lab/h"}, "unknown key"), ({"webhook_url": "https://chat.lab/h\nx"}, "webhook_url")):
        with pytest.raises(ConfigError, match=reason):
            parse_config({"notify": bad})


def test_the_text_of_a_notification():
    sim = {"project_uid": "P2", "uid": "S7", "title": "OmpA", "status": "killed", "message": "Stopped by its lane during step7: queue it again to continue",
           "spec": {"kind": "build"}, "started_at": 100.0, "ended_at": 100.0 + 2 * 86400 + 3 * 3600}
    assert notify.event_of(sim) == "stopped" and notify.event_of({**sim, "kill_requested_at": 5.0}) == ""
    assert notify.event_of({"status": "queued"}) == "" and notify.event_of({"status": "failed", "kill_requested_at": None}) == "failed"
    body = notify.message(sim, "stopped", "https://nf.example")
    assert body["text"] == ("Build P2/S7 “OmpA” was stopped by its lane: Stopped by its lane during step7: queue it again to continue\n"
                            "https://nf.example/#/projects/P2/S7")
    assert notify.message({**sim, "status": "completed"}, "completed")["text"] == "Build P2/S7 “OmpA” completed after 2 d 3 h"
    loud = notify.message({**sim, "title": "run @channel <!here> <https://x.example|click>"}, "completed")
    assert "@channel" not in loud["text"] and "<" not in loud["text"] and loud["title"] == "run @channel <!here> <https://x.example|click>"
    assert [notify.duration(s) for s in (0, 59, 61, 3600, 3725, 90000)] == ["0 s", "59 s", "1 min 01 s", "1 h 00 min", "1 h 02 min", "1 d 1 h"]


def test_the_webhook_is_tried_from_the_command_line(tmp_path, webhook, capsys):
    config = tmp_path / "config.toml"
    config.write_text(f'[server]\ndata_dir = "{tmp_path}/data"\nprojects_root = "{tmp_path}/projects"\npublic_url = "https://nf.lab.example"\n'
                      f'[notify]\nwebhook_url = "{webhook.url}"\n')
    cli.main(["-c", str(config), "notify-test"])
    assert "Message sent to 127.0.0.1 (HTTP 200)." in capsys.readouterr().out
    assert webhook.received[0]["body"]["event"] == "test" and "https://nf.lab.example" in webhook.received[0]["body"]["text"]
    webhook.answer = 404
    with pytest.raises(SystemExit, match=r"127.0.0.1 refused the message \(HTTP 404\)"):
        cli.main(["-c", str(config), "notify-test"])
    config.write_text(f'[server]\ndata_dir = "{tmp_path}/data"\nprojects_root = "{tmp_path}/projects"\n')
    with pytest.raises(SystemExit, match="webhook_url is not set"):
        cli.main(["-c", str(config), "notify-test"])
