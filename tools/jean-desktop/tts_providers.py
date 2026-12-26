"""Modular TTS providers for J.E.A.N. with Windows SAPI automatic fallback.

Supports:
  - ``edge``   : Method 1 — Edge Neural TTS (online, ``edge-tts`` + PyAV WAV decode)
  - ``kokoro`` : Method 2a — Kokoro ONNX (offline neural TTS via ``kokoro-onnx``)
  - ``piper``  : Method 2b — Piper ONNX (offline neural TTS via ``piper-tts``)
  - ``sapi``   : Windows SAPI via ``jean.exe speak --wav-stdout`` (offline fallback)
"""

from __future__ import annotations

import asyncio
import dataclasses
import io
import os
import struct
import subprocess
import sys
import wave
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional

VALID_PROVIDERS = ("edge", "kokoro", "piper")
ALL_PROVIDERS = ("edge", "kokoro", "piper", "sapi")
DEFAULT_PROVIDER = "edge"

DEFAULT_EDGE_VOICE = "en-US-AvaMultilingualNeural"
DEFAULT_KOKORO_VOICE = "af_heart"

_INPUT_LIMIT = 100_000
_SHORT_REPLY = 480

_SAPI_NOISE_PREFIXES = (
    "exit status ",
    "provider ",
    "endpoint ",
    "credential ",
    "prompt ceiling ",
    "proposals ",
    "authority ",
    "task t-",
    "plan p-",
)

_RESULT_LABEL_PREFIXES = (
    "result: ",
    "result ",
    "outcome: ",
    "outcome ",
    "verdict: ",
    "verdict ",
    "reason: ",
    "clarify: ",
    "playbook: ",
    "next: ",
)

_KOKORO_CACHE: dict[tuple[str, str], object] = {}
_PIPER_CACHE: dict[str, object] = {}


@dataclasses.dataclass
class SynthesisResult:
    wav_bytes: bytes
    provider_used: str
    fallback_used: bool = False
    fallback_reason: str = ""
    sample_rate: int = 0
    duration_sec: float = 0.0
    first_chunk_ms: Optional[float] = None


def normalize_provider(name: Optional[str], *, allow_sapi: bool = False) -> str:
    value = (name or "").strip().lower()
    allowed = ALL_PROVIDERS if allow_sapi else VALID_PROVIDERS
    return value if value in allowed else DEFAULT_PROVIDER


def default_data_dir() -> Path:
    env = os.environ.get("JEAN_DATA_DIR")
    if env:
        return Path(env)
    local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local_app_data) / "JEAN"


def default_kokoro_dir(data_dir: Optional[Path] = None) -> Path:
    env = os.environ.get("JEAN_KOKORO_DIR")
    if env:
        return Path(env)
    return (Path(data_dir) if data_dir else default_data_dir()) / "models" / "kokoro"


def default_piper_dir(data_dir: Optional[Path] = None) -> Path:
    env = os.environ.get("JEAN_PIPER_DIR")
    if env:
        return Path(env)
    return (Path(data_dir) if data_dir else default_data_dir()) / "models" / "piper"


def resolve_kokoro_assets(kokoro_dir: Optional[Path] = None) -> Optional[tuple[Path, Path]]:
    base = Path(kokoro_dir) if kokoro_dir else default_kokoro_dir()
    if not base.is_dir():
        return None
    onnx_candidates = [base / "kokoro-v1.0.onnx", *sorted(base.glob("*.onnx"))]
    voices_candidates = [base / "voices-v1.0.bin", base / "voices.bin", *sorted(base.glob("*.bin"))]
    model_path = next((p for p in onnx_candidates if p.is_file()), None)
    voices_path = next((p for p in voices_candidates if p.is_file()), None)
    if model_path and voices_path:
        return model_path, voices_path
    return None


def resolve_piper_model(piper_dir: Optional[Path] = None) -> Optional[Path]:
    base = Path(piper_dir) if piper_dir else default_piper_dir()
    if not base.is_dir():
        return None
    preferred = base / "en_US-lessac-medium.onnx"
    if preferred.is_file():
        return preferred
    for path in sorted(base.glob("*.onnx")):
        if path.is_file():
            return path
    return None


def reset_caches() -> None:
    """Clear in-process cached neural TTS models (useful for cold-start benchmarks)."""
    _KOKORO_CACHE.clear()
    _PIPER_CACHE.clear()


