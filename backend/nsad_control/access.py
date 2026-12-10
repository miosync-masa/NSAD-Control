"""Local-only access boundary for every HTTP request and WebSocket.

NSAD-Control has no authentication or authorisation, so the initial version
serves this machine only.  The boundary is enforced on three independent
facts of each connection, identically for REST and the WebSocket:

* the peer address is a loopback address;
* the ``Host`` header names a loopback host (stops DNS-rebinding pages);
* an ``Origin`` header, when present (browsers always send one on a
  WebSocket and on a cross-origin request), is this server's own origin or one
  of the local development origins.

Clients without an ``Origin`` (curl, scripts on this machine) are accepted
because the first two checks already confine them to this machine.  Serving a
shared network requires authentication and authorisation, which this version
does not provide; ``python -m nsad_control`` therefore refuses such a bind.
"""
from __future__ import annotations

import ipaddress
import json
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

LOOPBACK_NAMES = frozenset({"localhost"})
DEV_ORIGINS = ("http://127.0.0.1:5173", "http://localhost:5173")

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict]]
Send = Callable[[dict], Awaitable[None]]


def is_loopback_host(host: str | None) -> bool:
    """True for ``localhost`` and every loopback IP literal (``127.0.0.0/8``, ``::1``)."""
    if not host:
        return False
    host = host.strip().lower().rstrip(".")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def split_host(value: str) -> tuple[str, str | None]:
    """``host[:port]`` or ``[v6][:port]`` into host and optional port."""
    value = value.strip()
    if value.startswith("["):
        end = value.find("]")
        if end < 0:
            return value, None
        rest = value[end + 1:]
        return value[: end + 1], rest[1:] if rest.startswith(":") else None
    if value.count(":") == 1:
        host, port = value.split(":")
        return host, port
    return value, None


class LocalOnlyMiddleware:
    def __init__(self, app: Callable, extra_origins: Iterable[str] = DEV_ORIGINS) -> None:
        self.app = app
        self.extra_origins = frozenset(o.lower() for o in extra_origins)

    def refusal(self, scope: Scope) -> str | None:
        client = scope.get("client")
        if not client or not is_loopback_host(str(client[0])):
            return "connections are accepted from this machine only"
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        host_header = headers.get("host")
        if host_header is None:
            return "a Host header is required"
        host, _ = split_host(host_header)
        if not is_loopback_host(host):
            return "the Host header must name this machine (localhost or a loopback address)"
        origin = headers.get("origin")
        if origin is not None:
            allowed = {f"http://{host_header.lower()}"} | self.extra_origins
            if origin.lower() not in allowed:
                return f"origin {origin!r} is not allowed"
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        reason = self.refusal(scope)
        if reason is None:
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            # Closing before accept makes the server answer the handshake with HTTP 403.
            await send({"type": "websocket.close", "code": 1008, "reason": reason[:120]})
            return
        body = json.dumps({"detail": reason, "boundary": "local-only"}).encode()
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
