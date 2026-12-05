"""Wake-word hotword engines (pyopen-wakeword / sherpa-onnx KWS / Porcupine).

All three run fully on-device. Config, platform probes and sensitivity accessors
live in :mod:`speech.wake_word.listener`; engines read them lazily through that module (import cycle).
This module is the SINGLE owner of the engine implementations — ``speech.wake_word.listener``
imports these classes and must not shadow them with copies.

Dependency admission: constructing an engine ensures its ``wake-*`` extra. The
``audio-io`` extra (sounddevice + numpy) is ensured only when the resolved
capture mode is ``local`` — client capture (desktop/TUI streaming PCM via
``wake.feed``) never needs, and must never trigger installation of, local
audio libraries.
"""

from __future__ import annotations

import logging
import os
from contextlib import suppress
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger("speech.wake_word.listener")


def _ww():
    from speech.wake_word import listener as wake_word
    return wake_word


def _ensure_dep(feature: str, cfg: dict[str, Any]) -> None:
    import pm

    pm.ensure_import(feature)
    # Only local capture needs the microphone dependencies.
    if _ww().resolve_capture_mode(cfg) == "local" and not pm.available("audio-io"):
        pm.ensure_import("audio-io")


class _Engine:
    """Minimal hotword-engine contract: feed int16 frames, get a bool. Subclasses set ``feature``
    (the pm extra ensured before ``_build``) and their own ``cfg`` sub-section ``section``."""

    feature: str = ""
    section: str = ""
    frame_length: int = 1280  # 80 ms at 16 kHz

    #: (matched phrase, profile name) of the most recent fire. Multi-phrase engines
    #: (sherpa) set this for profile routing; single-phrase engines leave it None.
    last_match: Optional[tuple[str, str]] = None

    def __init__(self, cfg: dict[str, Any]):
        _ensure_dep(self.feature, cfg)
        self._build(cfg, _sub(cfg, self.section), _ww())

    def _build(self, cfg: dict[str, Any], sub: dict[str, Any], ww) -> None:
        raise NotImplementedError

    def process(self, frame) -> bool:  # frame: 1-D int16 ndarray
        raise NotImplementedError

    def reset(self) -> None:
        """Clear any internal audio/feature buffer (called on every (re)start)."""

    def close(self) -> None:
        """Release engine resources (called once on stop)."""


def _looks_like_path(value: str) -> bool:
    return os.sep in value or value.endswith((".onnx", ".tflite", ".ppn")) or os.path.exists(value)


def _sub(cfg: dict[str, Any], key: str) -> dict[str, Any]:
    sub = cfg.get(key)
    return sub if isinstance(sub, dict) else {}


class _OpenWakeWordEngine(_Engine):
    """pyopen-wakeword — free, local hotword detection (TFLite via a bundled
    tensorflowlite_c lib; no runtime download, no framework choice). Scores one
    ~80 ms frame at a time; ``sensitivity`` IS the raw 0..1 threshold (higher =
    stricter). A real utterance holds the score high across frames while a stray
    phoneme spikes one, so ``confirmation_frames`` hits are required."""

    feature, section = "wake-openwakeword", "openwakeword"

    def _build(self, cfg, sub, ww) -> None:
        from pyopen_wakeword import OpenWakeWord, OpenWakeWordFeatures

        model_ref = str(sub.get("model") or ww._BUNDLED_MODEL_NAME).strip()
        # Default (or explicit "hey_hermes") → the bundled model; a custom path
        # is used as-is. pyopen-wakeword bundles the shared feature models
        # (melspectrogram + embedding — byte-identical to the openWakeWord
        # v0.5.1 files) inside its wheel, so there is no download_models step.
        if model_ref.lower() in ww._BUNDLED_MODEL_ALIASES:
            model_ref = ww._bundled_wakeword_path()
        # pyopen-wakeword returns a 0..1 score per completed window; sensitivity
        # IS the raw threshold a score must clear. Higher = stricter (fewer
        # false fires). Default 0.6 sits above openWakeWord's permissive 0.5
        # baseline, which let near-misses like "hey hor" through.
        self._threshold = ww._sensitivity(cfg)
        self._confirm_needed = ww._confirmation_frames(cfg)
        self._confirm_streak = 0
        self._features = OpenWakeWordFeatures.from_builtin()
        self._model = OpenWakeWord.from_model(model_ref)
        self._labels = [self._model.id]

    def process(self, frame) -> bool:
        # frame is a 1-D int16 ndarray; the features pipeline consumes int16
        # bytes. process_streaming() yields embeddings as the window fills and
        # the model yields one 0..1 score per completed window.
        over = False
        for emb in self._features.process_streaming(frame.tobytes()):
            for score in self._model.process_streaming(emb):
                if score >= self._threshold:
                    over = True
        # Require N consecutive over-threshold frames: a real phrase holds the
        # score high across frames, a stray ambient phoneme spikes just one.
        if over:
            self._confirm_streak += 1
            if self._confirm_streak >= self._confirm_needed:
                self._confirm_streak = 0
                return True
            return False
        self._confirm_streak = 0
        return False

    def reset(self) -> None:
        # Clears pyopen-wakeword's rolling feature/prediction buffer so stale
        # audio captured before a pause can't re-fire the moment we resume.
        self._confirm_streak = 0
        with suppress(Exception):
            self._features.reset()
            self._model.reset()

    def close(self) -> None:
        self.reset()
        with suppress(Exception):
            self._features.close()
            self._model.close()


