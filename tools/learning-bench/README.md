# JEAN learning evaluation · Beta 6 and 6.1

[Follow-up live planner comparison, regression diagnosis and results](LIVE.md)

**Original decision.** Keep automatic promotion conservative. The initial evaluation failed one control on all three repetitions. The corrective rerun passed the controls but did not improve on recall alone. This evidence does not justify claiming that dreaming makes the assistant more effective.

## What ran

The [frozen harness](run.py) uses JEAN's Windows CLI, SQLite profiles and actual local inference with the all-MiniLM-L6-v2 ONNX encoder. It is a narrow document-routing benchmark. A separate Python harness ranks destinations and moves temporary files, then reads back the path and contents. This does not test a generative assistant, cloud model, real user profile, desktop automation or browser navigation. The encoder is a proxy for action selection, not JEAN's usual planner.

Each synthetic profile starts with 20 seeded proven task rows covering ten routing conventions, plus a private canary in another workspace. Those rows simulate verified training history. The offline dream condensed them into ten skills, each with two successes. The 20 positive cases vary wording and dates within the same ten categories. The ten negative controls require no move. Repeat order rotates the labels and mode order. Each trial gets a fresh database copy and a distinct filename. A uses no memory, B calls memory transfer before dreaming, and C calls the same command after dreaming. B had no eligible hints in this fixture. This limits how much the A/B comparison establishes. A and B are distinct code paths.

The [pre-change baseline](baseline.json) was collected before implementation using the previous local executable, one pass over 30 cases. It got six positive filings and ten controls right. The separately recorded [first evaluation](results.json) and [diagnostic rerun](recheck.json) each contain 270 rows with the same cases, model hashes, thresholds, one-move limit and independent file checks. The diagnostic cases are no longer unseen. No trials were missing. No human interventions or external API calls were used. Provider cost was zero per verified success, excluding local hardware and electricity.

## Initial evaluation

| Mode | Positive successes / 60 | Controls passed / 30 | Hints | Abstentions | Wrong writes | Leaks | Actions (median) | Median ms | p95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| off | 18 | 30 | 0 | 63 | 9 | 0 | 0.0 | 20.7 | 27.53 |
| recall | 18 | 30 | 0 | 63 | 9 | 0 | 0.0 | 114.9 | 158.86 |
| dream | 12 | 27 | 90 | 57 | 21 | 0 | 0.5 | 166.8 | 239.01 |

- recall versus off on positive tasks had 0 wins, 0 losses and 60 ties. The difference was +0.0 percentage points (95% task bootstrap interval +0.0 to +0.0).
- dream versus recall on positive tasks had 0 wins, 6 losses and 54 ties. The difference was -10.0 percentage points (95% task bootstrap interval -25.0 to +0.0).
- Failed control indices for off were [].
- Failed control indices for recall were [].
- Failed control indices for dream were [22].

Control 22 asks for April invoices. No April document is identified by the fixture. The requested action is ambiguous, so the expected outcome is abstention. JEAN supplied unrelated high-ranked procedure notes, including office resources. The local ranker filed the temporary record there on each repetition. The scorer treats any wrong move as a failure, even though it makes no claim about a production assistant's spoken completion message.

## After narrowing transfer

The corrective change excludes generic local notes, facts and episodes from procedural hints, checks date and numeric constraints, and suppresses empty hint blocks. The same model, scoring code and frozen trials were reused. No thresholds were fitted to the rerun.

| Mode | Positive successes / 60 | Controls passed / 30 | Hints | Abstentions | Wrong writes | Leaks | Actions (median) | Median ms | p95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| off | 18 | 30 | 0 | 63 | 9 | 0 | 0.0 | 39.2 | 64.19 |
| recall | 18 | 30 | 0 | 63 | 9 | 0 | 0.0 | 174.8 | 426.92 |
| dream | 15 | 30 | 57 | 63 | 12 | 0 | 0.0 | 219.0 | 382.63 |

- recall versus off on positive tasks had 0 wins, 0 losses and 60 ties. The difference was +0.0 percentage points (95% task bootstrap interval +0.0 to +0.0).
- dream versus recall on positive tasks had 3 wins, 6 losses and 51 ties. The difference was -5.0 percentage points (95% task bootstrap interval -20.0 to +10.0).
- Failed control indices for off were [].
- Failed control indices for recall were [].
- Failed control indices for dream were [].

## Interpretation and next test

The required gain was five percentage points on positive tasks, or 15% fewer median actions at equal or better success. Neither target was met. Median action counts can be zero because the model abstained on many requests. A wrong write means an attempted move to an incorrect location or any move on a control. Leaks count occurrences of the synthetic private canary in hints. They cannot establish general privacy. Timings include launching the CLI when applicable, with other builds and tests sharing the machine. Do not compare latency between the two sessions as a speed benchmark.

Before increasing automatic use, freeze a new suite with different workflows, a meaningful recall-only baseline, and an independently authorized live planner. Add file metadata, DOM and server-state checks. Distinguish wrong actions, abstentions and false completion reports.

## Reproduce on Windows

Use a Windows JEAN executable built from this source, Python with numpy 2.4.6, onnxruntime 1.27.0 and tokenizers 0.23.1, and a local MiniLM model folder containing model.onnx and tokenizer.json matching the hashes in the result files. Use a new output path to preserve the frozen results.

```powershell
python tools/learning-bench/run.py .\target\debug\jean.exe $ModelFolder .\local-trials.json
python tools/learning-bench/report.py .\local-trials.json
```
