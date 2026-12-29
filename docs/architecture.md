# Architecture

[Home](../README.md) · [Release history](../RELEASES.md) · [Security](security.md)

The desktop and command line share a Rust execution core. The desktop also handles some requests directly, including clock queries and audio controls. This diagram follows the path for a task that needs tools.

![A request passes through routing, permissions, execution, verification and reporting. Memory can inform a future request.](jean-architecture-status.svg)

## Trace a request

1. **Receive.** The [PyQt6 overlay](../tools/jean-desktop/jean-desktop.py) accepts text or a transcript. Smart mode routes questions and actions. The [desktop bridge](../apps/jean-cli/src/desktop_request.rs) exchanges progress, approval and cancellation messages over standard input and output.
2. **Choose a route.** [Playbooks](../crates/jean-core/src/playbooks.rs) match previously taught or learned steps. The [solver](../crates/jean-core/src/solver.rs) can propose a route for a new request. [Admission checks](../crates/jean-core/src/admit.rs) distinguish a concrete action from a task that needs planning.
3. **Check permission.** [Policy](../crates/jean-policy/) evaluates the proposed operation. A saved procedure, model response or retrieved memory cannot grant permission. Some observations require explicit consent even in YOLO mode.
4. **Execute.** The chosen adapter runs the operation. Windows processes use Job Objects and bounded output capture. Browser sessions use a separate profile. Coding workers can produce changes in an isolated worktree for review.
5. **Verify and report.** The supervisor checks available evidence. A result can be proven, unproven or unverifiable. A concrete sequence stops on an unsuccessful step so earlier success cannot hide a later failure.

For example, launching an editor can satisfy “Open the editor.” A request to change text inside that editor needs a second check. A visible window alone cannot prove the edit.

## What persists

The default database is `%LOCALAPPDATA%\JEAN\jean.db`. SQLite uses WAL for storage and FTS5 for search. The [migration list](../crates/jean-store/src/migrations.rs) now defines schema 10. Beta 5 introduced schema 9 for evidence and quarantine. Schema 10 adds durable execution and step records, retry ancestry, dream candidates, review history and local undo. Older clients reject newer databases. Stop the desktop and tray and restore a matching snapshot before downgrading.

## Learning and memory review

Direct and replayed step lists create a parent task before execution. The supported step checks cover verified window launches, file matches, process snapshots and browser results. Each step needs a distinct proven child task. A clock reading, an unchecked command, or a delegated workflow returning only an exit status gives no verified parent credit. Replay the same logical operation with `jean playbook run NAME --retry-of RUN_ID` only after checking the target. This flag groups evidence and does not make side effects safe to repeat.

Dreaming pages through eligible tasks without episodes, then selects pending episodes in one scope. Durable candidates can match a later run. SQLite savepoints group evidence claims, counter updates, reflections and acknowledgement. Optional model suggestions run after the writer is released. A proposal has no verified credit. Changing or undoing playbook steps starts a new revision.

Open **More → Memory** or use `jean memory review`. Enter a workspace scope to switch away from the global view. Review sources and evidence counts before changing a fact or note. Correct and Forget keep one reversible edit per item on this device. Restore reverses forgetting. Undo reverses the last review edit. These are not secure erasure operations. Existing backups can retain earlier text. The audit records IDs and actions separately from undo text.

The [paired learning evaluation](../tools/learning-bench/README.md) measures local file routing and lists its limits.

From Beta 5.1 the store reserves the SQLite writer lock, reads the version and snapshots an existing older database through a second read-only connection. SQLite online backup includes committed WAL pages. Integrity and version checks must pass before migrations run in one transaction. Failures include the backup path. Fresh and current databases skip the snapshot. See [offline rollback](../RELEASES.md#roll-back-a-database-upgrade).

The Windows job builds the CLI and tray from the same checkout as the desktop. Both report the version in `tools/install/VERSION`. The ZIP and per-user installer share one staged payload. The smoke test compares extracted files and launches each twice with separate profiles.

| Schema | Data added |
| --- | --- |
| 1–4 | Tasks, tool runs, events, health, approvals, plans, delegations and worker events |
| 5 | Search indexes, saved facts, preferences and memory changes |
| 6 | Episodes, notes, dream cycles, versioned playbooks and run history |
| 7 | Reminders and their due times |
| 8 | Knowledge skills and links between memory records |

Schema support describes what the store can open. The CLI and desktop expose a subset of these tables.

The [dream engine](../crates/jean-core/src/dream.rs) reviews episodes and settled tasks, updates notes and can turn repeated verified patterns into playbooks. The overlay checks every ten minutes for at least three pending turns and an idle session. Offline consolidation runs locally. An explicit deep cycle uses the configured model and can send selected context off the machine.

## Source map

The [workspace manifest](../Cargo.toml) defines 15 Rust packages. The Python overlay runs separately.

| Component | Responsibility |
| --- | --- |
| [jean-cli](../apps/jean-cli/) | Command parsing, desktop requests, workspace and desktop goals |
| [jean-tray](../apps/jean-tray/) · [jean-elevated](../apps/jean-elevated/) | Windows tray and a refusal stub for unsupported runtime elevation |
| [jean-voice](../workers/voice/) · [Desktop overlay](../tools/jean-desktop/) | Speech worker, input capture, wake controls and spoken replies |
| [jean-core](../crates/jean-core/) | Routing, planning, execution, verification and memory consolidation |
| [jean-protocol](../crates/jean-protocol/) · [jean-policy](../crates/jean-policy/) | Shared data types, configuration, permissions and audit records |
| [jean-store](../crates/jean-store/) | SQLite migrations, history and memory search |
| [jean-process](../crates/jean-process/) · [jean-tools](../crates/jean-tools/) | Process supervision, cancellation, app discovery and local probes |
| [jean-windows](../crates/jean-windows/) · [jean-browser](../crates/jean-browser/) | Windows UI Automation and browser control through the DevTools protocol |
| [jean-model](../crates/jean-model/) | Ollama and OpenAI-compatible model clients |
| [jean-acp](../crates/jean-acp/) · [jean-mcp](../crates/jean-mcp/) | Coding agent connections and MCP tools over stdio |

## Try the memory loop

Use a fresh PowerShell window after [building the CLI](../README.md#build-from-source). The temporary data directory keeps this example separate from your normal JEAN memory. Close the shell to stop using the example directory.

```powershell
$env:JEAN_DATA_DIR = Join-Path $env:TEMP ("jean-demo-" + [guid]::NewGuid())
$jean = ".\target\debug\jean.exe"
& $jean memory add "My project uses Rust"
& $jean memory recall "Rust" --spoken
& $jean memory observe "My editor is VS Code"
& $jean memory observe "Actually, my editor is Cursor"
& $jean memory notes --all
& $jean memory dream
& $jean memory dream-log
& $jean playbook list
```

Check whether the newer editor preference superseded the previous note. A dream cycle may produce no new notes or playbooks when there is little activity.

## Inspect a task

```powershell
& $jean tasks
& $jean history search "git"
& $jean playbook --help
& $jean plan "Check git status"
```

Planning requires a configured provider. Review a proposed plan and its permissions before running a task. See [decision model selection](decision-model.md) and the [desktop learning design](desktop-learning-plan.md) for more detail.
