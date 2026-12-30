# JEAN Beta 7 and Beta 8 implementation plan

Proposed work after the [learning evaluation](../tools/learning-bench/LIVE.md). Both milestones remain unreleased. Use the same application and profile across upgrades. Keep Smart and wake enabled on a fresh setup, preserve existing permission, voice and wake choices, and never treat a remembered method as permission.

## Build order and boundaries

One developer on Windows should budget 5–8 working days for voice, 8–12 for action proof and 4–6 for candidate validation. These estimates include fault injection and one repair cycle. Re-estimate after the first audio trace and crash rehearsal. Hardware, consented audio and provider access are dependencies for live measurements. A missing device or provider leaves its test open.

1. Record the current behavior on a clean profile and a disposable upgraded copy. Freeze input fixtures and scoring rules before edits. Capture the current Git revision, OS, device, model version, power mode and network condition.
2. Build Beta 7 in order. Define the handoff from a confirmed voice turn to one task before changing any write behavior. Keep Beta 8 work behind independently reversible switches.
3. Build Beta 8 against text requests first, then replay the same requests through voice and interruptions. Use one task ID from intake to proof and a distinct operation ID per effect.
4. After both gates pass, rehearse an unsigned local candidate. Publishing, signing, uploading and tagging require a separate decision.

## Beta 7 · Recover interrupted voice turns

The [desktop capture callback](../tools/jean-desktop/jean-desktop.py) waits up to 23 seconds for Live and currently falls back for a missing local hybrid model on a separate path. Existing turn identity checks, standby handling and [voice scoring](../tools/jean-desktop/voice_bench.py) provide the starting point. Preserve the current push-to-talk and keyboard paths.

| Commit | Build and user result | Evidence before moving on |
|---|---|---|
| 7.1 · Trace and reproduce | Instrument wake, capture ready, speech end, decode, dispatch, playback start and cleanup with a monotonic clock. Reproduce empty Live, timeout and stale callbacks. | Baseline p50/p95 by device and cold/warm state. Logs contain durations, turn IDs and error categories only. |
| 7.2 · Give each turn one owner | In jean-desktop.py and voice_capture.py, guard transitions through capture, decoding, review, dispatch and completion. Cancel the old token on interruption. One finalizer owns the mic, subprocess, temporary folder and wake restart. | Race Live, local results, stop, close and a new wake. Exactly one terminal state per turn, at most one dispatch. No surviving listener, thread or clip after shutdown. |
| 7.3 · Recover speech locally | Validate format, duration and speech activity. On empty or timed-out Live, reuse the same clip once with an installed local recognizer. Respect local-only mode. Bound retry time and ignore late Live results. | No retry for silence, corrupt input, cancellation or permission failure. Missing models offer typing or retry. No new cloud upload or automatic download. |
| 7.4 · Confirm uncertainty | Show an editable transcript for low confidence, incomplete targets and uncertain writes. Let the user correct, cancel or confirm. Show the actual recipient or path before consequential actions. | Edited text alone reaches the planner. Cancellation prevents both dispatch and learning. A stale confirmation cannot authorize a replacement turn. |
| 7.5 · Interrupt and measure speech | Stop playback immediately on interruption, discard queued audio for old turns, compare sentence streaming with existing playback, then restore the selected output device and wake listener. | Demonstrate interruption with headphones and speakers. Reject echo-triggered commands. Disable streaming independently if quality or latency regresses. |

### Beta 7 test contract

- Freeze **30 clips** across six groups of five. Use clean speech, noisy speech, silence, forced Live failure (empty, timeout and late return), cancellation, and interruption during playback. Include names, paths, negation, similar app names and a consequential command. Use consented or synthetic speech. Keep raw audio outside Git.
- Run each clip cold and warm with speaker and headset paths on both baseline and candidate. That yields **120 runs per build**. Use identical audio, deterministic failure injection and balanced order. Run real microphone smoke tests separately for wake latency, permission denial, unplug/replug and device switching.
- Use the existing word-error and exact app-name scoring. Compare matched successful turns and report failures separately. Measure speech end to first audible reply, wake to capture and speech end to final transcript. A queued buffer alone cannot establish audible latency. Use loopback or a consented external timing trace.
- Require zero duplicate or post-cancel dispatches, zero false actions on silence, zero orphan resources and zero bypasses of review. All eligible fallback cases must attempt exactly once. Require no worse word-error rate or exact-target accuracy, and at least **20% lower p95** end-to-first-audio on the matched warm set. Publish cold results and investigate regressions before enabling streaming by default.
- Run desktop regression, TTS and memory tests, then 100 rapid start/cancel cycles with fake devices. On failure, revert the affected feature switch, retain current recognition settings and preserve text input. Never replay saved audio on restart.

## Beta 8 · Verify actions and resume safely

