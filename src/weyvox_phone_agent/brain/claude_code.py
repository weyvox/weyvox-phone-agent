"""Claude Code as the brain: the person's own program, signed in by the person, using the tools of this one.

Claude Code is run as it was published, the way its documentation describes for scripts: one process for each conversation,
which reads messages from its input and writes events to its output. This program never sees the sign-in. The tools stay
here, too: Claude Code reaches them at an address on this computer, and each conversation has a secret address of its own.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
import shutil
import sys
import tempfile
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from pathlib import Path

import mcp_types as types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from ..errors import ServiceError, with_words
from ..keys import ENVIRONMENT
from ..texts import t
from .llm import Usage
from .mind import CAREFUL_LIMIT, NO_ANSWER, QUICK_LIMIT, ROUNDS
from .tools import Tool, use

log = logging.getLogger(__name__)

_START_LIMIT = 15.0  # seconds more for the first answer, while the process is still starting
_TOOL_LIMIT = 30.0  # and for an answer that waits for a tool
_LONGEST_EVENT = 8 * 1024 * 1024
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@\[\]-]{0,99}")

# Only what this program needs. The person's own settings stay as they are, because their way to sign in may be there.
_OPTIONS = (
    "-p", "--verbose", "--input-format", "stream-json", "--output-format", "stream-json",
    "--tools", "", "--allowedTools", "mcp__phone", "--strict-mcp-config", "--permission-mode", "dontAsk",
    "--setting-sources", "user", "--disable-slash-commands", "--no-session-persistence", "--max-turns", str(ROUNDS),
)  # fmt: skip
_SETTINGS = {"disableAllHooks": True, "outputStyle": "default"}
_SWITCHES = {
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
    "CLAUDE_CODE_DISABLE_ARTIFACT": "1",
    "ENABLE_TOOL_SEARCH": "false",  # the tools are few and must be there from the first word
    "MCP_CONNECTION_NONBLOCKING": "0",
}


class Toolbox:
    """The address at which Claude Code finds the tools of a conversation. It is part of the program's web application."""

    PATH = "/tools/"

    def __init__(self) -> None:
        self.address = ""  # where the web application listens, known once the program has started
        self._open: dict[str, tuple[list[Tool], asyncio.Lock]] = {}
        server = Server("phone", on_list_tools=self._list, on_call_tool=self._call)
        self._manager = StreamableHTTPSessionManager(server, json_response=True, stateless=True)

    @contextlib.asynccontextmanager
    async def run(self) -> AsyncIterator[None]:
        async with self._manager.run():
            yield

    def open(self, tools: list[Tool]) -> str:
        secret = secrets.token_urlsafe(32)
        self._open[secret] = (tools, asyncio.Lock())
        return secret

    def url(self, secret: str) -> str:
        return f"{self.address}{self.PATH}{secret}"

    def shut(self, secret: str) -> None:
        self._open.pop(secret, None)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["path_params"]["secret"] not in self._open:
            await Response(status_code=404)(scope, receive, send)
            return
        await self._manager.handle_request(scope, receive, send)

    async def _list(self, context, _) -> types.ListToolsResult:
        tools, _ = self._open.get(context.request.path_params["secret"], ((), None))
        return types.ListToolsResult(
            tools=[types.Tool(name=tool.name, description=tool.description, input_schema=tool.schema) for tool in tools]
        )

    async def _call(self, context, asked) -> types.CallToolResult:
        secret = context.request.path_params["secret"]
        text = "Not done: the conversation is over."
        if box := self._open.get(secret):
            tools, one_at_a_time = box
            async with one_at_a_time:
                if secret in self._open:
                    text = await use(tools, asked.name, asked.arguments or {})
        return types.CallToolResult(content=[types.TextContent(type="text", text=text or "(empty)")])


@dataclass(frozen=True)
class Status:
    installed: bool = False
    signed_in: bool = False
    plan: str = ""  # for example "max"; empty when Claude Code uses an API key or a cloud service

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def not_found() -> str:
    return t("Claude Code is not on this computer.")


def not_signed_in() -> str:
    return t("Claude Code is not signed in. Type claude auth login in a terminal and sign in with your account.")


def find() -> list[str]:
    """The command that starts Claude Code, or an empty list."""
    home, name = Path.home(), "claude.exe" if sys.platform == "win32" else "claude"
    places = [
        shutil.which("claude"),
        home / ".local" / "bin" / name,
        Path(os.environ.get("APPDATA") or home) / "npm" / "claude.cmd",
        "/opt/homebrew/bin/claude",
        "/usr/local/bin/claude",
    ]
    for place in places:
        if place and os.path.isfile(place):
            # npm puts a script for the command line in front of the program. The program itself is next to it.
            behind = Path(place).parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
            return [str(behind if str(place).lower().endswith(".cmd") and behind.is_file() else place)]
    return []


