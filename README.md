# J.E.A.N. — The AI Companion

> **Give J.E.A.N. the goal. J.E.A.N. remembers, plans, executes, and verifies the result.**

**J.E.A.N.** is a Windows-native, local-first AI desktop companion and task orchestrator inspired by **J.A.R.V.I.S.** — combining continuous voice interaction, self-updating local memory with offline & deep dreaming consolidation, procedural playbooks for known tasks, and an autonomous strategy solver for unfamiliar tasks — built on a strict Rust supervision, policy, and verification core.

---

## Key Capabilities

### 1. Hands-Free Voice & J.A.R.V.I.S. Desktop Overlay
- **Reactor Overlay (`Open JEAN Desktop.cmd` / `tools/jean-desktop/jean-desktop.py`)**: Always-on-top PyQt6 audio-reactive orb + compact command card with **Smart / Task / Chat** modes, activity log, audio device selectors (built-in, Bluetooth, USB), and Windows notification tray (`jean-tray`).
- **Continuous Voice Loop**:
  - Local wake-word listening (**"Jean"**, **"Hey Jean"**) that keeps the conversation active across follow-up turns, retries once on a missed utterance, and returns cleanly to standby on natural sign-offs (**"Thank you"**, **"That's all"**, **"Stand by"**, **"Stop Jean"**).
  - Global push-to-talk hotkey (`Shift + Caps Lock`) and spoken task controls (**"task status"**, **"cancel task"**, **"task approved"**, **"deny task"**, **"Jean terminate"**).
  - Pluggable listening backends: **Gemini Live** (streaming PCM over WebSocket), **Faster-Whisper**, **Zipformer + Parakeet hybrid**, and **Windows Speech** / **Sherpa ONNX** (`jean-voice` worker).
  - Natural spoken replies (`jean speak --task-result`) that strip CLI boilerplate and read back memory recalls, dream reports, workflow summaries, and verified task outcomes concisely.
- **Rolling Conversation Context & Smart Escalation**:
  - `jean chat` automatically receives rolling conversation history (`--context`) and relevant local memories.
  - In **Smart** mode, if a conversational request actually requires desktop action, J.E.A.N. automatically escalates it once into the policy-gated task pipeline instead of asking you to switch modes manually.

### 2. Memory, Dreaming & Self-Updating Memory (SQLite WAL + FTS5)
All memory lives locally in `%LOCALAPPDATA%\JEAN\jean.db` (or `JEAN_DATA_DIR`, Schema **v8**), protected by a credential-rejection floor (`ksk` ID prefix, never secret-like tokens) and `jean_redact` FTS5 triggers. **Retrieved memory is always reference data, never execution authority.**

- **Explicit Operator Facts (`saved_facts`)**:
  - Save, search, list, update, or forget explicit facts by voice (*"Remember that my project uses Rust"*, *"What do you remember about Rust?"*, *"List memories"*) or CLI (`jean memory add | search | list | update | forget`).
- **Episodic Memory (`memory_episodes`)**:
  - Automatically captures bounded, redacted observations from conversations (`jean memory observe`), task successes, task failures, recovery chains, and operator corrections.
- **Self-Updating Semantic Memory (`memory_notes`)**:
  - Automatically extracts durable facts, preferences, rules, and corrections (e.g., *"My editor is VS Code"* → *"Actually, my editor is Cursor"*, *"For Rust projects..."*, *"In PowerShell..."*), reinforcing repeated facts and **superseding** contradictory or near-duplicate notes on the same `topic_key` while keeping full lineage.
  - Automatically injected into `jean chat` and `jean plan` / `jean do` prompts as bounded, untrusted reference context (`jean memory recall`).
- **Transferable Skill Graph & Spreading Activation (`knowledge_skills` + `memory_links`)**:
  - Distills reusable domain-transferable workflows, pitfall warnings, and verified patterns across **web**, **desktop UI**, **workspace**, and **CLI** domains with associative graph edges (`recovered_by`, `generalizes`, `transfers_to`, `supports`, `contradicts`, `refined_from`, `verified_by`).
  - `recall_for_transfer` combines multi-signal FTS5 search, 1-hop associative graph spreading activation, and cross-scope lesson/skill transfer so knowledge learned in one website, app, or workspace assists unfamiliar ones (`jean memory skills`, `jean memory graph`, `jean memory transfer`, `jean memory forget-skill`), also inspectable from **Settings → Memory & Playbooks → Skills (N)**.
