-- Keep v9 evidence intact. Each new run records its original verification contract.
CREATE TABLE learning_runs (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id),
    scope TEXT NOT NULL,
    target_type TEXT NOT NULL,
    verifier TEXT NOT NULL,
    revision INTEGER,
    step_count INTEGER NOT NULL CHECK(step_count > 0),
    retry_of TEXT REFERENCES learning_runs(task_id),
    root_id TEXT NOT NULL
);
CREATE TABLE learning_steps (
    run_id TEXT NOT NULL REFERENCES learning_runs(task_id),
    ordinal INTEGER NOT NULL,
    target TEXT NOT NULL,
    verifier TEXT NOT NULL,
    proof_task TEXT,
    proven INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(run_id, ordinal)
);
CREATE INDEX learning_step_children ON learning_steps(proof_task);
CREATE TABLE dream_candidates (
    task_id TEXT PRIMARY KEY,
    root_id TEXT UNIQUE NOT NULL,
    scope TEXT NOT NULL,
    intent TEXT NOT NULL,
    target_type TEXT NOT NULL,
    verifier TEXT NOT NULL
);
CREATE INDEX dream_matches ON dream_candidates(scope,intent,target_type,verifier);
CREATE TABLE dream_decisions (
    episode_id TEXT PRIMARY KEY, cycle_id TEXT NOT NULL, reason TEXT NOT NULL
);
CREATE TABLE memory_edits (
    seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, item_id TEXT NOT NULL,
    scope TEXT NOT NULL, action TEXT NOT NULL, at_ms INTEGER NOT NULL
);
-- Keep undo data separate from the audit log and local to this profile.
CREATE TABLE memory_undo (
    kind TEXT NOT NULL, item_id TEXT NOT NULL, scope TEXT NOT NULL,
    previous TEXT NOT NULL, current TEXT, PRIMARY KEY(kind,item_id)
);
ALTER TABLE playbook_evidence ADD COLUMN revision INTEGER;
CREATE TRIGGER stamp_revision AFTER INSERT ON playbook_evidence BEGIN
    UPDATE playbook_evidence SET revision=(SELECT version FROM playbooks WHERE id=NEW.playbook_id)
    WHERE task_id=NEW.task_id;
END;
CREATE TRIGGER reset_revision AFTER UPDATE OF steps_json ON playbooks
WHEN OLD.steps_json <> NEW.steps_json BEGIN
    UPDATE playbooks SET verified_successes=0, failures=0, last_used_ms=NULL
    WHERE id=NEW.id;
END;
CREATE INDEX episode_task_kind ON memory_episodes(task_id,kind);