async def status(command: Sequence[str]) -> Status:
    """Whether Claude Code is there and signed in. Name and address of the account are in the answer, too; they are left."""
    if not command:
        return Status()
    try:
        process = await _run([*command, "auth", "status"], stdin=asyncio.subprocess.DEVNULL)
    except OSError:
        return Status()
    try:
        async with asyncio.timeout(20):
            answer, _ = await process.communicate()
        found = json.loads(answer)
    except (TimeoutError, ValueError):
        if process.returncode is None:
            process.kill()
        return Status(installed=True)
    subscription = found.get("authMethod") in ("claude.ai", "oauth_token")
    return Status(
        installed=True,
        signed_in=bool(found.get("loggedIn")),
        plan=str(found.get("subscriptionType") or "subscription") if subscription else "",
    )


async def models(command: Sequence[str]) -> list[str]:
    """The models Claude Code offers on the person's plan. It tells them before the first message, so nothing is used up."""
    if not command:
        return []
    found: list[str] = []
    process = None
    try:
        with tempfile.TemporaryDirectory(prefix="phone-agent-", ignore_cleanup_errors=True) as folder:
            start = [*command, *_OPTIONS, "--mcp-config", '{"mcpServers": {}}']
            process = await _run(start, stdin=asyncio.subprocess.PIPE, cwd=folder, limit=_LONGEST_EVENT)
            question = {"type": "control_request", "request_id": "models", "request": {"subtype": "initialize"}}
            async with asyncio.timeout(20):
                process.stdin.write(json.dumps(question).encode() + b"\n")
                await process.stdin.drain()
                while line := await process.stdout.readline():
                    event = json.loads(line)
                    if event.get("type") == "control_response":
                        answer = (event.get("response") or {}).get("response") or {}
                        found = [str(item.get("resolvedModel") or "") for item in answer.get("models") or []]
                        break
                process.stdin.close()
                await process.wait()
    except (OSError, TimeoutError, ValueError, AttributeError) as error:  # then the known ones have to do
        log.info("Claude Code did not tell its models: %s", type(error).__name__)
    finally:
        if process and process.returncode is None:
            process.kill()
            await process.wait()
    return [name for name in dict.fromkeys(found) if _MODEL.fullmatch(name) and "[" not in name]


