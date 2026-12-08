"""Pure-text helpers for voice mode: Whisper hallucination filter, voice-chat
stop phrases, and the TTS self-echo guard. No audio dependencies."""

import difflib
import re
from contextlib import suppress
from typing import Optional


def _voice_config() -> dict:
    """``voice`` section of config.yaml, or ``{}`` when missing, malformed, or the
    config system can't be imported (broken config mid-install)."""
    with suppress(Exception):
        from hermes_cli.config import load_config
        voice_cfg = load_config().get("voice", {})
        return voice_cfg if isinstance(voice_cfg, dict) else {}
    return {}


# Whisper commonly hallucinates these phrases on silent/near-silent audio
# (matched with trailing '.'/'!' stripped, so the bare form suffices).
WHISPER_HALLUCINATIONS = {
    "thank you", "thanks for watching", "subscribe to my channel", "like and subscribe",
    "please subscribe", "thank you for watching", "bye", "you", "the end",
    # Non-English hallucinations (common on silence)
    "продолжение следует", "sous-titres", "sous-titres réalisés par la communauté d'amara.org",
    "sottotitoli creati dalla comunità amara.org", "untertitel von stephanie geiges",
    "amara.org", "www.mooji.org", "ご視聴ありがとうございました",
}

# Repetitive hallucinations (e.g. "Thank you. Thank you. Thank you.")
_HALLUCINATION_REPEAT_RE = re.compile(r'^(?:thank you|thanks|bye|you|ok|okay|the end|\.|\s|,|!)+$',
                                      flags=re.IGNORECASE)


# Zermo: Chinese silence hallucinations. Whisper learned from subtitled video, so on silence or
# room noise it emits the credit lines those subtitles carried. Punctuation and spacing vary,
# so match a distinctive fragment — only on short utterances, where a real request quoting
# one of these lines is unlikely.
_CHINESE_HALLUCINATION_MARKERS = (
    "明镜与点点", "请不吝点赞", "点赞订阅转发", "订阅转发打赏", "打赏支持明镜",
    "字幕由", "字幕志愿者", "谢谢观看", "感谢观看", "下集再见",
)
_MARKER_MAX_CHARS = 40

_PUNCT_RE = re.compile(r"[\s\W_]+", flags=re.UNICODE)
_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?，,；;、\n]+")


def _squash(text: str) -> str:
    return _PUNCT_RE.sub("", text).lower()


def _stt_initial_prompt() -> str:
    """``stt.local.initial_prompt`` (or ``stt.initial_prompt``): the text Whisper is primed with."""
    with suppress(Exception):
        from hermes_cli.config import load_config
        stt = load_config().get("stt") or {}
        local = stt.get("local") or {}
        prompt = local.get("initial_prompt") or stt.get("initial_prompt") or ""
        return prompt if isinstance(prompt, str) else ""
    return ""


def _echoes_initial_prompt(transcript: str, prompt: str) -> bool:
    """True when every sentence of the transcript is the priming prompt read back. On silence
    Whisper often returns its own initial_prompt — whole, in pieces, or lightly paraphrased
    ("以下是…" → "这些是…") — sometimes several times over."""
    whole = _squash(prompt)
    refs = [whole, *(_squash(p) for p in _SENTENCE_SPLIT_RE.split(prompt) if _squash(p))]
    parts = [_squash(p) for p in _SENTENCE_SPLIT_RE.split(transcript) if _squash(p)]
    if not whole or not parts:
        return False
    for part in parts:
        if part in whole:
            continue
        if max(difflib.SequenceMatcher(None, part, ref).ratio() for ref in refs) < 0.7:
            return False
    return True


def is_whisper_hallucination(transcript: str, initial_prompt: Optional[str] = None) -> bool:
    """Check if a transcript is a known Whisper hallucination on silence."""
    cleaned = transcript.strip().lower()
    if (not cleaned or cleaned.rstrip('.!') in WHISPER_HALLUCINATIONS
            or bool(_HALLUCINATION_REPEAT_RE.match(cleaned))):
        return True
    squashed = _squash(cleaned)
    if len(squashed) <= _MARKER_MAX_CHARS and any(m in squashed for m in _CHINESE_HALLUCINATION_MARKERS):
        return True
    prompt = _stt_initial_prompt() if initial_prompt is None else initial_prompt
    return bool(prompt) and _echoes_initial_prompt(cleaned, prompt)


