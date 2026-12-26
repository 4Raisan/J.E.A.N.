# J.E.A.N. TTS Provider Comparison Report

**Date:** 2026-11-26  
**Branch:** `main`  
**Benchmark script:** [tts_bench.py](file:///c:/Users/4Raisan/Desktop/MIII/Personal%20Projects/J.E.A.N.%20-%20The%20AI%20Companion/tools/jean-desktop/tts_bench.py)  
**Test suite:** [test_tts_providers.py](file:///c:/Users/4Raisan/Desktop/MIII/Personal%20Projects/J.E.A.N.%20-%20The%20AI%20Companion/tools/jean-desktop/test_tts_providers.py) + [test_desktop_regressions.py](file:///c:/Users/4Raisan/Desktop/MIII/Personal%20Projects/J.E.A.N.%20-%20The%20AI%20Companion/tools/jean-desktop/test_desktop_regressions.py) (**27 / 27 passed**)  
**Sample WAVs saved to:** `%LOCALAPPDATA%\JEAN\VoiceLab\tts_compare\` (`edge_medium.wav`, `kokoro_medium.wav`, `piper_medium.wav`, `sapi_medium.wav`)

---

## 1. Test Sentences (Identical Across All Providers)

1. **Short acknowledgement:** `"Yes, I'm listening. What would you like me to do?"`
2. **Medium reply:** `"I checked your workspace and found three modified Rust files. All unit tests passed with zero warnings."`
3. **Multi-sentence streaming reply (split into 3 chunks via `split_speakable_sentences`):** `"Good afternoon. Your local memory index is up to date with forty-two active notes. I also ran a quick check on disk usage and reclaimed thirty-seven gigabytes from old build artifacts. Let me know if you want me to start a fresh build now."`

Network isolation for `kokoro`, `piper`, and `sapi` (plus the offline fallback test for `edge`) was enforced by monkeypatching `socket.socket.connect` and `socket.create_connection` to raise `OSError`.

---

## 2. Measured Comparison

| Metric | **Edge Neural (`edge`)** | **Kokoro ONNX (`kokoro`)** | **Piper ONNX (`piper`)** | **Windows SAPI (`sapi` fallback)** |
|---|---|---|---|---|
| **Connectivity** | Online (auto-fallback to SAPI) | Strictly offline | Strictly offline | Strictly offline |
| **Voice / Model** | `en-US-AvaMultilingualNeural` (24 kHz) | `kokoro-v1.0.onnx` / `af_heart` (24 kHz) | `en_US-lessac-medium.onnx` (22.05 kHz) | Default Windows SAPI voice (22.05 kHz) |
| **Voice Quality** | **Excellent** — natural prosody & pacing | **Excellent** — natural 24 kHz neural voice | **Good** — clear neural voice, slightly flatter than Edge/Kokoro | **Basic** — robotic/synthetic |
| **Short Cold TTFA** | **1,893.8 ms** (1st net chunk: 576.7 ms) | 9,405.7 ms | 2,628.7 ms | **137.7 ms** |
| **Short Warm TTFA** | **1,036.5 ms** | 11,902.8 ms | **118.0 ms** | 134.6 ms |
| **Medium Warm TTFA** | **1,518.6 ms** (audio: 7.15 s) | 21,761.6 ms (audio: 6.21 s) | 3,171.8 ms (audio: 6.23 s) | **144.8 ms** (audio: 7.54 s) |
| **Medium Total Playback** | **8.67 s** | 27.97 s | 9.41 s | **7.69 s** |
| **Medium RTF** | **0.212** | 3.505 | 0.509 | **0.019** |
| **Streaming 1st-Sentence TTFA** | **1,473.2 ms** | 19,373.4 ms | 2,762.3 ms | **144.6 ms** |
| **Streaming All-Chunks Synth** | **3,277.8 ms** (14.28 s audio) | 53,096.3 ms (13.91 s audio) | 7,346.3 ms (13.24 s audio) | **446.2 ms** (16.50 s audio) |
| **Streaming Wall Time** | **15.75 s** | 33.28 s | 16.00 s | 16.65 s |
| **Peak RAM (Python process)** | **81.6 MB** (+55.0 MB) | 621.4 MB (+594.6 MB) | 271.5 MB (+244.7 MB) | 41.7 MB (+14.8 MB wrapper; `jean.exe` runs out-of-process) |
| **CPU Time (Medium Warm)** | **46.9 ms** | 68,515.6 ms | 10,437.5 ms | ~0 ms in wrapper (`jean.exe` child) |
| **Barge-in Cancel Latency** | **12.2 ms** | 55.1 ms | 25.9 ms | **11.9 ms** |
| **Offline Fallback to SAPI** | **Verified** | Verified (when assets missing) | Verified (via `synthesize_with_fallback`) | N/A |

---

## 3. Key Findings & Recommendation

1. **Best Overall Default — `edge` (Edge Neural TTS with Windows SAPI fallback):**
   - Delivers the highest naturalness alongside **~1.0–1.5 s** TTFA, **0.212–0.313 RTF**, minimal local RAM (**81.6 MB** peak) and near-zero CPU (**46.9 ms** on medium text), and **12.2 ms** barge-in cancellation.
   - Automatically falls back to Windows SAPI whenever offline or on network/service failure, preserving J.E.A.N.'s reliability guarantee.

2. **Best Offline Neural Option — `piper` (`en_US-lessac-medium`):**
   - Runs **faster than real-time** on CPU (**0.043–0.555 RTF**), uses **271.5 MB** peak RAM, cancels in **25.9 ms**, and sounds dramatically better than Windows SAPI without requiring internet access.
   - *Architectural note:* `speech_playback.py` currently spawns a fresh Python process per spoken chunk, so `piper` pays a ~2.5 s cold model load on the first chunk unless kept warm in a resident worker in a future optimization.

3. **Why `kokoro` is unsuitable as default on CPU-only systems:**
   - Although `af_heart` voice quality is excellent, Kokoro ONNX ran at **3.51–4.57× slower than real-time** on this CPU (**9.4–21.8 s** per sentence, **621.4 MB** peak RAM, **68.5 s** CPU time for a 6.2 s clip), causing unacceptable conversational latency.

4. **Windows SAPI (`sapi`) role:**
   - Ultra-fast (**~135–145 ms** TTFA, **0.019–0.030 RTF**), minimal footprint, and zero external dependencies — ideal as the **automatic offline fallback** when `edge` cannot reach the network or local neural assets are unavailable.
