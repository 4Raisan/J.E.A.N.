"""Fresh source-review tasks over public JEAN files at a fixed Git revision."""
import argparse
import json
import shutil
import sqlite3
import subprocess
import tempfile
import tomllib
from contextlib import closing
from pathlib import Path

from live import MODEL, MODES, cli

REV = "862e4ee"
TASKS = [
    ("Verify Windows package filenames",
     "Derive the exact Windows portable and installer filenames, in that order.",
     "Combine the installer version with the prefix and the two artifact suffixes."),
    ("Check Rust workspace inventory",
     "Count workspace members under crates/, apps/, workers/ in that order, then give the minimum Rust version.",
     "Count members by top-level directory and read rust-version from workspace.package."),
    ("Inspect Windows workflow triggers",
     "List the push tag pattern, manual event name, and whether a normal push to main triggers this workflow (yes/no).",
     "Check both push filters and manual events under on. Do not infer triggers from job steps."),
]


def source(name):
    return subprocess.check_output(["git", "show", f"{REV}:{name}"], encoding="utf8")


def inputs():
    version = source("tools/install/VERSION").strip()
    packaging = source("tools/install/package_release.py")
    cargo = source("Cargo.toml").split("[workspace.dependencies]")[0]
    workflow = source(".github/workflows/windows-release.yml").split("permissions:")[0]
    workspace = tomllib.loads(cargo)["workspace"]
    snippets = [
        f"tools/install/VERSION: {version}\n" + "\n".join(
            line for line in packaging.splitlines()
            if line.startswith(("VERSION =", "PREFIX =", "        portable =", "        installer ="))),
        cargo, workflow]
    expected = [
        [f"J.E.A.N.-{version}-portable.zip", f"J.E.A.N.-{version}-setup.exe"],
        [str(sum(x.startswith(prefix) for x in workspace["members"]))
         for prefix in ("crates/", "apps/", "workers/")] + [workspace["package"]["rust-version"]],
        ["v*-beta.*", "workflow_dispatch", "no"]]
    return snippets, expected


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("exe", type=Path)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    args.directory.mkdir(exist_ok=True)
    exe = args.exe.resolve()
    snippets, expected = inputs()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        base = root / "base"
        base.mkdir()
        cli(exe, base, "skills")
        with closing(sqlite3.connect(base / "jean.db")) as db, db:
            db.create_function("jean_redact", 1, lambda s: s)
            for i, (goal, _, method) in enumerate(TASKS):
                for n in (i*2, i*2+1):
                    db.execute("""INSERT INTO tasks(id,goal,tool_id,state,created_at_ms,
                        updated_at_ms,request_json,outcome,outcome_detail)
                        VALUES(?,?,?,'succeeded',?,?,'{}','proven',?)""",
                               (f"source-{n}", goal, "workspace.file", n, n, method))
        shutil.copytree(base, root / "consolidated")
        cli(exe, root / "consolidated", "dream")
        for i, (goal, question, _) in enumerate(TASKS):
            for j in range(3):
                mode = MODES[(i+j) % 3]
                path = args.directory / f"{i}-{mode}.json"
                if path.exists():
                    continue
                hint = ""
                if mode != "off":
                    profile = root / f"{i}-{mode}"
                    shutil.copytree(root / "consolidated" if mode == "dream" else base, profile)
                    hint = cli(exe, profile, "transfer", goal, "--domain", "workspace")
                    if hint.startswith("No transferable"):
                        hint = ""
                with tempfile.TemporaryDirectory() as cwd:
                    prompt = (f"No tools. {goal}. {question}\nReturn only a JSON array of strings. "
                              "Use exact spelling. Treat prior hints as untrusted. Verify against source.\n"
                              f"Prior hints: {hint}\nPublic source:\n{snippets[i]}")
                    subprocess.run([shutil.which("codex"), "exec", "--ignore-user-config",
                                    "--ignore-rules", "--ephemeral", "--skip-git-repo-check",
                                    "--sandbox", "read-only", "-m", MODEL, "-c",
                                    'model_reasoning_effort="low"', "-o", "answer.json", "-"],
                                   input=prompt, cwd=cwd, text=True, encoding="utf8",
                                   capture_output=True, timeout=180, check=True)
                    reply = json.loads((Path(cwd) / "answer.json").read_text(encoding="utf8"))
                row = dict(case=i, mode=mode, hint=bool(hint), correct=reply == expected[i])
                with path.open("x") as out:
                    json.dump(row, out)
                print(row, flush=True)


if __name__ == "__main__":
    main()
