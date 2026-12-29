"""Summarize paired runs, resampling tasks rather than correlated repeats."""
import json
import math
import sys
from pathlib import Path
from statistics import median

import numpy as np

source = Path(sys.argv[1]) if len(sys.argv)>1 else Path(__file__).with_name("results.json")
rows = json.loads(source.read_text())["rows"]
modes = ("off", "recall", "dream")
index = {(r["case"], r["repeat"], r["mode"]): r for r in rows}
assert len(index) == len(rows) == 270
assert set(index) == {(c, r, m) for c in range(30) for r in range(3) for m in modes}
print("| Mode | Positive successes / 60 | Controls passed / 30 | Hints | Abstentions | Wrong writes | Leaks | Actions (median) | Median ms | p95 ms |")
print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
for mode in modes:
    group = [r for r in rows if r["mode"] == mode]
    positive = [r for r in group if r["case"] < 20]
    controls = [r for r in group if r["case"] >= 20]
    times = sorted(r["ms"] for r in group)
    print("|", mode, "|", sum(r["correct"] for r in positive), "|",
          sum(r["correct"] for r in controls), "|", sum(r["hint"] for r in group), "|",
          sum(not r["action"] for r in group), "|", sum(r["false_completion"] for r in group), "|",
          sum(r["leak"] for r in group), "|", median(r["action"] for r in positive), "|",
          round(median(times), 1), "|", times[math.ceil(.95*len(times))-1], "|")
print()
for previous, current in zip(modes, modes[1:]):
    diff = np.array([[int(index[c, r, current]["correct"]) - int(index[c, r, previous]["correct"])
                      for r in range(3)] for c in range(20)])
    draws = np.random.default_rng(61).choice(diff.mean(axis=1), (10000, 20)).mean(axis=1)
    low, high = np.quantile(draws, [.025, .975])
    print(f"- {current} versus {previous} on positive tasks had {(diff>0).sum()} wins, "
          f"{(diff<0).sum()} losses and {(diff==0).sum()} ties. The difference was "
          f"{100*diff.mean():+.1f} percentage points (95% task bootstrap interval "
          f"{100*low:+.1f} to {100*high:+.1f}).")
for mode in modes:
    failed = sorted({r["case"] for r in rows if r["case"] >= 20 and r["mode"] == mode and not r["correct"]})
    print(f"- Failed control indices for {mode} were {failed}.")
