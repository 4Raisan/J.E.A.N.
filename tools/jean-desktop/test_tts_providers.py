"""Independent unit & integration tests for J.E.A.N. TTS providers, streaming, fallback, and barge-in."""

from __future__ import annotations

import contextlib
import importlib.util
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CLI_EXE = ROOT / "target" / "debug" / "jean.exe"

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import tts_providers  # noqa: E402


def _load_desktop_module():
    spec = importlib.util.spec_from_file_location("jean_desktop_mod", HERE / "jean-desktop.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


@contextlib.contextmanager
def block_network():
    """Simulate strict offline execution by failing all socket connections."""
    def _deny(*_args, **_kwargs):
        raise OSError("network disabled for offline test")

    with mock.patch.object(socket.socket, "connect", side_effect=_deny), \
         mock.patch.object(socket, "create_connection", side_effect=_deny):
        yield


class TtsProvidersTests(unittest.TestCase):
    SAMPLE = "I checked your workspace and found three modified Rust files."

    def test_01_edge_online_synthesis(self):
        provider = tts_providers.EdgeTtsProvider()
        self.assertEqual(provider.resolve_voice("Microsoft David Desktop"), tts_providers.DEFAULT_EDGE_VOICE)
        self.assertEqual(provider.format_rate(-2), "-20%")
        res = provider.synthesize(self.SAMPLE, voice="Microsoft Zira Desktop", rate=0)
        self.assertEqual(res.provider_used, "edge")
        self.assertFalse(res.fallback_used)
        self.assertTrue(res.wav_bytes.startswith(b"RIFF"))
        self.assertEqual(res.sample_rate, 24000)
        self.assertGreater(res.duration_sec, 1.0)

    def test_02_kokoro_offline_synthesis(self):
        provider = tts_providers.KokoroOnnxProvider()
        with block_network():
            res = provider.synthesize(self.SAMPLE, voice="Microsoft David Desktop", rate=0)
        self.assertEqual(res.provider_used, "kokoro")
        self.assertFalse(res.fallback_used)
        self.assertTrue(res.wav_bytes.startswith(b"RIFF"))
        self.assertGreater(res.sample_rate, 0)
        self.assertGreater(res.duration_sec, 1.0)

    def test_03_piper_offline_synthesis(self):
        provider = tts_providers.PiperTtsProvider()
        with block_network():
            res = provider.synthesize(self.SAMPLE, rate=0)
        self.assertEqual(res.provider_used, "piper")
        self.assertFalse(res.fallback_used)
        self.assertTrue(res.wav_bytes.startswith(b"RIFF"))
        self.assertGreater(res.sample_rate, 0)
        self.assertGreater(res.duration_sec, 1.0)

    def test_04_sapi_offline_synthesis(self):
        self.assertTrue(CLI_EXE.is_file(), f"Expected built CLI at {CLI_EXE}")
        provider = tts_providers.WindowsSapiProvider(cli_path=CLI_EXE)
        with block_network():
            res = provider.synthesize(self.SAMPLE, rate=0)
        self.assertEqual(res.provider_used, "sapi")
        self.assertFalse(res.fallback_used)
        self.assertTrue(res.wav_bytes.startswith(b"RIFF"))
        self.assertGreater(res.duration_sec, 1.0)

    def test_05_edge_offline_falls_back_to_sapi(self):
        with block_network():
            res = tts_providers.synthesize_with_fallback(
                self.SAMPLE,
                provider="edge",
                cli_path=CLI_EXE,
                allow_fallback=True,
            )
        self.assertTrue(res.fallback_used)
        self.assertEqual(res.provider_used, "sapi")
        self.assertIn("edge failed", res.fallback_reason)
        self.assertTrue(res.wav_bytes.startswith(b"RIFF"))
        self.assertGreater(res.duration_sec, 1.0)

    def test_06_missing_local_assets_falls_back_to_sapi(self):
        with tempfile.TemporaryDirectory() as empty_dir:
            res = tts_providers.synthesize_with_fallback(
                self.SAMPLE,
                provider="kokoro",
                cli_path=CLI_EXE,
                kokoro_dir=Path(empty_dir),
                allow_fallback=True,
            )
        self.assertTrue(res.fallback_used)
        self.assertEqual(res.provider_used, "sapi")
        self.assertIn("kokoro failed", res.fallback_reason)
        self.assertTrue(res.wav_bytes.startswith(b"RIFF"))

    def test_07_sentence_streaming_chunks(self):
        desktop_mod = _load_desktop_module()
        text = (
            "Good afternoon. Your local memory index is up to date with forty-two active notes. "
            "Let me know if you want me to start a fresh build now."
        )
        ready, rem = desktop_mod.split_speakable_sentences(text)
        chunks = [*ready, *([rem.strip()] if rem.strip() else [])]
        self.assertGreaterEqual(len(chunks), 2)
        with block_network():
            for chunk in chunks:
                res = tts_providers.synthesize_with_fallback(chunk, provider="piper", cli_path=CLI_EXE)
                self.assertEqual(res.provider_used, "piper")
                self.assertGreater(res.duration_sec, 0.3)

    def test_08_playback_barge_in_cancellation(self):
        long_text = (
            "Good afternoon. Your local memory index is up to date with forty-two active notes. "
            "I also ran a quick check on disk usage and reclaimed thirty-seven gigabytes from old build artifacts."
        )
        for prov in ("piper", "sapi"):
            with self.subTest(provider=prov):
                proc = subprocess.Popen(
                    [sys.executable, str(HERE / "speech_playback.py"), str(CLI_EXE), f"--provider={prov}"],
                    cwd=ROOT,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                try:
                    assert proc.stdin is not None
                    proc.stdin.write(long_text.encode("utf-8"))
                    proc.stdin.close()
                    # Allow synthesis to complete and audio playback to begin, then simulate barge-in terminate().
                    time.sleep(1.5)
                    self.assertIsNone(proc.poll(), f"{prov} playback ended too early before barge-in")
                    t0 = time.perf_counter()
                    proc.terminate()
                    proc.wait(timeout=2.0)
                    cancel_ms = (time.perf_counter() - t0) * 1000.0
                    self.assertLess(cancel_ms, 500.0)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=2.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
