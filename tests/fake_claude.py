"""A stand-in for the `claude` program: it takes the same options, speaks the same lines and uses the tools it is given.

What it answers comes from `rules.json` in the folder named by FAKE_CLAUDE: the first rule whose "when" is in the message is
followed. What it was started with and what it was told is written to `seen.jsonl` there.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

FOLDER = Path(os.environ["FAKE_CLAUDE"])


def note(**what) -> None:
    with (FOLDER / "seen.jsonl").open("a", encoding="utf-8") as file:
        file.write(json.dumps(what) + "\n")


def tell(kind: str, **fields) -> None:
    print(json.dumps({"type": kind, **fields}), flush=True)


def option(name: str) -> str:
    return sys.argv[sys.argv.index(name) + 1]


async def use_tool(url: str, name: str, arguments: dict) -> str:
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    async with Client(streamable_http_client(url)) as client:
        names = [tool.name for tool in (await client.list_tools()).tools]
        result = await client.call_tool(name, arguments)
    note(tools=names, url=url)
    return result.content[0].text


def answer(text: str) -> None:
    now = text.rsplit("Now:\n")[-1]  # what was said earlier may be in front of it
    rules = json.loads((FOLDER / "rules.json").read_text("utf-8"))
    rule = next((rule for rule in rules if rule["when"] in now), {"say": "NOTHING"})
    if "stop" in rule:
        sys.exit(rule["stop"])
    if "wait" in rule:
        time.sleep(rule["wait"])
    said = rule.get("say", "")
    if "tool" in rule:
        block = {"type": "tool_use", "id": "t1", "name": f"mcp__phone__{rule['tool'][0]}", "input": rule["tool"][1]}
        tell("assistant", message={"role": "assistant", "content": [block]})
        servers = json.loads(Path(option("--mcp-config")).read_text("utf-8"))["mcpServers"]
        result = asyncio.run(use_tool(servers["phone"]["url"], *rule["tool"]))
        tell("user", message={"role": "user", "content": [{"type": "tool_result", "content": result}]})
        said = said.replace("{result}", result)
    tell("assistant", message={"role": "assistant", "content": [{"type": "text", "text": said}]})
    usage = {"input_tokens": 10, "cache_read_input_tokens": 90, "cache_creation_input_tokens": 5, "output_tokens": 7}
    failed = {"is_error": True, "result": rule["fail"]} if "fail" in rule else {"is_error": False, "result": said}
    tell("result", subtype="success", usage=usage, **failed)


def main() -> None:
    if sys.argv[1:3] == ["auth", "status"]:
        print((FOLDER / "status.json").read_text("utf-8"))
        return
    keys = [name for name in ("TELNYX_API_KEY", "OPENAI_API_KEY", "BRAIN_API_KEY") if name in os.environ]
    if "--system-prompt-file" in sys.argv:  # otherwise it is only asked what it offers
        note(options=sys.argv[1:], system=Path(option("--system-prompt-file")).read_text("utf-8"), keys=keys)
    for line in sys.stdin:
        event = json.loads(line)
        if event["type"] == "control_request":  # what it offers on this plan
            names = [None, "claude-opus-5-5", "claude-opus-5-5[1m]", "claude-haiku-4-5-20251001", "claude-next-9"]
            models = [{"value": "x", "displayName": "X"} | ({"resolvedModel": name} if name else {}) for name in names]
            answered = {"subtype": "success", "request_id": event["request_id"], "response": {"models": models}}
            tell("system", subtype="hook_started")
            tell("control_response", response=answered)
            continue
        text = event["message"]["content"]
        note(message=text)
        tell("system", subtype="init")
        answer(text)
    note(ended=True)


main()