# sherpa-onnx open-vocabulary KWS model: small streaming zipformer transducer, bilingual
# (Chinese pinyin + English phonemes), downloaded once under HERMES_HOME. Keywords are
# tokenized at RUNTIME: Chinese through text2token's ppinyin, English words through the
# model's own en.phone lexicon, so one listener can hold "hey hermes" and "嗨赫尔墨斯".
_SHERPA_KWS_MODEL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/"
    "sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20.tar.bz2"
)
_SHERPA_KWS_MODEL_DIR = "sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20"


def _sherpa_model_root() -> Path:
    from hermes_constants import get_hermes_home
    return get_hermes_home() / "cache" / "wakewords"


def _ensure_sherpa_model(root: Optional[Path] = None) -> Path:
    """Download + unpack the sherpa KWS model once; return its directory."""
    root = root or _sherpa_model_root()
    target = root / _SHERPA_KWS_MODEL_DIR
    if (target / "tokens.txt").exists():
        return target
    import tarfile
    import urllib.request
    root.mkdir(parents=True, exist_ok=True)
    archive = root / f"{_SHERPA_KWS_MODEL_DIR}.tar.bz2"
    logger.info("wake word: downloading sherpa KWS model (one-time, ~33 MB)")
    urllib.request.urlretrieve(_SHERPA_KWS_MODEL_URL, archive)
    with tarfile.open(archive, "r:bz2") as tf:
        tf.extractall(root, filter="data")
    archive.unlink(missing_ok=True)
    if not (target / "tokens.txt").exists():
        raise RuntimeError(f"sherpa KWS model unpack failed: {target}")
    return target


def _has_cjk(text: str) -> bool:
    return any("㐀" <= ch <= "鿿" or "豈" <= ch <= "﫿" for ch in text)


def _en_phone(model_dir: Path) -> dict[str, str]:
    """``WORD -> phoneme tokens`` from the bilingual model's ``en.phone``. Empty on English-only
    models, where callers fall back to BPE."""
    table: dict[str, str] = {}
    try:
        for line in (model_dir / "en.phone").read_text(encoding="utf-8", errors="replace").splitlines():
            word, _, phones = line.strip().partition(" ")
            if word and phones.strip():
                table[word.upper()] = phones.strip()
    except OSError:
        return {}
    return table


def _keyword_tokens(phrase: str, model_dir: Path, en_phone: dict[str, str]) -> list[str]:
    """Tokens for one keyword on the bilingual KWS model: CJK runs go through ppinyin,
    Latin words through the model's en.phone lexicon (BPE when the model ships one)."""
    import re
    import sherpa_onnx
    tokens_path = str(model_dir / "tokens.txt")
    bpe_model = model_dir / "bpe.model"
    out: list[str] = []
    for word in phrase.split():
        for run in re.findall(r"[㐀-鿿豈-﫿]+|[^㐀-鿿豈-﫿]+", word):
            run = run.strip()
            if not run:
                continue
            if _has_cjk(run):
                out.extend(sherpa_onnx.text2token([run], tokens=tokens_path, tokens_type="ppinyin")[0])
                continue
            mapped = en_phone.get(run.upper())
            if mapped:
                out.extend(mapped.split())
            elif bpe_model.exists():
                out.extend(sherpa_onnx.text2token([run.upper()], tokens=tokens_path, tokens_type="bpe",
                                                  bpe_model=str(bpe_model))[0])
            else:
                out.extend(sherpa_onnx.text2token([run], tokens=tokens_path, tokens_type="ppinyin")[0])
    return out


