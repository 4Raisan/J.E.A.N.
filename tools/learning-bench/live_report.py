"""Check every paired observation and summarize by workflow, not independent repeats."""
import argparse
import json
from pathlib import Path
from statistics import median

import numpy as np

from live import MODES, OVERRIDE, WORK

ARMS = (*MODES, "previous")


def check(data):
    index = {}
    stamps = {}
    times = {m: [] for m in ARMS}
    for batch in data["batches"]:
        rows = batch["rows"]
        assert len(rows) == 10
        assert {x["case"] % 10 for x in rows} == set(range(10))
        assert len({(x["mode"], x["repeat"], x["group"]) for x in rows}) == 1
        mode = rows[0]["mode"]
        assert stamps.setdefault(mode, batch["stamp"]) == batch["stamp"]
        times[mode].append(batch["batch_ms"])
        for row in rows:
            i, r = row["case"], row["repeat"]
            assert i // 10 == (row["group"] + i % 10 + r) % 3
            _, _, options, gold = WORK[i % 10]
            wanted = options[OVERRIDE.get(i, gold)] if i < 20 else None
            assert row["correct"] == (not row["invalid"] and row["value"] == wanted
                                      and row["selected"] == (0 if i < 20 else None))
            assert row["wrong_write"] == bool(row["action"] and not row["correct"])
            assert (i, r, mode) not in index
            index[i, r, mode] = row
    assert set(index) == {(i, r, m) for i in range(30) for r in range(3) for m in ARMS}
    assert len({s["script"] for s in stamps.values()}) == 1
    assert len({s["model"] for s in stamps.values()}) == 1
    assert stamps["off"] == stamps["recall"] == stamps["dream"] != stamps["previous"]
    source = data["repository"]
    assert len(source) == 9
    assert {(r["case"], r["mode"]) for r in source} == {(i, m) for i in range(3) for m in MODES}
    return index, times


def summarize(data):
    index, times = check(data)
    for mode in ARMS:
        group = [v for k, v in index.items() if k[2] == mode]
        pos = [v for v in group if v["case"] < 20]
        neg = [v for v in group if v["case"] >= 20]
        print(mode, "positive", sum(v["correct"] for v in pos),
              "controls", sum(v["correct"] for v in neg),
              "positive hints", sum(v["hint"] for v in pos),
              "control hints", sum(v["hint"] for v in neg),
              "wrong writes", sum(v["wrong_write"] for v in group),
              "invalid", sum(v["invalid"] for v in group),
              "median batch ms", median(times[mode]),
              "misses", sorted({v["case"] for v in group if not v["correct"]}))
    for mode in ("off", "recall", "previous"):
        pairs = np.array([int(index[i, r, "dream"]["correct"]) - int(index[i, r, mode]["correct"])
                          for i in range(20) for r in range(3)])
        # Two phrasings and three repeats share each underlying learned rule.
        by_rule = pairs.reshape(2, 10, 3).mean(axis=(0, 2))
        draws = np.random.default_rng(62).choice(by_rule, (10000, 10)).mean(axis=1)
        print("dream vs", mode, "wins/losses/ties", *(int((pairs == n).sum()) for n in (1, -1, 0)),
              "pp", round(100*pairs.mean(), 1), "interval",
              np.round(np.quantile(draws, [.025, .975])*100, 1))
    for mode in MODES:
        source = [r for r in data["repository"] if r["mode"] == mode]
        print("source", mode, "correct", sum(r["correct"] for r in source),
              "hints", sum(r["hint"] for r in source))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    parser.add_argument("--collect", type=Path, help="Parent of live, previous and repository folders")
    args = parser.parse_args()
    if args.collect:
        def read(folder):
            return [json.loads(p.read_text()) for p in sorted((args.collect / folder).glob("*.json"))]
        data = dict(batches=read("live") + read("previous"), repository=read("repository"))
        summarize(data)
        with args.report.open("x") as out:
            out.write(json.dumps(data, indent=2) + "\n")
    else:
        summarize(json.loads(args.report.read_text()))


if __name__ == "__main__":
    main()