- **Multi-Stage Dreaming (`dream_cycles`)**:
  - **Offline multi-stage dreaming** (`jean memory dream` or say **"Dream now"** / **"Consolidate memories"**): harvests recent settled tasks and unconsolidated episodes across scopes, pairs failure→recovery episodes into transferable `knowledge_skills`, generalizes recurring workspace/app lessons for cross-domain transfer, supersedes near-duplicate notes (Jaccard >= 80%), decays stale notes (`evidence_count < 3` protection), promotes repeated verified task patterns into reusable Playbooks, and verifies FTS5 index consistency.
  - **Model-assisted deep dreaming** (`jean memory dream --deep` or say **"Deep dream"**): performs a read-only JSON synthesis pass over redacted episodes and active notes — proposing distilled `skills` and `links` alongside notes and playbooks — while still enforcing redaction and credential rejection on every output.
  - **Automatic idle dreaming**: the desktop overlay runs a lightweight offline dream cycle in the background when completely idle after accumulating new activity.

### 3. Known Tasks (Playbooks) vs. New Tasks (Autonomous Solver)
- **Known Tasks — Procedural Playbooks (`playbooks` + `playbook_runs`)**:
  - Teach reusable workflows by voice/text (*"Remember workflow morning as check my mail; what time is it"*, *"Remember workflow clips as search {query} on YouTube"*) or CLI (`jean playbook teach`).
  - J.E.A.N. matches incoming requests against saved and learned playbooks by **exact name**, **exact trigger**, **parameterized trigger templates** (`{query}`, `{url}`), **structural cross-scope analogy** (`find_analogous_playbooks`), and **high-confidence FTS5 recall** over previously verified skills.
  - Replaying a playbook **re-resolves targets live** and passes every step (including `BrowserGoal { url, goal }`) through JEAN's real policy engine, audit log, and independent verification — recording `verified_success`, `failed`, `uncertain`, or `cancelled` separately, with instant version rollback (`jean playbook undo <name>`).
  - If a matched playbook fails in execution (excluding policy denials and user cancellations), the desktop bridge automatically falls back to the autonomous `propose_strategy` solver so J.E.A.N. adapts to changed workflows instead of dead-ending.
- **New Tasks — Autonomous Problem-Solving & Unfamiliar Platforms (`crates/jean-core/src/solver.rs`)**:
  - When asked to perform a task it has **never done before**, J.E.A.N. recalls transferable skills, cross-scope lessons, analogous playbooks, visible desktop window titles, workspace context, desktop/browser settings, and coding workers to pick a grounded execution strategy:
    1. **Direct verified probes & registered tools** (top CPU/RAM processes, disk space, Git status, Windows version, file search) — works even offline.
    2. **Autonomous Unknown Webpage Exploration (`jean web <url> <goal>` / `/web <url> <goal>`)** in `jean-core::browser` + `jean-browser`: runs a bounded `Observe → Act → Verify` DOM loop (`OwnedBrowser::observe_interactive_dom` + `perform_web_action`, up to 10 actions / 2 recoveries), gates both `browser_origin_access` and explicit unrememberable `browser_goal_observation` approval (never bypassed by YOLO), excludes and refuses `input[type="password"]` / `autocomplete*="password"` fields, enforces per-origin redirect checks, captures screenshot witness evidence, and distills verified web skills.
    3. **Bounded Windows UI Automation (`desktop-goal`)** with up to 2 failure-recovery retries (preserving policy denials and uncertain states), `transferred_hints`, and reflection into `knowledge_skills` (supports `Invoke`, `SetValue`, `Toggle`, `Select`, `Expand`, `Collapse`, `SetFocus`, redacted witness verification, and password length-only readback).
    4. **Bounded Workspace Tasks (`workspace-goal`)** for inspecting nested relative workspace directories (up to depth 5), summarizing, creating, or performing atomic edits on workspace files with mandatory read-back verification, rollback on failed writes, and skill/lesson reflection.
    5. **Controlled Browser Playback & Queries (`jean-browser`)** using an isolated profile, origin allowlist revalidation after navigation/clicks, YouTube `watch_url` verification, and IPv6-safe URL parsing.
    6. **Coding-Agent Delegation (`jean delegate`)** via ACP / CLI workers (e.g., Codex, OpenCode) with git worktree isolation, baseline + post-run independent verification, and review/apply/discard patch gating.
    7. **Multi-step Structured Planning (`jean plan` / `jean do`)** enriched with `recall_for_transfer` transferable skills and lessons.
    8. **Focused Clarification** when a critical target is genuinely missing.
  - **Automatic Skill Capture**: when J.E.A.N. solves a new task and independently verifies success, it captures both the verified recipe into `playbooks` and an abstract transferable recipe into `knowledge_skills` so future unfamiliar targets benefit immediately.