class _SherpaKwsEngine(_Engine):
    """sherpa-onnx open-vocabulary keyword spotting — any typed phrase, zero training. ``wake_word.phrases``
    (or the single ``phrase``) is tokenized at runtime against the model's vocabulary: DETECTION config,
    not a cosmetic label. One spotter holds every enrolled profile's phrasings, Chinese and English."""

    feature, section = "wake-sherpa", "sherpa"
    frame_length = 1280  # streaming zipformer accepts any chunk; match capture path.

    def _build(self, cfg, sub, ww) -> None:
        import sherpa_onnx
        import tempfile
        model_dir = str(sub.get("model_dir") or "").strip()
        d = Path(model_dir) if model_dir else _ensure_sherpa_model()
        if not (d / "tokens.txt").exists():
            raise RuntimeError(f"sherpa KWS model not found at {d}")

        # Phrase set: this profile's phrasings plus — with profile routing on — every other
        # wake-enabled profile's, so ONE listener can wake any profile.
        phrase_map: dict[str, str] = {}
        for p in ww.wake_phrases(cfg):
            phrase_map.setdefault(p, ww._active_profile_name())
        if bool(cfg.get("profile_routing", True)):
            for prof, phrases in ww.enrolled_profile_phrases().items():
                for p in phrases:
                    phrase_map.setdefault(p, prof)

        en_phone = _en_phone(d)
        self._display_info: dict[str, tuple[str, str]] = {}
        kw = tempfile.NamedTemporaryFile(mode="w", suffix=".txt", prefix="hermes-kws-", delete=False,
                                         encoding="utf-8")
        for index, (p, prof) in enumerate(phrase_map.items()):
            toks = _keyword_tokens(p, d, en_phone)
            if not toks:
                logger.warning("wake word: keyword %r produced no tokens — skipped", p)
                continue
            # ASCII display: the keyword file stays plain whatever script the phrase uses,
            # and the spotter echoes it back for routing.
            display = f"KW{index}"
            self._display_info[display] = (p.lower(), prof)
            kw.write(" ".join(toks) + f" @{display}\n")
        kw.close()
        self._keywords_file = kw.name

        # Shared 0..1 sensitivity → sherpa keywords_threshold. 0.5 lands on sherpa's
        # recommended 0.25; a stricter 0.35 missed ~12% of true positives in live TTS
        # matrix tests while 0.25 held zero false fires.
        threshold = 0.05 + 0.4 * ww._sensitivity(cfg)

        def _model_file(part: str) -> str:
            hits = sorted(d.glob(f"{part}-*[!8].onnx"))
            if not hits:
                raise RuntimeError(f"sherpa KWS model file missing: {d}/{part}-*[!8].onnx")
            return str(hits[0])

        self._spotter = sherpa_onnx.KeywordSpotter(
            tokens=str(d / "tokens.txt"), encoder=_model_file("encoder"), decoder=_model_file("decoder"),
            joiner=_model_file("joiner"), keywords_file=self._keywords_file, keywords_threshold=threshold,
            num_threads=1,
        )
        self._stream = self._spotter.create_stream()

    def process(self, frame) -> bool:
        import numpy as np
        self._stream.accept_waveform(_ww().SAMPLE_RATE, np.asarray(frame, dtype=np.float32) / 32768.0)
        fired = False
        while self._spotter.is_ready(self._stream):
            self._spotter.decode_stream(self._stream)
            result = self._spotter.get_result(self._stream)
            if result:
                fired, display = True, str(result)
                self.last_match = self._display_info.get(display, (display.lower(), ""))
                self._spotter.reset_stream(self._stream)  # one utterance must not fire repeatedly
        return fired

    def reset(self) -> None:
        # Fresh stream drops buffered audio/decoder state (pause → resume must not re-fire).
        with suppress(Exception):
            self._stream = self._spotter.create_stream()

    def close(self) -> None:
        with suppress(OSError):
            os.unlink(self._keywords_file)


class _ParallelEngine(_Engine):
    """Two detectors reading the same frames; either may fire. Used to keep the shipped
    ``hey_hermes`` TFLite model — trained on that exact phrase — listening beside an
    open-vocabulary engine, so a real voice the KWS model misses still wakes. ``secondary_match``
    is the (phrase, profile) the secondary engine answers to (it is single-phrase)."""

    def __init__(self, engines, secondary_match: Optional[tuple[str, str]] = None):
        self._engines = list(engines)
        self._secondary_match = secondary_match
        self.last_match: Optional[tuple[str, str]] = None

    def process(self, frame) -> bool:
        fired = False
        for index, engine in enumerate(self._engines):
            if engine.process(frame):
                fired = True
                match = self._secondary_match if index else getattr(engine, "last_match", None)
                if match:
                    self.last_match = match
        return fired

    def reset(self) -> None:
        for engine in self._engines:
            engine.reset()

    def close(self) -> None:
        for engine in self._engines:
            with suppress(Exception):
                engine.close()


class _PorcupineEngine(_Engine):
    """Picovoice Porcupine — premium, on-device, needs an access key."""

    feature, section = "wake-porcupine", "porcupine"

    def _build(self, cfg, sub, ww) -> None:
        import pvporcupine
        access_key = (os.getenv("PORCUPINE_ACCESS_KEY") or "").strip()
        if not access_key:
            raise RuntimeError("Porcupine wake word requires PORCUPINE_ACCESS_KEY "
                               "(get a free key at https://console.picovoice.ai).")
        keyword = str(sub.get("keyword") or "jarvis").strip()
        # Porcupine's `sensitivities` runs the OPPOSITE way to our shared knob (higher =
        # looser); invert so "higher = stricter" holds for every engine.
        kwargs: dict[str, Any] = {"access_key": access_key, "sensitivities": [1.0 - ww._sensitivity(cfg)]}
        kwargs["keyword_paths" if _looks_like_path(keyword) else "keywords"] = [keyword]
        self._porcupine = pvporcupine.create(**kwargs)
        self.frame_length = self._porcupine.frame_length

    def process(self, frame) -> bool:
        return self._porcupine.process(frame) >= 0  # pvporcupine wants a plain sequence of int16

    def close(self) -> None:
        with suppress(Exception):
            self._porcupine.delete()
