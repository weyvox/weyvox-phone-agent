"""The voices to choose from: two services, each with its own key, prices and speakers."""

from __future__ import annotations

from dataclasses import dataclass

from . import google, openai
from .session import VoiceSession
from .transcribe import Transcriber


@dataclass(frozen=True)
class Voice:
    id: str
    name: str
    presentation: str  # feminine | masculine
    origin: str = ""  # an accent or a character


@dataclass(frozen=True)
class VoiceService:
    id: str  # also the name of its key in the key store
    company: str
    name: str
    model: str
    key_page: str
    prices: dict[str, float]  # US dollars for a minute
    transcribe_minute: float
    voices: tuple[Voice, ...]
    session: type[VoiceSession]
    transcriber: type[Transcriber]
    url: str
    transcribe_url: str
    paced: bool = True  # the sound comes at the speed of speech; otherwise all at once
    slowness: float = 1.0  # how much longer than usual the first word may take

    @property
    def default_voice(self) -> str:
        return self.voices[0].id

    def speaker(self, wanted: str) -> str:
        """The voice the person has chosen, or the first one if it belongs to the other service."""
        return wanted if wanted in {voice.id for voice in self.voices} else self.default_voice


# https://developers.openai.com/api/docs/guides/live-conversations, "Voice options"
_OPENAI = {
    "feminine": (
        "Marin", "Gleam: North American", "Delta: Southern U.S.", "Halo: British", "Willow: Irish", "Pearl: Australian",
        "Quartz: Australian", "Aabha: Indian English", "Brise: French", "Nuri: German", "Juni: German", "Senda: Spanish",
        "Calandria: Argentine", "Luciérnaga: Mexican", "Bossa: Brazilian", "Yaz: Turkish", "Yomna: Arabic", "Nira: Hindi",
        "Harema: Japanese", "Noeul: Korean", "Bailin: Mandarin",
    ),
    "masculine": (
        "Meridian: North American", "Cinder: Southern U.S.", "Vesper: British", "Stone: Irish", "Ripple: Australian",
        "Beacon: Filipino", "Sillage: French", "Flitz: German", "Lino: Spanish", "Compás: Argentine", "Hornero: Argentine",
        "Destello: Mexican", "Tempo: Brazilian", "Orkun: Turkish", "Nader: Arabic", "Shida: Japanese", "Sandeul: Korean",
        "Tanyang: Mandarin",
    ),
}  # fmt: skip

# https://ai.google.dev/gemini-api/docs/speech-generation, "Prebuilt voices". Every one of them speaks every language.
_GOOGLE = {
    "feminine": (
        "Sulafat: warm", "Aoede: breezy", "Achernar: soft", "Autonoe: bright", "Callirrhoe: easy-going", "Despina: smooth",
        "Erinome: clear", "Gacrux: mature", "Kore: firm", "Laomedeia: upbeat", "Leda: youthful", "Pulcherrima: forward",
        "Vindemiatrix: gentle", "Zephyr: bright",
    ),
    "masculine": (
        "Achird: friendly", "Algenib: gravelly", "Algieba: smooth", "Alnilam: firm", "Charon: informative",
        "Enceladus: breathy", "Fenrir: excitable", "Iapetus: clear", "Orus: firm", "Puck: upbeat",
        "Rasalgethi: informative", "Sadachbia: lively", "Sadaltager: knowledgeable", "Schedar: even",
        "Umbriel: easy-going", "Zubenelgenubi: casual",
    ),
}  # fmt: skip


def _voices(groups: dict[str, tuple[str, ...]], as_id) -> tuple[Voice, ...]:
    return tuple(
        Voice(as_id(name), name, presentation, origin)
        for presentation, group in groups.items()
        for name, _, origin in (item.partition(": ") for item in group)
    )


SERVICES = {
    service.id: service
    for service in (
        VoiceService(
            id="openai",
            company="OpenAI",
            name="GPT-Live",
            model=openai.MODEL,
            key_page="https://platform.openai.com/api-keys",
            prices={"minute": openai.MINUTE},
            transcribe_minute=openai.TRANSCRIBE_MINUTE,
            voices=_voices(_OPENAI, lambda name: name.lower().replace("é", "e").replace("á", "a")),
            session=openai.OpenAiVoice,
            transcriber=openai.OpenAiTranscriber,
            url=openai.URL,
            transcribe_url=openai.TRANSCRIBE_URL,
        ),
        VoiceService(
            id="google",
            company="Google",
            name="Gemini Live",
            model=google.MODEL,
            key_page="https://aistudio.google.com/apikey",
            prices={"heard": google.HEARD_MINUTE, "spoken": google.SPOKEN_MINUTE},
            transcribe_minute=google.TRANSCRIBE_MINUTE,
            voices=_voices(_GOOGLE, str),
            session=google.GoogleVoice,
            transcriber=google.GoogleTranscriber,
            url=google.URL,
            transcribe_url=google.URL,
            paced=False,
            slowness=1.75,
        ),
    )
}
RECOMMENDED = "openai"
VOICES = {voice.id for service in SERVICES.values() for voice in service.voices}
