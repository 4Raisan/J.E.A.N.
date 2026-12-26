"""Play JEAN's synthesized speech on the desktop output (Edge / Kokoro / Piper with SAPI fallback)."""

import argparse
import os
import sys
import winsound
from pathlib import Path

import tts_providers


def parse_args(argv):
    parser = argparse.ArgumentParser(description="Play JEAN speech from UTF-8 stdin.")
    parser.add_argument("cli", help="Path to jean.exe (used for Windows SAPI fallback)")
    parser.add_argument(
        "--provider",
        default=os.environ.get("JEAN_TTS_PROVIDER", tts_providers.DEFAULT_PROVIDER),
        help="TTS provider: edge, kokoro, piper, or sapi",
    )
    parser.add_argument("--rate", type=int, default=0, help="Speaking rate (-10 to 10)")
    parser.add_argument("--voice", default="", help="Optional voice name")
    parser.add_argument("--task-result", action="store_true", help="Condense CLI task result")
    parser.add_argument("--no-fallback", action="store_true", help="Disable Windows SAPI fallback")
    parser.add_argument("--wav-out", default="", help="Write synthesized WAV to path instead of playing")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    text = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    result = tts_providers.synthesize_with_fallback(
        text,
        provider=args.provider,
        cli_path=Path(args.cli),
        voice=args.voice or None,
        rate=args.rate,
        task_result=args.task_result,
        allow_fallback=not args.no_fallback,
    )
    if args.wav_out:
        Path(args.wav_out).write_bytes(result.wav_bytes)
        return 0
    winsound.PlaySound(result.wav_bytes, winsound.SND_MEMORY | winsound.SND_NODEFAULT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
