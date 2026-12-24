"""Tools the person adds: a web address that is called, or a server that speaks the Model Context Protocol.

Whoever is on the phone can ask the agent to use the tools that are allowed during calls. That is why nothing is allowed
there until the person says so, tool by tool.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
from collections.abc import Callable
from urllib.parse import urlsplit

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from .brain.tools import Tool
from .texts import t

_TIMEOUT = 12.0
_NAME = re.compile(r"[a-z][a-z0-9_]{1,39}")
_TYPES = ("string", "number", "integer", "boolean")


class ToolError(ValueError):
    """What is wrong with a connection, for the person."""


def check_url(url: str) -> str:
    url = url.strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ToolError(t("Write the full address, starting with https://."))
    if parts.username or parts.password:
        raise ToolError(t("Put the key into its own field, not into the address."))
    if parts.scheme == "http" and not _local(parts.hostname):
        raise ToolError(t("Use https:// — over http:// the key and the data could be read on the way."))
    return url


def _local(host: str) -> bool:
    if host == "localhost" or host.endswith((".local", ".internal")):
        return True
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def check(kind: str, name: str, settings: dict) -> tuple[str, dict]:
    """The checked form of what the person entered."""
    url = check_url(str(settings.get("url") or ""))
    header = str(settings.get("header") or "Authorization").strip()
    if not re.fullmatch(r"[A-Za-z0-9-]{1,60}", header):
        raise ToolError(t("The header may only have letters, digits and dashes."))
    if kind == "mcp":
        name = " ".join(name.split())[:60] or urlsplit(url).hostname
        tools = [
            {
                "name": str(tool.get("name") or ""),
                "description": str(tool.get("description") or "")[:1000],
                "schema": tool.get("schema") if isinstance(tool.get("schema"), dict) else {"type": "object"},
                "on_calls": bool(tool.get("on_calls")),
                "in_chat": bool(tool.get("in_chat")),
            }
            for tool in settings.get("tools") or []
            if tool.get("name")
        ]
        return name, {"url": url, "header": header, "tools": tools}
    if kind != "webhook":
        raise ToolError(t("Unknown kind of connection."))
    name = re.sub(r"\W+", "_", name.strip().lower()).strip("_")
    if not _NAME.fullmatch(name):
        raise ToolError(t("Give the tool a short English name, for example book_table."))
    description = " ".join(str(settings.get("description") or "").split())
    if len(description) < 10:
        raise ToolError(t("Describe in a sentence what the tool does and when to use it."))
    method = str(settings.get("method") or "POST").upper()
    if method not in ("GET", "POST"):
        raise ToolError(t("The method is GET or POST."))
    parameters = []
    for item in settings.get("parameters") or []:
        key = str(item.get("name") or "").strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,39}", key) or item.get("type", "string") not in _TYPES:
            raise ToolError(t("Names of parameters are short English words, for example date or guests."))
        parameters.append(
            {
                "name": key,
                "type": item.get("type", "string"),
                "description": str(item.get("description") or "")[:300],
                "required": bool(item.get("required")),
            }
        )
    return name, {
        "url": url,
        "header": header,
        "method": method,
        "description": description[:1000],
        "parameters": parameters,
        "on_calls": bool(settings.get("on_calls")),
        "in_chat": bool(settings.get("in_chat")),
    }


async def discover(url: str, header: str, secret: str) -> list[dict]:
    """The tools an MCP server offers."""
    try:
        async with (
            asyncio.timeout(_TIMEOUT),
            _http(header, secret) as http,
            Client(streamable_http_client(check_url(url), http_client=http)) as client,
        ):
            found = await client.list_tools()
    except ToolError:
        raise
    except TimeoutError as error:
        raise ToolError(t("The server did not answer in time.")) from error
    except Exception as error:  # noqa: BLE001 - whatever the server does wrong
        raise ToolError(t("The server could not be used ({reason}).", reason=_innermost(error))) from error
    return [
        {
            "name": tool.name,
            "description": tool.description or "",
            "schema": tool.input_schema,
            "on_calls": False,
            "in_chat": True,
        }
        for tool in found.tools
    ]


def _innermost(error: BaseException) -> str:
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    if isinstance(error, httpx2.HTTPStatusError):
        return str(error.response.status_code)
    return type(error).__name__


def _http(header: str, secret: str) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(headers={header: secret} if secret else {}, timeout=_TIMEOUT)


def tools(connections: list[dict], secret_of: Callable[[int], str], place: str, call: dict | None = None) -> list[Tool]:
    """The tools allowed in one place: "on_calls" or "in_chat". `call` tells a webhook which call it is about."""
    found: list[Tool] = []
    for connection in connections:
        settings, secret = connection["settings"], secret_of(connection["id"])
        if connection["kind"] == "webhook":
            if settings[place]:
                found.append(_webhook(connection["name"], settings, secret, call))
            continue
        slug = re.sub(r"\W+", "_", connection["name"].lower()).strip("_")[:20] or "mcp"
        for item in settings["tools"]:
            if item[place]:
                name = re.sub(r"[^A-Za-z0-9_-]", "_", f"{slug}_{item['name']}")[:64]
                found.append(_remote(name, item, settings, secret))
    unique = {tool.name: tool for tool in found}
    return list(unique.values())


def _webhook(name: str, settings: dict, secret: str, call: dict | None) -> Tool:
    async def run(**arguments: object) -> str:
        async with _http(settings["header"], secret) as http:
            if settings["method"] == "GET":
                response = await http.get(settings["url"], params=arguments)
            else:
                body = {"tool": name, "arguments": arguments, "call": call}
                response = await http.post(settings["url"], json=body)
        if response.status_code >= 300:
            return f"Not done: the service answered with status {response.status_code}. {response.text[:500]}"
        return response.text or "Done."

    return Tool(
        name,
        settings["description"],
        run,
        {
            item["name"]: {"type": item["type"], "description": item["description"] or item["name"]}
            for item in settings["parameters"]
        },
        tuple(item["name"] for item in settings["parameters"] if item["required"]),
    )


def _remote(name: str, item: dict, settings: dict, secret: str) -> Tool:
    async def run(arguments: dict) -> str:
        async with (
            asyncio.timeout(_TIMEOUT),
            _http(settings["header"], secret) as http,
            Client(streamable_http_client(settings["url"], http_client=http)) as client,
        ):
            result = await client.call_tool(item["name"], arguments)
        text = "\n".join(getattr(part, "text", "") for part in result.content if getattr(part, "text", ""))
        if not text and result.structured_content:
            text = json.dumps(result.structured_content, ensure_ascii=False)
        return f"Not done: {text}" if result.is_error else text or "Done."

    return Tool(name, item["description"] or item["name"], run, whole_schema=item["schema"])
