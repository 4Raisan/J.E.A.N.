"""Fair benchmark comparing Edge Neural TTS, Kokoro ONNX, Piper, and Windows SAPI for J.E.A.N."""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CLI_EXE = ROOT / "target" / "debug" / "jean.exe"

TEST_SENTENCES = {
    "short": "Yes, I'm listening. What would you like me to do?",
    "medium": "I checked your workspace and found three modified Rust files. All unit tests passed with zero warnings.",
    "streaming": (
        "Good afternoon. Your local memory index is up to date with forty-two active notes. "
        "I also ran a quick check on disk usage and reclaimed thirty-seven gigabytes from old build artifacts. "
        "Let me know if you want me to start a fresh build now."
    ),
}


class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]


def _proc_metrics():
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(FILETIME),
        ctypes.POINTER(FILETIME),
        ctypes.POINTER(FILETIME),
        ctypes.POINTER(FILETIME),
    ]
    k32.GetProcessTimes.restype = wintypes.BOOL
    psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
        wintypes.DWORD,
    ]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

    handle = k32.GetCurrentProcess()
    pmc = PROCESS_MEMORY_COUNTERS()
    pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
    psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb)
    c_time, e_time, k_time, u_time = FILETIME(), FILETIME(), FILETIME(), FILETIME()
    k32.GetProcessTimes(handle, ctypes.byref(c_time), ctypes.byref(e_time), ctypes.byref(k_time), ctypes.byref(u_time))
    cpu_sec = (((k_time.dwHighDateTime << 32) | k_time.dwLowDateTime) + ((u_time.dwHighDateTime << 32) | u_time.dwLowDateTime)) / 1e7
    return {
        "rss_mb": pmc.WorkingSetSize / (1024 * 1024),
        "peak_rss_mb": pmc.PeakWorkingSetSize / (1024 * 1024),
        "cpu_sec": cpu_sec,
    }


@contextlib.contextmanager
def _block_network():
    def _deny(*_args, **_kwargs):
        raise OSError("network disabled")

    orig_connect = socket.socket.connect
    orig_create = socket.create_connection
    socket.socket.connect = _deny
    socket.create_connection = _deny
    try:
        yield
    finally:
        socket.socket.connect = orig_connect
        socket.create_connection = orig_create