def _clean_line_for_speech(line: str) -> Optional[str]:
    trimmed = line.strip()
    if not trimmed:
        return None
    lower = trimmed.lower()
    if any(lower.startswith(prefix) for prefix in _SAPI_NOISE_PREFIXES):
        return None
    for prefix in _RESULT_LABEL_PREFIXES:
        if trimmed.startswith(prefix):
            trimmed = trimmed[len(prefix):].strip()
            break
    return trimmed or None


def clean_spoken_text(text: str, task_result: bool = False) -> str:
    """Clean CLI output for spoken readback, matching apps/jean-cli/src/spoken_reply.rs."""
    raw = (text or "").strip()
    if not raw:
        raise ValueError("speech input is empty")
    if len(raw.encode("utf-8")) > _INPUT_LIMIT:
        raise ValueError(f"speech input exceeds {_INPUT_LIMIT} bytes")
    if not task_result:
        return raw
    cleaned_lines = [line for line in (_clean_line_for_speech(ln) for ln in raw.splitlines()) if line]
    joined = "\n".join(cleaned_lines) if cleaned_lines else raw
    if len(joined) <= _SHORT_REPLY:
        return joined.replace("\n", " ")
    non_empty = [ln.strip() for ln in joined.splitlines() if ln.strip()]
    if not non_empty:
        return ""
    first = non_empty[0]
    spoken = first[:180] + ("…" if len(first) > 180 else "")
    extra = [ln for ln in non_empty[1:] if len(ln) <= 180][:2]
    if extra:
        spoken = f"{spoken} {' '.join(extra)}"
    return spoken


def wav_info(wav_bytes: bytes) -> tuple[int, float]:
    """Return (sample_rate, duration_seconds) for a RIFF WAV byte buffer."""
    if not wav_bytes.startswith(b"RIFF"):
        raise ValueError("output is not a RIFF WAV")
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        rate = wf.getframerate()
        frames = wf.getnframes()
        duration = (frames / float(rate)) if rate > 0 else 0.0
        return rate, duration