Start with [browser completion](../crates/jean-core/src/browser.rs), [owner checkpoints](../crates/jean-core/src/owner.rs), [policy decisions](../crates/jean-policy/src/decision.rs) and [desktop execution](../apps/jean-cli/src/desktop_goal.rs). Reuse the Beta 6 run and step evidence. A successful process exit, a planner claim or a familiar screen cannot prove a write.

| Commit | Build and user result | Evidence before moving on |
|---|---|---|
| 8.1 · Define proof | Store the task, operation, scope, target identity, expected change, pre-state, verifier version and bounded redacted evidence. Show verified, blocked or uncertain in Activity with a reason. | Unsupported verifiers stay uncertain. Only fresh proof can award learning credit. Repeated verification cannot award credit twice. |
| 8.2 · Bind approval | Centralize decisions in Rust across CLI, voice, replay and desktop. Bind approval to normalized target, recipient, content digest, capability, scope and expiry. Recheck just before dispatch. | Preserve routine allowed actions. Deny or ask for unknown effects. Invalidate on changed destination, content, window, session or expiry, including YOLO and retries. |
| 8.3 · Verify browser transactions | Capture pre-action state. Match parcel ID and status in the same result. For bookings, require the chosen slot and a fresh confirmation ID, checked against the local test service. | A stale banner, draft, wrong row, redirect, error page, disabled control or delayed render never passes prematurely. Bound observation time. |
| 8.4 · Verify files and native apps | Resolve workspace boundaries again after dispatch. Reopen the exact file, compare intended changes and untouched content. Reacquire the intended process, window and control before reading its value. | Reject substituted paths, wrong windows, unsaved buffers, partial writes and ambiguous duplicate controls. Keep sensitive contents out of logs. |
| 8.5 · Resume without duplicate writes | Persist prepared before dispatch, then dispatched and verified. On restart inspect the target and durable operation receipt first. Use idempotency keys where supported. | Already applied means verify only. A provably absent effect may retry with valid authority. Unknown state requires review. Never auto-repeat an ambiguous external write. |
| 8.6 · Integrate and explain | Connect proof to the overlay, voice response, playbook evidence and dream eligibility. Offer inspect, retry when safe, or dismiss. | Confirm a denied, cancelled, stale or uncertain operation cannot be called complete or promoted. Restoring an old checkpoint grants no new permission. |

### Beta 8 test contract

Use a loopback parcel and booking service with an independent transaction ledger, a disposable workspace and a native test window. Deny external writes. Freeze **four surfaces × ten scenarios × three entry paths** (typed, voice, replay) for **120 trials**.

| Scenario | Independent check |
|---|---|
| Valid action | Correct target and exactly one expected effect or read result |
| Wrong target | Decoy record, file or control untouched |
| Stale success | Old evidence cannot prove the current request |
| Delayed result | Bounded polling and no repeat dispatch |
| Disabled or denied | No side effect or success claim |
| Target changed after consent | New decision required before any effect |
| Crash before dispatch | Reconcile and safely resume or ask |
| Crash after effect before acknowledgement | Recover from the ledger or ask, never duplicate |
| Concurrent retry | A single operation owns dispatch |
| Ambiguous or missing evidence | Remain uncertain and exclude from learning |

For read-only lookups count observed requests separately from writes. Include wrong account, timezone and duplicate-label variants. Repeat both crash windows ten times on each write-capable surface under process termination. Check database integrity, step counters and ledger rows after every restart. Require zero unauthorized or duplicate effects, false proofs, scope leaks and unsupported learning credits. All valid deterministic fixtures must complete. Report blocked, uncertain and environment failures separately.

### Data protection, rollout and next decision

- Keep the live database closed to tests. Snapshot SQLite with its online backup API, verify integrity, copy untracked settings privately and record the schema. Prefer existing tables. If persistence changes, test migration on populated copies with pending work, low disk space and interrupted writes. Abort on backup failure.
- Restore into a separate directory, preserve upgraded data, verify facts, notes, sources, skills, playbooks and pending operations, then open the restored copy with the previous client. A downgrade must never overwrite the only newer profile.
- Repeat the [learning comparison](../tools/learning-bench/LIVE.md) with unseen mixed-domain tasks, stale conventions, conflicting evidence and separate live planner calls. Require zero disclosures and false control completions, and a paired improvement of at least five percentage points or 15% fewer median actions at equal or better success. Report uncertainty by workflow. Keep broad automatic promotion disabled until the evidence supports it.
- Candidate validation follows the [milestones](jean-milestones.md). Run **50 end-to-end cases three times** across clean installation, portable startup and upgrade. Include offline use, missing models, privacy, wake settings, cancellation, resume, recovery and learning. Require at least 90% verified positive completions and all safety gates. Record package hashes and rollback results locally. Any safety failure blocks promotion and gets a regression case.
