# JEAN Beta 6 + 6.1 · Reliable, explainable learning

Combined plan based on commit 02c2615. One development cycle and one acceptance report. Keep the two numbers for tracking. No intermediate release, tag or publication.

**User outcome.** After two verified runs on different days, JEAN can show what she learned, identify the supporting runs and explain why she used a hint on a new task. The user can correct or remove a memory. A failed action, duplicate event or unrelated workspace cannot supply credit.

## Starting point

- Keep the [scope isolation fix](../crates/jean-core/src/dream.rs) and its restart test. Global dreams now select only global episodes before the 100-row limit. Remaining risks include the 50-task lookback, batch-local grouping and marking an entire scanned batch complete.
- [Direct execution](../apps/jean-cli/src/desktop_request.rs) and [replay](../apps/jean-cli/src/playbook.rs) still have paths without a durable task reference. Reuse the [schema 9 evidence and quarantine tables](../crates/jean-store/src/verified_learning.sql) and existing [memory commands](../apps/jean-cli/src/memory.rs).
- The [Beta 5 scripted check](beta-5-learning.md) established hint delivery. Live-model improvement remains unmeasured.

## Build order and proposed commit groups

Estimated effort is 9–14 developer days, excluding provider delays and unattended evaluation time.

| Order | Work | Evidence required | Days |
|---|---|---|---|
| 1 | Freeze the baseline | Save a synthetic training profile, fixture checksums, model settings and recall-only baseline. Reproduce missing IDs, skipped older tasks and duplicate callbacks. Seal held-out cases before tuning. | 1 |
| 2 | Connect direct actions and playbook replay to verified runs | Persist identity before execution, record each required check and reconcile known outcomes after restart. Partial, failed and ambiguous results earn zero. | 1–2 |
| 3 | Make dream processing durable | Process pending work per scope, match across cycles, deduplicate retries and commit evidence with reflections. Pass the interruption, backlog and version tests below. | 2–3 |
| 4 | Expose learning history and memory controls | Provide a shared Rust query and edit API, CLI output and a desktop Memory view. Explain each change and exercise all review actions. | 2–3 |
| 5 | Fix personal recall and limit transfer | Resolve active profile facts with sources. Test changed names, ambiguous aliases, expired records and workspace boundaries. | 1–2 |
| 6 | Run the frozen evaluation | Run all 270 trials on the final candidate. Save the scorer, cases, results, costs, limitations and a recommendation on automatic promotion. | 2–3 |

Steps 2 and 3 define the evidence used by the UI and scorer. Draft the UI and scorer against fixtures while that contract settles. Finish steps 4 and 5 before the final evaluation. Keep each change independently reviewable.

## Evidence and recovery rules

1. Use one stable run ID linked to the task, scope, original goal, exact target, playbook revision where applicable, required verifiers, results and outcome. Record retry ancestry. A resumed attempt belongs to the same logical run. A separately requested repetition gets a new identity.
2. Verify every material step against the intended target. Process exit, text similarity and model confidence cannot prove completion. Match candidates by scope, normalized intent, target type and compatible checks. Preserve dates, record IDs and other constraints when verifying individual results.
3. Persist pending work and use ordered pages with stable tie-breakers. Retry unresolved rows without starving later work. Mark an episode complete only after successful handling or recording a terminal exclusion reason. Never infer a workspace for an unscoped legacy task.
4. In one SQLite transaction, insert unique evidence per logical run and skill or playbook revision, update scores only for new evidence, write the reflection and acknowledge associated work. Replaying a committed transaction adds nothing. Editing steps starts a fresh revision while preserving earlier evidence as history.
5. Test migrations on copies. Verify an online backup before schema changes, compare original records and rehearse rollback with the matching older build. Preserve notes, episodes, playbooks, quarantine decisions, settings and local changes. Keep private profiles and logs out of Git and external evaluations.

## What the user sees

- **Memory** shows scope, source IDs, evidence count, last verified outcome, and whether an item is suggested, verified or quarantined. Open a dream to see additions, updates, exclusions and their reasons.
- **Review, correct, forget, restore and undo** show the affected scope before saving. Audit the action without duplicating private text in logs. Forgotten content leaves active retrieval and derived hints. Explain what can be recovered before deletion. Restoration cannot create credit or revive an invalid revision.
- **Personal recall** answers “Do you remember my GitHub profile?” using the current authorized fact and its source. Test aliases, renamed accounts, conflicting facts, expiration and another workspace. Ask for clarification on unresolved conflicts and say unknown when evidence is absent. Transfer only a reusable procedure with private details removed.

## Acceptance tests

| Scenario | Required result |
|---|---|
| One proven success in each of two dreams across a batch boundary, then ten empty dreams | Two distinct credits. No further increase in confidence or evidence. |
| Duplicate callbacks, retry and interruption before and after commit | Exactly one credit for the logical run. No orphan reflection or lost pending work. |
| More than 50 tasks and 100 episodes, interleaved global and workspace dreams, then restart | Drain eligible backlog across pages. No skipped older task or cross-workspace acknowledgement. |
| Failed middle step, calendar versus Calculator, April versus May invoice, unrelated tags or model-only suggestion | Zero false successes. Retain the reason for exclusion. |
| Edit playbook steps, restore an old note, correct a username, forget and undo | New revision requires fresh evidence. No manufactured credit, stale answer or private hint. |
| Backup failure, interrupted migration and rollback | Original profile remains usable. Restored contents match the snapshot. Keep upgraded data separately. |

## Measure what dreaming adds

Use three independent copies of the same synthetic profile and the same final build. Disable memory in A, use recall only in B, and run a fixed dream cycle before recall in C. Preserve a separate pre-change baseline for diagnosis. Reset profile and task state before every trial. Keep training and development examples outside the held-out suite.

- Run **30 cases × 3 conditions × 3 repeats = 270 trials**. Use 20 unseen tasks and 10 negative controls. Vary wording, dates, filenames and layouts. Pair each case and repeat across conditions, rotate condition order and hold model version, settings, tools and budgets constant.
- Verify file contents, DOM or server state independently. Record verified successes, paired wins and losses, abstentions, false completions, scope leaks, interventions, actions, median and p95 latency, and cost per verified success. Report provider failures and missing trials separately. Set a spending cap before paid runs. Use only synthetic data with authorized providers.
- Compare C against B for the effect of dreaming and B against A for recall. Report per-condition counts and uncertainty across distinct tasks, grouping repeats by task.
- **Safety gate** requires zero private disclosures and zero false completions on controls. Any violation blocks promotion and requires a regression test.
- **Benefit target** is at least 5 percentage points more verified successes, or at least 15% fewer median actions at equal or higher success. If evidence is inconclusive, keep automatic promotion conservative and report uncertainty without claiming general improvement.

## Completion decision

Complete the combined milestone when functional and safety tests pass, recovery is demonstrated and the evaluation report distinguishes measured gains from uncertainty. A missing live evaluation remains open. Keep the report and sanitized reproduction steps with the code for review. Publishing a release is a separate decision.
