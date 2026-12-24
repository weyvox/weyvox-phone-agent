"""The web pages and the interface behind them, for this computer only.

Any page open in a browser can send requests to programs on the same computer. Three things keep them out: the address must
be the one this program was opened with (so a foreign name pointing here does not work), requests that come from another
page are refused, and everything needs the session that only the link printed at the start gives.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import json
import logging
import os
import re
import secrets
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocket, WebSocketDisconnect

from .. import __version__, connections, texts
from ..agent import PhoneAgent, Refused
from ..brain.claude_code import Toolbox
from ..calls import Listener
from ..errors import ServiceError
from ..numbers import NumberError
from ..texts import t

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
COOKIE = "phone_agent"
_MAX_JSON = 512 * 1024
_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; font-src 'self'; "
    "media-src 'self'; manifest-src 'self'; form-action 'none'; frame-ancestors 'none'; base-uri 'none'"
)
_HEADERS = [
    (b"content-security-policy", _POLICY.encode()),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"cross-origin-resource-policy", b"same-origin"),
    (b"permissions-policy", b"microphone=(self), camera=(), geolocation=()"),
]


class Guard:
    """Lets a request through only if it comes from the program's own page or carries the local token."""

    def __init__(self, app: ASGIApp, token: str, hosts: set[str]) -> None:
        self._app, self._token, self._hosts = app, token, hosts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self._app(scope, receive, send)
            return
        headers = {key.decode("latin-1").lower(): value.decode("latin-1") for key, value in scope["headers"]}
        problem = self._problem(scope, headers)
        if problem:
            if scope["type"] == "websocket":
                await receive()
                await send({"type": "websocket.close", "code": 4403})
            else:
                await _refusal(scope, problem)(scope, receive, send)
            return

        async def with_headers(message) -> None:
            if message["type"] == "http.response.start":
                names = {key.lower() for key, _ in message["headers"]}
                message["headers"] = [*message["headers"], *(item for item in _HEADERS if item[0] not in names)]
                # The files of the page are asked for anew each time, so that parts of two versions never mix.
                kept = b"no-cache" if scope["path"].startswith("/static/") else b"no-store"
                message["headers"].append((b"cache-control", kept))
            await send(message)

        await self._app(scope, receive, with_headers)

    def _problem(self, scope: Scope, headers: dict[str, str]) -> int:
        if scope["type"] == "http" and scope["path"].startswith(Toolbox.PATH) and "origin" not in headers:
            return 0  # Claude Code, not a browser. The address itself is the secret.
        host = headers.get("host", "").lower()
        if host not in self._hosts:
            return 421
        origin = headers.get("origin")
        if origin and origin.split("://")[-1].lower() != host:
            return 403
        path = scope["path"]
        if path == "/open" or path.startswith("/static/") or path == "/health":
            return 0
        bearer = headers.get("authorization", "").removeprefix("Bearer ")
        if bearer and secrets.compare_digest(bearer.encode(), self._token.encode()):
            return 0
        # A page always names itself when it opens a socket or changes something. No name: not a page of ours.
        changing = scope["type"] == "websocket" or scope["method"] not in ("GET", "HEAD")
        if changing and not origin:
            return 403
        cookies = dict(part.strip().split("=", 1) for part in headers.get("cookie", "").split(";") if "=" in part)
        return 0 if secrets.compare_digest(cookies.get(COOKIE, "").encode(), self._token.encode()) else 401


def _page(name: str, status: int = 200, headers: dict[str, str] | None = None) -> Response:
    """A page in the language of the program: {{texts}} in it are translated."""

    def words(found: re.Match) -> str:
        return texts.language() if found[1] == "language" else html.escape(t(found[1]))

    return HTMLResponse(re.sub(r"\{\{(.+?)\}\}", words, (STATIC / name).read_text("utf-8")), status, headers)


def _refusal(scope: Scope, status: int) -> Response:
    words = {
        401: t("Open the program with the link it shows when it starts."),
        403: t("This request did not come from the program's own page."),
        421: t("This address does not belong to the program."),
    }[status]
    if status == 401 and scope["path"] == "/":
        return _page("locked.html", status, headers={"content-security-policy": _POLICY})
    return JSONResponse({"error": words}, status)


