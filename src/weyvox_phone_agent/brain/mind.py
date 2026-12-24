"""Who thinks for the agent. Calls, the chat and the note after a call use a mind and do not care what is behind it: a
model with an API key (`ApiMind`) or Claude Code on this computer (`claude_code.ClaudeCode`).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from ..errors import ServiceError
from .llm import Llm, Usage
from .tools import Tool, use

ROUNDS = 10  # of tools within one answer
QUICK_LIMIT = 10.0  # seconds for the model when a caller is waiting
CAREFUL_LIMIT = 90.0  # and when nobody is on the phone
NO_ANSWER = "(no answer: technical problem)"


class Talk(Protocol):
    """One conversation. What was said before stays in it, also after an answer that failed."""

    usage: Usage

    async def turn(self, text: str) -> str:
        """The answer to `text`, after as many tools as it takes. Raises `ServiceError`."""

    async def close(self) -> None: ...


class Mind(Protocol):
    def talk(self, system: str, tools: list[Tool], *, quick: bool, history: Sequence[dict] = ()) -> Talk:
        """`quick` is for calls: somebody is waiting. `history` has the messages so far, {"role": "user" or "assistant",
        "text": …}."""

    def cost(self, usage: Usage) -> float | None:
        """US dollars on top of a subscription, or None when the price is not known."""

    async def close(self) -> None: ...


class ApiMind:
    def __init__(self, llm: Llm) -> None:
        self._llm = llm

    def talk(self, system: str, tools: list[Tool], *, quick: bool, history: Sequence[dict] = ()) -> ApiTalk:
        return ApiTalk(self._llm, system, tools, quick, history)

    def cost(self, usage: Usage) -> float | None:
        return usage.cost(self._llm.model)

    async def close(self) -> None:
        await self._llm.close()


class ApiTalk:
    def __init__(self, llm: Llm, system: str, tools: list[Tool], quick: bool, history: Sequence[dict]) -> None:
        self._llm, self._system, self._tools, self._quick = llm, system, tools, quick
        self._messages = [dict(message) for message in history]
        self.usage = Usage()

    async def close(self) -> None:
        pass  # the connection belongs to the mind

    async def turn(self, text: str) -> str:
        if self._messages and self._messages[-1]["role"] == "user":  # some models insist on taking turns
            self._messages[-1]["text"] += "\n\n" + text
        else:
            self._messages.append({"role": "user", "text": text})
        asked = len(self._messages)
        try:
            return await self._think()
        except ServiceError:
            # The conversation must stay in a form the model accepts: keep the question, drop unfinished tool rounds.
            del self._messages[asked:]
            self._messages.append({"role": "assistant", "text": NO_ANSWER})
            raise

    async def _think(self) -> str:
        said = ""
        for _ in range(ROUNDS):
            reply = await self._llm.reply(
                self._system,
                self._messages,
                self._tools,
                quick=self._quick,
                max_tokens=1200 if self._quick else 6000,
                timeout=QUICK_LIMIT if self._quick else CAREFUL_LIMIT,
            )
            self.usage.add(reply.usage)
            self._messages.append(reply.message())
            said = reply.text or said
            if not reply.calls:
                return said
            for call in reply.calls:
                result = await use(self._tools, call.name, call.arguments)
                self._messages.append({"role": "tool", "call": call, "text": result})
        # Too many rounds: the next request must not start with tool results nobody answered.
        self._messages.append({"role": "assistant", "text": said or NO_ANSWER})
        return said
