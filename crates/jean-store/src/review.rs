//! Explicit local memory review. No provider, prompts, or tool permissions.
use super::{now_ms, Result, Store, StoreError};
use crate::memory::{normalize_for_comparison, valid_fact_scope, valid_fact_text};
use rusqlite::{params, OptionalExtension};
use serde_json::{json, Value};

fn invalid(reason: &str) -> StoreError {
    StoreError::Memory {
        reason: reason.into(),
    }
}

impl Store {
    pub fn review_memory(&self, scope: &str) -> Result<Value> {
        let scope = valid_fact_scope(scope)?;
        let sql = "
          SELECT 'fact', id, text, 'active', 0, 'operator', updated_at_ms FROM saved_facts WHERE scope=?1
          UNION ALL SELECT 'note',n.id,n.text,coalesce(q.reason,n.status),n.evidence_count,n.origin,n.updated_at_ms
            FROM memory_notes n LEFT JOIN learning_quarantine q ON q.object_id=n.id AND q.kind='note'
            WHERE n.scope=?1 AND (n.status='active' OR q.reason IS NOT NULL)
          UNION ALL SELECT 'forgotten '||kind,item_id,'Hidden from recall','recoverable',0,'local undo',0
            FROM memory_undo WHERE scope=?1 AND current IS NULL
          UNION ALL SELECT 'skill',s.id,s.title,coalesce(q.reason,CASE WHEN s.verified_successes=0 THEN 'suggestion'
            ELSE s.status END),s.verified_successes,coalesce((SELECT group_concat(task_id) FROM skill_evidence e WHERE e.slug=s.slug),'no verified source'),s.updated_at_ms
            FROM knowledge_skills s LEFT JOIN learning_quarantine q ON q.kind='skill' AND q.object_id=s.id
            WHERE EXISTS(SELECT 1 FROM json_each(s.source_scopes) WHERE value=?1)
               OR (?1='' AND (s.source_scopes='[]' OR s.source_scopes='[\"global\"]'))
          UNION ALL SELECT 'playbook',p.id,p.display_name,'revision '||p.version,p.verified_successes,
            coalesce((SELECT group_concat(task_id) FROM playbook_evidence WHERE playbook_id=p.id AND revision=p.version),'no current proof'),p.updated_at_ms
            FROM playbooks p WHERE p.scope=?1
          UNION ALL SELECT 'dream',d.id,d.summary,d.mode,d.episodes_scanned,
            coalesce((SELECT group_concat(episode_id || ' ' || reason, char(10)) FROM dream_decisions WHERE cycle_id=d.id),'no episodes'),d.created_at_ms
            FROM dream_cycles d WHERE d.scope=?1
          UNION ALL SELECT 'run',r.task_id,t.goal,coalesce(t.outcome,t.state),
            (SELECT count(*) FROM learning_steps WHERE run_id=r.task_id AND proven=1),
            r.verifier || ' · ' || coalesce(t.outcome_detail,'pending') || char(10) ||
              (SELECT group_concat(target || ' [' || verifier || '] ' || coalesce(proof_task,'no proof'),char(10))
               FROM learning_steps WHERE run_id=r.task_id),t.updated_at_ms
            FROM learning_runs r JOIN tasks t ON r.task_id=t.id WHERE r.scope=?1
          UNION ALL SELECT 'audit',cast(seq AS TEXT),action,kind,0,item_id,at_ms FROM memory_edits WHERE scope=?1
          ORDER BY 7 DESC,2";
        let mut stmt = self
            .conn
            .prepare(sql)
            .map_err(StoreError::sqlite("prepare memory review"))?;
        let rows = stmt
            .query_map([&scope], |r| {
                Ok(json!({
                    "kind":r.get::<_,String>(0)?, "id":r.get::<_,String>(1)?,
                    "text":r.get::<_,String>(2)?, "status":r.get::<_,String>(3)?,
                    "count":r.get::<_,i64>(4)?, "source":r.get::<_,String>(5)?,
                    "time":r.get::<_,i64>(6)?, "scope":scope
                }))
            })
            .map_err(StoreError::sqlite("query memory review"))?;
        let values = rows
            .collect::<rusqlite::Result<Vec<_>>>()
            .map_err(StoreError::sqlite("read memory review"))?;
        Ok(Value::Array(values))
    }