def create_app(agent: PhoneAgent, token: str, hosts: set[str]) -> ASGIApp:
    """The web application. `hosts` are the names, port included, under which the program may be opened."""

    def api(handler: Callable[[Request], Awaitable[object]]) -> Callable[[Request], Awaitable[Response]]:
        async def endpoint(request: Request) -> Response:
            try:
                return JSONResponse(await handler(request) or {"ok": True})
            except (Refused, NumberError, connections.ToolError) as error:
                return JSONResponse({"error": str(error)}, 400)
            except ServiceError as error:
                return JSONResponse({"error": str(error)}, 502)
            except (KeyError, TypeError, ValueError) as error:
                return JSONResponse(
                    {"error": str(error) if type(error) is ValueError else t("The request is incomplete.")}, 400
                )

        return endpoint

    async def body(request: Request) -> dict:
        data = b""
        async for part in request.stream():
            data += part
            if len(data) > _MAX_JSON:
                raise ValueError(t("That is too much text."))
        parsed = json.loads(data or b"{}")
        if not isinstance(parsed, dict):
            raise ValueError(t("The request is incomplete."))
        return parsed

    async def open_page(request: Request) -> Response:
        """The link printed at the start: it exchanges its token for a cookie and goes on to the program."""
        if not secrets.compare_digest(request.query_params.get("token", "").encode(), token.encode()):
            return _page("locked.html", 401)
        response = _page("opening.html")  # the page goes on by itself, so the strict cookie counts
        response.set_cookie(COOKIE, token, max_age=365 * 86400, httponly=True, samesite="strict")
        return response

    async def page(request: Request) -> Response:
        if not agent.language:  # the first visit: the browser knows what the person reads
            agent.set_language(texts.match(request.headers.get("accept-language", "")))
        return _page("index.html")

    async def health(_: Request) -> Response:
        return JSONResponse({"program": "weyvox-phone-agent", "version": __version__})

    # Settings.

    async def state(_: Request) -> dict:
        return {**agent.state(), "version": __version__, "mcp": _mcp_command()}

    async def telnyx(request: Request) -> dict:
        return await agent.check_telnyx(str((await body(request)).get("key") or "").strip())

    # What is changed comes back at once: the page goes on with the answer and need not wait for the event.
    def changed() -> dict:
        return {"setup": agent.setup(), "profile": agent.profile.as_dict(), "line": agent.line_state()}

    async def first_number(request: Request) -> dict:
        found = await agent.get_number(str((await body(request)).get("country") or ""))
        return {"first_number": found, **changed()}

    async def line(request: Request) -> dict:
        data = await body(request)
        if request.method == "DELETE":
            await agent.remove_line()
        elif data.get("number_id"):
            await agent.set_line(str(data["number_id"]), list(data["countries"]), float(data["daily_limit"]))
        else:
            await agent.set_limits(list(data["countries"]), float(data["daily_limit"]))
        return changed()

    async def voice(request: Request) -> dict:
        data = await body(request)
        await agent.set_voice(str(data["service"]), str(data.get("key") or "").strip())
        return changed()

    async def brain(request: Request) -> dict:
        data = {key: str(value or "").strip() for key, value in (await body(request)).items()}
        await agent.set_brain(data["provider"], data.get("key", ""), data.get("model", ""), data.get("base_url", ""))
        return changed()

    async def brain_models(request: Request) -> dict:
        data = {key: str(value or "").strip() for key, value in (await body(request)).items()}
        return {"models": await agent.brain_models(data["provider"], data.get("key", ""), data.get("base_url", ""))}

    async def claude_code(_: Request) -> dict:
        return (await agent.claude_code_status()).as_dict()

    async def profile(request: Request) -> dict:
        await agent.change_profile(await body(request))
        return changed()

    async def options(request: Request) -> dict:
        data = await body(request)
        if "language" in data:
            agent.set_language(str(data["language"]))
        if "calls_without_asking" in data:
            agent.store.set("calls_without_asking", bool(data["calls_without_asking"]))
            agent.publish("setup", agent.setup())
        return changed()

    # The chat.

    async def chat(request: Request) -> object:
        if request.method == "DELETE":
            agent.store.clear_chat()
            agent.publish("chat_cleared", None)
            return None
        text = str((await body(request))["text"]).strip()
        if not text:
            raise ValueError(t("Write something first."))
        agent.spawn(agent.chat.send(text[:20_000]))
        return None

    async def approve(request: Request) -> dict:
        return agent.approve(request.path_params["id"], await body(request))

    async def dismiss(request: Request) -> None:
        agent.dismiss(request.path_params["id"])

    # Calls.

    async def calls(request: Request) -> object:
        if request.method == "GET":
            before = request.query_params.get("before")
            return {"calls": agent.store.calls(50, int(before) if before else None, request.query_params.get("q", ""))}
        if request.method == "DELETE":
            agent.store.delete_all_calls()
            agent.publish("calls", None)
            return None
        data = await body(request)
        return agent.place(str(data["number"]), str(data.get("task") or "")).as_dict()

    async def request_call(request: Request) -> dict:
        data = await body(request)
        return agent.request_call(str(data["number"]), str(data.get("task") or ""), str(data.get("source") or ""))

    async def request_state(request: Request) -> dict:
        message = agent.store.chat_message(request.path_params["id"])
        if not message or not message["card"]:
            raise ValueError(t("There is no such request."))
        return message

    async def one_call(request: Request) -> object:
        call_id = request.path_params["id"]
        if request.method == "DELETE":
            if agent.call and agent.call.id == call_id:
                raise ValueError(t("The call is still going on."))
            agent.store.delete_call(call_id)
            agent.publish("calls", None)
            return None
        if agent.call and agent.call.id == call_id:
            return agent.call.as_dict()
        call = agent.store.call(call_id)
        if call is None:
            raise ValueError(t("There is no such call."))
        return {**call, "state": "ended", "holder": "agent"}

    async def hang_up(_: Request) -> None:
        await agent.hang_up()

    # Connections.

    async def all_connections(request: Request) -> object:
        if request.method == "POST":
            return {"id": agent.save_connection(await body(request))}
        return {"connections": agent.list_connections()}

    async def one_connection(request: Request) -> None:
        agent.delete_connection(request.path_params["id"])

    async def discover(request: Request) -> dict:
        data = await body(request)
        secret = str(data.get("secret") or "").strip()
        if not secret and data.get("id"):
            secret = agent.connection_secret(int(data["id"]), str(data["url"]).strip())
        return {
            "tools": await connections.discover(str(data["url"]), str(data.get("header") or "Authorization"), secret)
        }

    # Sockets.

    async def events(socket: WebSocket) -> None:
        """Everything that changes, as it changes."""
        await socket.accept()
        queue = agent.subscribe()
        gone = asyncio.create_task(_until_gone(socket))
        try:
            while not gone.done():
                following = asyncio.create_task(queue.get())
                await asyncio.wait({following, gone}, return_when=asyncio.FIRST_COMPLETED)
                if not following.done():
                    following.cancel()
                    break
                await socket.send_text(json.dumps(following.result()))
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            agent.unsubscribe(queue)
            gone.cancel()

    async def voice_sample(socket: WebSocket) -> None:
        """How a voice sounds, while it speaks. The end of the sound is the end of the connection."""
        await socket.accept()
        asked = socket.query_params

        async def speak() -> None:
            try:
                async with contextlib.aclosing(agent.preview(asked.get("voice", ""), asked.get("name", ""))) as sounds:
                    async for sound in sounds:
                        await socket.send_bytes(sound)
            except (Refused, ServiceError) as error:
                await socket.send_text(json.dumps({"error": str(error)}))
            await socket.close()

        speaking, gone = asyncio.create_task(speak()), asyncio.create_task(_until_gone(socket))
        try:
            await asyncio.wait({speaking, gone}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            speaking.cancel()  # nobody listens any more, and every second is paid for
            gone.cancel()
            with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect, RuntimeError):
                await speaking

    async def audio(socket: WebSocket) -> None:
        """The sound of the call for the browser, and the person's microphone when they take the call over."""
        call = agent.call
        await socket.accept()
        if call is None or call.leg is None:
            await socket.close(4404)
            return
        listener = call.add_listener()
        sending = asyncio.create_task(_send_frames(socket, listener))
        try:
            await socket.send_text(json.dumps({"type": "codec", "codec": call.leg.codec.name}))
            while True:
                message = await socket.receive()
                if message["type"] == "websocket.disconnect":
                    break
                if sound := message.get("bytes"):
                    call.speak(listener, sound[:4000])
                elif text := message.get("text"):
                    action = json.loads(text).get("action")
                    if action == "take":
                        done = await call.take(listener)
                        await socket.send_text(json.dumps({"type": "taken", "done": done}))
                    elif action == "give_back":
                        await call.give_back(listener)
        except (WebSocketDisconnect, RuntimeError, ValueError, AttributeError):
            pass
        finally:
            sending.cancel()
            await call.remove_listener(listener)

    number = "{id:int}"
    routes = [
        Route("/", page),
        Route("/open", open_page),
        Route("/health", health),
        Route("/api/state", api(state)),
        Route("/api/setup/telnyx", api(telnyx), methods=["POST"]),
        Route("/api/setup/number", api(first_number), methods=["POST"]),
        Route("/api/setup/line", api(line), methods=["POST", "DELETE"]),
        Route("/api/setup/voice", api(voice), methods=["POST"]),
        Route("/api/setup/brain", api(brain), methods=["POST"]),
        Route("/api/setup/brain/models", api(brain_models), methods=["POST"]),
        Route("/api/setup/claude-code", api(claude_code)),
        Route("/api/options", api(options), methods=["POST"]),
        Route("/api/profile", api(profile), methods=["POST"]),
        Route("/api/chat", api(chat), methods=["POST", "DELETE"]),
        Route(f"/api/chat/{number}/approve", api(approve), methods=["POST"]),
        Route(f"/api/chat/{number}/dismiss", api(dismiss), methods=["POST"]),
        Route("/api/calls", api(calls), methods=["GET", "POST", "DELETE"]),
        Route(f"/api/calls/{number}", api(one_call), methods=["GET", "DELETE"]),
        Route("/api/requests", api(request_call), methods=["POST"]),
        Route(f"/api/requests/{number}", api(request_state)),
        Route("/api/hang-up", api(hang_up), methods=["POST"]),
        Route("/api/connections", api(all_connections), methods=["GET", "POST"]),
        Route("/api/connections/discover", api(discover), methods=["POST"]),
        Route(f"/api/connections/{number}", api(one_connection), methods=["DELETE"]),
        WebSocketRoute("/ws/events", events),
        WebSocketRoute("/ws/audio", audio),
        WebSocketRoute("/ws/voice-sample", voice_sample),
        Route(Toolbox.PATH + "{secret}", agent.toolbox),
        Mount("/static/locales", StaticFiles(directory=texts.FOLDER)),
        Mount("/static", StaticFiles(directory=STATIC)),
    ]
    return Guard(Starlette(routes=routes, lifespan=lambda _: agent.toolbox.run()), token, hosts)


def _mcp_command() -> dict:
    """How another agent on this computer starts the bridge to this program."""
    command = {"command": sys.executable, "args": ["-m", "weyvox_phone_agent", "mcp"]}
    if home := os.environ.get("PHONE_AGENT_HOME"):
        command["env"] = {"PHONE_AGENT_HOME": home}
    return command


async def _until_gone(socket: WebSocket) -> None:
    """The browser has closed the connection. It says nothing before that."""
    with contextlib.suppress(WebSocketDisconnect, RuntimeError):
        while True:
            await socket.receive_text()


async def _send_frames(socket: WebSocket, listener: Listener) -> None:
    with contextlib.suppress(WebSocketDisconnect, RuntimeError):
        while True:
            frame = await listener.frames.get()
            if frame[0] == 255:
                await socket.close(1000)
                return
            await socket.send_bytes(frame)