### 4. Security, Policy & Verification Boundaries
- **Local-first, zero network listeners**: task cancellation uses Windows named pipes with a per-user SID protected DACL (`D:P(A;;FA;;;<user SID>)`).
- **Model output never grants authority**: policy evaluation (`jean-policy`) has no dependency on `jean-model`; explicit approval is preserved for workspace and desktop observations even when YOLO mode is toggled.
- **Process containment**: supervised children run inside Windows Job Objects with `KILL_ON_JOB_CLOSE`, allowlisted environments (model API keys are isolated and stripped from unrelated subprocesses), bounded stdout/stderr capture, and crash reconciliation.
- **Three-valued honest verification**: every act concludes as `Proven`, `NotProven`, or `Unverifiable` (exit codes `0 / 1 / 3 / 4 / 5 / 130`).
- **Recoverable Workspace Trash**: explicit file/folder deletes route to a safe workspace trash store with cross-drive copy verification, read-only purge handling, and non-overwriting restore.

---

## Workspace Architecture

| Member | Role |
|---|---|
| `apps/jean-cli` | `jean` CLI, desktop request bridge, `web`, `memory`, `playbook`, `remind`, `chat`, `plan`, `do`, `desktop`, `workspace-goal`, `delegate`, `speak` |
| `apps/jean-tray` | Windows notification-area tray icon with Win32 event loop, `"Open J.E.A.N. Overlay"`, and persistent status console |
| `apps/jean-elevated` | Reserved elevation refusal stub (runtime elevation is unsupported by design) |
| `workers/voice` | `jean-voice` out-of-process speech worker (Fixture, Windows SAPI, optional Sherpa ONNX) |
| `crates/jean-core` | Orchestrator core: config, intents, planner, plan runner, memory/dreaming (`dream.rs`), playbooks (`playbooks.rs`), new-task solver (`solver.rs`), autonomous web loop (`browser.rs`), delegation, MCP, desktop |
| `crates/jean-store` | SQLite WAL persistence, append-only migrations (v1–v8), FTS5 search, episodic/semantic/dream/knowledge-skill/memory-graph/playbook/reminder storage |
| `crates/jean-policy` | Tiers, capability rules, run grants, audit JSONL writer |
| `crates/jean-process` | Windows Job Objects, ConPTY, bounded pipe capture, cancellation |
| `crates/jean-windows` | Windows UI Automation, window discovery, capture, witness readback, `jean-desktop-fixture` |
| `crates/jean-browser` | Chrome/Edge CDP controller with isolated profile & origin allowlist enforcement |
| `crates/jean-acp` / `crates/jean-mcp` | Coding-agent ACP/CLI connectors and bidirectional MCP stdio support |
| `crates/jean-model` | Provider-neutral Ollama & OpenAI-compatible HTTP/TLS client |
| `crates/jean-protocol` / `crates/jean-tools` | Shared schemas, redactor, 9-state machine, app discovery, process & file probes |
| `tools/jean-desktop` | PyQt6 J.A.R.V.I.S. overlay, audio metering/selectors, Gemini Live streaming, workspace trash, regression suite |

---

## Quickstart & CLI Examples

### Launch the Desktop Companion
Double-click **`Open JEAN Desktop.cmd`** (or run from PowerShell):
```powershell
py -3 tools/jean-desktop/jean-desktop.py
```

