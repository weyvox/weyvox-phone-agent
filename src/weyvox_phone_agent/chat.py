"""The chat in which the person gives the agent work and asks about calls."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from .brain.prompts import chat_system
from .brain.tools import Tool
from .errors import ServiceError
from .numbers import NumberError, normalize
from .texts import t

if TYPE_CHECKING:
    from .agent import PhoneAgent

log = logging.getLogger(__name__)

_REMEMBERED = 40  # messages the model sees
_KNOWLEDGE_LIMIT = 8000  # characters: they go into every call
_CALL_WORDS = {
    "they_hung_up": "completed",
    "agent_hung_up": "completed",
    "hung_up": "ended from the screen",
    "time_limit": "ended at the time limit",
    "silence": "ended because nobody spoke",
    "busy": "busy",
    "no_answer": "no answer",
    "declined": "declined",
    "cancelled": "cancelled",
    "refused": "refused by the phone network",
    "failed": "failed",
}


def call_line(call: dict) -> str:
    """One call in one paragraph, for the models."""
    when = time.strftime("%d %B %Y %H:%M", time.localtime(call["started_at"]))
    who = f"{call['name']} ({call['number']})" if call["name"] else call["number"] or "hidden number"
    text = f"Call {call['id']}, {when}, {'from' if call['incoming'] else 'to'} {who}: "
    text += _CALL_WORDS.get(call["ending"], call["ending"] or "in progress")
    for label, value in (
        ("", call["detail"]),
        ("About", call["title"]),
        ("Note", call["summary"]),
        ("To do", call["todo"]),
    ):
        if value:
            text += f". {label + ': ' if label else ''}{value.rstrip('.')}"
    if call["messages"]:
        text += ". Messages taken: " + " | ".join(call["messages"])
    return text


class Chat:
    def __init__(self, agent: PhoneAgent) -> None:
        self._agent = agent
        self._lock = asyncio.Lock()
        self._cards: list[dict] = []
        self.thinking = False

    async def send(self, text: str) -> None:
        """The person's words, and the agent's answer to them."""
        agent = self._agent
        message = agent.store.add_chat("person", text)
        agent.show_chat(message)
        async with self._lock:
            self.thinking = True
            agent.publish("thinking", True)
            try:
                answer = await self._answer(message)
            except ServiceError as error:
                answer = t("I cannot answer right now. {problem}", problem=error)
            finally:
                self.thinking = False
                agent.publish("thinking", False)
            cards, self._cards = self._cards, []
            agent.show_chat(agent.store.add_chat("agent", answer, cards[0] if cards else None))
            for card in cards[1:]:
                agent.show_chat(agent.store.add_chat("agent", "", card))

    async def _answer(self, message: dict) -> str:
        agent = self._agent
        mind = agent.new_mind()
        talk = mind.talk(
            chat_system(agent.profile, self._facts()),
            [*self._tools(), *agent.own_tools("in_chat")],
            quick=False,
            history=self._history(message["id"]),
        )
        try:
            said = await talk.turn(message["text"])
        finally:
            await talk.close()
            await mind.close()
        return said or (t("Here is the call.") if self._cards else t("I have no answer to that."))

    def _facts(self) -> str:
        agent = self._agent
        number = agent.line_settings.get("number") or "none yet"
        return "\n".join(
            (
                f"Today is {time.strftime('%A, %d %B %Y, %H:%M')}.",
                f"Your phone number: {number}. The line is "
                + ("working." if agent.line_online else f"not working: {agent.line_problem}"),
                f"Incoming calls: {'you answer them' if agent.profile.answer_calls else 'you do not answer them now'}.",
            )
        )

    def _history(self, asked: int) -> list[dict]:
        """Everything but the message that is being answered."""
        messages: list[dict] = []
        for item in self._agent.store.chat(_REMEMBERED):
            if item["id"] == asked:
                continue
            text = item["text"]
            card = item["card"] or {}
            if card.get("type") == "call_result":
                if call := self._agent.store.call(card["call_id"], with_lines=False):
                    text = f"[{call_line(call)}]"
            elif card.get("type") == "call":
                text += f"\n[card: call {card['number']}, {card['state']}. Task: {card['task']}]"
            if not text.strip():
                continue
            role = "assistant" if item["role"] == "agent" else "user"
            if messages and messages[-1]["role"] == role:
                messages[-1]["text"] += "\n\n" + text
            elif messages or role == "user":  # a conversation begins with the person
                messages.append({"role": role, "text": text})
        return messages

    def _tools(self) -> list[Tool]:
        agent = self._agent

        async def propose_call(number: str, task: str) -> str:
            try:
                number = normalize(number)
            except NumberError as error:
                return f"Not done: {error}"
            if not task.strip():
                return "Not done: the task is empty."
            self._cards.append(new_card(number, task))
            return "The card is shown. The call starts when the person presses the button."

        async def list_calls(search: str = "", limit: int = 10) -> str:
            calls = agent.store.calls(limit=max(1, min(int(limit), 30)), query=search)
            return "\n".join(call_line(call) for call in calls) or "No calls found."

        async def read_call(call_id: int) -> str:
            call = agent.store.call(int(call_id))
            if call is None:
                return "There is no such call."
            lines = "\n".join(f"{line['who']}: {line['text']}" for line in call["lines"])
            return f"{call_line(call)}\n\nTranscript:\n{lines or '(nothing was said)'}"

        async def remember(fact: str) -> str:
            text = f"{agent.profile.knowledge}\n{' '.join(fact.split())}".strip()
            if len(text) > _KNOWLEDGE_LIMIT:
                return "Not done: there is no room for more. Something has to be forgotten first."
            agent.set_profile({"knowledge": text})
            return "Saved. You know it on calls from now on."

        async def forget(fact: str) -> str:
            known = agent.profile.knowledge.splitlines()
            left = [line for line in known if line != " ".join(fact.split())]
            if len(left) == len(known):
                return "Not done: give the line exactly as it stands in what you know."
            agent.set_profile({"knowledge": "\n".join(left)})
            return "Forgotten."

        text = {"type": "string"}
        return [
            Tool(
                "propose_call",
                "Prepare a phone call. The person sees a card and starts the call with a button.",
                propose_call,
                {
                    "number": {**text, "description": "International form, for example +33639981234"},
                    "task": {**text, "description": "What to achieve on the call, with every detail the caller needs"},
                },
                ("number", "task"),
            ),
            Tool(
                "list_calls",
                "Recent calls with their notes, newest first. Search by name, number or words that were said.",
                list_calls,
                {"search": text, "limit": {"type": "integer"}},
            ),
            Tool(
                "read_call",
                "The full transcript of one call.",
                read_call,
                {"call_id": {"type": "integer"}},
                ("call_id",),
            ),
            Tool(
                "remember",
                "Save a fact you may tell on calls, such as opening hours, or how to behave there. One short sentence.",
                remember,
                {"fact": text},
                ("fact",),
            ),
            Tool(
                "forget",
                "Remove a line from what you know. To correct one, forget it and remember the new one.",
                forget,
                {"fact": {**text, "description": "The line, word for word"}},
                ("fact",),
            ),
        ]


def new_card(number: str, task: str, source: str = "") -> dict:
    """A call that waits for the person's button. `source` names the program that asked for it, if one did."""
    return {
        "type": "call",
        "state": "waiting",
        "number": number,
        "task": task.strip()[:4000],
        "source": source[:60],
        "call_id": None,
    }