async def _run(command: Sequence[str], **options) -> asyncio.subprocess.Process:
    if sys.platform == "win32":
        options["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    else:
        options["start_new_session"] = True  # Ctrl+C is for this program, which then closes Claude Code itself
    # The keys of this program are none of its business.
    environment = {key: value for key, value in os.environ.items() if key not in ENVIRONMENT.values()}
    environment |= _SWITCHES | options.pop("env", {})
    return await asyncio.create_subprocess_exec(
        *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=environment, **options
    )


class ClaudeCode:
    """The mind that is Claude Code."""

    def __init__(self, command: Sequence[str], model: str, plan: str, toolbox: Toolbox) -> None:
        if not command:
            raise ServiceError(not_found())
        if not _MODEL.fullmatch(model):
            raise ServiceError(t("This is not the name of a model."))
        self.command, self.model, self.toolbox = list(command), model, toolbox
        self._plan = plan

    def talk(self, system: str, tools: list[Tool], *, quick: bool, history: Sequence[dict] = ()) -> ClaudeCodeTalk:
        return ClaudeCodeTalk(self, system, tools, quick, history)

    def cost(self, usage: Usage) -> float | None:
        return 0.0 if self._plan else usage.cost(self.model)

    async def close(self) -> None:
        pass  # nothing runs outside a conversation


class ClaudeCodeTalk:
    """The process starts with the conversation, not with the first question: a caller should not wait for it. When an
    answer fails, the next one comes from a new process that is told what was said before."""

    def __init__(self, mind: ClaudeCode, system: str, tools: list[Tool], quick: bool, history: Sequence[dict]) -> None:
        self._mind, self._system, self._tools, self._quick = mind, system, tools, quick
        self._said = [dict(message) for message in history]
        self.usage = Usage()
        self._process: _Process | None = self._new()
        self._untold = bool(self._said)  # the process does not know what was said before

    def _new(self) -> _Process:
        return _Process(self._mind, self._system, self._tools, self._quick)

    async def turn(self, text: str) -> str:
        if self._process is None:
            self._process, self._untold = self._new(), True
        message = _with_past(self._said, text) if self._untold else text
        self._untold = False
        self._said.append({"role": "user", "text": text})
        try:
            answer = await self._process.ask(message, self.usage)
        except ServiceError:
            self._said.append({"role": "assistant", "text": NO_ANSWER})
            await self.close()
            raise
        self._said.append({"role": "assistant", "text": answer or NO_ANSWER})
        return answer

    async def close(self) -> None:
        process, self._process = self._process, None
        if process:
            await process.close()


def _with_past(said: list[dict], text: str) -> str:
    if not said:
        return text
    names = {"user": "To you", "assistant": "You"}
    past = "\n\n".join(f"{names[message['role']]}: {message['text']}" for message in said)
    return f"What was said so far:\n<earlier>\n{past}\n</earlier>\n\nNow:\n{text}"


class _Process:
    """One running Claude Code."""

    def __init__(self, mind: ClaudeCode, system: str, tools: list[Tool], quick: bool) -> None:
        self._mind, self._system, self._tools, self._quick = mind, system, tools, quick
        self._secret = mind.toolbox.open(tools)
        self._folder = tempfile.TemporaryDirectory(prefix="phone-agent-", ignore_cleanup_errors=True)
        self._running: asyncio.subprocess.Process | None = None
        self._reading: asyncio.Task | None = None
        self._errors = ""
        self._answered = self._busy = False
        self._starting = asyncio.create_task(self._start())

    async def _start(self) -> None:
        folder = Path(self._folder.name)  # only this user can open it
        phone = {"type": "http", "url": self._mind.toolbox.url(self._secret), "alwaysLoad": True}
        files = {
            "system.txt": self._system,
            "tools.json": json.dumps({"mcpServers": {"phone": phone} if self._tools else {}}),
            "settings.json": json.dumps(_SETTINGS),
        }
        for name, text in files.items():
            (folder / name).write_text(text, "utf-8")
        command = [
            *self._mind.command, *_OPTIONS,
            "--model", self._mind.model,
            "--effort", "low" if self._quick else "medium",
            "--system-prompt-file", str(folder / "system.txt"),
            "--mcp-config", str(folder / "tools.json"),
            "--settings", str(folder / "settings.json"),
        ]  # fmt: skip
        try:
            self._running = await _run(
                command,
                stdin=asyncio.subprocess.PIPE,
                cwd=folder,
                limit=_LONGEST_EVENT,
                env={"MAX_THINKING_TOKENS": "0"} if self._quick else {},
            )
        except OSError as error:
            raise ServiceError(
                t("Claude Code could not be started ({reason}).", reason=type(error).__name__)
            ) from error
        self._reading = asyncio.create_task(self._read_errors())

    async def _read_errors(self) -> None:
        while text := await self._running.stderr.read(4096):
            self._errors = (self._errors + text.decode(errors="replace"))[-2000:]

    async def ask(self, text: str, usage: Usage) -> str:
        await asyncio.shield(self._starting)
        self._busy = True
        clock = asyncio.get_running_loop().time
        limit = QUICK_LIMIT if self._quick else CAREFUL_LIMIT
        deadline = clock() + limit + (0 if self._answered else _START_LIMIT)
        message = {"type": "user", "message": {"role": "user", "content": text}}
        with contextlib.suppress(ConnectionError):  # it has ended; reading tells why
            self._running.stdin.write(json.dumps(message).encode() + b"\n")
            await self._running.stdin.drain()
        said = ""
        while True:
            event = await self._event(deadline)
            kind = event.get("type")
            if kind in ("assistant", "user"):
                deadline = clock() + limit
                blocks = (event.get("message") or {}).get("content")
                blocks = [block for block in blocks if isinstance(block, dict)] if isinstance(blocks, list) else []
                if kind == "assistant":
                    said = "".join(block.get("text") or "" for block in blocks if block.get("type") == "text") or said
                    if any(block.get("type") == "tool_use" for block in blocks):
                        deadline += _TOOL_LIMIT
            elif kind == "result":
                self._answered, self._busy = True, False
                usage.add(_usage(event.get("usage") or {}))
                if event.get("is_error") and event.get("subtype") != "error_max_turns":
                    raise _failure(event)
                return (event.get("result") or said).strip()

    async def _event(self, deadline: float) -> dict:
        try:
            async with asyncio.timeout_at(deadline):
                line = await self._running.stdout.readline()
        except TimeoutError as error:
            raise ServiceError(t("{service} did not answer in time.", service="Claude Code")) from error
        except ValueError as error:
            raise ServiceError(t("{service} sent something that is not an answer.", service="Claude Code")) from error
        if not line:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(self._reading), 1.0)
            words = " ".join(self._errors.split())[-300:]
            raise ServiceError(with_words(t("Claude Code stopped."), words))
        with contextlib.suppress(ValueError):
            if isinstance(event := json.loads(line), dict):
                return event
        return {}

    async def close(self) -> None:
        self._mind.toolbox.shut(self._secret)
        await asyncio.gather(self._starting, return_exceptions=True)
        if process := self._running:
            process.stdin.close()  # it ends by itself when nothing more can come
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), 0.2 if self._busy else 3.0)
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
            self._reading.cancel()
        self._folder.cleanup()


def _usage(numbers: dict) -> Usage:
    return Usage(
        (numbers.get("input_tokens") or 0) + (numbers.get("cache_creation_input_tokens") or 0),
        numbers.get("output_tokens") or 0,
        numbers.get("cache_read_input_tokens") or 0,
    )


def _failure(event: dict) -> ServiceError:
    words = str(event.get("result") or "; ".join(map(str, event.get("errors") or [])))[:300]
    if "/login" in words or event.get("api_error_status") == 401:
        return ServiceError(not_signed_in(), 401)
    return ServiceError(with_words(t("Claude Code could not answer."), words), int(event.get("api_error_status") or 0))