def _pcm16_to_wav(pcm_bytes: bytes, sample_rate: int, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def _is_windows_sapi_voice(voice: Optional[str]) -> bool:
    return bool(voice and voice.strip().lower().startswith("microsoft "))


def _clamp_rate(rate: int) -> int:
    return max(-10, min(10, int(rate)))


class TtsProvider(ABC):
    name: str = ""
    requires_network: bool = False

    @abstractmethod
    def synthesize(self, text: str, *, voice: Optional[str] = None, rate: int = 0) -> SynthesisResult:
        """Synthesize `text` into mono/stereo PCM RIFF WAV bytes."""


class EdgeTtsProvider(TtsProvider):
    """Method 1: Online Edge Neural TTS via ``edge_tts`` + in-memory PyAV MP3->WAV decode."""

    name = "edge"
    requires_network = True

    def __init__(self, connect_timeout: float = 4.0, receive_timeout: float = 10.0):
        self.connect_timeout = connect_timeout
        self.receive_timeout = receive_timeout

    @staticmethod
    def resolve_voice(voice: Optional[str]) -> str:
        trimmed = (voice or "").strip()
        if not trimmed or _is_windows_sapi_voice(trimmed):
            return DEFAULT_EDGE_VOICE
        # Edge voices typically look like "en-US-AvaMultilingualNeural".
        if "-" not in trimmed or "Neural" not in trimmed:
            return DEFAULT_EDGE_VOICE
        return trimmed

    @staticmethod
    def format_rate(rate: int) -> str:
        pct = max(-50, min(50, _clamp_rate(rate) * 10))
        return f"{pct:+d}%"

    @staticmethod
    def _decode_mp3_to_wav(mp3_bytes: bytes) -> tuple[bytes, int, float]:
        import av
        import numpy as np

        container = av.open(io.BytesIO(mp3_bytes), format="mp3")
        resampler = av.audio.resampler.AudioResampler(format="s16", layout="mono", rate=24000)
        chunks: list[bytes] = []
        for frame in container.decode(audio=0):
            for out_frame in resampler.resample(frame):
                arr = out_frame.to_ndarray()
                chunks.append(np.asarray(arr, dtype=np.int16).tobytes())
        for out_frame in resampler.resample(None):
            arr = out_frame.to_ndarray()
            chunks.append(np.asarray(arr, dtype=np.int16).tobytes())
        container.close()
        pcm = b"".join(chunks)
        if not pcm:
            raise RuntimeError("Edge TTS produced empty audio stream")
        wav_bytes = _pcm16_to_wav(pcm, 24000, channels=1)
        rate, dur = wav_info(wav_bytes)
        return wav_bytes, rate, dur

    async def _stream_mp3(self, text: str, voice: str, rate_str: str) -> tuple[bytes, Optional[float]]:
        import time
        import edge_tts

        t0 = time.perf_counter()
        first_chunk_ms: Optional[float] = None
        communicate = edge_tts.Communicate(
            text,
            voice=voice,
            rate=rate_str,
            connect_timeout=int(self.connect_timeout),
            receive_timeout=int(self.receive_timeout),
        )
        mp3_parts: list[bytes] = []
        async for msg in communicate.stream():
            if msg.get("type") == "audio":
                data = msg.get("data") or b""
                if data:
                    if first_chunk_ms is None:
                        first_chunk_ms = (time.perf_counter() - t0) * 1000.0
                    mp3_parts.append(data)
        if not mp3_parts:
            raise RuntimeError("Edge TTS returned no audio chunks")
        return b"".join(mp3_parts), first_chunk_ms

    def synthesize(self, text: str, *, voice: Optional[str] = None, rate: int = 0) -> SynthesisResult:
        resolved_voice = self.resolve_voice(voice)
        rate_str = self.format_rate(rate)
        total_timeout = self.connect_timeout + self.receive_timeout
        coro = asyncio.wait_for(
            self._stream_mp3(text, resolved_voice, rate_str),
            timeout=total_timeout,
        )
        try:
            mp3_bytes, first_chunk_ms = asyncio.run(coro)
        except BaseException:
            coro.close()
            raise
        wav_bytes, sr, dur = self._decode_mp3_to_wav(mp3_bytes)
        return SynthesisResult(
            wav_bytes=wav_bytes,
            provider_used=self.name,
            sample_rate=sr,
            duration_sec=dur,
            first_chunk_ms=first_chunk_ms,
        )


class KokoroOnnxProvider(TtsProvider):
    """Method 2a: Offline Local Neural TTS via ``kokoro-onnx``."""

    name = "kokoro"
    requires_network = False

    def __init__(self, kokoro_dir: Optional[Path] = None):
        self.kokoro_dir = Path(kokoro_dir) if kokoro_dir else None

    @staticmethod
    def resolve_voice(voice: Optional[str], model=None) -> str:
        trimmed = (voice or "").strip()
        if trimmed and not _is_windows_sapi_voice(trimmed):
            if model is None or trimmed in getattr(model, "voices", {}):
                return trimmed
        return DEFAULT_KOKORO_VOICE

    @staticmethod
    def format_speed(rate: int) -> float:
        return max(0.6, min(1.5, 1.0 + _clamp_rate(rate) * 0.08))

    def _get_model(self):
        from kokoro_onnx import Kokoro

        assets = resolve_kokoro_assets(self.kokoro_dir)
        if not assets:
            target = self.kokoro_dir or default_kokoro_dir()
            raise FileNotFoundError(
                f"Kokoro ONNX assets not found in {target} (expected kokoro-v1.0.onnx and voices-v1.0.bin)"
            )
        model_path, voices_path = assets
        key = (str(model_path), str(voices_path))
        model = _KOKORO_CACHE.get(key)
        if model is None:
            model = Kokoro(str(model_path), str(voices_path))
            _KOKORO_CACHE[key] = model
        return model

    def synthesize(self, text: str, *, voice: Optional[str] = None, rate: int = 0) -> SynthesisResult:
        import numpy as np

        model = self._get_model()
        resolved_voice = self.resolve_voice(voice, model=model)
        speed = self.format_speed(rate)
        samples, sample_rate = model.create(text, voice=resolved_voice, speed=speed, lang="en-gb" if resolved_voice.startswith("b") else "en-us")
        clipped = np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0)
        pcm16 = (clipped * 32767.0).astype("<i2").tobytes()
        wav_bytes = _pcm16_to_wav(pcm16, int(sample_rate), channels=1)
        sr, dur = wav_info(wav_bytes)
        return SynthesisResult(wav_bytes=wav_bytes, provider_used=self.name, sample_rate=sr, duration_sec=dur)


