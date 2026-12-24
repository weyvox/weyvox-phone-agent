"""Phone calls for other AI agents: a Model Context Protocol server on standard input and output.

It is a thin layer over the running program. By default a call another agent asks for waits until a person confirms it.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Annotated

import httpx2
from mcp.server.mcpserver import MCPServer
from pydantic import Field

from . import __version__
from .cli import LOCAL_FILE
from .store import data_folder

INSTRUCTIONS = """\
Make phone calls through the Weyvox Phone Agent that runs on this computer. An AI voice makes the call, carries out the task
you describe and returns a note and a transcript. The owner decides how it introduces itself. One call at a time.
Use place_call, then call_status until the state is "ended". Unless the owner has decided otherwise, a person has to
confirm every call on the program's page first; tell them so."""

server = MCPServer("weyvox-phone-agent", instructions=INSTRUCTIONS, version=__version__)


class NotRunning(Exception):
    pass


async def _ask(method: str, path: str, body: dict | None = None, **params: object) -> dict:
    try:
        local = json.loads((data_folder() / LOCAL_FILE).read_text("utf-8"))
    except (OSError, ValueError):
        raise NotRunning("The phone agent is not running. Start it with: weyvox-phone-agent") from None
    async with httpx2.AsyncClient(
        base_url=f"http://127.0.0.1:{local['port']}",
        headers={"Authorization": f"Bearer {local['token']}"},
        timeout=30.0,
    ) as http:
        try:
            response = await http.request(method, path, json=body, params=params)
        except httpx2.HTTPError:
            raise NotRunning("The phone agent does not answer. Start it with: weyvox-phone-agent") from None
    answer = response.json()
    if response.status_code >= 400:
        raise ValueError(answer.get("error") or "The phone agent refused.")
    return answer


def _call(call: dict, with_lines: bool) -> dict:
    keys = (
        "id",
        "number",
        "name",
        "incoming",
        "task",
        "ending",
        "detail",
        "title",
        "summary",
        "todo",
        "messages",
        "cost",
    )
    short = {key: call[key] for key in keys if call.get(key) not in ("", None, [])}
    short["state"] = call.get("state") or ("ended" if call.get("ended_at") else "talking")
    short["started"] = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(call["started_at"]))
    if with_lines:
        short["transcript"] = [f"{line['who']}: {line['text']}" for line in call.get("lines", [])]
    return short


_TASK = """Who is called and what to achieve, with every detail the caller needs. The greeting is in the language of the
country of the number; name another one here if you want it."""


@server.tool()
async def place_call(
    number: Annotated[str, Field(description="International form, for example +33639981234")],
    task: Annotated[str, Field(description=_TASK)],
) -> dict:
    """Ask for a phone call. Returns a request; follow it with call_status."""
    message = await _ask("POST", "/api/requests", {"number": number, "task": task, "source": "another AI agent"})
    waiting = message["card"]["state"] == "waiting"
    return {
        "request_id": message["id"],
        "state": "waiting for a person to confirm it on the program's page" if waiting else "calling",
    }


@server.tool()
async def call_status(
    request_id: Annotated[int, Field(description="From place_call")],
    wait_seconds: Annotated[int, Field(description="Wait up to this long for the call to end", ge=0, le=50)] = 20,
) -> dict:
    """How a requested call is going. When it has ended: the note, messages and transcript."""
    until = time.monotonic() + wait_seconds
    while True:
        card = (await _ask("GET", f"/api/requests/{request_id}"))["card"]
        if card["state"] == "dismissed":
            return {"state": "dismissed", "detail": "A person decided not to make this call."}
        if card["state"] == "called":
            call = await _ask("GET", f"/api/calls/{card['call_id']}")
            if call.get("ended_at") or time.monotonic() >= until:
                return _call(call, with_lines=True)
        elif time.monotonic() >= until:
            return {"state": "waiting for a person to confirm it on the program's page"}
        await asyncio.sleep(1.0)


@server.tool()
async def list_calls(
    search: Annotated[str, Field(description="A name, a number or words that were said")] = "",
) -> list[dict]:
    """Recent incoming and outgoing calls with their notes, newest first."""
    return [_call(call, with_lines=False) for call in (await _ask("GET", "/api/calls", q=search))["calls"][:20]]


@server.tool()
async def get_transcript(call_id: Annotated[int, Field(description="From list_calls")]) -> dict:
    """One call with its full transcript."""
    return _call(await _ask("GET", f"/api/calls/{call_id}"), with_lines=True)


@server.tool()
async def hang_up() -> str:
    """End the call that is going on now."""
    await _ask("POST", "/api/hang-up", {})
    return "Done."


def run() -> None:
    server.run("stdio")
