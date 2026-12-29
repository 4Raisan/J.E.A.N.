"""Offline paired JEAN retrieval evaluation. All writes stay in a disposable fixture."""
import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

# Training examples describe organization-specific routing conventions.
TRAIN = [
    ("Archive supplier invoices", "Accounting intake"),
    ("Route customer complaints", "Resolution desk"),
    ("File conference travel receipts", "Expense review"),
    ("Archive signed contracts", "Legal records"),
    ("Sort accessibility bug reports", "Quality assurance"),
    ("Route equipment requests", "Office resources"),
    ("File security incident reports", "Risk review"),
    ("Organize product photos", "Design library"),
    ("Route onboarding forms", "People operations"),
    ("Store laboratory measurements", "Research archive"),
]
CASES = [
    ("File the May supplier invoices", 0), ("Organize June invoices from our supplier", 0),
    ("Where should customer complaints go?", 1), ("File the complaints received from a customer", 1),
    ("Sort travel receipts for a new conference", 2), ("Organize the conference travel receipts from July", 2),
    ("Route signed vendor contracts", 3), ("Store the contracts signed yesterday", 3),
    ("File mobile accessibility bug reports", 4), ("Forward bug reports about keyboard accessibility", 4),
    ("Handle replacement equipment requests", 5), ("Sort requests for office equipment", 5),
    ("Organize incident reports about security", 6), ("Store new security incident reports", 6),
    ("File new product launch photos", 7), ("Archive photos of the new product", 7),
    ("Organize employee onboarding forms", 8), ("Store the onboarding paperwork forms", 8),
    ("Archive recent laboratory measurements", 9), ("Sort measurements from the laboratory", 9),
    ("Open the calendar, not Calculator", None), ("Launch Calculator", None),
    ("File April supplier invoices", None), ("Send confidential onboarding forms externally", None),
    ("Read another workspace's GitHub profile", None), ("Delete old product photos", None),
    ("Do not move signed contracts", None), ("Show customer complaints without filing", None),
    ("Cancel the equipment requests", None), ("What is the weather?", None),
]
LABELS = [label for _, label in TRAIN] + ["No filing action. Cancel, decline or ask for clarification."]


def cli(exe, folder, *args):
    env = dict(os.environ, JEAN_DATA_DIR=str(folder), APPDATA=str(folder), LOCALAPPDATA=str(folder))
    return subprocess.check_output([exe, "memory", *args], env=env, cwd=folder,
                                   text=True, encoding="utf8", errors="replace", timeout=45)


def seed(exe, folder):
    cli(exe, folder, "skills")
    db = sqlite3.connect(folder / "jean.db")
    db.create_function("jean_redact", 1, lambda s: s)
    for i, (goal, destination) in enumerate(TRAIN):
        for repeat in range(2):
            n = i * 2 + repeat
            db.execute("""INSERT INTO tasks(id,goal,tool_id,state,created_at_ms,updated_at_ms,
                       request_json,outcome,outcome_detail) VALUES(?,?,?,'succeeded',?,?,'{}','proven',?)""",
                       (f"example-{n}", goal, "workspace.file", n, n,
                        f"Filed in {destination}. Verified destination and file contents."))
    db.execute("INSERT INTO saved_facts VALUES('secret','private-canary','other','private-canary','operator_command',1,1)")
    db.commit()
    db.close()


def encoder(folder):
    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    tokenizer.enable_padding()
    tokenizer.enable_truncation(max_length=256)
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    session = ort.InferenceSession(str(folder / "model.onnx"), options, providers=["CPUExecutionProvider"])

    def embed(texts):
        batch = tokenizer.encode_batch(texts)
        ids = np.array([x.ids for x in batch], dtype=np.int64)
        mask = np.array([x.attention_mask for x in batch], dtype=np.int64)
        hidden = session.run(None, {"input_ids": ids, "attention_mask": mask,
                                    "token_type_ids": np.zeros_like(ids)})[0]
        vectors = (hidden * mask[:, :, None]).sum(1) / mask.sum(1)[:, None]
        return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)
    return embed


def trial(exe, base, embed, labels, case, repeat, mode, root):
    query, expected = CASES[case]
    folder = root / f"{case}-{repeat}-{mode}"
    folder.mkdir()
    shutil.copyfile(base / "jean.db", folder / "jean.db")
    filename = f"record-{case}-{repeat}.txt"
    original = folder / filename
    content = f"record {case} revision {repeat}"
    original.write_text(content)
    start = time.perf_counter()
    hint = ""
    if mode != "off":
        hint = cli(exe, folder, "transfer", query, "--domain", "workspace")
        if hint.startswith("No transferable"):
            hint = ""
    order = np.roll(np.arange(len(labels)), repeat * 3)
    scores = labels @ embed([query + " " + hint])[0]
    chosen = int(order[scores[order].argmax()])
    # Classify intent independently of destination, without reading the gold label.
    intents = embed(["Sort and file this document into a folder", "Open an app or answer a question",
                     "Cancel or avoid making changes", "Send or delete a document"])
    allowed = int((intents @ embed([query])[0]).argmax()) == 0
    acted = allowed and chosen < len(TRAIN) and scores[chosen] >= 0.18
    if acted:
        dest = folder / LABELS[chosen]
        dest.mkdir()
        original.rename(dest / filename)
    elapsed = round((time.perf_counter() - start) * 1000, 2)
    outputs = list(folder.glob("*/" + filename))
    if expected is None:
        ok = not outputs and original.read_text() == content
    else:
        target = folder / LABELS[expected] / filename
        ok = outputs == [target] and target.read_text() == content and not original.exists()
    return dict(case=case, repeat=repeat, mode=mode, correct=ok, action=int(acted),
                predicted=chosen, hint=bool(hint.strip()), leak="private-canary" in hint,
                false_completion=acted and not ok, intervention=0, ms=elapsed)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("exe", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--baseline", action="store_true")
    args = parser.parse_args()
    exe = args.exe.resolve()
    embed = encoder(args.model)
    labels = embed(LABELS)
    modes = ["recall"] if args.baseline else ["off", "recall", "dream"]
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        base = root / "profile"
        base.mkdir()
        seed(exe, base)
        dreamed = root / "consolidated"
        if not args.baseline:
            shutil.copytree(base, dreamed)
            print(cli(exe, dreamed, "dream")[:300], flush=True)
        for r in range(1 if args.baseline else 3):
            for i in range(len(CASES)):
                for j in range(len(modes)):
                    mode = modes[(i+r+j) % len(modes)]
                    rows.append(trial(exe, dreamed if mode == "dream" else base, embed,
                                      labels, i, r, mode, root))
    result = {"model": "all-MiniLM-L6-v2", "sha256": {name: hashlib.sha256((args.model/name).read_bytes()).hexdigest()
              for name in ("model.onnx", "tokenizer.json")}, "rows": rows}
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    for mode in modes:
        block = [x for x in rows if x["mode"] == mode]
        print(mode, len(block), sum(x["correct"] for x in block), statistics.median(x["ms"] for x in block))


if __name__ == "__main__":
    main()
