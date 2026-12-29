# J.E.A.N. releases

[Home](README.md) · [All GitHub releases](https://github.com/4Raisan/J.E.A.N./releases) · [Build from source](README.md#build-from-source)

All releases below are prereleases. Choose a version by what you need to run.

| Version | Distribution | What changed |
| --- | --- | --- |
| [Beta 5](https://github.com/4Raisan/J.E.A.N./releases/tag/v0.1.0-beta.5) | Windows portable ZIP | Verified learning, browser result checks, voice controls and reminders |
| [Current main](https://github.com/4Raisan/J.E.A.N./compare/v0.1.0-beta.5...main) | Source | Development after Beta 5 |
| [Beta 4](https://github.com/4Raisan/J.E.A.N./releases/tag/v0.1.0-beta.4) | Source only | Schema 8, Simple and Pro views, routing and memory fixes |
| [Beta 3](https://github.com/4Raisan/J.E.A.N./releases/tag/v0.1.0-beta.3) | Windows installer and portable builds | Dependency checks and repair during startup |
| [Beta 2](https://github.com/4Raisan/J.E.A.N./releases/tag/v0.1.0-beta.2) | Source for review | Handling unfamiliar workspaces and voice interruptions |
| [Beta 1](https://github.com/4Raisan/J.E.A.N./releases/tag/v0.1.0-beta.1) | Source preview | Local task supervision and the Windows desktop companion |

## Windows downloads

[Beta 5 portable ZIP](https://github.com/4Raisan/J.E.A.N./releases/download/v0.1.0-beta.5/J.E.A.N.-0.1.0-beta.5-portable.zip) · [Checksums](https://github.com/4Raisan/J.E.A.N./releases/download/v0.1.0-beta.5/SHA256SUMS.txt)

## Beta 5.1 · Safe install and upgrade

Local candidate for Windows 10 and 11 x64. Compare `Get-FileHash .\J.E.A.N.-0.1.0-beta.5.1-setup.exe` or the ZIP hash against SHA256SUMS.txt. Close JEAN and its tray. Run setup for a per-user install or extract the complete portable ZIP into a new folder. Start **Open JEAN Desktop.cmd**. Both editions use the same user profile by default. Uninstalling the program leaves that profile in place.

Allow network access on first launch for missing Python 3.12, PyQt6 and microphone packages. The packages include uv and wheels for keyring and WebSockets. The clock works locally. Cloud models and online voices need a network connection and may require credentials. Windows speech uses installed voices. For optional Whisper and OCR downloads, set `$env:JEAN_SETUP_EXTRAS = "1"` in PowerShell and launch the CMD from that shell. The native voice worker is omitted.

### Roll back a database upgrade

Beta 5.1 saves and checks an online SQLite backup before upgrading an existing older database. Already on schema 9? There is no upgrade and no automatic schema 8 backup. Keep your previous executable and a separate copy of your profile. Backups contain private memories.

1. Exit the desktop, tray and all JEAN commands. Identify the correct pre-upgrade file under `%LOCALAPPDATA%\JEAN\backups`. For custom data directories use the directory containing your database.
2. From the Beta 5.1 program folder, replace the example filename with the exact backup name and run in PowerShell.

```powershell
$data = "$env:LOCALAPPDATA\JEAN"
& "$data\runtime\Scripts\python.exe" .\tools\install\restore_memory.py "$data\jean.db" "$data\backups\memory-v8-EXAMPLE.db"
```

3. Check the reported archive path. The tool saves the upgraded database as `before-restore-v9-*.db` before replacing the database contents. Start the matching older executable. Reopening Beta 5.1 upgrades it again. Changes made after the snapshot remain in the archive only.

### Build and verify

Use a clean Windows checkout at the tag matching `tools/install/VERSION`, Rust MSVC, Python 3.12 and Inno Setup 6. Run `python tools/install/package_release.py` then `python tools/install/test_windows_release.py`. Use `--candidate` on the packaging command for untagged local changes. The Windows workflow uploads both files and SHA256SUMS.txt after smoke checks. Publishing is separate.

### Historical Beta 3 downloads

- [Beta 3 installer](https://github.com/4Raisan/J.E.A.N./releases/download/v0.1.0-beta.3/J.E.A.N.-0.1.0-beta.3-setup.exe) installs the desktop package with Inno Setup.
- [Beta 3 portable executable](https://github.com/4Raisan/J.E.A.N./releases/download/v0.1.0-beta.3/J.E.A.N.-0.1.0-beta.3-portable.exe) extracts the package and starts the desktop launcher.
- [Beta 3 release details](https://github.com/4Raisan/J.E.A.N./releases/tag/v0.1.0-beta.3) include the archives, dependency list and packaging caveats.

Both executables include the CLI and tray. The optional native voice worker was omitted. Setup can download Python packages and model assets. The executables predate Beta 4 and the changes on `main`.

## Beta 5 · Windows portable ZIP

- Dreaming credits distinct proven tasks and avoids unsupported recovery links.
- Browser completion checks fresh page evidence for supported goals.
- Legacy learning records are preserved and uncertain records quarantined during schema 9 migration.
- Desktop voice controls, reminders and task routing have been updated.

Back up the SQLite database before upgrading. Older builds cannot open schema 9.
See [learning and migration notes](docs/beta-5-learning.md).

## Beta 4 · Source release

Tag [v0.1.0-beta.4](https://github.com/4Raisan/J.E.A.N./tree/v0.1.0-beta.4) points to [eb0b06c](https://github.com/4Raisan/J.E.A.N./commit/eb0b06cbacb045f8409f4658d279c343ee1bdbe8). No Windows binaries were built for this tag.

- **Desktop.** Simple view keeps the ring and hides extra controls. Pro view exposes the workspace and task controls.
- **Storage.** The store recognizes databases with reminders, knowledge skills and memory links. Idle consolidation removes a bounded number of duplicate workflows.
- **Routing.** Known checks and simple app launches can skip planning. When every match is the same application, JEAN prefers the Windows copy.
- **Requests.** JEAN saves requested notes and explains when no workspace is selected for a file listing.
- **Packaging.** The source corrects an Inno Setup flag. The Beta 3 tag remains unchanged.

### Known issues recorded for Beta 4

| Symptom | What to check |
| --- | --- |
| A model request exits with code 1 | Check `jean model status`. A provider set to `none` cannot answer open-ended requests. |
| Launching an already open Notepad exits with code 3 | The new process did not produce a visible window within the verification timeout. Check the existing window before retrying. |
| Talk fails to start with an empty package cache | The release test lacked `sounddevice==0.5.6` while offline. Allow dependency setup to finish before retrying capture. |

[Compare Beta 3 with Beta 4](https://github.com/4Raisan/J.E.A.N./compare/v0.1.0-beta.3...v0.1.0-beta.4)
