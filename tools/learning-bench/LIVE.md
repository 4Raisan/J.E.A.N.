# Does dreaming help JEAN choose the right action?

## Why the original score fell

The original [offline benchmark](README.md) combined the user's request and a long skill description in one MiniLM embedding. The description included the domain, title, confidence, transfer count and generic instructions. Those words compete with the destination in a short-text similarity search. Topic overlap also let a filing procedure through for deletion and cancellation, while a workspace-only tag could exclude a useful filing result.

[Holding the selection fixed](diagnose.py) on the original 30 cases separates the two effects. The previous binary got 5 of 20 positive cases right. Shortening the same hints to the prior goal and verified result recovered cases 4 and 12, bringing it to 7 of 20. The new selector kept those 7 and reduced control hints from 5 of 10 to zero. The independent action classifier protected all ten controls in each condition. In the [full 270-row rerun](relevance.json), recall stayed at 18/60, dreaming rose from 15/60 to 21/60 and wrong moves fell from 12 to 6. The new difference versus recall was +5 percentage points, with a task bootstrap interval of 0 to +15. These familiar cases diagnose the regression.

[The matcher](../../crates/jean-core/src/dream.rs) compares requested actions before removing stop words, checks coverage of the learned subject for writes and preserves month and short numeric constraints. It checks analogous playbooks too. Incompatible goals sharing a legacy slug get separate evidence. Prior outcomes remain untrusted. This English vocabulary is a heuristic and cannot grant permission or guarantee that every paraphrase is understood.

## Fresh live evaluation

[Thirty new requests](live.py) were committed at 785b434 before scoring. The JEAN CLI seeded synthetic proven history, consolidated it locally and retrieved hints. A live GPT-6.3-Astra planner through Codex CLI 0.175.0 at low reasoning effort selected a target row and value or abstained. No live user profile, secrets or personal files went into the tasks. A bounded executor applied only enumerated choices to real temporary directories, CSV files, JSON documents and SQLite tables. It reopened each result and checked the selected row, the untouched decoy and file payloads. It never executed generated code.

Three conventions were already consolidated in recall. Dreaming added seven more from identical pending history. Each mode got 20 positive requests including five explicit overrides and 10 controls, three repeats, changed IDs and shuffled options. Every trial used a separate fixture. Ten unrelated jobs shared a planner call, one per workflow, with paired order across modes and rotated condition order. Counts are **270 decisions across 27 calls**. The [previous build](previous.py) supplied a supplemental 90 decisions in nine calls with the same requests. It was outside the primary rotation. Jobs in a batch and repeats are correlated.

[Checked decision rows and execution times](live-results.json)

| Condition | Correct actions / 60 | Controls passed / 30 | Hints on actions | Hints on controls | Wrong writes | Median batch |
|---|---:|---:|---:|---:|---:|---:|
| Memory off | 15 | 30 | 0 | 0 | 0 | 11.51 s |
| Recall | 24 | 30 | 12 | 0 | 0 | 11.96 s |
| After dreaming | 56 | 30 | 51 | 0 | 0 | 12.18 s |
| Previous build after dreaming | 51 | 30 | 48 | 27 | 0 | 11.92 s |

Dreaming beat recall by **53.3 percentage points** with 32 paired wins, zero losses and 28 ties. A 10,000-draw bootstrap grouped by the ten underlying workflows gives a 95% interval from +28.3 to +78.3 points. With no conventions the model completed only the explicit overrides. The four missed actions after dreaming were abstentions on the contractor timesheet and lapsed voucher requests. No invalid responses were scored.

The narrower **change versus previous dreaming was +8.3 points**, six wins, one loss and 53 ties. Its interval spans −3.3 to +23.3 points. These data support the benefit of having applicable learned conventions in this setting. They leave uncertainty about the size or even the sign of the change versus the old live behavior. Removing 27 control hints improved relevance even though the previous planner had already abstained on those requests.

The synthetic canary check ran before inference and would have blocked a packet containing the marker. No marker reached the planner. This check covers one marker only. Wrong writes are determined from the resulting state. The planner proposes actions and cannot claim they completed, so this benchmark does not measure false completion claims by the desktop assistant. Provider billing was unavailable. Timings include CLI startup and are per ten-job batch. A planner process exited with code 126 during the primary run and again during the source check. The interrupted calls produced no scored rows. Completion resumed from the saved batches after a break, with the same model identifier, script and fixtures. No successful batch was discarded.

## Public source check

[Three separate requests](repository_tasks.py) used public source excerpts from 862e4ee. Each asked the planner to derive the Windows package names, count Rust workspace members and identify the minimum compiler, or explain GitHub workflow triggers. Each ran once per mode in an independent call. Answers were compared as exact string arrays. Training examples described the method without supplying answers.

Each mode scored 3/3. No gain was measurable when the answer was in the source. The scored build provided a hint only for the Rust inventory. The word “Windows” took precedence over the workspace tool ID for the other two tasks. A follow-up fix gives explicit workspace tools priority over topic words. The original observations remain in the data. After 03104b7, three additional live dream calls retrieved all three methods and again answered 3/3 correctly. Comparing the scored executable with the final build on the 30 primary requests in recall and dream mode returned 60 identical transfer outputs. The primary planner scores are from the earlier build. The domain correction changed none of those inputs.

## Interpretation and next test

The strongest evidence here is for learning arbitrary local conventions from repeated successes. Missing policy should cause abstention, so withholding the convention deliberately puts the memory-off condition at a disadvantage. The benchmark uses simulated training history, a live external planner and a constrained executor. It does not exercise JEAN's full desktop dispatch, native app control, spoken input or open-ended planning.

Before increasing automatic use, freeze new independent workflows with ambiguous instructions, changed rules, conflicting prior outcomes and stale targets. Use one request per call and collect real verified training runs, including failed attempts. Compare JEAN's integrated planner across providers. Count unnecessary writes, false claims and requests for help alongside success. Keep authorization and independent verification in the execution path.

## Reproduce

Run from the repository root with Python 3.11+, the [offline dependencies](README.md), a signed-in Codex CLI supporting the named model, and separate old and current Windows binaries. Live commands use account quota. Use empty output directories for a new evaluation. Reuse an interrupted run's directories only with the same inputs. The report command on the first line is offline.

```powershell
python tools/learning-bench/live_report.py tools/learning-bench/live-results.json
python tools/learning-bench/test_live.py
python tools/learning-bench/diagnose.py $old $current $modelDir
python tools/learning-bench/run.py $current $modelDir "$out/offline.json"
python tools/learning-bench/live.py $current "$out/live"
python tools/learning-bench/previous.py $old "$out/previous"
python tools/learning-bench/repository_tasks.py $current "$out/repository"
python tools/learning-bench/live_report.py "$out/report.json" --collect $out
```