def _split_sentences(text: str) -> list[str]:
    spec = importlib.util.spec_from_file_location("jean_desktop_mod", HERE / "jean-desktop.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    ready, rem = mod.split_speakable_sentences(text)
    if rem.strip():
        ready.append(rem.strip())
    return ready


def _bench_single_provider(provider_name: str, out_dir: Path) -> dict:
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import tts_providers

    tts_providers.reset_caches()
    offline = provider_name != "edge"
    baseline = _proc_metrics()
    prov = tts_providers.build_provider(provider_name, cli_path=CLI_EXE)

    ctx = _block_network() if offline else contextlib.nullcontext()
    results = {}
    with ctx:
        # 1. Cold start on short sentence
        t0 = time.perf_counter()
        c0 = _proc_metrics()["cpu_sec"]
        res_cold = prov.synthesize(TEST_SENTENCES["short"], rate=0)
        cold_ms = (time.perf_counter() - t0) * 1000.0
        cold_cpu_ms = (_proc_metrics()["cpu_sec"] - c0) * 1000.0
        results["short_cold"] = {
            "synth_ms": round(cold_ms, 1),
            "ttfa_ms": round(cold_ms, 1),
            "first_chunk_ms": round(res_cold.first_chunk_ms, 1) if res_cold.first_chunk_ms else None,
            "audio_sec": round(res_cold.duration_sec, 2),
            "playback_total_sec": round(cold_ms / 1000.0 + res_cold.duration_sec, 2),
            "rtf": round((cold_ms / 1000.0) / max(res_cold.duration_sec, 1e-6), 3),
            "cpu_ms": round(cold_cpu_ms, 1),
            "sample_rate": res_cold.sample_rate,
        }

        # 2. Warm short sentence
        t0 = time.perf_counter()
        c0 = _proc_metrics()["cpu_sec"]
        res_short = prov.synthesize(TEST_SENTENCES["short"], rate=0)
        short_ms = (time.perf_counter() - t0) * 1000.0
        short_cpu_ms = (_proc_metrics()["cpu_sec"] - c0) * 1000.0
        results["short_warm"] = {
            "synth_ms": round(short_ms, 1),
            "ttfa_ms": round(short_ms, 1),
            "first_chunk_ms": round(res_short.first_chunk_ms, 1) if res_short.first_chunk_ms else None,
            "audio_sec": round(res_short.duration_sec, 2),
            "playback_total_sec": round(short_ms / 1000.0 + res_short.duration_sec, 2),
            "rtf": round((short_ms / 1000.0) / max(res_short.duration_sec, 1e-6), 3),
            "cpu_ms": round(short_cpu_ms, 1),
        }

        # 3. Medium sentence + save sample WAV
        t0 = time.perf_counter()
        c0 = _proc_metrics()["cpu_sec"]
        res_med = prov.synthesize(TEST_SENTENCES["medium"], rate=0)
        med_ms = (time.perf_counter() - t0) * 1000.0
        med_cpu_ms = (_proc_metrics()["cpu_sec"] - c0) * 1000.0
        (out_dir / f"{provider_name}_medium.wav").write_bytes(res_med.wav_bytes)
        results["medium_warm"] = {
            "synth_ms": round(med_ms, 1),
            "ttfa_ms": round(med_ms, 1),
            "first_chunk_ms": round(res_med.first_chunk_ms, 1) if res_med.first_chunk_ms else None,
            "audio_sec": round(res_med.duration_sec, 2),
            "playback_total_sec": round(med_ms / 1000.0 + res_med.duration_sec, 2),
            "rtf": round((med_ms / 1000.0) / max(res_med.duration_sec, 1e-6), 3),
            "cpu_ms": round(med_cpu_ms, 1),
        }

        # 4. Multi-sentence streaming (chunked via split_speakable_sentences)
        chunks = _split_sentences(TEST_SENTENCES["streaming"])
        t_stream_start = time.perf_counter()
        c0 = _proc_metrics()["cpu_sec"]
        first_sentence_ms = None
        total_audio_sec = 0.0
        chunk_synth_ms = []
        for idx, chunk in enumerate(chunks):
            tc = time.perf_counter()
            r = prov.synthesize(chunk, rate=0)
            dt_ms = (time.perf_counter() - tc) * 1000.0
            chunk_synth_ms.append(round(dt_ms, 1))
            if idx == 0:
                first_sentence_ms = (time.perf_counter() - t_stream_start) * 1000.0
            total_audio_sec += r.duration_sec
        stream_total_ms = (time.perf_counter() - t_stream_start) * 1000.0
        stream_cpu_ms = (_proc_metrics()["cpu_sec"] - c0) * 1000.0
        results["streaming"] = {
            "chunks": len(chunks),
            "first_sentence_ttfa_ms": round(first_sentence_ms or 0.0, 1),
            "all_chunks_synth_ms": round(stream_total_ms, 1),
            "per_chunk_synth_ms": chunk_synth_ms,
            "audio_sec": round(total_audio_sec, 2),
            "streamed_playback_wall_sec": round((first_sentence_ms or 0.0) / 1000.0 + total_audio_sec, 2),
            "rtf": round((stream_total_ms / 1000.0) / max(total_audio_sec, 1e-6), 3),
            "cpu_ms": round(stream_cpu_ms, 1),
        }

    after = _proc_metrics()

    # 5. Barge-in cancellation test via speech_playback.py subprocess
    proc = subprocess.Popen(
        [sys.executable, str(HERE / "speech_playback.py"), str(CLI_EXE), f"--provider={provider_name}"],
        cwd=ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    assert proc.stdin is not None
    proc.stdin.write(TEST_SENTENCES["streaming"].encode("utf-8"))
    proc.stdin.close()
    # Wait until synthesis finishes and playback is active (bounded for ultra-slow CPUs)
    wait_sec = min(8.0, max(1.8, (results["medium_warm"]["synth_ms"] / 1000.0) + 0.6))
    time.sleep(wait_sec)
    alive_before_kill = proc.poll() is None
    t_kill = time.perf_counter()
    proc.terminate()
    proc.wait(timeout=3.0)
    barge_in_ms = (time.perf_counter() - t_kill) * 1000.0

    # 6. Fallback verification (for edge: offline -> sapi)
    fallback_ok = None
    if provider_name == "edge":
        with _block_network():
            fb = tts_providers.synthesize_with_fallback(TEST_SENTENCES["short"], provider="edge", cli_path=CLI_EXE)
            fallback_ok = bool(fb.fallback_used and fb.provider_used == "sapi" and fb.wav_bytes.startswith(b"RIFF"))

    return {
        "provider": provider_name,
        "tested_offline": offline,
        "rss_before_mb": round(baseline["rss_mb"], 1),
        "rss_after_mb": round(after["rss_mb"], 1),
        "peak_rss_mb": round(after["peak_rss_mb"], 1),
        "ram_delta_mb": round(max(0.0, after["peak_rss_mb"] - baseline["rss_mb"]), 1),
        "barge_in_active_before_kill": alive_before_kill,
        "barge_in_cancel_ms": round(barge_in_ms, 1),
        "offline_fallback_to_sapi_ok": fallback_ok,
        "results": results,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", default="", help="Internal single-provider worker mode")
    parser.add_argument("--out-dir", default=str(Path(os.environ["LOCALAPPDATA"]) / "JEAN" / "VoiceLab" / "tts_compare"))
    parser.add_argument("--json-out", default="")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.worker:
        report = _bench_single_provider(args.worker, out_dir)
        print(json.dumps(report))
        return 0

    providers = ["edge", "kokoro", "piper", "sapi"]
    all_reports = []
    for p in providers:
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--worker", p, "--out-dir", str(out_dir)],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=360,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Benchmark worker failed for {p}: {proc.stderr}\n{proc.stdout}")
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        all_reports.append(data)

    payload = {"sentences": TEST_SENTENCES, "sample_dir": str(out_dir), "providers": all_reports}
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
