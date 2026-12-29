![J.E.A.N. — Windows desktop companion for voice, memory and supervised tasks](docs/jean-banner.svg)

[Windows downloads](https://github.com/4Raisan/J.E.A.N./releases/tag/v0.1.0-beta.5) · [Release notes](RELEASES.md) · [Architecture](docs/architecture.md) · [Security](docs/security.md) · [Build from source](#build-from-source)

# J.E.A.N. — The AI Companion

J.E.A.N. is a Windows desktop assistant that takes requests by voice or text. It can inspect a workspace, run a saved workflow and check the result. A Rust supervisor manages permissions and records task outcomes. The desktop interface uses PyQt6.

> **Beta 5** is available as a Windows portable ZIP. The older Beta 3 installer predates schema 9. See the [Beta 5.1 upgrade and rollback guide](RELEASES.md#beta-51--safe-install-and-upgrade) before opening an existing profile.

## Try it on Windows

1. Download the [Beta 5 portable ZIP](https://github.com/4Raisan/J.E.A.N./releases/download/v0.1.0-beta.5/J.E.A.N.-0.1.0-beta.5-portable.zip), check its SHA256SUMS.txt on GitHub and extract the whole folder. Back up your database manually before running Beta 5.
2. Allow time for the launcher to check dependencies. Some packages and speech models download during setup.
3. Start **Open JEAN Desktop.cmd** and type **What time is it?** to try a local command. For a task, try **Show the top processes by CPU**.

On `main`, **Simple** keeps the ring and basic controls visible. Select **Pro** for workspace, model and task controls. Use **Talk** or **Shift + Caps Lock** for voice input. You can type while you configure a microphone or model.

## Memory changes on main

The combined Beta 6 and 6.1 work is available in source only. **Opening an older profile with this code upgrades it to schema 10.** Keep the backup and matching older executable. See [memory review and recovery](docs/architecture.md#learning-and-memory-review) and [evaluation results](tools/learning-bench/README.md). No new binary release accompanies these changes.

## What can I ask?

| Goal | Example | What to check |
| --- | --- | --- |
| Inspect the PC | “Show the top processes by CPU.” | Check the process names and resource readings. |
| Recall a fact | “Remember that my project uses Rust.” Then ask “What do you remember about Rust?” | Compare the answer with the saved fact. |
| Review memory | “Dream now.” Then “Show dream log.” | See how many tasks and episodes the last cycle scanned. |
| Reuse a workflow | “List playbooks.” | Inspect the saved steps before replaying them. |

## How a request becomes a task

![Task flow from request through routing, permission checks, tools, verification and reporting, with local memory for future tasks](docs/jean-architecture-status.svg)

A known task can reuse a playbook. A new task can use a direct tool, a bounded desktop or workspace operation, or a model-generated plan. Opening an application proves that it opened. Work inside that application needs its own evidence.

[Explore the 15 Rust packages and desktop bridge](docs/architecture.md) · [Review the decision benchmarks](tools/decision-bench/)

## Memory and permissions

J.E.A.N. stores task history, facts, notes and playbooks in SQLite under `%LOCALAPPDATA%\JEAN`. Set `JEAN_DATA_DIR` to use another data directory. Local dream cycles consolidate past activity. **Deep dream** sends selected memory context to the configured model, which may run remotely.

Review the approval setting before starting a task. **YOLO** automatically approves routine operations. The desktop still asks before sharing workspace files, observing desktop controls or accessing an unlisted browser origin. Read the [security notes](docs/security.md) before using sensitive data.

## Build from source

Use an x64 Visual Studio 2022 developer shell with C++ Build Tools, the Windows SDK, Rust 1.90 or newer and Python 3.12 or newer. Run these commands from the repository root.

```powershell
cargo build --locked --bin jean --bin jean-tray --bin jean-voice
.\target\debug\jean.exe --help
.\target\debug\jean.exe model status
& ".\Open JEAN Desktop.cmd"
```

The launcher checks the Python runtime and desktop dependencies. Configure a model for open-ended chat and planning. For optional native speech recognition, see the [voice asset guide](docs/voice-assets.md).

### Run checks

```powershell
cargo test --locked --workspace
py -3 -m unittest discover -s tools/jean-desktop -p "test_desktop_regressions.py"
```

The Python suite needs the desktop dependencies, including PyQt6. Some integration tests open browser or desktop fixtures. Use a test environment where those windows can run.

## Project guides

- [Release history and known issues](RELEASES.md)
- [Architecture, CLI examples and source map](docs/architecture.md)
- [Desktop automation](docs/desktop-control-plan.md) and [learning design](docs/desktop-learning-plan.md)
- [Decision model](docs/decision-model.md) and [security boundaries](docs/security.md)
- [Implementation history](IMPLEMENTATION_STATUS.md), [engineering guide](IMPLEMENTATION_GUIDE.md) and [planning index](PLANNING/README.md)
- [Project vision](Goal%20-%20README.md)