### Useful CLI Commands
```powershell
# Inspect commands & model status
.\target\debug\jean.exe --help
.\target\debug\jean.exe model status

# Memory, self-updating & dreaming
.\target\debug\jean.exe memory add "My primary language is Rust"
.\target\debug\jean.exe memory observe "Actually, my editor is Cursor"
.\target\debug\jean.exe memory recall "editor" --spoken
.\target\debug\jean.exe memory notes
.\target\debug\jean.exe memory dream
.\target\debug\jean.exe memory dream --deep
.\target\debug\jean.exe memory dream-log
.\target\debug\jean.exe memory skills
.\target\debug\jean.exe memory graph
.\target\debug\jean.exe memory transfer "inspect project" --domain workspace --scope project-b
.\target\debug\jean.exe memory forget-skill <slug>

# Autonomous unknown webpage exploration & known tasks (playbooks)
.\target\debug\jean.exe web https://example.com "Find the first article link"
.\target\debug\jean.exe playbook list
.\target\debug\jean.exe playbook show <name>
.\target\debug\jean.exe playbook match "check git status"
.\target\debug\jean.exe playbook run <name> --param query="Iron Man"
.\target\debug\jean.exe playbook undo <name>

# Conversation & planning
.\target\debug\jean.exe chat "What editor do I prefer?"
.\target\debug\jean.exe chat --stream "Briefly introduce your streaming voice queue"
.\target\debug\jean.exe remind add --in 10m --message "Check build"
.\target\debug\jean.exe remind list
.\target\debug\jean.exe plan "Check git status and list top memory processes"
.\target\debug\jean.exe do "Check git status"

# History & audit
.\target\debug\jean.exe tasks
.\target\debug\jean.exe history search "git"
.\target\debug\jean.exe history rebuild
```

---

## Build & Test on Windows

Requires **Rust 1.90+**, **Visual Studio 2022 C++ Build Tools + Windows 10/11 SDK**, and **Python 3.12+** (with `PyQt6` for the desktop overlay and `uv` for isolated microphone capture).

Run from an x64 Visual Studio developer shell (or via `target\dev.cmd` which initializes `vcvars64.bat`):

```powershell
# Build core binaries
.\target\dev.cmd build --bin jean --bin jean-tray --bin jean-voice

# Run the entire Rust workspace test suite (unit + integration + live UIA fixture)
.\target\dev.cmd test --workspace --locked

# Check optional Sherpa voice feature
$env:DOCS_RS="1"; .\target\dev.cmd check -p jean-voice --features sherpa

# Run the Python desktop overlay & audio/trash/JARVIS regression suite
py -3 -m unittest -v tools/jean-desktop/test_desktop_regressions.py
```

---

## Further Documentation

- [Implementation Status](IMPLEMENTATION_STATUS.md) — current baseline and historical verification records
- [Architecture Overview](docs/architecture.md) — subsystem boundaries, storage schema, and budgets
- [Desktop Learning & Playbooks](docs/desktop-learning-plan.md) — known tasks, new task learning, and evaluation design
- [Security Model](docs/security.md) — local-first, policy, redaction, UIPI, and browser invariants
- [Decision Model](docs/decision-model.md) — shadow/active replacement-worker selection
## Desktop Companion & Voice Additions

- **Acoustic Voice Barge-In (`tools/jean-desktop/barge_in.py`, `wake-listener.ps1 -BargeIn`)**: Interrupts ongoing TTS speech when saying `"JEAN"` while suppressing speaker echo via Realtek/WASAPI endpoint peak metering (`audio_meter.py`) and reopening microphone capture cleanly.
- **Streaming Replies & Sentence-Queued TTS (`jean chat --stream`)**: Streams secret-redacted NDJSON deltas from configured OpenAI-compatible or Ollama backends into a cancellable sentence-by-sentence speech playback queue (`jean-desktop.py`).
- **Proactive Timers & Reminders (`jean remind add|list|cancel|due`)**: Persists due reminders in SQLite Schema v8 and surfaces toast/overlay notifications without duplicate firing.
- **Verified YouTube Handoff (`watch_url`)**: `desktop-request` / playback playbooks emit `watch_url: <url>` once real HTML5 video advancement is proven so the desktop overlay can offer "Keep watching".
- **Everyday Windows Controls & Consent-Gated Screen Summary (`tools/jean-desktop/windows_controls.py`)**: Local media-key transport, window list/focus/minimize/maximize/snap, secret-redacted clipboard summaries, and explicit-approval active-window context summaries (always gated even with YOLO on).
- **Interactive Settings & Safe `jean.toml` Editor (`desktop_panels.py`, `config_editor.py`)**: 4-tab `SettingsDialog` (`General`, `Voice & Audio`, `Safety & Tools`, `Memory & Playbooks`) with honest TTS engine status, allowlist & `jean.toml` round-trip editing, memory/playbook/skills (`Skills (N)` modal)/reminder actions, explicit `browser_goal_observation` YOLO guard, close-to-tray behavior, and `"Open J.E.A.N. Overlay"` in `apps/jean-tray`.

- [Goal & Vision](Goal%20-%20README.md) · [Implementation Guide](IMPLEMENTATION_GUIDE.md) · [Planning Index](PLANNING/README.md) · [Decision Benchmarks](tools/decision-bench/)
