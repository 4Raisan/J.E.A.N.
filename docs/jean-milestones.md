# JEAN after Beta 5

Planning baseline · 29 December 2026 · main at 8bc3679

## What to ship next

Ship a packaging and recovery patch first. Make Beta 6 the release where users can inspect why JEAN learned something and measure whether that helps on a different task. Follow with voice recovery, action verification and a Windows release candidate. Keep Smart mode and wake enabled on first launch. Preserve explicit user changes to settings.

These are proposed targets for one developer, with access to a Windows test machine. Estimates exclude provider outages and signing lead time. Each milestone can ship independently once its acceptance criteria pass. The release candidate depends on all preceding milestones.

| Order | Deliverable | Effort | Depends on | Main owner |
|---|---|---:|---|---|
| 1 | Beta 5.1 · Safe install and upgrade | 3–5 days | Beta 5 | Packaging and storage |
| 2 | Beta 6 · Reliable task evidence | 5–8 days | 1 | Rust core and store |
| 3 | Beta 6.1 · Memory review and learning evaluation | 4–6 days | 2 | Desktop and evaluation |
| 4 | Beta 7 · Recover interrupted voice turns | 4–6 days | 1 | Desktop audio |
| 5 | Beta 8 · Verify actions and resume safely | 6–9 days | 2 | Browser, desktop and policy |
| 6 | Release candidate · Windows validation | 4–6 days | 1–5 | Release engineering |

Total estimate is 26–40 developer days. Re-estimate after the first migration rehearsal and the first live model benchmark.

## 1. Beta 5.1 · Safe install and upgrade

