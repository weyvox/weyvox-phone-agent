"""Stand-ins for the voice and the brain. No request leaves this computer and nothing costs money."""

from __future__ import annotations

import array
import asyncio
import base64
import contextlib
import dataclasses
import json
import math
import secrets
import time
from collections.abc import Callable

import httpx2
import websockets

from weyvox_phone_agent.voice.services import SERVICES, VoiceService

TONE = bytes([0x10, 0x90] * 80)
QUIET = b"\xff" * 160


class LiveSession:
    """One conversation as the server sees it. Like the real one it keeps its time by the audio it receives."""

    def __init__(self, server: FakeOpenAI, socket) -> None:
        self.server, self.socket = server, socket
        self.start: dict = {}
        self.told: list[dict] = []  # everything appended by the program
        self.heard = bytearray()
        self.spoken = False
        self.closed = False
        self._speech: list[bytes] = []

    async def send(self, kind: str, **fields) -> None:
        with contextlib.suppress(websockets.ConnectionClosed):
            await self.socket.send(json.dumps({"type": kind, "event_id": secrets.token_hex(4), **fields}))

    async def speak(self, text: str) -> None:
        """Say something: 40 ms of sound for every word."""
        for word in text.split():
            await self.send("session.output_transcript.delta", delta=word + " ", start_ms=0, end_ms=0)
            self._speech += [TONE] * 2
        self.spoken = True

    async def caller_says(self, text: str, answer: str = "", task: bool = False) -> str:
        """The model has understood the caller. It answers by itself, or opens a task for the brain."""
        for word in text.split():
            await self.send("session.input_transcript.delta", delta=word + " ", start_ms=0, end_ms=0)
        if answer:
            await self.speak(answer)
        if not task:
            return ""
        task_id = "item_" + secrets.token_hex(4)
        await self.send(
            "session.delegation.created",
            offset_ms=0,
            delegation={"id": task_id, "type": "delegation", "target": "client"},
        )
        return task_id

    async def run(self) -> None:
        async for raw in self.socket:
            event = json.loads(raw)
            match event["type"]:
                case "session.input_audio.append":
                    audio = base64.b64decode(event["audio"])
                    self.heard += audio
                    if self.spoken and not self.server.mute:
                        frames = [self._speech.pop(0) if self._speech else QUIET for _ in range(len(audio) // 160)]
                        await self.send("session.output_audio.delta", delta=base64.b64encode(b"".join(frames)).decode())
                case "session.commentary.append" | "session.thinking.append" | "session.instructions.append":
                    assert set(event) == {"type", "delegation_id", "content"}
                    self.told.append(event)
                    if event["type"] == "session.commentary.append" and not self.server.mute:
                        await self.speak(event["content"])
                case "session.close":
                    self.closed = True
                    seconds = len(self.heard) / 8000
                    await self.send("session.closed", usage={"seconds": seconds}, reason="close_requested")
                    return


class FakeOpenAI:
    """Voice sessions and transcription sessions on one local address."""

    def __init__(self) -> None:
        self.sessions: asyncio.Queue[LiveSession] = asyncio.Queue()
        self.all: list[LiveSession] = []
        self.mute = False  # accept sessions and never speak
        self.refuse: dict | None = None  # an error to answer `session.start` with
        self.committed: list[float] = []  # the length in seconds of each utterance sent for transcription
        self.utterances = ["This is the owner speaking."]

    async def start(self) -> None:
        self._server = await websockets.serve(self._serve, "127.0.0.1", 0, compression=None)
        port = self._server.sockets[0].getsockname()[1]
        self.service: VoiceService = dataclasses.replace(
            SERVICES["openai"],
            url=f"ws://127.0.0.1:{port}/v1/live/sessions",
            transcribe_url=f"ws://127.0.0.1:{port}/v1/realtime?intent=transcription",
        )

    async def stop(self) -> None:
        self._server.close()

    async def session(self) -> LiveSession:
        return await asyncio.wait_for(self.sessions.get(), 5)

    async def _serve(self, socket) -> None:
        assert socket.request.headers["Authorization"] == "Bearer voice-key"
        if "transcription" in socket.request.path:
            await self._transcribe(socket)
            return
        session = LiveSession(self, socket)
        event = json.loads(await socket.recv())
        assert event["type"] == "session.start"
        session.start = event["session"]
        if self.refuse:
            await session.send("error", error=self.refuse)
            return
        await session.send("session.started", session={**session.start, "id": "live_1"})
        self.all.append(session)
        self.sessions.put_nowait(session)
        with contextlib.suppress(websockets.ConnectionClosed):
            await session.run()

    async def _transcribe(self, socket) -> None:
        update = json.loads(await socket.recv())
        assert update["session"]["type"] == "transcription"
        assert update["session"]["audio"]["input"]["format"] == {"type": "audio/pcm", "rate": 24000}
        audio = 0
        with contextlib.suppress(websockets.ConnectionClosed):
            async for raw in socket:
                event = json.loads(raw)
                if event["type"] == "input_audio_buffer.append":
                    audio += len(base64.b64decode(event["audio"]))
                else:
                    self.committed.append(audio / 48000)
                    audio = 0
                    words = self.utterances.pop(0) if self.utterances else ""
                    await socket.send(
                        json.dumps(
                            {"type": "conversation.item.input_audio_transcription.completed", "transcript": words}
                        )
                    )


WORD = array.array("h", (int(9000 * math.sin(math.tau * 500 * i / 24000)) for i in range(4800))).tobytes()  # 200 ms


class GeminiSession:
    """One conversation as Google's server sees it: it takes turns, and its sound comes at once instead of in time."""

    def __init__(self, server: FakeGoogle, socket, setup: dict) -> None:
        self.server, self.socket, self.setup = server, socket, setup
        self.told: list[str] = []  # the texts sent by the program
        self.silent: list[str] = []  # those that ask for no answer
        self.answers: dict[str, dict] = {}  # the answers to function calls
        self.heard = bytearray()  # plain samples
        self.speaks_until = 0.0
        self.cut_off = 0  # how often the program spoke into an answer; the real model then stops
        self._waiting: list[str] = []

    @property
    def instructions(self) -> str:
        return self.setup["systemInstruction"]["parts"][0]["text"]

    async def send(self, **event) -> None:
        with contextlib.suppress(websockets.ConnectionClosed):
            await self.socket.send(json.dumps(event).encode())  # the real one sends JSON in binary frames

    async def speak(self, text: str) -> None:
        self.speaks_until = max(self.speaks_until, time.monotonic()) + 0.2 * len(text.split())
        for word in text.split():
            sound = {"mimeType": "audio/pcm;rate=24000", "data": base64.b64encode(WORD).decode()}
            await self.send(serverContent={"modelTurn": {"parts": [{"inlineData": sound}]}})
            await self.send(serverContent={"outputTranscription": {"text": word + " "}})
        await self.send(serverContent={"generationComplete": True})
        usage = {
            "promptTokenCount": 1000,
            "cachedContentTokenCount": 0,
            "promptTokensDetails": [{"modality": "TEXT", "tokenCount": 600}, {"modality": "AUDIO", "tokenCount": 400}],
            "responseTokensDetails": [{"modality": "AUDIO", "tokenCount": 100}],
        }
        await self.send(serverContent={"turnComplete": True}, usageMetadata=usage)

    async def caller_says(self, text: str, answer: str = "", request: str = "") -> str:
        for word in text.split():
            await self.send(serverContent={"inputTranscription": {"text": word + " "}})
        if time.monotonic() < self.speaks_until:
            self.speaks_until = 0.0
            await self.send(serverContent={"interrupted": True})
        if answer:
            await self.speak(answer)
        if not request:
            return ""
        task = "function-call-" + secrets.token_hex(4)
        self._waiting.append(task)
        await self.send(toolCall={"functionCalls": [{"id": task, "name": "ask_backend", "args": {"request": request}}]})
        return task

    async def run(self) -> None:
        async for raw in self.socket:
            event = json.loads(raw)
            [(kind, body)] = event.items()
            if kind == "realtimeInput":
                assert body["audio"]["mimeType"] == "audio/pcm;rate=8000"
                self.heard += base64.b64decode(body["audio"]["data"])
            elif kind == "clientContent":
                [turn] = body["turns"]
                assert turn["role"] == "user"  # the model refuses any other
                text = turn["parts"][0]["text"]
                if time.monotonic() < self.speaks_until:
                    self.cut_off += 1
                if not body["turnComplete"]:
                    self.silent.append(text)
                    continue
                self.told.append(text)
                if not self.server.mute:
                    await self.speak("Hello from the agent")
            else:
                assert kind == "toolResponse"
                [answer] = body["functionResponses"]
                assert answer["name"] == "ask_backend" and answer["scheduling"] == "WHEN_IDLE"
                self._waiting.remove(answer["id"])
                self.answers[answer["id"]] = answer["response"]
                if say := answer["response"].get("say_now"):
                    await self.speak(say)


class FakeGoogle:
    """The one address where Google holds conversations and writes down speech."""

    def __init__(self) -> None:
        self.sessions: asyncio.Queue[GeminiSession] = asyncio.Queue()
        self.all: list[GeminiSession] = []
        self.mute = False
        self.refuse: tuple[int, str] | None = None  # how to close instead of starting
        self.retired = ""  # a speaker that does not exist any more
        self.utterances = ["This is the owner speaking."]

    async def start(self) -> None:
        self._server = await websockets.serve(self._serve, "127.0.0.1", 0, compression=None)
        url = f"ws://127.0.0.1:{self._server.sockets[0].getsockname()[1]}/"
        self.service: VoiceService = dataclasses.replace(SERVICES["google"], url=url, transcribe_url=url)

    async def stop(self) -> None:
        self._server.close()

    async def session(self) -> GeminiSession:
        return await asyncio.wait_for(self.sessions.get(), 8)

    async def _serve(self, socket) -> None:
        assert "key=" not in socket.request.path  # a key in an address ends up in logs
        setup = json.loads(await socket.recv())["setup"]
        if socket.request.headers["x-goog-api-key"] != "voice-key":
            await socket.close(1007, "API key not valid. Please pass a valid API key.")
            return
        if self.refuse:
            await socket.close(*self.refuse)
            return
        if self.retired and self.retired in json.dumps(setup["generationConfig"]):
            await socket.close(1007, f"Voice {self.retired} is not available.")
            return
        await socket.send(json.dumps({"setupComplete": {}}).encode())
        with contextlib.suppress(websockets.ConnectionClosed):
            if setup["model"] == "models/gemini-transcribe-live-1":
                await self._transcribe(socket)
                return
            assert setup["model"] == "models/gemini-live-1"
            session = GeminiSession(self, socket, setup)
            self.all.append(session)
            self.sessions.put_nowait(session)
            await session.run()

    async def _transcribe(self, socket) -> None:
        spoken = False
        async for raw in socket:
            body = json.loads(raw)["realtimeInput"]
            if "audio" in body:
                samples = array.array("h", base64.b64decode(body["audio"]["data"]))
                spoken = spoken or max(map(abs, samples)) > 1000
            elif spoken:
                words = {"serverContent": {"inputTranscription": {"text": self.utterances.pop(0)}}}
                await socket.send(json.dumps(words).encode())


class FakeBrain:
    """Answers like the Claude API and checks that every request is one the real API would accept."""

    def __init__(self, think: Callable[[str], list[dict] | str] | None = None) -> None:
        self.think = think or (lambda said: "NOTHING")
        self.requests: list[dict] = []
        self.fail: list[httpx2.Response] = []
        self.briefing = "LANGUAGE: none\nPURPOSE: none\nEARLIER: none"
        self.briefed: list[str] = []

    def client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(self._handle))

    def _brief(self, body: dict) -> httpx2.Response:
        """Before a call. It is counted apart: the tests look at what is asked during one."""
        self.briefed.append(json.dumps(body, ensure_ascii=False))
        if "messages" in body and "system" not in body:
            return httpx2.Response(
                200, json={"choices": [{"message": {"role": "assistant", "content": self.briefing}}]}
            )
        return httpx2.Response(
            200, json={"content": [{"type": "text", "text": self.briefing}], "stop_reason": "end_turn"}
        )

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        if b"LANGUAGE: " in request.content and b"EARLIER: " in request.content:
            return self._brief(json.loads(request.content))
        if self.fail:
            return self.fail.pop(0)
        if request.url.path.endswith("/models"):
            return httpx2.Response(200, json={"data": [{"id": "claude-haiku-5-5"}]})
        body = json.loads(request.content)
        self.requests.append(body)
        if request.url.path.endswith("/chat/completions"):  # the way Google and most others are asked
            message = {"role": "assistant", "content": self.think(body["messages"][-1]["content"])}
            return httpx2.Response(200, json={"choices": [{"message": message, "finish_reason": "stop"}]})
        check_claude(body)
        last = body["messages"][-1]["content"]
        said = (
            last
            if isinstance(last, str)
            else "\n".join(block.get("text") or str(block.get("content")) for block in last)
        )
        if "TITLE:" in body["system"] and "SUMMARY:" in body["system"]:
            answer = "TITLE: Ann wants a table\nSUMMARY: Ann asked for a table on Friday.\nTODO: none"
        else:
            answer = self.think(said)
        content = answer if isinstance(answer, list) else [{"type": "text", "text": answer}]
        content = [
            {"id": "toolu_" + secrets.token_hex(3), **block} if block["type"] == "tool_use" else block
            for block in content
        ]
        return httpx2.Response(
            200,
            json={
                "content": content,
                "stop_reason": "tool_use" if any(block["type"] == "tool_use" for block in content) else "end_turn",
                "usage": {"input_tokens": 1000, "output_tokens": 100},
            },
        )


def tool(name: str, /, **arguments) -> dict:
    return {"type": "tool_use", "name": name, "input": arguments}


def check_claude(body: dict) -> None:
    """The rules of the Messages API that are easy to break in a loop with tools."""
    messages = body["messages"]
    assert [message["role"] for message in messages] == ["user", "assistant"] * (len(messages) // 2) + ["user"]
    asked: list[str] = []
    for message in messages:
        blocks = (
            message["content"]
            if isinstance(message["content"], list)
            else [{"type": "text", "text": message["content"]}]
        )
        assert blocks and all(block["type"] != "text" or block["text"].strip() for block in blocks)
        if message["role"] == "assistant":
            asked = [block["id"] for block in blocks if block["type"] == "tool_use"]
        else:
            answered = [block["tool_use_id"] for block in blocks if block["type"] == "tool_result"]
            assert answered == asked
            assert [block["type"] for block in blocks[: len(answered)]] == ["tool_result"] * len(answered)
            asked = []
    assert "temperature" not in body
