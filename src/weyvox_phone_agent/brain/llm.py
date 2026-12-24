"""One small client for the language models this program can think with.

A conversation is a list of plain dictionaries, the same for every provider:

    {"role": "user", "text": …}
    {"role": "assistant", "text": …, "calls": [Call, …], "raw": the provider's own form of the message}
    {"role": "tool", "call": Call, "text": the result}

`raw` goes back to the provider unchanged: some models sign their messages and refuse altered ones.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

import httpx2

from ..errors import ServiceError, with_words
from ..texts import t
from .tools import Tool

log = logging.getLogger(__name__)

RETRY_AFTER = 0.6


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    base_url: str
    models: tuple[str, ...]  # known when this version was made; the first is the one to start with
    key_page: str
    speaks: str = "chat"  # how a conversation is written for it: claude | responses | chat

    @property
    def model(self) -> str:
        return self.models[0] if self.models else ""


CLAUDE_CODE = "claude_code"  # needs no key and no client: see claude_code.py
_CLAUDE = (
    "claude-haiku-5-5", "claude-sonnet-5-6", "claude-opus-5-6", "claude-fable-5-2",
    "claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-1", "claude-sonnet-5", "claude-opus-5", "claude-fable-5",
    "claude-opus-4-8", "claude-opus-4-7", "claude-opus-4-6", "claude-sonnet-4-6", "claude-haiku-4-5",
)  # fmt: skip
_GPT = (
    "gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.1-sol", "gpt-6-sol",
    "gpt-6-astra", "gpt-5.6-luna", "gpt-5.6-terra", "gpt-5.6-sol", "gpt-5.5", "gpt-5.5-pro", "gpt-5.4-mini", "gpt-5.4",
    "gpt-5.4-pro", "gpt-5.2", "gpt-5.2-pro",
)  # fmt: skip
_GEMINI = (
    "gemini-helium", "gemini-4-neon", "gemini-4-carbon", "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash",
    "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.1-pro-preview", "gemini-3-flash-preview",
    "gemini-2.5-flash-lite",
)  # fmt: skip

PROVIDERS = {
    provider.id: provider
    for provider in (
        Provider(CLAUDE_CODE, "Claude Code", "", _CLAUDE, ""),
        Provider(
            "anthropic",
            "Anthropic (Claude)",
            "https://api.anthropic.com/v1",
            _CLAUDE,
            "https://platform.claude.com/settings/keys",
            speaks="claude",
        ),
        Provider(
            "openai",
            "OpenAI",
            "https://api.openai.com/v1",
            _GPT,
            "https://platform.openai.com/api-keys",
            speaks="responses",
        ),
        Provider(
            "google",
            "Google (Gemini)",
            "https://generativelanguage.googleapis.com/v1beta/openai",
            _GEMINI,
            "https://aistudio.google.com/apikey",
        ),
        Provider("other", "Your own model", "", (), ""),
    )
}

# US dollars per million tokens, input and output, in December 2026. Others show no price.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-6": (2, 10), "claude-opus-5-6": (4, 20), "claude-fable-5-2": (8, 40),
    "claude-sonnet-5-5": (2, 10), "claude-opus-5-5": (4, 20), "claude-fable-5-1": (10, 50), "claude-sonnet-5": (2, 10),
    "claude-opus-5": (5, 25), "claude-fable-5": (10, 50), "claude-opus-4-8": (5, 25), "claude-opus-4-7": (5, 25),
    "claude-opus-4-6": (5, 25), "claude-sonnet-4-6": (3, 15), "claude-haiku-4-5": (1, 5),
    "gpt-6-luna": (0.10, 0.50), "gpt-6.1-terra": (1, 5), "gpt-6.2-sol": (2, 10), "gpt-6.3-astra": (8, 40),
    "gpt-6.2-astra": (8, 40), "gpt-6.1-sol": (2, 10), "gpt-6-sol": (2, 10), "gpt-6-astra": (10, 50),
    "gpt-5.6-luna": (0.20, 1.20), "gpt-5.6-terra": (2, 12), "gpt-5.6-sol": (5, 30), "gpt-5.5": (5, 30),
    "gpt-5.5-pro": (30, 180), "gpt-5.4-mini": (0.75, 4.50), "gpt-5.4": (2.50, 15), "gpt-5.4-pro": (30, 180),
    "gpt-5.2": (1.75, 14), "gpt-5.2-pro": (21, 168),
    "gemini-helium": (1.50, 7.50), "gemini-4-neon": (3, 15), "gemini-4-carbon": (4, 20), "gemini-4-hydrogen": (1.50, 7.50),
    "gemini-3.8-flash": (1.50, 7.50), "gemini-3.6-flash": (1.50, 7.50),  # from January 2027; half of it until then
    "gemini-3.5-flash-lite": (0.30, 2.50), "gemini-3.1-flash-lite": (0.25, 1.50), "gemini-3.1-pro-preview": (2, 12),
    "gemini-3-flash-preview": (0.50, 3), "gemini-2.5-flash-lite": (0.10, 0.40),
}  # fmt: skip

# The lists of the services also name models that draw, listen or compare, and the same model once more with a date.
_OTHER_TRADES = re.compile(
    r"embed|image|banana|audio|live|realtime|tts|transcri|whisper|moderation|sora|veo|imagen|lyria|genie|omni|decision|aqa|"
    r"robotics|computer-use|deep-research|search|babbage|davinci|instruct"
)
_DATE = re.compile(r"-(\d{4}-\d{2}-\d{2}|\d{8})$")


def thinkers(provider: Provider, names: list[str]) -> list[str]:
    """Those of a service's models that can be the brain: the ones known here first, the rest by name."""
    found = set()
    for name in names:
        short = _DATE.sub("", name)
        if provider.id == "other" or not _OTHER_TRADES.search(name):
            found.add(short if short in names or short in provider.models else name)
    known = [name for name in provider.models if name in found]
    return known + sorted(found.difference(known), key=str.lower)