DEFAULT_VOICE_STOP_PHRASES = ("stop",)


def _load_voice_stop_phrases() -> tuple:
    """Configured ``voice.stop_phrases`` (default ``("stop",)``); an empty tuple disables
    the feature. Malformed config (dict, list of non-strings) falls back to the default
    rather than crashing the voice loop."""
    with suppress(Exception):
        raw = _voice_config().get("stop_phrases", DEFAULT_VOICE_STOP_PHRASES)
        if isinstance(raw, str):
            raw = [raw]
        if isinstance(raw, (list, tuple)):
            return tuple(str(p).strip().lower() for p in raw if isinstance(p, (str, int, float)) and str(p).strip())
    return DEFAULT_VOICE_STOP_PHRASES


def is_voice_stop_phrase(transcript: str, stop_phrases: Optional[tuple] = None) -> bool:
    """True when *transcript* is EXACTLY a configured stop phrase. Deliberately strict: the whole
    utterance — lowercased, surrounding punctuation stripped — must equal a phrase, so "stop doing
    that and try again" still reaches the agent. ``voice.stop_phrases: []`` disables."""
    cleaned = transcript.strip().lower().strip(".,!?;: \t\n\"'") if transcript else ""
    return bool(cleaned) and cleaned in (_load_voice_stop_phrases() if stop_phrases is None else stop_phrases)


# Similarity ratio (difflib.SequenceMatcher) above which a playback-phase barge transcript
# is treated as a self-capture of Hermes' own TTS: the full-duplex listener has no echo
# cancellation, so speaker bleed can be transcribed near-verbatim (TTS -> STT -> TTS loop).
DEFAULT_TTS_ECHO_SIMILARITY_THRESHOLD = 0.6

# Minimum normalized-transcript length before the sliding-window fallback runs. Below
# this a genuine one-word barge-in ("yes") landing verbatim inside a longer reply would
# score a trivial 1.0; a real self-capture spans pre-roll plus time-to-silence, so it is longer.
# See #75792.
MIN_FRAGMENT_LENGTH_FOR_ECHO = 10


def _normalize_for_echo_compare(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def is_tts_echo(transcript: str, spoken_text: str,
                threshold: float = DEFAULT_TTS_ECHO_SIMILARITY_THRESHOLD) -> bool:
    """True when *transcript* looks like a self-capture of *spoken_text*. Character-level similarity
    (language-agnostic): a genuine interjection rarely matches Hermes' own words, so a high ratio signals
    speaker-bleed (fail-closed guard for the playback-phase listener). Playback capture spans only pre-roll
    plus time-to-silence, so for long replies the transcript is a FRAGMENT and the whole-string ratio dilutes
    toward 0; when it misses, a transcript-sized window slides across `spoken_text`. Transcripts shorter than
    `MIN_FRAGMENT_LENGTH_FOR_ECHO` skip the fallback (a short interjection trivially matches a short window)."""
    a, b = _normalize_for_echo_compare(transcript or ""), _normalize_for_echo_compare(spoken_text or "")
    if not a or not b:
        return False

    def _similar(x: str, y: str) -> bool:
        return difflib.SequenceMatcher(None, x, y).ratio() >= threshold

    if _similar(a, b):
        return True
    if len(a) < MIN_FRAGMENT_LENGTH_FOR_ECHO or len(a) >= len(b):
        return False
    return any(_similar(a, b[start : start + len(a)]) for start in range(len(b) - len(a) + 1))


def voice_stop_hint() -> str:
    """One-line 'Say "stop" to end the voice chat.' hint for voice-mode start, using the first
    ``voice.stop_phrases`` entry ("" when disabled). Every surface announcing voice-mode start
    (CLI, TUI, desktop) uses this one owner instead of hardcoding the wording."""
    phrases = _load_voice_stop_phrases()
    return f'Say "{phrases[0]}" to end the voice chat.' if phrases else ""
