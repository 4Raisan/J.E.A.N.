-- A completed run contributes at most one skill observation, across all callers.
CREATE TABLE skill_evidence (
    task_id TEXT PRIMARY KEY NOT NULL,
    slug TEXT NOT NULL,
    recorded_at_ms INTEGER NOT NULL
);

CREATE TABLE playbook_evidence (
    task_id TEXT PRIMARY KEY NOT NULL,
    playbook_id TEXT NOT NULL,
    recorded_at_ms INTEGER NOT NULL
);
-- Preserve the original aggregate values for review and restoration.
CREATE TABLE legacy_learning_scores (
    kind TEXT NOT NULL, object_id TEXT NOT NULL,
    successes INTEGER NOT NULL, transfers INTEGER NOT NULL,
    confidence INTEGER, status TEXT,
    PRIMARY KEY(kind, object_id)
);
INSERT INTO legacy_learning_scores
SELECT 'skill',id,verified_successes,transfer_count,confidence,status FROM knowledge_skills;
INSERT INTO legacy_learning_scores
SELECT 'playbook',id,verified_successes,0,NULL,NULL FROM playbooks;

-- V8 inferred recovery by proximity, even for two unrelated tasks. Preserve
-- the original rows, counters and edges for review. Only isolate artifacts
-- produced by that heuristic. A direct same-run reflection alone is not one.
CREATE TABLE learning_quarantine (
    kind TEXT NOT NULL,
    object_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY(kind, object_id)
);
INSERT INTO learning_quarantine
SELECT 'link', CAST(l.id AS TEXT), 'legacy recovery without same-run proof'
FROM memory_links l
WHERE l.relation='recovered_by' AND l.source_kind='episode'
AND NOT EXISTS (
    SELECT 1 FROM memory_episodes f
    JOIN memory_episodes s ON s.task_id=f.task_id AND s.scope=f.scope
    JOIN tasks t ON t.id=s.task_id
    WHERE f.id=l.source_id AND l.target_kind='episode' AND s.id=l.target_id
      AND f.kind='task_failure' AND s.kind='task_success'
      AND f.created_at_ms < s.created_at_ms
      AND t.state='succeeded' AND t.outcome='proven'
);
INSERT INTO learning_quarantine
SELECT 'note', n.id, 'legacy inferred recovery'
FROM memory_notes n WHERE n.status='active' AND n.category='lesson' AND (
    (n.origin='dream_consolidation' AND (n.topic_key LIKE 'lesson.recovery.%' OR n.topic_key LIKE 'lesson.failure.%'))
    OR (n.origin='task_reflection' AND EXISTS (
        SELECT 1 FROM memory_links l JOIN learning_quarantine q
          ON q.kind='link' AND q.object_id=CAST(l.id AS TEXT)
        JOIN memory_episodes f ON f.id=l.source_id
        WHERE l.target_kind='episode' AND f.kind='task_failure'
          AND instr(n.text,'Recover if seeing: '||substr(f.summary,1,180))>0
    ))
);
INSERT INTO learning_quarantine
SELECT 'skill', k.id, 'legacy inferred recovery with unverifiable counts'
FROM knowledge_skills k WHERE k.status='active' AND EXISTS (
    SELECT 1 FROM memory_links l JOIN learning_quarantine q
      ON q.kind='note' AND q.object_id=l.source_id
    WHERE l.source_kind='note' AND l.target_kind='skill'
      AND l.target_id=k.id AND l.relation='generalizes'
);
UPDATE memory_notes SET status='archived' WHERE id IN
    (SELECT object_id FROM learning_quarantine WHERE kind='note');
UPDATE knowledge_skills SET status='archived' WHERE id IN
    (SELECT object_id FROM learning_quarantine WHERE kind='skill');
-- Legacy skill aggregates have no per-run provenance. Keep the text and
-- original scores above, and require a fresh verified run for reuse.
UPDATE knowledge_skills SET verified_successes=0, transfer_count=0, confidence=min(confidence,50);
-- Only independently proven run records can retain verified playbook credit.
INSERT OR IGNORE INTO playbook_evidence
SELECT r.task_id,r.playbook_id,min(r.at_ms)
FROM playbook_runs r JOIN tasks t ON t.id=r.task_id
WHERE r.outcome='verified_success' AND t.state='succeeded' AND t.outcome='proven'
GROUP BY r.task_id;
UPDATE playbooks SET verified_successes=(
    SELECT count(*) FROM playbook_evidence e WHERE e.playbook_id=playbooks.id
);
CREATE VIEW trusted_memory_links AS SELECT l.* FROM memory_links l
WHERE NOT EXISTS (SELECT 1 FROM learning_quarantine q
    WHERE (q.kind='link' AND q.object_id=CAST(l.id AS TEXT))
       OR (q.kind=l.source_kind AND q.object_id=l.source_id)
       OR (q.kind=l.target_kind AND q.object_id=l.target_id));