class PiperTtsProvider(TtsProvider):
    """Method 2b: Offline Local Neural TTS via ``piper-tts``."""

    name = "piper"
    requires_network = False

    def __init__(self, piper_dir: Optional[Path] = None):
        self.piper_dir = Path(piper_dir) if piper_dir else None

    @staticmethod
    def format_length_scale(rate: int) -> float:
        speed = max(0.6, min(1.5, 1.0 + _clamp_rate(rate) * 0.08))
        return max(0.65, min(1.5, 1.0 / speed))

    def _get_voice(self):
        from piper.voice import PiperVoice

        model_path = resolve_piper_model(self.piper_dir)
        if not model_path:
            target = self.piper_dir or default_piper_dir()
            raise FileNotFoundError(f"Piper ONNX voice model not found in {target}")
        key = str(model_path)
        voice_obj = _PIPER_CACHE.get(key)
        if voice_obj is None:
            voice_obj = PiperVoice.load(key)
            _PIPER_CACHE[key] = voice_obj
        return voice_obj

    def synthesize(self, text: str, *, voice: Optional[str] = None, rate: int = 0) -> SynthesisResult:
        from piper.config import SynthesisConfig

        _ = voice  # Model file determines Piper speaker; optional future voice-name lookup.
        piper_voice = self._get_voice()
        syn_cfg = SynthesisConfig(length_scale=self.format_length_scale(rate))
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            piper_voice.synthesize_wav(text, wf, syn_config=syn_cfg)
        wav_bytes = buf.getvalue()
        sr, dur = wav_info(wav_bytes)
        return SynthesisResult(wav_bytes=wav_bytes, provider_used=self.name, sample_rate=sr, duration_sec=dur)


class WindowsSapiProvider(TtsProvider):
    """Preserved offline fallback via ``jean.exe speak --wav-stdout``."""

    name = "sapi"
    requires_network = False

    def __init__(self, cli_path: Optional[Path | str] = None):
        self.cli_path = Path(cli_path) if cli_path else None

    def _resolve_cli(self) -> Path:
        if self.cli_path and self.cli_path.is_file():
            return self.cli_path
        repo_root = Path(__file__).resolve().parents[2]
        for candidate in (
            repo_root / "target" / "debug" / "jean.exe",
            repo_root / "target" / "release" / "jean.exe",
        ):
            if candidate.is_file():
                return candidate
        raise FileNotFoundError("jean.exe CLI binary not found for Windows SAPI fallback")

    def synthesize(self, text: str, *, voice: Optional[str] = None, rate: int = 0) -> SynthesisResult:
        cli = self._resolve_cli()
        argv = [str(cli), "speak", "--wav-stdout", f"--rate={_clamp_rate(rate)}"]
        if voice and voice.strip():
            argv.extend(["--voice", voice.strip()])
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            argv,
            input=text.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=creationflags,
            timeout=30,
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip() or f"exit code {proc.returncode}"
            raise RuntimeError(f"Windows SAPI failed: {err}")
        wav_bytes = proc.stdout
        sr, dur = wav_info(wav_bytes)
        return SynthesisResult(wav_bytes=wav_bytes, provider_used=self.name, sample_rate=sr, duration_sec=dur)


def build_provider(
    name: str,
    *,
    cli_path: Optional[Path | str] = None,
    kokoro_dir: Optional[Path] = None,
    piper_dir: Optional[Path] = None,
) -> TtsProvider:
    norm = normalize_provider(name, allow_sapi=True)
    if norm == "edge":
        return EdgeTtsProvider()
    if norm == "kokoro":
        return KokoroOnnxProvider(kokoro_dir=kokoro_dir)
    if norm == "piper":
        return PiperTtsProvider(piper_dir=piper_dir)
    if norm == "sapi":
        return WindowsSapiProvider(cli_path=cli_path)
    raise ValueError(f"Unknown TTS provider: {name}")


def synthesize_with_fallback(
    text: str,
    *,
    provider: str = DEFAULT_PROVIDER,
    cli_path: Optional[Path | str] = None,
    voice: Optional[str] = None,
    rate: int = 0,
    task_result: bool = False,
    allow_fallback: bool = True,
    kokoro_dir: Optional[Path] = None,
    piper_dir: Optional[Path] = None,
) -> SynthesisResult:
    """Synthesize spoken text with `provider`, falling back to Windows SAPI on failure."""
    spoken = clean_spoken_text(text, task_result=task_result)
    requested = normalize_provider(provider, allow_sapi=True)
    primary = build_provider(requested, cli_path=cli_path, kokoro_dir=kokoro_dir, piper_dir=piper_dir)
    try:
        return primary.synthesize(spoken, voice=voice, rate=rate)
    except Exception as exc:
        if not allow_fallback or requested == "sapi":
            raise
        reason = f"{requested} failed ({type(exc).__name__}: {exc})"
        print(f"[tts] {reason}; falling back to Windows SAPI", file=sys.stderr)
        sapi = WindowsSapiProvider(cli_path=cli_path)
        res = sapi.synthesize(spoken, voice=voice if _is_windows_sapi_voice(voice) else None, rate=rate)
        res.fallback_used = True
        res.fallback_reason = reason
        return res