    /// Keep one reversible edit per item. The audit contains IDs only.
    pub fn edit_memory(
        &self,
        kind: &str,
        id: &str,
        scope: &str,
        action: &str,
        value: Option<&str>,
    ) -> Result<()> {
        let scope = valid_fact_scope(scope)?;
        let tx = self.learning_write()?;
        let sql = match kind {
            "fact" => "SELECT text FROM saved_facts WHERE id=?1 AND scope=?2",
            "note" => "SELECT text FROM memory_notes WHERE id=?1 AND scope=?2 AND status='active'",
            _ => return Err(invalid("Only facts and notes can be edited")),
        };
        let current = tx
            .query_row(sql, params![id, scope], |r| r.get::<_, String>(0))
            .optional()
            .map_err(StoreError::sqlite("read review item"))?;
        let replacement = match action {
            "correct" | "forget" => {
                let old = current
                    .as_ref()
                    .ok_or_else(|| invalid("Item is no longer active in this scope"))?;
                let next = if action == "correct" {
                    Some(valid_fact_text(
                        value.ok_or_else(|| invalid("Missing correction"))?,
                    )?)
                } else {
                    None
                };
                tx.execute(
                    "INSERT OR REPLACE INTO memory_undo VALUES(?1,?2,?3,?4,?5)",
                    params![kind, id, scope, old, next],
                )
                .map_err(StoreError::sqlite("stage undo"))?;
                next
            }
            "restore" | "undo" => {
                let (previous, expected) = tx
                    .query_row(
                        "SELECT previous,current FROM memory_undo
                    WHERE kind=?1 AND item_id=?2 AND scope=?3",
                        params![kind, id, scope],
                        |r| Ok((r.get::<_, String>(0)?, r.get::<_, Option<String>>(1)?)),
                    )
                    .optional()
                    .map_err(StoreError::sqlite("read undo"))?
                    .ok_or_else(|| invalid("No reversible edit"))?;
                if current != expected || (action == "restore" && current.is_some()) {
                    return Err(invalid(
                        "Item has changed. Refresh review before restoring.",
                    ));
                }
                tx.execute(
                    "DELETE FROM memory_undo WHERE kind=?1 AND item_id=?2",
                    params![kind, id],
                )
                .map_err(StoreError::sqlite("consume undo"))?;
                Some(previous)
            }
            _ => return Err(invalid("Unknown review action")),
        };
        let now = now_ms();
        let changed=match (kind,replacement) {
            ("fact",None)=>tx.execute("DELETE FROM saved_facts WHERE id=?1 AND scope=?2",params![id,scope]),
            ("fact",Some(text))=>tx.execute("INSERT INTO saved_facts(id,text,scope,norm,source,created_at_ms,updated_at_ms)
                VALUES(?1,?2,?3,?4,'operator_command',?5,?5) ON CONFLICT(id) DO UPDATE SET
                text=excluded.text,norm=excluded.norm,updated_at_ms=excluded.updated_at_ms WHERE saved_facts.scope=excluded.scope",
                params![id,text,scope,normalize_for_comparison(&text),now]),
            (_,None)=>tx.execute("UPDATE memory_notes SET status='archived',updated_at_ms=?3 WHERE id=?1 AND scope=?2",params![id,scope,now]),
            (_,Some(text))=>tx.execute("UPDATE memory_notes SET status='active', text=?3,norm=?4,updated_at_ms=?5
                WHERE id=?1 AND scope=?2 AND status IN ('active','archived') AND NOT EXISTS(
                SELECT 1 FROM memory_notes n WHERE n.scope=?2 AND n.id<>?1 AND n.status='active'
                AND n.topic_key=memory_notes.topic_key AND n.topic_key<>'')",
                params![id,scope,text,normalize_for_comparison(&text),now]),
        }.map_err(StoreError::sqlite("apply review edit"))?;
        if changed != 1 {
            return Err(invalid("A newer record prevents this edit"));
        }
        tx.execute(
            "INSERT INTO memory_edits(kind,item_id,scope,action,at_ms) VALUES(?1,?2,?3,?4,?5)",
            params![kind, id, scope, action, now],
        )
        .map_err(StoreError::sqlite("audit memory edit"))?;
        tx.commit()
            .map_err(StoreError::sqlite("commit review edit"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn edit_undo_and_restore_are_scoped_and_audited() {
        let db = Store::open_in_memory().unwrap();
        db.add_saved_fact("f", "Original", Some("alpha")).unwrap();
        assert!(db.edit_memory("fact", "f", "beta", "forget", None).is_err());
        db.edit_memory("fact", "f", "alpha", "correct", Some("Changed"))
            .unwrap();
        assert_eq!(db.saved_fact("f").unwrap().unwrap().text, "Changed");
        db.edit_memory("fact", "f", "alpha", "undo", None).unwrap();
        db.edit_memory("fact", "f", "alpha", "forget", None)
            .unwrap();
        assert!(db.saved_fact("f").unwrap().is_none());
        assert!(!db
            .review_memory("alpha")
            .unwrap()
            .to_string()
            .contains("Original"));
        db.edit_memory("fact", "f", "alpha", "restore", None)
            .unwrap();
        assert_eq!(db.saved_fact("f").unwrap().unwrap().text, "Original");
        assert_eq!(
            db.review_memory("alpha").unwrap().as_array().unwrap().len(),
            5
        );
        assert_eq!(db.review_memory("").unwrap(), json!([]));
    }
}
