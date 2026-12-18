"""The HTTP client the tools use to reach a nanoflipper server from outside it (``nanoflipper mcp``)."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class AgentError(Exception):
    """Something the agent can read and act on."""


class ApiError(AgentError):
    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


def api_error(status: int, content: bytes, path: str) -> ApiError:
    detail = ""
    try:
        data = json.loads(content or b"null")
        if isinstance(data, dict) and isinstance(data.get("detail"), str):
            detail = data["detail"]
    except ValueError:
        pass
    if status == 401:
        return ApiError("nanoflipper asks for a credential: give the MCP server a CryoPlug API token "
                        "(NANOFLIPPER_TOKEN, or an Authorization: Bearer header)", status)
    return ApiError(detail or f"{path} answered {status}", status)


class HttpClient:
    """Requests to the REST API of a nanoflipper server, with a CryoPlug API token when there is one."""

    def __init__(self, url: str, token: str = "", timeout: float = 60.0):
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout
        # straight to the server: a proxy of the environment has no business with a machine of the lab
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(self, method: str, path: str, params: dict[str, Any] | None = None, body: Any = None, raw: bool = False,
                max_bytes: int | None = None) -> Any:
        query = {k: (str(v).lower() if isinstance(v, bool) else v) for k, v in (params or {}).items() if v is not None}
        url = self.url + path + ("?" + urllib.parse.urlencode(query) if query else "")
        headers = {"Accept": "application/json", "User-Agent": "nanoflipper-mcp"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                content = response.read(max_bytes) if max_bytes else response.read()
                if raw:
                    return content, response.headers.get("Content-Type", "")
                return json.loads(content) if content else None
        except urllib.error.HTTPError as exc:
            raise api_error(exc.code, exc.read(), path) from None
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise AgentError(f"The nanoflipper server at {self.url} does not answer ({reason})") from None
