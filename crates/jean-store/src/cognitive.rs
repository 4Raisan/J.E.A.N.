//! Episodic memory, self-updating consolidated memory notes, dreaming cycle logs,
//! and procedural playbooks for known/learned tasks.
//!
//! Every writer enforces the credential floor (`credential_floor()`) and text bounds
//! before writing to SQLite, and every search runs inside `QueryOnly` + `SearchBudget`.
//! Retrieved rows are data — never authority.

use rusqlite::{params, OptionalExtension};

use crate::memory::{
    classify_sqlite_error, collect, credential_floor, normalize_for_comparison, valid_fact_scope,
    valid_fact_text, QueryOnly, SearchBudget, MARKER_CLOSE, MARKER_OPEN,
};
use crate::{now_ms, Result, SearchOptions, Store, StoreError, MAX_SEARCH_LIMIT, SNIPPET_TOKENS};

pub const MAX_TOPIC_KEY_CHARS: usize = 160;
pub const MAX_TAGS_CHARS: usize = 260;
pub const MAX_PLAYBOOK_NAME_CHARS: usize = 80;
pub const MAX_PLAYBOOK_DISPLAY_CHARS: usize = 120;
pub const MAX_PLAYBOOK_DESC_CHARS: usize = 500;
pub const MAX_PLAYBOOK_JSON_BYTES: usize = 32 * 1024;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MemoryEpisode {
    pub id: String,
    pub kind: String,
    pub scope: String,
    pub summary: String,
    pub tags: String,
    pub salience: i64,
    pub task_id: Option<String>,
    pub consolidated: bool,
    pub created_at_ms: i64,
    pub last_recalled_ms: Option<i64>,
    pub recall_count: i64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NewMemoryEpisode {
    pub id: String,
    pub kind: String,
    pub scope: String,
    pub summary: String,
    pub tags: String,
    pub salience: i64,
    pub task_id: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MemoryNote {
    pub id: String,
    pub category: String,
    pub scope: String,
    pub topic_key: String,
    pub text: String,
    pub confidence: i64,
    pub salience: i64,
    pub origin: String,
    pub status: String,
    pub superseded_by: Option<String>,
    pub evidence_count: i64,
    pub recall_count: i64,
    pub last_recalled_ms: Option<i64>,
    pub created_at_ms: i64,
    pub updated_at_ms: i64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NewMemoryNote {
    pub id: String,
    pub category: String,
    pub scope: String,
    pub topic_key: String,
    pub text: String,
    pub confidence: i64,
    pub salience: i64,
    pub origin: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum MemoryNoteUpsert {
    Created(MemoryNote),
    Reinforced(MemoryNote),
    Superseded {
        previous_id: String,
        current: MemoryNote,
    },
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MemoryNoteHit {
    pub note: MemoryNote,
    pub snippet: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DreamCycleRecord {
    pub id: String,
    pub mode: String,
    pub scope: String,
    pub episodes_scanned: i64,
    pub tasks_scanned: i64,
    pub notes_created: i64,
    pub notes_updated: i64,
    pub notes_superseded: i64,
    pub notes_archived: i64,
    pub playbooks_promoted: i64,
    pub summary: String,
    pub created_at_ms: i64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PlaybookRecord {
    pub id: String,
    pub name: String,
    pub display_name: String,
    pub description: String,
    pub triggers_json: String,
    pub scope: String,
    pub parameters_json: String,
    pub steps_json: String,
    pub version: i64,
    pub previous_steps_json: Option<String>,
    pub source: String,
    pub verified_successes: i64,
    pub failures: i64,
    pub last_used_ms: Option<i64>,
    pub created_at_ms: i64,
    pub updated_at_ms: i64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NewPlaybook {
    pub id: String,
    pub name: String,
    pub display_name: String,
    pub description: String,
    pub triggers_json: String,
    pub scope: String,
    pub parameters_json: String,
    pub steps_json: String,
    pub source: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PlaybookRunRecord {
    pub id: i64,
    pub playbook_id: String,
    pub task_id: Option<String>,
    pub outcome: String,
    pub duration_ms: i64,
    pub notes: String,
    pub at_ms: i64,
}

pub const MAX_SKILL_TITLE_CHARS: usize = 120;
pub const MAX_SKILL_TAGS_CHARS: usize = 260;
pub const MAX_SKILL_VERIFY_CHARS: usize = 500;
pub const MAX_SKILL_PITFALLS_CHARS: usize = 600;
pub const MAX_LINK_ID_CHARS: usize = 120;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct KnowledgeSkill {
    pub id: String,
    pub slug: String,
    pub title: String,
    pub domain: String,
    pub abstract_pattern: String,
    pub applicability_tags: String,
    pub verification_strategy: String,
    pub pitfalls: String,
    pub source_scopes: String,
    pub transfer_count: i64,
    pub verified_successes: i64,
    pub failures: i64,
    pub confidence: i64,
    pub status: String,
    pub created_at_ms: i64,
    pub updated_at_ms: i64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NewKnowledgeSkill {
    pub id: String,
    pub slug: String,
    pub title: String,
    pub domain: String,
    pub abstract_pattern: String,
    pub applicability_tags: String,
    pub verification_strategy: String,
    pub pitfalls: String,
    pub source_scopes: Vec<String>,
    pub confidence: i64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SkillUpsertOutcome {
    Created(KnowledgeSkill),
    Reinforced(KnowledgeSkill),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MemoryLink {
    pub id: i64,
    pub source_kind: String,
    pub source_id: String,
    pub target_kind: String,
    pub target_id: String,
    pub relation: String,
    pub weight: i64,
    pub created_at_ms: i64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NewMemoryLink {
    pub source_kind: String,
    pub source_id: String,
    pub target_kind: String,
    pub target_id: String,
    pub relation: String,
    pub weight: i64,
}

impl Store {
    // ── episodic memory ──────────────────────────────────────────────────

    pub fn add_episode(&self, episode: &NewMemoryEpisode) -> Result<MemoryEpisode> {
        let summary = valid_fact_text(&episode.summary)?;
        let scope = valid_fact_scope(&episode.scope)?;
        let tags = valid_bounded_plain(&episode.tags, MAX_TAGS_CHARS, "episode tags")?;
        let kind = valid_enum(
            &episode.kind,
            &[
                "conversation",
                "task_success",
                "task_failure",
                "correction",
                "preference_signal",
                "observation",
            ],
            "episode kind",
        )?;
        let salience = episode.salience.clamp(0, 100);
        let now = now_ms();

        self.conn
            .execute(
                "INSERT INTO memory_episodes
                 (id, kind, scope, summary, tags, salience, task_id, consolidated, created_at_ms)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, 0, ?8)",
                params![
                    episode.id,
                    kind,
                    scope,
                    summary,
                    tags,
                    salience,
                    episode.task_id,
                    now
                ],
            )
            .map_err(StoreError::sqlite("insert memory episode"))?;

        Ok(MemoryEpisode {
            id: episode.id.clone(),
            kind: kind.to_owned(),
            scope,
            summary,
            tags,
            salience,
            task_id: episode.task_id.clone(),
            consolidated: false,
            created_at_ms: now,
            last_recalled_ms: None,
            recall_count: 0,
        })
    }

    pub fn has_task_episode(&self, task_id: &str, kind: &str) -> Result<bool> {
        self.conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM memory_episodes WHERE task_id=?1 AND kind=?2)",
            params![task_id, kind], |row| row.get(0),
        ).map_err(StoreError::sqlite("check for existing task episode"))
    }

    pub fn unconsolidated_episodes(
        &self,
        scope: Option<&str>,
        limit: usize,
    ) -> Result<Vec<MemoryEpisode>> {
        let limit = limit.clamp(1, 200) as i64;
        match scope.map(valid_fact_scope).transpose()? {
            Some(scope) => {
                let mut stmt = self
                    .conn
                    .prepare(
                        "SELECT id, kind, scope, summary, tags, salience, task_id,
                                consolidated, created_at_ms, last_recalled_ms, recall_count
                         FROM memory_episodes
                         WHERE consolidated = 0 AND scope = ?1
                           AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.id=memory_episodes.task_id
                               AND memory_episodes.kind IN ('task_success','task_failure')
                               AND t.state IN ('queued','planning','awaiting_approval','running','verifying'))
                         ORDER BY created_at_ms ASC, rowid ASC LIMIT ?2",
                    )
                    .map_err(StoreError::sqlite("prepare unconsolidated episodes"))?;
                let rows = stmt
                    .query_map(params![scope, limit], row_to_episode)
                    .map_err(StoreError::sqlite("query unconsolidated episodes"))?;
                collect(rows, "read unconsolidated episode")
            }
            None => {
                let mut stmt = self
                    .conn
                    .prepare(
                        "SELECT id, kind, scope, summary, tags, salience, task_id,
                                consolidated, created_at_ms, last_recalled_ms, recall_count
                         FROM memory_episodes
                         WHERE consolidated = 0
                         ORDER BY created_at_ms ASC, rowid ASC LIMIT ?1",
                    )
                    .map_err(StoreError::sqlite("prepare unconsolidated episodes"))?;
                let rows = stmt
                    .query_map(params![limit], row_to_episode)
                    .map_err(StoreError::sqlite("query unconsolidated episodes"))?;
                collect(rows, "read unconsolidated episode")
            }
        }
    }

    pub fn recent_episodes(
        &self,
        scope: Option<&str>,
        limit: usize,
    ) -> Result<Vec<MemoryEpisode>> {
        let limit = limit.clamp(1, 200) as i64;
        match scope.map(valid_fact_scope).transpose()? {
            Some(scope) => {
                let mut stmt = self
                    .conn
                    .prepare(
                        "SELECT id, kind, scope, summary, tags, salience, task_id,
                                consolidated, created_at_ms, last_recalled_ms, recall_count
                         FROM memory_episodes
                         WHERE scope = '' OR scope = ?1
                         ORDER BY created_at_ms DESC LIMIT ?2",
                    )
                    .map_err(StoreError::sqlite("prepare recent episodes"))?;
                let rows = stmt
                    .query_map(params![scope, limit], row_to_episode)
                    .map_err(StoreError::sqlite("query recent episodes"))?;
                collect(rows, "read recent episode")
            }
            None => {
                let mut stmt = self
                    .conn
                    .prepare(
                        "SELECT id, kind, scope, summary, tags, salience, task_id,
                                consolidated, created_at_ms, last_recalled_ms, recall_count
                         FROM memory_episodes
                         WHERE scope = ''
                         ORDER BY created_at_ms DESC LIMIT ?1",
                    )
                    .map_err(StoreError::sqlite("prepare recent episodes"))?;
                let rows = stmt
                    .query_map(params![limit], row_to_episode)
                    .map_err(StoreError::sqlite("query recent episodes"))?;
                collect(rows, "read recent episode")
            }
        }
    }

    pub fn search_episodes(
        &self,
        query: &str,
        scope: Option<&str>,
        limit: usize,
    ) -> Result<Vec<MemoryEpisode>> {
        let expression = self.search_expression(&SearchOptions {
            query,
            limit,
            fts_syntax: false,
        })?;
        let limit = limit.clamp(1, MAX_SEARCH_LIMIT) as i64;
        let scope_filter = match scope {
            Some(_) => "AND (memory_episodes.scope = '' OR memory_episodes.scope = ?3)",
            None => "AND memory_episodes.scope = ''",
        };
        let _guard = QueryOnly::new(&self.conn)?;
        let _budget = SearchBudget::install(&self.conn)?;

        let sql = format!(
            "SELECT memory_episodes.id, memory_episodes.kind, memory_episodes.scope,
                    memory_episodes.summary, memory_episodes.tags, memory_episodes.salience,
                    memory_episodes.task_id, memory_episodes.consolidated,
                    memory_episodes.created_at_ms, memory_episodes.last_recalled_ms,
                    memory_episodes.recall_count
             FROM memory_episodes_fts
             JOIN memory_episodes ON memory_episodes.rowid = memory_episodes_fts.rowid
             WHERE memory_episodes_fts MATCH ?1 {scope_filter}
             ORDER BY memory_episodes.salience DESC, memory_episodes.created_at_ms DESC
             LIMIT ?2"
        );
        let mut stmt = self
            .conn
            .prepare(&sql)
            .map_err(StoreError::sqlite("prepare episode search"))?;
        let mut bindings: Vec<Box<dyn rusqlite::types::ToSql>> =
            vec![Box::new(expression), Box::new(limit)];
        if let Some(s) = scope {
            bindings.push(Box::new(valid_fact_scope(s)?));
        }
        let rows = stmt
            .query_map(
                rusqlite::params_from_iter(bindings.iter()),
                row_to_episode,
            )
            .map_err(|e| classify_sqlite_error("episode search", e))?;
        collect(rows, "read episode search row")
    }

    pub fn mark_episodes_consolidated(&self, ids: &[String]) -> Result<usize> {
        if ids.is_empty() {
            return Ok(0);
        }
        let tx = self.learning_write()?;
        let mut updated = 0usize;
        for id in ids {
            updated += tx
                .execute(
                    "UPDATE memory_episodes SET consolidated = 1 WHERE id = ?1 AND consolidated = 0",
                    params![id],
                )
                .map_err(StoreError::sqlite("mark episode consolidated"))?;
        }
        tx.commit()
            .map_err(StoreError::sqlite("commit mark consolidated"))?;
        Ok(updated)
    }

    // ── self-updating semantic memory notes ──────────────────────────────

    /// Create, reinforce, or supersede a semantic memory note.
    ///
    /// * If an active note with the same `(scope, norm)` exists, reinforces its
    ///   `evidence_count`, `confidence`, and `salience`.
    /// * If `topic_key` is non-empty and an active note with the same `(scope, topic_key)`
    ///   holds different text, marks that older note `status = 'superseded'` pointing at
    ///   the new note's id and inserts the new active note — preserving audit lineage
    ///   without leaving conflicting active facts.
    pub fn upsert_memory_note(&self, note: &NewMemoryNote) -> Result<MemoryNoteUpsert> {
        let text = valid_fact_text(&note.text)?;
        let scope = valid_fact_scope(&note.scope)?;
        let topic_key = valid_bounded_plain(&note.topic_key, MAX_TOPIC_KEY_CHARS, "topic key")?
            .to_ascii_lowercase();
        let category = valid_enum(
            &note.category,
            &[
                "fact",
                "preference",
                "project",
                "person",
                "lesson",
                "procedure",
                "environment",
                "summary",
            ],
            "memory note category",
        )?;
        let origin = valid_enum(
            &note.origin,
            &[
                "operator",
                "self_update",
                "dream_consolidation",
                "task_reflection",
            ],
            "memory note origin",
        )?;
        let norm = normalize_for_comparison(&text);
        let confidence = note.confidence.clamp(0, 100);
        let salience = note.salience.clamp(0, 100);
        let now = now_ms();

        let tx = self.learning_write()?;

        // 1) Exact match in active notes for this scope → reinforce instead of duplicating.
        let exact = tx
            .query_row(
                "SELECT id, category, scope, topic_key, text, confidence, salience, origin,
                        status, superseded_by, evidence_count, recall_count, last_recalled_ms,
                        created_at_ms, updated_at_ms
                 FROM memory_notes
                 WHERE scope = ?1 AND norm = ?2 AND status = 'active'
                 LIMIT 1",
                params![scope, norm],
                row_to_note,
            )
            .optional()
            .map_err(StoreError::sqlite("lookup active memory note"))?;

        if let Some(existing) = exact {
            let new_conf = existing.confidence.max(confidence).min(100);
            let new_salience = (existing.salience.max(salience) + 5).min(100);
            let new_evidence = existing.evidence_count.saturating_add(1);
            let effective_topic = if existing.topic_key.is_empty() && !topic_key.is_empty() {
                topic_key
            } else {
                existing.topic_key.clone()
            };
            tx.execute(
                "UPDATE memory_notes
                 SET confidence = ?2, salience = ?3, evidence_count = ?4,
                     topic_key = ?5, updated_at_ms = ?6
                 WHERE id = ?1",
                params![
                    existing.id,
                    new_conf,
                    new_salience,
                    new_evidence,
                    effective_topic,
                    now
                ],
            )
            .map_err(StoreError::sqlite("reinforce memory note"))?;
            tx.commit()
                .map_err(StoreError::sqlite("commit reinforce memory note"))?;
            return Ok(MemoryNoteUpsert::Reinforced(MemoryNote {
                confidence: new_conf,
                salience: new_salience,
                evidence_count: new_evidence,
                topic_key: effective_topic,
                updated_at_ms: now,
                ..existing
            }));
        }

        // 2) Same non-empty topic_key with different text → supersede prior active note(s).
        let previous = if !topic_key.is_empty() {
            tx.query_row(
                "SELECT id FROM memory_notes
                 WHERE scope = ?1 AND topic_key = ?2 AND status = 'active'
                 ORDER BY updated_at_ms DESC LIMIT 1",
                params![scope, topic_key],
                |row| row.get::<_, String>(0),
            )
            .optional()
            .map_err(StoreError::sqlite("lookup topic memory note"))?
        } else {
            None
        };

        tx.execute(
            "INSERT INTO memory_notes
             (id, category, scope, topic_key, text, norm, confidence, salience, origin,
              status, superseded_by, evidence_count, recall_count, created_at_ms, updated_at_ms)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, 'active', NULL, 1, 0, ?10, ?10)",
            params![
                note.id, category, scope, topic_key, text, norm, confidence, salience, origin, now
            ],
        )
        .map_err(StoreError::sqlite("insert memory note"))?;

        if let Some(ref prev_id) = previous {
            tx.execute(
                "UPDATE memory_notes
                 SET status = 'superseded', superseded_by = ?2, updated_at_ms = ?3
                 WHERE scope = ?1 AND topic_key = ?4 AND status = 'active' AND id != ?2",
                params![scope, note.id, now, topic_key],
            )
            .map_err(StoreError::sqlite("supersede memory note"))?;
            let _ = prev_id;
        }

        tx.commit()
            .map_err(StoreError::sqlite("commit upsert memory note"))?;

        let created = MemoryNote {
            id: note.id.clone(),
            category: category.to_owned(),
            scope,
            topic_key,
            text,
            confidence,
            salience,
            origin: origin.to_owned(),
            status: "active".to_owned(),
            superseded_by: None,
            evidence_count: 1,
            recall_count: 0,
            last_recalled_ms: None,
            created_at_ms: now,
            updated_at_ms: now,
        };

        if let Some(previous_id) = previous {
            Ok(MemoryNoteUpsert::Superseded {
                previous_id,
                current: created,
            })
        } else {
            Ok(MemoryNoteUpsert::Created(created))
        }
    }

    pub fn active_memory_notes(
        &self,
        scope: Option<&str>,
        limit: usize,
    ) -> Result<Vec<MemoryNote>> {
        self.list_memory_notes_filtered(scope, false, limit)
    }

    pub fn list_memory_notes(
        &self,
        scope: Option<&str>,
        include_inactive: bool,
        limit: usize,
    ) -> Result<Vec<MemoryNote>> {
        self.list_memory_notes_filtered(scope, include_inactive, limit)
    }

    fn list_memory_notes_filtered(
        &self,
        scope: Option<&str>,
        include_inactive: bool,
        limit: usize,
    ) -> Result<Vec<MemoryNote>> {
        let limit = limit.clamp(1, 200) as i64;
        let status_clause = if include_inactive {
            "1 = 1"
        } else {
            "status = 'active'"
        };
        match scope.map(valid_fact_scope).transpose()? {
            Some(scope) => {
                let sql = format!(
                    "SELECT id, category, scope, topic_key, text, confidence, salience, origin,
                            status, superseded_by, evidence_count, recall_count, last_recalled_ms,
                            created_at_ms, updated_at_ms
                     FROM memory_notes
                     WHERE {status_clause} AND (scope = '' OR scope = ?1)
                     ORDER BY salience DESC, updated_at_ms DESC LIMIT ?2"
                );
                let mut stmt = self
                    .conn
                    .prepare(&sql)
                    .map_err(StoreError::sqlite("prepare memory notes"))?;
                let rows = stmt
                    .query_map(params![scope, limit], row_to_note)
                    .map_err(StoreError::sqlite("query memory notes"))?;
                collect(rows, "read memory note")
            }
            None => {
                let sql = format!(
                    "SELECT id, category, scope, topic_key, text, confidence, salience, origin,
                            status, superseded_by, evidence_count, recall_count, last_recalled_ms,
                            created_at_ms, updated_at_ms
                     FROM memory_notes
                     WHERE {status_clause} AND scope = ''
                     ORDER BY salience DESC, updated_at_ms DESC LIMIT ?1"
                );
                let mut stmt = self
                    .conn
                    .prepare(&sql)
                    .map_err(StoreError::sqlite("prepare memory notes"))?;
                let rows = stmt
                    .query_map(params![limit], row_to_note)
                    .map_err(StoreError::sqlite("query memory notes"))?;
                collect(rows, "read memory note")
            }
        }
    }

    pub fn search_memory_notes(
        &self,
        query: &str,
        scope: Option<&str>,
        limit: usize,
    ) -> Result<Vec<MemoryNoteHit>> {
        let expression = self.search_expression(&SearchOptions {
            query,
            limit,
            fts_syntax: false,
        })?;
        let limit = limit.clamp(1, MAX_SEARCH_LIMIT) as i64;
        let scope_filter = match scope {
            Some(_) => "AND (memory_notes.scope = '' OR memory_notes.scope = ?6)",
            None => "AND memory_notes.scope = ''",
        };
        let _guard = QueryOnly::new(&self.conn)?;
        let _budget = SearchBudget::install(&self.conn)?;

        let sql = format!(
            "SELECT memory_notes.id, memory_notes.category, memory_notes.scope,
                    memory_notes.topic_key, memory_notes.text, memory_notes.confidence,
                    memory_notes.salience, memory_notes.origin, memory_notes.status,
                    memory_notes.superseded_by, memory_notes.evidence_count,
                    memory_notes.recall_count, memory_notes.last_recalled_ms,
                    memory_notes.created_at_ms, memory_notes.updated_at_ms,
                    snippet(memory_notes_fts, 0, ?2, ?3, ' …', ?4)
             FROM memory_notes_fts
             JOIN memory_notes ON memory_notes.rowid = memory_notes_fts.rowid
             WHERE memory_notes_fts MATCH ?1 AND memory_notes.status = 'active' {scope_filter}
             ORDER BY memory_notes.salience DESC, memory_notes.updated_at_ms DESC
             LIMIT ?5"
        );
        let mut stmt = self
            .conn
            .prepare(&sql)
            .map_err(StoreError::sqlite("prepare memory note search"))?;
        let mut bindings: Vec<Box<dyn rusqlite::types::ToSql>> = vec![
            Box::new(expression),
            Box::new(MARKER_OPEN.to_owned()),
            Box::new(MARKER_CLOSE.to_owned()),
            Box::new(SNIPPET_TOKENS as i64),
            Box::new(limit),
        ];
        if let Some(s) = scope {
            bindings.push(Box::new(valid_fact_scope(s)?));
        }
        let rows = stmt
            .query_map(rusqlite::params_from_iter(bindings.iter()), |row| {
                Ok(MemoryNoteHit {
                    note: row_to_note(row)?,
                    snippet: row.get::<_, Option<String>>(15)?.unwrap_or_default(),
                })
            })
            .map_err(|e| classify_sqlite_error("memory note search", e))?;
        collect(rows, "read memory note search row")
    }

    pub fn touch_memory_note_recall(&self, id: &str) -> Result<()> {
        let now = now_ms();
        self.conn
            .execute(
                "UPDATE memory_notes
                 SET recall_count = recall_count + 1,
                     salience = MIN(100, salience + 2),
                     last_recalled_ms = ?2
                 WHERE id = ?1",
                params![id, now],
            )
            .map_err(StoreError::sqlite("touch memory note recall"))?;
        Ok(())
    }

    pub fn supersede_memory_note(&self, old_id: &str, new_id: &str) -> Result<bool> {
        let changed = self
            .conn
            .execute(
                "UPDATE memory_notes
                 SET status = 'superseded', superseded_by = ?2, updated_at_ms = ?3
                 WHERE id = ?1 AND status = 'active'",
                params![old_id, new_id, now_ms()],
            )
            .map_err(StoreError::sqlite("supersede memory note"))?;
        Ok(changed > 0)
    }

    /// Gently decay untouched low-salience notes older than `stale_before_ms`,
    /// archiving those whose salience drops below `archive_threshold`.
    pub fn decay_stale_memory_notes(
        &self,
        stale_before_ms: i64,
        decay_points: i64,
        archive_threshold: i64,
    ) -> Result<(usize, usize)> {
        let decay = decay_points.clamp(1, 25);
        let threshold = archive_threshold.clamp(0, 50);
        let tx = self.learning_write()?;
        let decayed = tx
            .execute(
                "UPDATE memory_notes
                 SET salience = MAX(0, salience - ?2)
                 WHERE status = 'active'
                   AND origin != 'operator'
                   AND updated_at_ms < ?1
                   AND (last_recalled_ms IS NULL OR last_recalled_ms < ?1)
                   AND recall_count = 0
                   AND evidence_count < 3",
                params![stale_before_ms, decay],
            )
            .map_err(StoreError::sqlite("decay stale memory notes"))?;
        let archived = tx
            .execute(
                "UPDATE memory_notes
                 SET status = 'archived', updated_at_ms = ?2
                 WHERE status = 'active'
                   AND origin != 'operator'
                   AND salience <= ?1
                   AND recall_count = 0
                   AND evidence_count < 3",
                params![threshold, now_ms()],
            )
            .map_err(StoreError::sqlite("archive low-salience memory notes"))?;
        tx.commit()
            .map_err(StoreError::sqlite("commit decay memory notes"))?;
        Ok((decayed, archived))
    }

    pub fn forget_memory_note(&self, id: &str) -> Result<Option<MemoryNote>> {
        let existing = self
            .conn
            .query_row(
                "SELECT id, category, scope, topic_key, text, confidence, salience, origin,
                        status, superseded_by, evidence_count, recall_count, last_recalled_ms,
                        created_at_ms, updated_at_ms
                 FROM memory_notes WHERE id = ?1",
                params![id],
                row_to_note,
            )
            .optional()
            .map_err(StoreError::sqlite("lookup memory note"))?;
        if existing.is_none() {
            return Ok(None);
        }
        self.conn
            .execute("DELETE FROM memory_notes WHERE id = ?1", params![id])
            .map_err(StoreError::sqlite("delete memory note"))?;
        Ok(existing)
    }

    // ── dream cycles ─────────────────────────────────────────────────────

    pub fn record_dream_cycle(&self, record: &DreamCycleRecord) -> Result<()> {
        let mode = valid_enum(
            &record.mode,
            &["deterministic", "model_assisted"],
            "dream cycle mode",
        )?;
        let scope = valid_fact_scope(&record.scope)?;
        let summary = valid_fact_text(&record.summary)?;
        self.conn
            .execute(
                "INSERT INTO dream_cycles
                 (id, mode, scope, episodes_scanned, tasks_scanned, notes_created,
                  notes_updated, notes_superseded, notes_archived, playbooks_promoted,
                  summary, created_at_ms)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)",
                params![
                    record.id,
                    mode,
                    scope,
                    record.episodes_scanned,
                    record.tasks_scanned,
                    record.notes_created,
                    record.notes_updated,
                    record.notes_superseded,
                    record.notes_archived,
                    record.playbooks_promoted,
                    summary,
                    record.created_at_ms,
                ],
            )
            .map_err(StoreError::sqlite("insert dream cycle"))?;
        Ok(())
    }

    pub fn recent_dream_cycles(&self, limit: usize) -> Result<Vec<DreamCycleRecord>> {
        let limit = limit.clamp(1, 50) as i64;
        let mut stmt = self
            .conn
            .prepare(
                "SELECT id, mode, scope, episodes_scanned, tasks_scanned, notes_created,
                        notes_updated, notes_superseded, notes_archived, playbooks_promoted,
                        summary, created_at_ms
                 FROM dream_cycles
                 ORDER BY created_at_ms DESC LIMIT ?1",
            )
            .map_err(StoreError::sqlite("prepare dream cycles"))?;
        let rows = stmt
            .query_map(params![limit], row_to_dream_cycle)
            .map_err(StoreError::sqlite("query dream cycles"))?;
        collect(rows, "read dream cycle")
    }

    pub fn last_dream_cycle(&self) -> Result<Option<DreamCycleRecord>> {
        Ok(self.recent_dream_cycles(1)?.into_iter().next())
    }

    // ── procedural playbooks (known tasks) ───────────────────────────────

    pub fn save_playbook(&self, pb: &NewPlaybook) -> Result<PlaybookRecord> {
        let name = valid_playbook_name(&pb.name)?;
        let display_name = valid_bounded_plain(
            &pb.display_name,
            MAX_PLAYBOOK_DISPLAY_CHARS,
            "playbook display_name",
        )?;
        let description = valid_bounded_plain(
            &pb.description,
            MAX_PLAYBOOK_DESC_CHARS,
            "playbook description",
        )?;
        let scope = valid_fact_scope(&pb.scope)?;
        let source = valid_enum(
            &pb.source,
            &["taught", "learned_from_task", "dream_promoted", "migrated"],
            "playbook source",
        )?;
        valid_json_payload(&pb.triggers_json, "playbook triggers")?;
        valid_json_payload(&pb.parameters_json, "playbook parameters")?;
        valid_json_payload(&pb.steps_json, "playbook steps")?;

        let now = now_ms();
        let tx = self.learning_write()?;

        let existing = tx
            .query_row(
                "SELECT id, name, display_name, description, triggers_json, scope,
                        parameters_json, steps_json, version, previous_steps_json, source,
                        verified_successes, failures, last_used_ms, created_at_ms, updated_at_ms
                 FROM playbooks WHERE name = ?1",
                params![name],
                row_to_playbook,
            )
            .optional()
            .map_err(StoreError::sqlite("lookup playbook"))?;

        if let Some(prev) = existing {
            let changed = prev.steps_json != pb.steps_json;
            let next_version = if changed { prev.version + 1 } else { prev.version };
            let prev_steps = if changed {
                Some(prev.steps_json.clone())
            } else {
                prev.previous_steps_json.clone()
            };
            tx.execute(
                "UPDATE playbooks
                 SET display_name = ?2, description = ?3, triggers_json = ?4,
                     scope = ?5, parameters_json = ?6, steps_json = ?7,
                     version = ?8, previous_steps_json = ?9, source = ?10, updated_at_ms = ?11
                 WHERE id = ?1",
                params![
                    prev.id,
                    display_name,
                    description,
                    pb.triggers_json,
                    scope,
                    pb.parameters_json,
                    pb.steps_json,
                    next_version,
                    prev_steps,
                    source,
                    now
                ],
            )
            .map_err(StoreError::sqlite("update playbook"))?;
            tx.commit()
                .map_err(StoreError::sqlite("commit update playbook"))?;
            return Ok(PlaybookRecord {
                display_name,
                description,
                triggers_json: pb.triggers_json.clone(),
                scope,
                parameters_json: pb.parameters_json.clone(),
                steps_json: pb.steps_json.clone(),
                version: next_version,
                verified_successes: if changed { 0 } else { prev.verified_successes },
                failures: if changed { 0 } else { prev.failures },
                last_used_ms: if changed { None } else { prev.last_used_ms },
                previous_steps_json: prev_steps,
                source: source.to_owned(),
                updated_at_ms: now,
                ..prev
            });
        }

        tx.execute(
            "INSERT INTO playbooks
             (id, name, display_name, description, triggers_json, scope, parameters_json,
              steps_json, version, previous_steps_json, source, verified_successes, failures,
              created_at_ms, updated_at_ms)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, 1, NULL, ?9, 0, 0, ?10, ?10)",
            params![
                pb.id,
                name,
                display_name,
                description,
                pb.triggers_json,
                scope,
                pb.parameters_json,
                pb.steps_json,
                source,
                now
            ],
        )
        .map_err(StoreError::sqlite("insert playbook"))?;
        tx.commit()
            .map_err(StoreError::sqlite("commit insert playbook"))?;

        Ok(PlaybookRecord {
            id: pb.id.clone(),
            name,
            display_name,
            description,
            triggers_json: pb.triggers_json.clone(),
            scope,
            parameters_json: pb.parameters_json.clone(),
            steps_json: pb.steps_json.clone(),
            version: 1,
            previous_steps_json: None,
            source: source.to_owned(),
            verified_successes: 0,
            failures: 0,
            last_used_ms: None,
            created_at_ms: now,
            updated_at_ms: now,
        })
    }

    pub fn get_playbook(&self, name: &str) -> Result<Option<PlaybookRecord>> {
        let norm = name.trim().to_ascii_lowercase();
        self.conn
            .query_row(
                "SELECT id, name, display_name, description, triggers_json, scope,
                        parameters_json, steps_json, version, previous_steps_json, source,
                        verified_successes, failures, last_used_ms, created_at_ms, updated_at_ms
                 FROM playbooks WHERE name = ?1 OR id = ?1 LIMIT 1",
                params![norm],
                row_to_playbook,
            )
            .optional()
            .map_err(StoreError::sqlite("get playbook"))
    }

    pub fn list_playbooks(
        &self,
        scope: Option<&str>,
        limit: usize,
    ) -> Result<Vec<PlaybookRecord>> {
        let limit = limit.clamp(1, 200) as i64;
        match scope.map(valid_fact_scope).transpose()? {
            Some(scope) => {
                let mut stmt = self
                    .conn
                    .prepare(
                        "SELECT id, name, display_name, description, triggers_json, scope,
                                parameters_json, steps_json, version, previous_steps_json, source,
                                verified_successes, failures, last_used_ms, created_at_ms, updated_at_ms
                         FROM playbooks
                         WHERE scope = '' OR scope = ?1
                         ORDER BY verified_successes DESC, updated_at_ms DESC LIMIT ?2",
                    )
                    .map_err(StoreError::sqlite("prepare list playbooks"))?;
                let rows = stmt
                    .query_map(params![scope, limit], row_to_playbook)
                    .map_err(StoreError::sqlite("query list playbooks"))?;
                collect(rows, "read playbook")
            }
            None => {
                let mut stmt = self
                    .conn
                    .prepare(
                        "SELECT id, name, display_name, description, triggers_json, scope,
                                parameters_json, steps_json, version, previous_steps_json, source,
                                verified_successes, failures, last_used_ms, created_at_ms, updated_at_ms
                         FROM playbooks
                         ORDER BY verified_successes DESC, updated_at_ms DESC LIMIT ?1",
                    )
                    .map_err(StoreError::sqlite("prepare list playbooks"))?;
                let rows = stmt
                    .query_map(params![limit], row_to_playbook)
                    .map_err(StoreError::sqlite("query list playbooks"))?;
                collect(rows, "read playbook")
            }
        }
    }

    pub fn search_playbooks(
        &self,
        query: &str,
        scope: Option<&str>,
        limit: usize,
    ) -> Result<Vec<PlaybookRecord>> {
        let trimmed = query.trim();
        if trimmed.is_empty() {
            return Ok(Vec::new());
        }
        // Build an OR query of safe alphanumeric tokens so natural utterances recall playbooks cleanly.
        let tokens: Vec<String> = trimmed
            .split(|c: char| !c.is_alphanumeric())
            .filter(|w| w.len() >= 2)
            .take(12)
            .map(|w| format!("\"{}\"", w.replace('"', "\"\"")))
            .collect();
        if tokens.is_empty() {
            return Ok(Vec::new());
        }
        let expression = tokens.join(" OR ");
        let limit = limit.clamp(1, 50) as i64;
        let scope_filter = match scope {
            Some(_) => "AND (playbooks.scope = '' OR playbooks.scope = ?3)",
            None => "",
        };
        let _guard = QueryOnly::new(&self.conn)?;
        let _budget = SearchBudget::install(&self.conn)?;

        let sql = format!(
            "SELECT playbooks.id, playbooks.name, playbooks.display_name, playbooks.description,
                    playbooks.triggers_json, playbooks.scope, playbooks.parameters_json,
                    playbooks.steps_json, playbooks.version, playbooks.previous_steps_json,
                    playbooks.source, playbooks.verified_successes, playbooks.failures,
                    playbooks.last_used_ms, playbooks.created_at_ms, playbooks.updated_at_ms
             FROM playbooks_fts
             JOIN playbooks ON playbooks.rowid = playbooks_fts.rowid
             WHERE playbooks_fts MATCH ?1 {scope_filter}
             ORDER BY bm25(playbooks_fts), playbooks.verified_successes DESC
             LIMIT ?2"
        );
        let mut stmt = self
            .conn
            .prepare(&sql)
            .map_err(StoreError::sqlite("prepare playbook search"))?;
        let mut bindings: Vec<Box<dyn rusqlite::types::ToSql>> =
            vec![Box::new(expression), Box::new(limit)];
        if let Some(s) = scope {
            bindings.push(Box::new(valid_fact_scope(s)?));
        }
        let rows = stmt
            .query_map(
                rusqlite::params_from_iter(bindings.iter()),
                row_to_playbook,
            )
            .map_err(|e| classify_sqlite_error("playbook search", e))?;
        collect(rows, "read playbook search row")
    }

    pub fn undo_playbook(&self, name: &str) -> Result<Option<PlaybookRecord>> {
        let Some(existing) = self.get_playbook(name)? else {
            return Ok(None);
        };
        let Some(prev_steps) = existing.previous_steps_json.clone() else {
            return Err(StoreError::Memory {
                reason: format!("playbook {:?} has no previous version to restore", existing.name),
            });
        };
        let now = now_ms();
        self.conn
            .execute(
                "UPDATE playbooks
                 SET steps_json = ?2, previous_steps_json = NULL,
                     version = version + 1, updated_at_ms = ?3
                 WHERE id = ?1",
                params![existing.id, prev_steps, now],
            )
            .map_err(StoreError::sqlite("undo playbook"))?;
        self.get_playbook(&existing.name)
    }

    pub fn forget_playbook(&self, name: &str) -> Result<Option<PlaybookRecord>> {
        let Some(existing) = self.get_playbook(name)? else {
            return Ok(None);
        };
        self.conn
            .execute("DELETE FROM playbooks WHERE id = ?1", params![existing.id])
            .map_err(StoreError::sqlite("delete playbook"))?;
        Ok(Some(existing))
    }

    pub fn has_playbook_evidence(&self, task_id: &str) -> Result<bool> {
        self.conn.query_row(
            "SELECT EXISTS(SELECT 1 FROM playbook_evidence WHERE task_id=?1)",
            params![task_id], |row| row.get(0),
        ).map_err(StoreError::sqlite("check playbook evidence"))
    }

    pub fn record_playbook_run(
        &self,
        playbook_id: &str,
        task_id: Option<&str>,
        outcome: &str,
        duration_ms: i64,
        notes: &str,
    ) -> Result<()> {
        let mut outcome = valid_enum(
            outcome,
            &[
                "dispatched",
                "verified_success",
                "failed",
                "uncertain",
                "cancelled",
            ],
            "playbook run outcome",
        )?;
        let notes = credential_floor().redact(notes.trim());
        let notes: String = notes.chars().take(500).collect();
        let now = now_ms();
        let tx = self.learning_write()?;
        if outcome == "verified_success" {
            let claimed = if let Some(task_id) = task_id {
                tx.execute(
                    "INSERT OR IGNORE INTO playbook_evidence(task_id,playbook_id,recorded_at_ms)
                     SELECT id,?2,?3 FROM tasks WHERE id=?1 AND state='succeeded' AND outcome='proven'
                     AND NOT EXISTS (SELECT 1 FROM learning_runs r JOIN playbooks p ON p.id=?2
                         WHERE r.task_id=?1 AND r.revision IS NOT NULL AND r.revision<>p.version)",
                    params![task_id, playbook_id, now],
                ).map_err(StoreError::sqlite("claim playbook evidence"))?
            } else { 0 };
            if claimed == 0 {
                let already_counted: bool = tx.query_row(
                    "SELECT EXISTS(SELECT 1 FROM playbook_evidence WHERE task_id=?1)",
                    params![task_id], |r| r.get(0),
                ).map_err(StoreError::sqlite("check duplicate playbook evidence"))?;
                if already_counted { return Ok(()) }
                outcome = "uncertain";
            }
        }
        tx.execute(
            "INSERT INTO playbook_runs (playbook_id, task_id, outcome, duration_ms, notes, at_ms)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
            params![playbook_id, task_id, outcome, duration_ms.max(0), notes, now],
        )
        .map_err(StoreError::sqlite("insert playbook run"))?;
        match outcome {
            "verified_success" => {
                tx.execute(
                    "UPDATE playbooks
                     SET verified_successes = verified_successes + 1, last_used_ms = ?2, updated_at_ms = ?2
                     WHERE id = ?1",
                    params![playbook_id, now],
                )
                .map_err(StoreError::sqlite("increment playbook success"))?;
            }
            "failed" => {
                tx.execute(
                    "UPDATE playbooks
                     SET failures = failures + 1, last_used_ms = ?2, updated_at_ms = ?2
                     WHERE id = ?1",
                    params![playbook_id, now],
                )
                .map_err(StoreError::sqlite("increment playbook failure"))?;
            }
            _ => {
                tx.execute(
                    "UPDATE playbooks SET last_used_ms = ?2 WHERE id = ?1",
                    params![playbook_id, now],
                )
                .map_err(StoreError::sqlite("touch playbook last_used"))?;
            }
        }
        tx.commit()
            .map_err(StoreError::sqlite("commit record playbook run"))?;
        Ok(())
    }

    pub fn playbook_runs(
        &self,
        playbook_id: &str,
        limit: usize,
    ) -> Result<Vec<PlaybookRunRecord>> {
        let limit = limit.clamp(1, 50) as i64;
        let mut stmt = self
            .conn
            .prepare(
                "SELECT id, playbook_id, task_id, outcome, duration_ms, notes, at_ms
                 FROM playbook_runs
                 WHERE playbook_id = ?1
                 ORDER BY at_ms DESC, id DESC LIMIT ?2",
            )
            .map_err(StoreError::sqlite("prepare playbook runs"))?;
        let rows = stmt
            .query_map(params![playbook_id, limit], |row| {
                Ok(PlaybookRunRecord {
                    id: row.get(0)?,
                    playbook_id: row.get(1)?,
                    task_id: row.get(2)?,
                    outcome: row.get(3)?,
                    duration_ms: row.get(4)?,
                    notes: row.get(5)?,
                    at_ms: row.get(6)?,
                })
            })
            .map_err(StoreError::sqlite("query playbook runs"))?;
        collect(rows, "read playbook run")
    }

    // ── transferable knowledge skills & associative memory graph (v8) ────

    pub fn learn_skill(
        &self,
        skill: &NewKnowledgeSkill,
        task_id: Option<&str>,
    ) -> Result<Option<SkillUpsertOutcome>> {
        let slug = valid_playbook_name(&skill.slug)?;
        let title = valid_bounded_plain(&skill.title, MAX_SKILL_TITLE_CHARS, "skill title")?;
        let domain = valid_enum(
            &skill.domain,
            &[
                "web",
                "desktop_ui",
                "workspace",
                "cli",
                "debugging",
                "workflow",
                "general",
            ],
            "skill domain",
        )?;
        let abstract_pattern = valid_fact_text(&skill.abstract_pattern)?;
        let applicability_tags =
            valid_bounded_plain(&skill.applicability_tags, MAX_SKILL_TAGS_CHARS, "skill tags")?;
        let verification_strategy = valid_bounded_plain(
            &skill.verification_strategy,
            MAX_SKILL_VERIFY_CHARS,
            "skill verification_strategy",
        )?;
        let pitfalls =
            valid_bounded_plain(&skill.pitfalls, MAX_SKILL_PITFALLS_CHARS, "skill pitfalls")?;
        let incoming_scopes = sanitize_scopes(&skill.source_scopes)?;
        let confidence = skill.confidence.clamp(0, if task_id.is_some() { 90 } else { 50 });
        let now = now_ms();

        let tx = self.learning_write()?;

        // Claim and update in one transaction. A proposal with no run is
        // searchable for inspection but can never reinforce another skill.
        if let Some(id) = task_id {
            let claimed = tx.execute(
                "INSERT OR IGNORE INTO skill_evidence(task_id,slug,recorded_at_ms)
                 SELECT id,?2,?3 FROM tasks WHERE id=?1 AND state='succeeded' AND outcome='proven'",
                params![id, slug, now],
            ).map_err(StoreError::sqlite("claim skill evidence"))?;
            if claimed == 0 {
                return Ok(None);
            }
        }
        let existing = tx
            .query_row(
                "SELECT id, slug, title, domain, abstract_pattern, applicability_tags,
                        verification_strategy, pitfalls, source_scopes, transfer_count,
                        verified_successes, failures, confidence, status,
                        created_at_ms, updated_at_ms
                 FROM knowledge_skills WHERE slug = ?1 LIMIT 1",
                params![slug],
                row_to_skill,
            )
            .optional()
            .map_err(StoreError::sqlite("lookup knowledge skill"))?;

        if let Some(prev) = existing {
            if task_id.is_none() || prev.status != "active" || prev.verified_successes == 0 {
                return Ok(None);
            }
            let (merged_scopes_json, added_scope) =
                merge_scope_lists(&prev.source_scopes, &incoming_scopes);
            let merged_tags = merge_tag_csv(&prev.applicability_tags, &applicability_tags);
            let merged_pitfalls = merge_pitfall_clauses(&prev.pitfalls, &pitfalls);
            let merged_pattern =
                if abstract_pattern.chars().count() >= prev.abstract_pattern.chars().count() {
                    abstract_pattern
                } else {
                    prev.abstract_pattern.clone()
                };
            let merged_verify = if !verification_strategy.is_empty()
                && verification_strategy.chars().count() >= prev.verification_strategy.chars().count()
            {
                verification_strategy
            } else {
                prev.verification_strategy.clone()
            };
            let next_transfers = if added_scope && prev.verified_successes >= 1 {
                prev.transfer_count + 1
            } else {
                prev.transfer_count
            };
            let next_successes = prev.verified_successes + 1;
            let next_confidence = (prev.confidence + if added_scope { 5 } else { 3 })
                .max(confidence)
                .clamp(0, 99);

            tx.execute(
                "UPDATE knowledge_skills
                 SET title = ?2, domain = ?3, abstract_pattern = ?4, applicability_tags = ?5,
                     verification_strategy = ?6, pitfalls = ?7, source_scopes = ?8,
                     transfer_count = ?9, verified_successes = ?10, confidence = ?11,
                     status = 'active', updated_at_ms = ?12
                 WHERE id = ?1",
                params![
                    prev.id,
                    title,
                    domain,
                    merged_pattern,
                    merged_tags,
                    merged_verify,
                    merged_pitfalls,
                    merged_scopes_json,
                    next_transfers,
                    next_successes,
                    next_confidence,
                    now
                ],
            )
            .map_err(StoreError::sqlite("update knowledge skill"))?;
            tx.commit()
                .map_err(StoreError::sqlite("commit update knowledge skill"))?;

            return Ok(Some(SkillUpsertOutcome::Reinforced(KnowledgeSkill {
                title,
                domain: domain.to_owned(),
                abstract_pattern: merged_pattern,
                applicability_tags: merged_tags,
                verification_strategy: merged_verify,
                pitfalls: merged_pitfalls,
                source_scopes: merged_scopes_json,
                transfer_count: next_transfers,
                verified_successes: next_successes,
                confidence: next_confidence,
                status: "active".to_owned(),
                updated_at_ms: now,
                ..prev
            })));
        }

        let scopes_json = serde_json::to_string(&incoming_scopes).map_err(|e| {
            StoreError::Serialization {
                what: "skill source_scopes",
                reason: e.to_string(),
            }
        })?;
        tx.execute(
            "INSERT INTO knowledge_skills
             (id, slug, title, domain, abstract_pattern, applicability_tags,
              verification_strategy, pitfalls, source_scopes, transfer_count,
              verified_successes, failures, confidence, status, created_at_ms, updated_at_ms)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, 0, ?12, 0, ?10, 'active', ?11, ?11)",
            params![
                skill.id,
                slug,
                title,
                domain,
                abstract_pattern,
                applicability_tags,
                verification_strategy,
                pitfalls,
                scopes_json,
                confidence,
                now,
                task_id.is_some()
            ],
        )
        .map_err(StoreError::sqlite("insert knowledge skill"))?;
        tx.commit()
            .map_err(StoreError::sqlite("commit insert knowledge skill"))?;

        Ok(Some(SkillUpsertOutcome::Created(KnowledgeSkill {
            id: skill.id.clone(),
            slug,
            title,
            domain: domain.to_owned(),
            abstract_pattern,
            applicability_tags,
            verification_strategy,
            pitfalls,
            source_scopes: scopes_json,
            transfer_count: 0,
            verified_successes: i64::from(task_id.is_some()),
            failures: 0,
            confidence,
            status: "active".to_owned(),
            created_at_ms: now,
            updated_at_ms: now,
        })))
    }

    pub fn get_knowledge_skill(&self, id_or_slug: &str) -> Result<Option<KnowledgeSkill>> {
        let trimmed = id_or_slug.trim();
        let slug_norm = trimmed.to_ascii_lowercase();
        self.conn
            .query_row(
                "SELECT id, slug, title, domain, abstract_pattern, applicability_tags,
                        verification_strategy, pitfalls, source_scopes, transfer_count,
                        verified_successes, failures, confidence, status,
                        created_at_ms, updated_at_ms
                 FROM knowledge_skills
                 WHERE id = ?1 OR slug = ?2
                 LIMIT 1",
                params![trimmed, slug_norm],
                row_to_skill,
            )
            .optional()
            .map_err(StoreError::sqlite("get knowledge skill"))
    }

    pub fn list_knowledge_skills(
        &self,
        domain: Option<&str>,
        include_inactive: bool,
        limit: usize,
    ) -> Result<Vec<KnowledgeSkill>> {
        let limit = limit.clamp(1, 200) as i64;
        let status_clause = if include_inactive {
            "1 = 1"
        } else {
            "status = 'active'"
        };
        match domain {
            Some(dom) => {
                let dom = valid_enum(
                    dom,
                    &[
                        "web",
                        "desktop_ui",
                        "workspace",
                        "cli",
                        "debugging",
                        "workflow",
                        "general",
                    ],
                    "skill domain",
                )?;
                let sql = format!(
                    "SELECT id, slug, title, domain, abstract_pattern, applicability_tags,
                            verification_strategy, pitfalls, source_scopes, transfer_count,
                            verified_successes, failures, confidence, status,
                            created_at_ms, updated_at_ms
                     FROM knowledge_skills
                     WHERE {status_clause} AND domain = ?1
                     ORDER BY confidence DESC, transfer_count DESC, updated_at_ms DESC
                     LIMIT ?2"
                );
                let mut stmt = self
                    .conn
                    .prepare(&sql)
                    .map_err(StoreError::sqlite("prepare list knowledge skills"))?;
                let rows = stmt
                    .query_map(params![dom, limit], row_to_skill)
                    .map_err(StoreError::sqlite("query list knowledge skills"))?;
                collect(rows, "read knowledge skill")
            }
            None => {
                let sql = format!(
                    "SELECT id, slug, title, domain, abstract_pattern, applicability_tags,
                            verification_strategy, pitfalls, source_scopes, transfer_count,
                            verified_successes, failures, confidence, status,
                            created_at_ms, updated_at_ms
                     FROM knowledge_skills
                     WHERE {status_clause}
                     ORDER BY confidence DESC, transfer_count DESC, updated_at_ms DESC
                     LIMIT ?1"
                );
                let mut stmt = self
                    .conn
                    .prepare(&sql)
                    .map_err(StoreError::sqlite("prepare list knowledge skills"))?;
                let rows = stmt
                    .query_map(params![limit], row_to_skill)
                    .map_err(StoreError::sqlite("query list knowledge skills"))?;
                collect(rows, "read knowledge skill")
            }
        }
    }

    pub fn search_knowledge_skills(
        &self,
        query: &str,
        domain: Option<&str>,
        limit: usize,
    ) -> Result<Vec<KnowledgeSkill>> {
        let trimmed = query.trim();
        if trimmed.is_empty() {
            return Ok(Vec::new());
        }
        let tokens: Vec<String> = trimmed
            .split(|c: char| !c.is_alphanumeric())
            .filter(|w| w.len() >= 2)
            .take(12)
            .map(|w| format!("\"{}\"", w.replace('"', "\"\"")))
            .collect();
        if tokens.is_empty() {
            return Ok(Vec::new());
        }
        let expression = tokens.join(" OR ");
        let limit = limit.clamp(1, MAX_SEARCH_LIMIT) as i64;
        let dom = domain
            .map(|d| {
                valid_enum(
                    d,
                    &[
                        "web",
                        "desktop_ui",
                        "workspace",
                        "cli",
                        "debugging",
                        "workflow",
                        "general",
                    ],
                    "skill domain",
                )
            })
            .transpose()?;
        let domain_filter = if dom.is_some() {
            "AND (knowledge_skills.domain = ?3 OR knowledge_skills.domain = 'general')"
        } else {
            ""
        };
        let _guard = QueryOnly::new(&self.conn)?;
        let _budget = SearchBudget::install(&self.conn)?;

        let sql = format!(
            "SELECT knowledge_skills.id, knowledge_skills.slug, knowledge_skills.title,
                    knowledge_skills.domain, knowledge_skills.abstract_pattern,
                    knowledge_skills.applicability_tags, knowledge_skills.verification_strategy,
                    knowledge_skills.pitfalls, knowledge_skills.source_scopes,
                    knowledge_skills.transfer_count, knowledge_skills.verified_successes,
                    knowledge_skills.failures, knowledge_skills.confidence,
                    knowledge_skills.status, knowledge_skills.created_at_ms,
                    knowledge_skills.updated_at_ms
             FROM knowledge_skills_fts
             JOIN knowledge_skills ON knowledge_skills.rowid = knowledge_skills_fts.rowid
             WHERE knowledge_skills_fts MATCH ?1 AND knowledge_skills.status = 'active' {domain_filter}
             ORDER BY bm25(knowledge_skills_fts), knowledge_skills.confidence DESC
             LIMIT ?2"
        );
        let mut stmt = self
            .conn
            .prepare(&sql)
            .map_err(StoreError::sqlite("prepare knowledge skill search"))?;
        let mut bindings: Vec<Box<dyn rusqlite::types::ToSql>> =
            vec![Box::new(expression), Box::new(limit)];
        if let Some(d) = dom {
            bindings.push(Box::new(d.to_owned()));
        }
        let rows = stmt
            .query_map(rusqlite::params_from_iter(bindings.iter()), row_to_skill)
            .map_err(|e| classify_sqlite_error("knowledge skill search", e))?;
        collect(rows, "read knowledge skill search row")
    }

    pub fn forget_knowledge_skill(&self, id_or_slug: &str) -> Result<Option<KnowledgeSkill>> {
        let Some(existing) = self.get_knowledge_skill(id_or_slug)? else {
            return Ok(None);
        };
        self.conn
            .execute("DELETE FROM knowledge_skills WHERE id = ?1", params![existing.id])
            .map_err(StoreError::sqlite("delete knowledge skill"))?;
        Ok(Some(existing))
    }

    pub fn add_memory_link(&self, link: &NewMemoryLink) -> Result<MemoryLink> {
        let source_kind = valid_enum(
            &link.source_kind,
            &["fact", "note", "episode", "playbook", "skill"],
            "link source_kind",
        )?;
        let target_kind = valid_enum(
            &link.target_kind,
            &["fact", "note", "episode", "playbook", "skill"],
            "link target_kind",
        )?;
        let relation = valid_enum(
            &link.relation,
            &[
                "supports",
                "contradicts",
                "generalizes",
                "transfers_to",
                "recovered_by",
                "used_in",
                "supersedes",
            ],
            "link relation",
        )?;
        let source_id = valid_bounded_plain(&link.source_id, MAX_LINK_ID_CHARS, "link source_id")?;
        let target_id = valid_bounded_plain(&link.target_id, MAX_LINK_ID_CHARS, "link target_id")?;
        if source_id.is_empty() || target_id.is_empty() {
            return Err(StoreError::Memory {
                reason: "memory link source_id and target_id must not be empty".to_owned(),
            });
        }
        let weight = link.weight.clamp(1, 100);
        let now = now_ms();

        self.conn
            .execute(
                "INSERT INTO memory_links
                 (source_kind, source_id, target_kind, target_id, relation, weight, created_at_ms)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)
                 ON CONFLICT(source_kind, source_id, relation, target_kind, target_id)
                 DO UPDATE SET weight = MAX(memory_links.weight, excluded.weight)",
                params![source_kind, source_id, target_kind, target_id, relation, weight, now],
            )
            .map_err(StoreError::sqlite("upsert memory link"))?;

        self.conn
            .query_row(
                "SELECT id, source_kind, source_id, target_kind, target_id, relation, weight, created_at_ms
                 FROM memory_links
                 WHERE source_kind = ?1 AND source_id = ?2 AND relation = ?3
                   AND target_kind = ?4 AND target_id = ?5",
                params![source_kind, source_id, relation, target_kind, target_id],
                row_to_link,
            )
            .map_err(StoreError::sqlite("fetch upserted memory link"))
    }

    pub fn links_for(&self, kind: &str, id: &str, limit: usize) -> Result<Vec<MemoryLink>> {
        let kind = valid_enum(
            kind,
            &["fact", "note", "episode", "playbook", "skill"],
            "link node kind",
        )?;
        let id = id.trim();
        let limit = limit.clamp(1, 100) as i64;
        let mut stmt = self
            .conn
            .prepare(
                "SELECT id, source_kind, source_id, target_kind, target_id, relation, weight, created_at_ms
                 FROM trusted_memory_links
                 WHERE (source_kind = ?1 AND source_id = ?2)
                    OR (target_kind = ?1 AND target_id = ?2)
                 ORDER BY weight DESC, created_at_ms DESC
                 LIMIT ?3",
            )
            .map_err(StoreError::sqlite("prepare links_for"))?;
        let rows = stmt
            .query_map(params![kind, id, limit], row_to_link)
            .map_err(StoreError::sqlite("query links_for"))?;
        collect(rows, "read memory link")
    }

    pub fn list_memory_links(&self, limit: usize) -> Result<Vec<MemoryLink>> {
        let limit = limit.clamp(1, 200) as i64;
        let mut stmt = self
            .conn
            .prepare(
                "SELECT id, source_kind, source_id, target_kind, target_id, relation, weight, created_at_ms
                 FROM trusted_memory_links
                 ORDER BY weight DESC, created_at_ms DESC
                 LIMIT ?1",
            )
            .map_err(StoreError::sqlite("prepare list memory links"))?;
        let rows = stmt
            .query_map(params![limit], row_to_link)
            .map_err(StoreError::sqlite("query list memory links"))?;
        collect(rows, "read memory link")
    }

    pub fn get_memory_note_by_id(&self, id: &str) -> Result<Option<MemoryNote>> {
        self.conn
            .query_row(
                "SELECT id, category, scope, topic_key, text, confidence, salience, origin,
                        status, superseded_by, evidence_count, recall_count, last_recalled_ms,
                        created_at_ms, updated_at_ms
                 FROM memory_notes WHERE id = ?1 LIMIT 1",
                params![id.trim()],
                row_to_note,
            )
            .optional()
            .map_err(StoreError::sqlite("get memory note by id"))
    }

    /// Fetch high-confidence procedural/lesson/environment notes from *other* scopes
    /// for cross-domain / cross-workspace knowledge transfer.
    pub fn cross_scope_memory_notes(
        &self,
        exclude_scope: Option<&str>,
        query: &str,
        limit: usize,
    ) -> Result<Vec<MemoryNote>> {
        let limit = limit.clamp(1, 50) as i64;
        let excluded = exclude_scope
            .map(valid_fact_scope)
            .transpose()?
            .unwrap_or_default();
        let trimmed = query.trim();
        let tokens: Vec<String> = trimmed
            .split(|c: char| !c.is_alphanumeric())
            .filter(|w| w.len() >= 3)
            .take(10)
            .map(|w| format!("\"{}\"", w.replace('"', "\"\"")))
            .collect();

        let mut results = Vec::new();
        let mut seen = std::collections::BTreeSet::new();
        if !tokens.is_empty() {
            let expression = tokens.join(" OR ");
            let _guard = QueryOnly::new(&self.conn)?;
            let _budget = SearchBudget::install(&self.conn)?;
            let mut stmt = self
                .conn
                .prepare(
                    "SELECT memory_notes.id, memory_notes.category, memory_notes.scope,
                            memory_notes.topic_key, memory_notes.text, memory_notes.confidence,
                            memory_notes.salience, memory_notes.origin, memory_notes.status,
                            memory_notes.superseded_by, memory_notes.evidence_count,
                            memory_notes.recall_count, memory_notes.last_recalled_ms,
                            memory_notes.created_at_ms, memory_notes.updated_at_ms
                     FROM memory_notes_fts
                     JOIN memory_notes ON memory_notes.rowid = memory_notes_fts.rowid
                     WHERE memory_notes_fts MATCH ?1
                       AND memory_notes.status = 'active'
                       AND memory_notes.scope != ''
                       AND memory_notes.scope != ?2
                       AND memory_notes.confidence >= 70
                       AND memory_notes.category IN ('lesson','procedure','environment')
                     ORDER BY bm25(memory_notes_fts), memory_notes.confidence DESC, memory_notes.salience DESC
                     LIMIT ?3",
                )
                .map_err(StoreError::sqlite("prepare cross scope fts notes"))?;
            let rows = stmt
                .query_map(params![expression, excluded, limit], row_to_note)
                .map_err(|e| classify_sqlite_error("cross scope memory note search", e))?;
            for row in rows {
                if let Ok(note) = row {
                    if seen.insert(note.id.clone()) {
                        results.push(note);
                    }
                }
            }
        }

        Ok(results)
    }

    pub fn cross_scope_playbooks(
        &self,
        exclude_scope: Option<&str>,
        limit: usize,
    ) -> Result<Vec<PlaybookRecord>> {
        let limit = limit.clamp(1, 100) as i64;
        let excluded = exclude_scope
            .map(valid_fact_scope)
            .transpose()?;
        match excluded {
            Some(ex) if !ex.is_empty() => {
                let mut stmt = self
                    .conn
                    .prepare(
                        "SELECT id, name, display_name, description, triggers_json, scope,
                                parameters_json, steps_json, version, previous_steps_json, source,
                                verified_successes, failures, last_used_ms, created_at_ms, updated_at_ms
                         FROM playbooks
                         WHERE scope != ?1 AND verified_successes >= 1
                         ORDER BY verified_successes DESC, updated_at_ms DESC LIMIT ?2",
                    )
                    .map_err(StoreError::sqlite("prepare cross scope playbooks"))?;
                let rows = stmt
                    .query_map(params![ex, limit], row_to_playbook)
                    .map_err(StoreError::sqlite("query cross scope playbooks"))?;
                collect(rows, "read cross scope playbook")
            }
            _ => {
                let mut stmt = self
                    .conn
                    .prepare(
                        "SELECT id, name, display_name, description, triggers_json, scope,
                                parameters_json, steps_json, version, previous_steps_json, source,
                                verified_successes, failures, last_used_ms, created_at_ms, updated_at_ms
                         FROM playbooks
                         WHERE verified_successes >= 1
                         ORDER BY verified_successes DESC, updated_at_ms DESC LIMIT ?1",
                    )
                    .map_err(StoreError::sqlite("prepare cross scope playbooks"))?;
                let rows = stmt
                    .query_map(params![limit], row_to_playbook)
                    .map_err(StoreError::sqlite("query cross scope playbooks"))?;
                collect(rows, "read cross scope playbook")
            }
        }
    }
}

fn sanitize_scopes(raw: &[String]) -> Result<Vec<String>> {
    let mut out = Vec::new();
    for item in raw {
        let clean = valid_fact_scope(item)?;
        if !clean.is_empty() && !out.iter().any(|existing| existing == &clean) {
            out.push(clean);
            if out.len() >= 24 {
                break;
            }
        }
    }
    Ok(out)
}

fn merge_scope_lists(existing_json: &str, incoming: &[String]) -> (String, bool) {
    let mut list: Vec<String> = serde_json::from_str(existing_json).unwrap_or_default();
    let mut added = false;
    for s in incoming {
        if !s.is_empty() && !list.iter().any(|e| e == s) && list.len() < 24 {
            list.push(s.clone());
            added = true;
        }
    }
    let encoded = serde_json::to_string(&list).unwrap_or_else(|_| "[]".to_owned());
    (encoded, added)
}

fn merge_tag_csv(existing: &str, incoming: &str) -> String {
    let mut tags: Vec<String> = Vec::new();
    for src in [existing, incoming] {
        for part in src.split(',') {
            let trimmed = part.trim();
            if !trimmed.is_empty()
                && !tags.iter().any(|t| t.eq_ignore_ascii_case(trimmed))
            {
                tags.push(trimmed.to_owned());
            }
        }
    }
    let joined = tags.join(", ");
    joined.chars().take(MAX_SKILL_TAGS_CHARS).collect()
}

fn merge_pitfall_clauses(existing: &str, incoming: &str) -> String {
    let mut parts: Vec<String> = Vec::new();
    for src in [existing, incoming] {
        for piece in src.split(';') {
            let trimmed = piece.trim();
            if !trimmed.is_empty()
                && !parts.iter().any(|p| p.eq_ignore_ascii_case(trimmed))
            {
                parts.push(trimmed.to_owned());
            }
        }
    }
    let joined = parts.join("; ");
    joined.chars().take(MAX_SKILL_PITFALLS_CHARS).collect()
}

fn row_to_skill(row: &rusqlite::Row<'_>) -> rusqlite::Result<KnowledgeSkill> {
    Ok(KnowledgeSkill {
        id: row.get(0)?,
        slug: row.get(1)?,
        title: row.get(2)?,
        domain: row.get(3)?,
        abstract_pattern: row.get(4)?,
        applicability_tags: row.get(5)?,
        verification_strategy: row.get(6)?,
        pitfalls: row.get(7)?,
        source_scopes: row.get(8)?,
        transfer_count: row.get(9)?,
        verified_successes: row.get(10)?,
        failures: row.get(11)?,
        confidence: row.get(12)?,
        status: row.get(13)?,
        created_at_ms: row.get(14)?,
        updated_at_ms: row.get(15)?,
    })
}

fn row_to_link(row: &rusqlite::Row<'_>) -> rusqlite::Result<MemoryLink> {
    Ok(MemoryLink {
        id: row.get(0)?,
        source_kind: row.get(1)?,
        source_id: row.get(2)?,
        target_kind: row.get(3)?,
        target_id: row.get(4)?,
        relation: row.get(5)?,
        weight: row.get(6)?,
        created_at_ms: row.get(7)?,
    })
}

fn valid_enum<'a>(value: &str, allowed: &[&'a str], label: &str) -> Result<&'a str> {
    allowed
        .iter()
        .copied()
        .find(|candidate| *candidate == value)
        .ok_or_else(|| StoreError::Memory {
            reason: format!(
                "invalid {label} {value:?}; expected one of {}",
                allowed.join(", ")
            ),
        })
}

fn valid_bounded_plain(text: &str, max_chars: usize, label: &str) -> Result<String> {
    let trimmed = text.trim();
    if credential_floor().redact(trimmed) != trimmed {
        return Err(StoreError::Memory {
            reason: format!("{label} contains credential-shaped text; nothing was saved"),
        });
    }
    if trimmed.chars().count() > max_chars {
        return Err(StoreError::Memory {
            reason: format!("{label} exceeds {max_chars} characters"),
        });
    }
    if trimmed.chars().any(|c| c.is_control() && c != '\t') {
        return Err(StoreError::Memory {
            reason: format!("{label} may not contain control characters"),
        });
    }
    Ok(trimmed.to_owned())
}

fn valid_playbook_name(name: &str) -> Result<String> {
    let norm = name
        .trim()
        .to_ascii_lowercase()
        .split_whitespace()
        .collect::<Vec<_>>()
        .join("-");
    if norm.is_empty() || norm.chars().count() > MAX_PLAYBOOK_NAME_CHARS {
        return Err(StoreError::Memory {
            reason: format!("playbook name must be 1..={MAX_PLAYBOOK_NAME_CHARS} characters"),
        });
    }
    if !norm
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.'))
    {
        return Err(StoreError::Memory {
            reason: "playbook name may only contain letters, digits, spaces, '-', '_', or '.'"
                .to_owned(),
        });
    }
    Ok(norm)
}

fn valid_json_payload(payload: &str, label: &str) -> Result<()> {
    if payload.len() > MAX_PLAYBOOK_JSON_BYTES {
        return Err(StoreError::Memory {
            reason: format!("{label} exceeds {MAX_PLAYBOOK_JSON_BYTES} bytes"),
        });
    }
    if credential_floor().redact(payload) != payload {
        return Err(StoreError::Memory {
            reason: format!("{label} contains credential-shaped text; nothing was saved"),
        });
    }
    serde_json::from_str::<serde_json::Value>(payload).map_err(|e| StoreError::Memory {
        reason: format!("{label} is not valid JSON: {e}"),
    })?;
    Ok(())
}

fn row_to_episode(row: &rusqlite::Row<'_>) -> rusqlite::Result<MemoryEpisode> {
    Ok(MemoryEpisode {
        id: row.get(0)?,
        kind: row.get(1)?,
        scope: row.get(2)?,
        summary: row.get(3)?,
        tags: row.get(4)?,
        salience: row.get(5)?,
        task_id: row.get(6)?,
        consolidated: row.get::<_, i64>(7)? != 0,
        created_at_ms: row.get(8)?,
        last_recalled_ms: row.get(9)?,
        recall_count: row.get(10)?,
    })
}

fn row_to_note(row: &rusqlite::Row<'_>) -> rusqlite::Result<MemoryNote> {
    Ok(MemoryNote {
        id: row.get(0)?,
        category: row.get(1)?,
        scope: row.get(2)?,
        topic_key: row.get(3)?,
        text: row.get(4)?,
        confidence: row.get(5)?,
        salience: row.get(6)?,
        origin: row.get(7)?,
        status: row.get(8)?,
        superseded_by: row.get(9)?,
        evidence_count: row.get(10)?,
        recall_count: row.get(11)?,
        last_recalled_ms: row.get(12)?,
        created_at_ms: row.get(13)?,
        updated_at_ms: row.get(14)?,
    })
}

fn row_to_dream_cycle(row: &rusqlite::Row<'_>) -> rusqlite::Result<DreamCycleRecord> {
    Ok(DreamCycleRecord {
        id: row.get(0)?,
        mode: row.get(1)?,
        scope: row.get(2)?,
        episodes_scanned: row.get(3)?,
        tasks_scanned: row.get(4)?,
        notes_created: row.get(5)?,
        notes_updated: row.get(6)?,
        notes_superseded: row.get(7)?,
        notes_archived: row.get(8)?,
        playbooks_promoted: row.get(9)?,
        summary: row.get(10)?,
        created_at_ms: row.get(11)?,
    })
}

fn row_to_playbook(row: &rusqlite::Row<'_>) -> rusqlite::Result<PlaybookRecord> {
    Ok(PlaybookRecord {
        id: row.get(0)?,
        name: row.get(1)?,
        display_name: row.get(2)?,
        description: row.get(3)?,
        triggers_json: row.get(4)?,
        scope: row.get(5)?,
        parameters_json: row.get(6)?,
        steps_json: row.get(7)?,
        version: row.get(8)?,
        previous_steps_json: row.get(9)?,
        source: row.get(10)?,
        verified_successes: row.get(11)?,
        failures: row.get(12)?,
        last_used_ms: row.get(13)?,
        created_at_ms: row.get(14)?,
        updated_at_ms: row.get(15)?,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn memory_notes_self_update_reinforce_and_supersede_cleanly() {
        let store = Store::open_in_memory().unwrap();

        let first = store
            .upsert_memory_note(&NewMemoryNote {
                id: "mn-1".into(),
                category: "preference".into(),
                scope: String::new(),
                topic_key: "preferred_editor".into(),
                text: "Operator prefers VS Code for Rust projects".into(),
                confidence: 85,
                salience: 70,
                origin: "self_update".into(),
            })
            .unwrap();
        assert!(matches!(first, MemoryNoteUpsert::Created(_)));

        // Identical text reinforces evidence and salience rather than duplicating.
        let reinforced = store
            .upsert_memory_note(&NewMemoryNote {
                id: "mn-2".into(),
                category: "preference".into(),
                scope: String::new(),
                topic_key: "preferred_editor".into(),
                text: "operator prefers vs code for rust projects".into(),
                confidence: 90,
                salience: 75,
                origin: "dream_consolidation".into(),
            })
            .unwrap();
        match reinforced {
            MemoryNoteUpsert::Reinforced(note) => {
                assert_eq!(note.id, "mn-1");
                assert_eq!(note.evidence_count, 2);
                assert!(note.salience >= 80);
            }
            other => panic!("expected reinforcement, got {other:?}"),
        }

        // Contradictory update on the same topic_key supersedes the older note.
        let superseded = store
            .upsert_memory_note(&NewMemoryNote {
                id: "mn-3".into(),
                category: "preference".into(),
                scope: String::new(),
                topic_key: "preferred_editor".into(),
                text: "Operator prefers Cursor for Rust projects".into(),
                confidence: 95,
                salience: 85,
                origin: "self_update".into(),
            })
            .unwrap();
        match superseded {
            MemoryNoteUpsert::Superseded {
                previous_id,
                current,
            } => {
                assert_eq!(previous_id, "mn-1");
                assert_eq!(current.id, "mn-3");
            }
            other => panic!("expected superseding, got {other:?}"),
        }

        let active = store.active_memory_notes(None, 10).unwrap();
        assert_eq!(active.len(), 1);
        assert_eq!(active[0].id, "mn-3");
        assert!(active[0].text.contains("Cursor"));

        let hits = store.search_memory_notes("Cursor", None, 5).unwrap();
        assert_eq!(hits.len(), 1);
        assert_eq!(hits[0].note.id, "mn-3");
        // Superseded note is excluded from active search.
        assert!(store.search_memory_notes("VS Code", None, 5).unwrap().is_empty());
    }

    #[test]
    fn cognitive_writers_refuse_credentials_and_playbooks_support_versioning_and_undo() {
        let store = Store::open_in_memory().unwrap();
        let err = store
            .add_episode(&NewMemoryEpisode {
                id: "ep-secret".into(),
                kind: "conversation".into(),
                scope: String::new(),
                summary: "my key is sk-live-SYNTHETICSECRET12345".into(),
                tags: "chat".into(),
                salience: 50,
                task_id: None,
            })
            .expect_err("credentials must be refused in episodes");
        assert!(err.to_string().contains("credential"));

        let saved = store
            .save_playbook(&NewPlaybook {
                id: "pb-1".into(),
                name: "Morning Check".into(),
                display_name: "Morning Check".into(),
                description: "Check Sri Lanka time and open Gmail".into(),
                triggers_json: r#"["morning check","start my morning"]"#.into(),
                scope: String::new(),
                parameters_json: "[]".into(),
                steps_json: r#"[{"kind":"clock","scope":"sri-lanka"}]"#.into(),
                source: "taught".into(),
            })
            .unwrap();
        assert_eq!(saved.name, "morning-check");
        assert_eq!(saved.version, 1);

        let updated = store
            .save_playbook(&NewPlaybook {
                id: "pb-2".into(),
                name: "Morning Check".into(),
                display_name: "Morning Check".into(),
                description: "Check Sri Lanka time and open Gmail".into(),
                triggers_json: r#"["morning check","start my morning"]"#.into(),
                scope: String::new(),
                parameters_json: "[]".into(),
                steps_json: r#"[{"kind":"clock","scope":"sri-lanka"},{"kind":"gmail"}]"#.into(),
                source: "taught".into(),
            })
            .unwrap();
        assert_eq!(updated.version, 2);
        assert!(updated.previous_steps_json.is_some());

        let task = crate::TaskRecord::new("t-1".into(), "morning".into(), Some("test".into()), "{}".into());
        store.insert_task(&task).unwrap();
        for state in [jean_protocol::state::TaskState::Running, jean_protocol::state::TaskState::Verifying, jean_protocol::state::TaskState::Succeeded] {
            store.transition("t-1", state, None).unwrap();
        }
        store.set_outcome("t-1", "proven", "checked").unwrap();
        store
            .record_playbook_run(&updated.id, Some("t-1"), "verified_success", 42, "all good")
            .unwrap();
        let found = store.search_playbooks("start my morning", None, 5).unwrap();
        assert_eq!(found.len(), 1);
        assert_eq!(found[0].verified_successes, 1);

        let restored = store.undo_playbook("morning-check").unwrap().unwrap();
        assert_eq!(restored.version, 3);
        assert_eq!(restored.verified_successes, 0);
        assert!(restored.steps_json.contains("sri-lanka"));
        assert!(!restored.steps_json.contains("gmail"));
    }

    #[test]
    fn knowledge_skills_memory_links_and_cross_scope_queries_work_safely() {
        let store = Store::open_in_memory().unwrap();

        // Credentials must be refused in knowledge skills too.
        let secret_err = store
            .learn_skill(&NewKnowledgeSkill {
                id: "sk-sec".into(),
                slug: "secret-skill".into(),
                title: "Bad skill".into(),
                domain: "web".into(),
                abstract_pattern: "Use token ghp_1234567890abcdefghij1234567890abcdef".into(),
                applicability_tags: "web".into(),
                verification_strategy: "none".into(),
                pitfalls: String::new(),
                source_scopes: vec![],
                confidence: 80,
            }, None)
            .expect_err("credentials must be rejected in skills");
        assert!(secret_err.to_string().contains("credential"));

        let mut input = NewKnowledgeSkill {
                id: "sk-1".into(),
                slug: "web-filter-verify".into(),
                title: "Locate filter input and verify updated list".into(),
                domain: "web".into(),
                abstract_pattern: "Inspect DOM controls, fill search/filter field, click submit/filter, then read updated list container.".into(),
                applicability_tags: "web,search,filter,dom".into(),
                verification_strategy: "Confirm list container text changed cleanly".into(),
                pitfalls: "Avoid cached selectors across reloads".into(),
                source_scopes: vec!["web:site-a.test".into()],
                confidence: 78,
            };
        assert!(store.learn_skill(&input, Some("unknown")).unwrap().is_none());
        for id in ["a", "b"] {
            store.insert_task(&crate::TaskRecord::new(id.into(), "filter".into(), Some("web".into()), "{}".into())).unwrap();
            for state in [jean_protocol::state::TaskState::Running, jean_protocol::state::TaskState::Verifying, jean_protocol::state::TaskState::Succeeded] {
                store.transition(id, state, None).unwrap();
            }
            store.set_outcome(id, "proven", "checked").unwrap();
        }
        assert!(matches!(store.learn_skill(&input, Some("a")).unwrap(), Some(SkillUpsertOutcome::Created(_))));
        input.source_scopes = vec!["web:site-b.test".into()];
        input.pitfalls = "Use fresh DOM".into();
        assert!(store.learn_skill(&input, Some("a")).unwrap().is_none());
        let Some(SkillUpsertOutcome::Reinforced(transferred)) = store.learn_skill(&input, Some("b")).unwrap() else { panic!("expected a transfer") };
        assert_eq!(transferred.transfer_count, 1);
        assert_eq!(transferred.verified_successes, 2);
        assert!(transferred.source_scopes.contains("web:site-b.test"));

        let found = store.search_knowledge_skills("filter list", Some("web"), 5).unwrap();
        assert_eq!(found.len(), 1);
        assert_eq!(found[0].slug, "web-filter-verify");

        // Cross-scope notes & memory graph links
        store
            .upsert_memory_note(&NewMemoryNote {
                id: "mn-alpha".into(),
                category: "lesson".into(),
                scope: r"C:\work\alpha".into(),
                topic_key: "lesson.build".into(),
                text: "Always run cargo test inside target dev script wrapper on Windows".into(),
                confidence: 88,
                salience: 80,
                origin: "task_reflection".into(),
            })
            .unwrap();
        let xnotes = store
            .cross_scope_memory_notes(Some(r"C:\work\beta"), "Windows build cargo", 5)
            .unwrap();
        assert_eq!(xnotes.len(), 1);
        assert_eq!(xnotes[0].id, "mn-alpha");

        let link = store
            .add_memory_link(&NewMemoryLink {
                source_kind: "note".into(),
                source_id: "mn-alpha".into(),
                target_kind: "skill".into(),
                target_id: "sk-1".into(),
                relation: "generalizes".into(),
                weight: 85,
            })
            .unwrap();
        assert_eq!(link.weight, 85);
        let note_links = store.links_for("note", "mn-alpha", 10).unwrap();
        assert_eq!(note_links.len(), 1);
        assert_eq!(note_links[0].target_id, "sk-1");
    }
}
