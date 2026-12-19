"""A word to the lab when a job ends: one JSON POST to a webhook.

The body carries a ``text`` field, which is what the incoming webhooks of Mattermost, Slack, Rocket.Chat and
Google Chat show, and the facts beside it for anything else that listens. The request is made in its own thread:
a chat server that does not answer never holds the scheduler back, and a notification that fails is only logged.
"""
from __future__ import annotations

import json
import logging
import threading
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlsplit

from nanoflipper import __version__

log = logging.getLogger("nanoflipper.notify")
EVENTS = ("completed", "failed", "stopped")
KINDS = {"simulation": "Simulation", "build": "Build", "analysis": "Analysis", "benchmark": "Benchmark"}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A webhook answers where it is: its address holds a secret that is not sent on to another one."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def event_of(sim: dict[str, Any]) -> str:
    """What the end of a job is worth telling: completed, failed, stopped by its lane, or nothing (its owner
    stopped it, and knows)."""
    status = sim.get("status")
    if status in ("completed", "failed"):
        return status
    if status == "killed" and not sim.get("kill_requested_at"):
        return "stopped"
    return ""


def duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days} d {hours} h"
    if hours:
        return f"{hours} h {minutes:02d} min"
    return f"{minutes} min {secs:02d} s" if minutes else f"{secs} s"


def plain(text: str) -> str:
    """A title as a chat shows it and nothing more: no mention that rings a whole channel (@channel, <!here>), no link
    of its own."""
    return text.replace("@", "@\u200b").replace("<", "‹").replace(">", "›")


def message(sim: dict[str, Any], event: str, public_url: str = "") -> dict[str, Any]:
    """The body of the notification of a job that ended."""
    kind = (sim.get("spec") or {}).get("kind") or "simulation"
    ref = f"{sim['project_uid']}/{sim['uid']}"
    ran = sim["ended_at"] - sim["started_at"] if sim.get("started_at") and sim.get("ended_at") else None
    text = f"{KINDS.get(kind, 'Job')} {ref} “{plain(sim.get('title') or '')}”"
    if event == "completed":
        text += " completed" + (f" after {duration(ran)}" if ran is not None else "")
    elif event == "failed":
        text += f" failed: {sim.get('error') or sim.get('message') or 'see its log'}"
    else:
        text += f" was stopped by its lane: {sim.get('message') or 'queue it again to continue'}"
    if sim.get("created_by"):
        text += f" ({sim['created_by']})"
    url = f"{public_url}/#/projects/{sim['project_uid']}/{sim['uid']}" if public_url else ""
    if url:
        text += f"\n{url}"
    return {"text": text, "event": event, "project": sim["project_uid"], "simulation": sim["uid"], "title": sim.get("title") or "",
            "kind": kind, "status": sim.get("status"), "message": sim.get("message") or "", "error": sim.get("error") or "",
            "user": sim.get("created_by") or "", "lane": sim.get("lane") or "", "seconds": round(ran, 1) if ran is not None else None,
            "url": url}


def post(url: str, body: dict[str, Any], timeout: float = 10.0) -> int:
    """Send a notification and return the HTTP status of the answer (raises OSError when it cannot be sent)."""
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": f"nanoflipper/{__version__}"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout) as answer:
            return int(answer.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


class Notifier:
    """Tells the webhook of the [notify] section when a job ends. Without a webhook, it does nothing."""

    def __init__(self, settings: Any, public_url: str = ""):
        self.settings = settings
        self.public_url = public_url
        self.host = urlsplit(settings.webhook_url).hostname or "" if settings.webhook_url else ""

    def ended(self, sim: dict[str, Any]) -> threading.Thread | None:
        """Send the notification of a job that just ended, if it is one to tell. Returns the thread that sends it."""
        event = event_of(sim)
        if not self.settings.webhook_url or event not in self.settings.events:
            return None
        ran = sim["ended_at"] - sim["started_at"] if sim.get("started_at") and sim.get("ended_at") else 0.0
        if event == "completed" and ran < self.settings.min_minutes * 60:
            return None
        body = message(sim, event, self.public_url)
        thread = threading.Thread(target=self._send, args=(body,), name="nanoflipper-notify", daemon=True)
        thread.start()
        return thread

    def _send(self, body: dict[str, Any]) -> None:
        # the address of a webhook is a secret: only its host is written in the logs
        try:
            status = post(self.settings.webhook_url, body, self.settings.timeout)
        except (OSError, ValueError) as exc:
            log.warning("notification of %s/%s not sent to %s: %s", body["project"], body["simulation"], self.host,
                        getattr(exc, "reason", exc))
            return
        if status >= 300:
            log.warning("notification of %s/%s refused by %s (HTTP %s)", body["project"], body["simulation"], self.host, status)