# How much a model reasons before it answers. A caller is waiting, so calls take the quickest setting the model accepts:
# the list is tried in order, and what the model refused is remembered.
_QUICK = {"anthropic": ("off", "low", None), "openai": ("none", "minimal", "low", None)}
_CAREFUL = {"anthropic": ("medium", None), "openai": ("medium", None)}
_REFUSED: dict[tuple[str, str], set[str]] = {}


@dataclass(frozen=True)
class Call:
    """The model wants a tool to run."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class Usage:
    input: int = 0
    output: int = 0
    cached: int = 0

    def add(self, other: Usage) -> None:
        self.input += other.input
        self.output += other.output
        self.cached += other.cached

    def cost(self, model: str) -> float | None:
        """US dollars, or None when the price is not known. Cached input is counted at a tenth, as the services do."""
        if model not in PRICES:
            return None
        price_in, price_out = PRICES[model]
        return ((self.input + self.cached / 10) * price_in + self.output * price_out) / 1_000_000


@dataclass
class Reply:
    text: str
    calls: list[Call]
    raw: Any
    usage: Usage = field(default_factory=Usage)

    def message(self) -> dict:
        return {"role": "assistant", "text": self.text, "calls": self.calls, "raw": self.raw}


class Llm:
    def __init__(
        self, provider: str, key: str, model: str = "", base_url: str = "", http: httpx2.AsyncClient | None = None
    ):
        known = PROVIDERS[provider]
        self.provider = known
        self.key = key
        self.model = model or known.model
        self.base_url = (base_url or known.base_url).rstrip("/")
        self._http = http or httpx2.AsyncClient(timeout=30.0)
        self._refused = _REFUSED.setdefault((self.base_url, self.model), set())

    async def close(self) -> None:
        await self._http.aclose()

    async def reply(
        self, system: str, messages: list[dict], tools: list[Tool], *, quick: bool, max_tokens: int, timeout: float
    ) -> Reply:
        """One answer of the model. Raises `ServiceError`."""
        build, read = {
            "claude": (self._claude, _read_claude),
            "responses": (self._responses, _read_responses),
            "chat": (self._chat, _read_chat),
        }[self.provider.speaks]
        retried = False
        while True:
            effort = self._effort(quick)
            path, body = build(system, messages, tools, effort, max_tokens)
            try:
                response = await self._post(path, body, timeout)
            except ServiceError as error:
                if error.status == 400 and effort is not None and _about_effort(f"{error.code} {error.said}"):
                    self._refused.add(effort)
                    continue
                if retried or not (error.status == 0 or error.status in (408, 409, 429) or error.status >= 500):
                    raise
                retried = True
                await asyncio.sleep(RETRY_AFTER)
                continue
            return read(response)

    def _effort(self, quick: bool) -> str | None:
        family = "anthropic" if self.provider.speaks == "claude" else "openai"
        return next(level for level in (_QUICK if quick else _CAREFUL)[family] if level not in self._refused)

    async def models(self) -> list[str]:
        """All models of the key, also those that cannot think. Doubles as the check of the key."""
        path = "/models?limit=1000" if self.provider.speaks == "claude" else "/models"
        response = await self._request("GET", path, None, 15.0)
        names = [str(item.get("id", "")).removeprefix("models/") for item in response.get("data") or []]
        return [name for name in names if name]

    async def _post(self, path: str, body: dict, timeout: float) -> dict:
        return await self._request("POST", path, body, timeout)

    async def _request(self, method: str, path: str, body: dict | None, timeout: float) -> dict:
        name = self.provider.name if self.base_url == self.provider.base_url else t("The service")
        headers = (
            {"x-api-key": self.key, "anthropic-version": "2026-10-21"}
            if self.provider.speaks == "claude"
            else {"Authorization": f"Bearer {self.key}"}
        )
        try:
            response = await self._http.request(
                method, self.base_url + path, json=body, headers=headers, timeout=timeout
            )
        except httpx2.TimeoutException as error:
            raise ServiceError(t("{service} did not answer in time.", service=name)) from error
        except (httpx2.HTTPError, httpx2.InvalidURL) as error:
            raise ServiceError(t("{service} cannot be reached.", service=name)) from error
        if response.status_code >= 400:
            raise ServiceError.http(name, response.status_code, response.content)
        try:
            data = response.json()
        except ValueError as error:
            raise ServiceError(t("{service} sent something that is not an answer.", service=name)) from error
        return data if isinstance(data, dict) else {"data": data}

    # Claude.

    def _claude(self, system: str, messages: list[dict], tools: list[Tool], effort: str | None, max_tokens: int):
        wire: list[dict] = []
        for message in messages:
            if message["role"] == "assistant":
                wire.append({"role": "assistant", "content": message.get("raw") or message["text"] or "…"})
                continue
            if message["role"] == "tool":
                block = {
                    "type": "tool_result",
                    "tool_use_id": message["call"].id,
                    "content": message["text"] or "(empty)",
                }
            else:
                block = {"type": "text", "text": message["text"]}
            if wire and wire[-1]["role"] == "user":
                wire[-1]["content"].append(block)
            else:
                wire.append({"role": "user", "content": [block]})
        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": wire,
            "cache_control": {"type": "ephemeral"},
        }
        if tools:
            body["tools"] = [
                {"name": tool.name, "description": tool.description, "input_schema": tool.schema} for tool in tools
            ]
        if effort == "off":
            body["thinking"] = {"type": "disabled"}
            if "low" not in self._refused:
                body["output_config"] = {"effort": "low"}
        elif effort:
            body["output_config"] = {"effort": effort}
        return "/messages", body

    # OpenAI. Its newer models take tools only in this format. Nothing is stored there: the whole conversation goes along.

    def _responses(self, system: str, messages: list[dict], tools: list[Tool], effort: str | None, max_tokens: int):
        wire: list[dict] = []
        for message in messages:
            if message["role"] == "assistant":
                wire += message.get("raw") or [{"role": "assistant", "content": message["text"] or "…"}]
            elif message["role"] == "tool":
                result = message["text"] or "(empty)"
                wire.append({"type": "function_call_output", "call_id": message["call"].id, "output": result})
            else:
                wire.append({"role": "user", "content": message["text"]})
        body: dict[str, Any] = {
            "model": self.model,
            "instructions": system,
            "input": wire,
            "max_output_tokens": max_tokens,
            "store": False,
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.schema,
                    "strict": False,
                }
                for tool in tools
            ]
        if effort:
            body["reasoning"] = {"effort": effort}
        return "/responses", body

    # Everybody else: the chat completions format.

    def _chat(self, system: str, messages: list[dict], tools: list[Tool], effort: str | None, max_tokens: int):
        wire: list[dict] = [{"role": "system", "content": system}]
        for message in messages:
            if message["role"] == "assistant":
                wire.append(message.get("raw") or {"role": "assistant", "content": message["text"] or "…"})
            elif message["role"] == "tool":
                wire.append(
                    {"role": "tool", "tool_call_id": message["call"].id, "content": message["text"] or "(empty)"}
                )
            else:
                wire.append({"role": "user", "content": message["text"]})
        limit = "max_tokens" if self.provider.id == "other" else "max_completion_tokens"
        body: dict[str, Any] = {"model": self.model, "messages": wire, limit: max_tokens}
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {"name": tool.name, "description": tool.description, "parameters": tool.schema},
                }
                for tool in tools
            ]
        if effort:
            body["reasoning_effort"] = effort
        return "/chat/completions", body


def _about_effort(said: str) -> bool:
    return bool(re.search(r"effort|thinking|reasoning|unsupported.value", said, re.IGNORECASE))


def _arguments(written: object) -> dict[str, Any]:
    """The arguments of a call, which most services send as text."""
    if not isinstance(written, dict):
        try:
            written = json.loads(str(written or "{}"))
        except ValueError:
            written = {}
    return written if isinstance(written, dict) else {}


def _read_claude(data: dict) -> Reply:
    content = data.get("content") or []
    usage = data.get("usage") or {}
    refused = data.get("stop_reason") == "refusal"
    return Reply(
        text="" if refused else "".join(block["text"] for block in content if block.get("type") == "text").strip(),
        calls=[]
        if refused
        else [
            Call(block["id"], block["name"], block.get("input") or {})
            for block in content
            if block.get("type") == "tool_use"
        ],
        raw=content or None,
        usage=Usage(
            (usage.get("input_tokens") or 0) + (usage.get("cache_creation_input_tokens") or 0),
            usage.get("output_tokens") or 0,
            usage.get("cache_read_input_tokens") or 0,
        ),
    )


def _read_responses(data: dict) -> Reply:
    if data.get("status") == "failed":
        error = data.get("error") or {}
        said = str(error.get("message") or "")[:300]
        message = t("{service} refused the request ({status}).", service="OpenAI", status=error.get("code") or "failed")
        raise ServiceError(with_words(message, said), 0, str(error.get("code") or ""), said)
    output = data.get("output") or []
    parts = [part for item in output if item.get("type") == "message" for part in item.get("content") or []]
    usage = data.get("usage") or {}
    cached = (usage.get("input_tokens_details") or {}).get("cached_tokens") or 0
    return Reply(
        text="".join(part.get("text") or "" for part in parts if part.get("type") == "output_text").strip(),
        calls=[
            Call(item["call_id"], item["name"], _arguments(item.get("arguments")))
            for item in output
            if item.get("type") == "function_call"
        ],
        raw=output or None,
        usage=Usage(max(0, (usage.get("input_tokens") or 0) - cached), usage.get("output_tokens") or 0, cached),
    )


def _read_chat(data: dict) -> Reply:
    message = ((data.get("choices") or [{}])[0]).get("message") or {}
    usage = data.get("usage") or {}
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    calls = []
    for index, item in enumerate(message.get("tool_calls") or []):
        function = item.get("function") or {}
        name = function.get("name") or ""
        calls.append(Call(item.get("id") or f"call_{index}", name, _arguments(function.get("arguments"))))
    return Reply(
        text=(message.get("content") or "").strip(),
        calls=calls,
        raw={**message, "role": "assistant"} if message else None,
        usage=Usage(max(0, (usage.get("prompt_tokens") or 0) - cached), usage.get("completion_tokens") or 0, cached),
    )