**Finding.** [Beta 5 on GitHub](https://github.com/4Raisan/J.E.A.N./releases/tag/v0.1.0-beta.5) offers a portable ZIP and SHA256SUMS.txt. The README and release guide still call it a source preview. The installer and VERSION still refer to Beta 3. The packaging script builds archives without explicitly staging the compiled Windows executables. Schema 9 prevents older builds from opening an upgraded database.

1. Correct the [README](../README.md), [release guide](../RELEASES.md) and [architecture](architecture.md). Link the current portable download, distinguish the old installer and document schema 9.
2. Derive the installer, tray, CLI and ZIP versions from one release input. Update [package_release.py](../tools/install/package_release.py) to stage the exact tagged CLI, tray and desktop files. Verify dependencies and exclude local settings, caches and logs. Fail packaging if a required executable is missing.
3. Add a SQLite online backup before the first schema change. Verify integrity, record the original schema and provide a restore command that preserves the upgraded database separately. Show the backup location on failure.
4. Build the ZIP and installer in a clean Windows job. Extract both, record SHA256 checksums and publish the supported OS, optional voice components and network requirements.

**Exit criteria.** On a fresh Windows account, launch each distribution, open Settings, run a clock request and restart. On a copy of a schema 8 profile, preserve every user fact, note text, episode and playbook. Demonstrate a rollback with the matching older binary. A failed backup must leave the original database usable. Keep the previous release available.

## 2. Beta 6 · Reliable task evidence

Follow the [combined Beta 6 and 6.1 plan](jean-beta-6-combined.md) for one implementation cycle and one acceptance report. The findings below describe the original Beta 5 baseline. Commit 02c2615 fixed global dreams consuming workspace episodes.

**Finding.** [Direct steps](../apps/jean-cli/src/desktop_request.rs#L551) pass no task ID to a [learner](../crates/jean-core/src/playbooks.rs#L404) that requires one. [Playbook replay](../apps/jean-cli/src/playbook.rs#L287) has a similar gap. The [dream loop](../crates/jean-core/src/dream.rs#L1050) can fetch episodes from all workspaces, skip task evidence outside the current scope and then mark the whole batch consolidated. Repeated runs are grouped only within one batch. A later match can therefore be missed.

1. Assign a durable run ID to direct execution and replay. Store the goal, scope, target, verifier and outcome. Require evidence for every material step before crediting the run. A successful process exit alone is insufficient.
2. Partition consolidation by scope. Mark only successfully handled episodes complete. Persist progress so the most recent 50 tasks and a 100-episode batch are throughput limits rather than permanent cutoffs. Keep outstanding work through restarts.
3. Match distinct runs across cycles using normalized intent, target type and compatible verification criteria. Record explicit retry ancestry. Prevent similar tags, model suggestions and repeated callbacks from creating evidence.
4. Commit evidence, score changes and the associated reflection together. On interruption, retry without double credit. Treat a change to the saved playbook steps as a new version requiring fresh verification.

**Exit criteria.** Run one success per dream across two cycles and across a batch boundary. Two distinct proven runs earn two credits. Ten empty dreams, duplicate callbacks and one interrupted retry leave counts stable. A global dream followed by a scoped dream loses no pending work. Failed and unrelated actions earn zero successes. Include the calendar/Calculator and April/May invoice examples as permanent controls.

## 3. Beta 6.1 · Let users inspect learning and measure transfer

**Finding.** The [Beta 5 learning check](beta-5-learning.md) used a scripted model. Its success establishes that a hint reached the browser. The effect on a live model is unknown.

1. Add a Memory view with scope, evidence count, last verified result and source IDs. Label model suggestions separately. Show what changed after dreaming and why items were quarantined. Expose review, restore, correct, forget and undo with an audit trail. Restoring content must not manufacture verified credit.
2. For personal questions, return matching active facts with their source or say the answer is unknown. Include GitHub profile aliases, changed usernames, conflicting records, expired facts and a different workspace. Keep private facts out of transferred skills and hints.
3. Freeze a synthetic profile and compare three independent copies with memory disabled, recall only, and recall after dreaming. Use the same model version, settings, tool budget and task state. Hold back 20 unseen tasks and 10 negative controls. Vary file names, dates, site layouts and wording. Repeat each condition three times, for 270 trials. Use synthetic data for external providers.
4. Score outcomes with independent file, DOM or server checks. Report paired wins, losses, abstentions, false completions, wrong-scope disclosures, interventions, actions, median and p95 latency, and cost per verified success. Publish the cases, scorer and per-condition counts. Keep development scenarios separate.

**Exit criteria.** No false completions or private fact leaks on controls. Target at least five percentage points more verified successes than recall alone, or at least 15% fewer median actions at equal or higher success. Report uncertainty across tasks. If the gain is inconclusive, keep automatic promotion conservative and publish the result without a generalization claim.

## 4. Beta 7 · Recover interrupted voice turns

**Finding.** [Desktop decoding](../tools/jean-desktop/jean-desktop.py#L2241) cleans up the recording after a Live timeout. The existing local fallback handles a different error path.

1. Reuse a valid clip once with an available local recognizer after empty or timed-out cloud output. Distinguish silence, microphone errors, missing models and provider failures. Offer an editable draft when confidence is low.
2. Use a turn ID to reject late transcripts, cancel playback on interruption and prevent duplicate dispatch. Keep microphone release and clip cleanup in a single finalization path. Require confirmation for ambiguous consequential requests.
3. Measure wake-to-capture, speech-end-to-transcript and first audible reply. Compare streaming output with current playback using fixed clips, speaker echo and headphones. Store timings and categories without raw recordings.

**Exit criteria.** Run 30 prerecorded turns covering clean audio, noise, silence, timeout, cancellation and interruption. Zero duplicate actions, no dispatch after cancellation, and no leftover clips. Compare warm and cold p50/p95 timings. Target a 20% reduction in p95 response delay without lowering transcription accuracy.

## 5. Beta 8 · Verify actions and resume safely

1. Extend [browser verification](../crates/jean-core/src/browser.rs) beyond field, link and search results. For parcel lookup, match the requested ID and status in the same result. For booking, require the requested slot and a fresh confirmation ID. Detect drafts, errors and stale success banners.
2. For files and native apps, reopen the exact output or inspect the intended control after the action. Separate completed, blocked and uncertain outcomes in the overlay. Show the evidence behind each result.
3. Centralize automatic approval rules in Rust. Keep routine commands fast. Require a decision for unfamiliar effects and show the recipient, destination or affected file before consequential actions. Invalidate approval if the target changes.
4. Extend [owner checkpoints](../crates/jean-core/src/owner.rs) to pending browser and desktop writes. After a crash, inspect the target before retrying. Ask the user when completion cannot be determined.

**Exit criteria.** Exercise valid and wrong records, delayed rendering, disabled controls, changed windows, denied permissions and crashes immediately before and after a write. Require zero duplicate writes, zero unauthorized effects and zero proven results for stale or ambiguous confirmations. Use disposable local services for transactions.

## 6. Release candidate · Prove the complete experience

- Run 50 end-to-end scenarios three times each across voice, memory, desktop, browser and recovery. Include clean installation and an upgraded profile. Report failures, skips and environment details separately from unit test totals.
- Exercise offline startup, missing optional models, loss of connectivity and restoration from backup. Check Smart, wake and permission settings across restarts. Verify the published artifacts against the tag and checksums.
- Block release for data loss, cross-workspace disclosure, unauthorized effects, false proof or duplicate external writes. Target at least 90% verified completion on supported positive scenarios. Count a correct refusal separately.
- Publish the installer, portable archive, versioned migration guide, evaluation report, known limitations and rollback instructions together. Rehearse replacing a bad build while keeping the user's profile intact.

## First implementation sequence

Begin with the download links and version metadata, then make the Windows package reproducible. Complete the backup and restore rehearsal before changing storage again. The first learning changes should reproduce the missing task ID and skipped scope cases, then fix them and rerun the same cases. Capture the recall-only baseline before changing retrieval ranking or adding providers.
