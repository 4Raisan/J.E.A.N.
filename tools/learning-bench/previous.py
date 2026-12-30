"""Supplemental dream-only comparison using the previous executable and frozen jobs."""
import argparse
import hashlib
import json
import tempfile
from pathlib import Path

import live


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("previous", type=Path)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    exe = args.previous.resolve()
    args.directory.mkdir(exist_ok=True)
    stamp = dict(model=live.MODEL, build=hashlib.sha256(exe.read_bytes()).hexdigest(),
                 script=hashlib.sha256(Path(live.__file__).read_bytes()).hexdigest())
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        live.prepare(exe, root)
        for repeat in range(3):
            for group in range(3):
                path = args.directory / f"{repeat}-{group}-previous.json"
                if path.exists():
                    assert json.loads(path.read_text())["stamp"] == stamp
                    continue
                result = live.batch(exe, root, "dream", repeat, group)
                for row in result["rows"]:
                    row["mode"] = "previous"
                with path.open("x") as out:
                    json.dump(dict(stamp=stamp, **result), out)
                print(path.name, result["batch_ms"], flush=True)


if __name__ == "__main__":
    main()
