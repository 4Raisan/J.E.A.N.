//! One transaction may include several existing memory writers. SQLite savepoints
//! nest, so an interrupted outer write also rolls back the inner evidence claims.
use super::{Connection, Result, Store, StoreError, TaskRecord, TaskState};
use rusqlite::params;

pub(crate) struct LearningWrite<'a> {
    conn: &'a Connection,
    finished: bool,
}

impl std::ops::Deref for LearningWrite<'_> {
    type Target = Connection;
    fn deref(&self) -> &Connection {
        self.conn
    }
}

impl LearningWrite<'_> {
    pub fn commit(mut self) -> rusqlite::Result<()> {
        self.conn.execute_batch("RELEASE jean_learning")?;
        self.finished = true;
        Ok(())
    }
}

impl Drop for LearningWrite<'_> {
    fn drop(&mut self) {
        if !self.finished {
            let _ = self
                .conn
                .execute_batch("ROLLBACK TO jean_learning; RELEASE jean_learning");
        }
    }
}

impl Store {
    pub(crate) fn learning_write(&self) -> Result<LearningWrite<'_>> {
        self.conn
            .execute_batch("SAVEPOINT jean_learning")
            .map_err(StoreError::sqlite("begin learning"))?;
        Ok(LearningWrite {
            conn: &self.conn,
            finished: false,
        })
    }

    pub fn begin_learning_run(
        &self,
        task: &TaskRecord,
        scope: &str,
        targets: &[(String, String)],
        revision: Option<i64>,
        retry_of: Option<&str>,
    ) -> Result<()> {
        let tx = self.learning_write()?;
        let scope = super::memory::valid_fact_scope(scope)?;
        let verifier = targets
            .iter()
            .map(|x| x.1.as_str())
            .collect::<Vec<_>>()
            .join("/");
        let root = match retry_of {
            Some(parent) => tx.query_row(
                "SELECT r.root_id FROM learning_runs r JOIN tasks t ON t.id=r.task_id
                 WHERE r.task_id=?1 AND r.scope=?2 AND t.goal=?3 AND r.verifier=?4 AND r.revision IS ?5",
                params![parent,scope,task.goal,verifier,revision], |r| r.get::<_,String>(0))
                .map_err(StoreError::sqlite("validate retry ancestry"))?,
            None => task.id.clone(),
        };
        if let Some(parent) = retry_of {
            let mut stmt = tx
                .prepare(
                    "SELECT target,verifier FROM learning_steps WHERE run_id=?1 ORDER BY ordinal",
                )
                .map_err(StoreError::sqlite("read retry contract"))?;
            let original = stmt
                .query_map([parent], |r| {
                    Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?))
                })
                .map_err(StoreError::sqlite("read retry steps"))?
                .collect::<rusqlite::Result<Vec<_>>>()
                .map_err(StoreError::sqlite("collect retry steps"))?;
            if original != targets || self.require_task(parent)?.tool_id != task.tool_id {
                return Err(StoreError::Memory {
                    reason: "Retry target or playbook changed".into(),
                });
            }
        }
        self.insert_task(task)?;
        self.transition(&task.id, TaskState::Running, None)?;
        tx.execute(
            "INSERT INTO learning_runs VALUES(?1,?2,?3,?4,?5,?6,?7,?8)",
            params![
                task.id,
                scope,
                task.tool_id,
                verifier,
                revision,
                targets.len() as i64,
                retry_of,
                root
            ],
        )
        .map_err(StoreError::sqlite("start learning run"))?;
        for (i, (target, check)) in targets.iter().enumerate() {
            tx.execute(
                "INSERT INTO learning_steps(run_id,ordinal,target,verifier) VALUES(?1,?2,?3,?4)",
                params![task.id, i as i64, target, check],
            )
            .map_err(StoreError::sqlite("record target"))?;
        }
        tx.commit()
            .map_err(StoreError::sqlite("commit learning run"))
    }

    pub fn check_learning_step(
        &self,
        run: &str,
        i: usize,
        child: &str,
        verified: bool,
    ) -> Result<()> {
        self.conn
            .execute(
                "UPDATE learning_steps SET proof_task=?3,proven=(?4 AND verifier<>'unverified' AND EXISTS(
            SELECT 1 FROM tasks WHERE id=?3 AND state='succeeded' AND outcome='proven'))
            WHERE run_id=?1 AND ordinal=?2 AND proof_task IS NULL AND ?3<>?1
            AND NOT EXISTS(SELECT 1 FROM learning_steps WHERE proof_task=?3)",
                params![run, i as i64, child, verified],
            )
            .map_err(StoreError::sqlite("record step proof"))?;
        Ok(())
    }

    pub fn finish_learning_run(&self, id: &str, completed: bool, detail: &str) -> Result<bool> {
        let tx = self.learning_write()?;
        let task = self.require_task(id)?;
        if task.state != TaskState::Running {
            return Ok(
                task.state == TaskState::Succeeded && task.outcome.as_deref() == Some("proven")
            );
        }
        let proven:bool=completed && tx.query_row(
            "SELECT step_count=(SELECT count(DISTINCT proof_task) FROM learning_steps WHERE run_id=?1 AND proven=1)
             AND NOT EXISTS (SELECT 1 FROM learning_runs other JOIN tasks t ON t.id=other.task_id
                 WHERE other.root_id=r.root_id AND t.outcome='proven')
             FROM learning_runs r WHERE task_id=?1",[id],|r|r.get(0)).map_err(StoreError::sqlite("check run proof"))?;
        if proven {
            self.transition(id, TaskState::Verifying, None)?;
            self.transition(id, TaskState::Succeeded, None)?;
        } else {
            self.transition(
                id,
                if completed {
                    TaskState::NeedsAttention
                } else {
                    TaskState::Failed
                },
                Some(detail),
            )?;
        }
        self.set_outcome(
            id,
            if proven {
                "proven"
            } else if completed {
                "uncertain"
            } else {
                "failed"
            },
            detail,
        )?;
        tx.commit().map_err(StoreError::sqlite("finish run"))?;
        Ok(proven)
    }

    pub fn hidden_skill_ids(&self) -> Result<std::collections::BTreeSet<String>> {
        let mut stmt = self
            .conn
            .prepare(
                "SELECT DISTINCT l.target_id FROM memory_links l
            LEFT JOIN memory_notes n ON n.id=l.source_id
            WHERE l.source_kind='note' AND l.target_kind='skill' AND l.relation='generalizes'
              AND (n.id IS NULL OR n.status='archived' OR EXISTS(
                  SELECT 1 FROM memory_undo u WHERE u.kind='note' AND u.item_id=l.source_id))",
            )
            .map_err(StoreError::sqlite("prepare hidden skills"))?;
        let rows = stmt
            .query_map([], |r| r.get(0))
            .map_err(StoreError::sqlite("query hidden skills"))?;
        rows.collect::<rusqlite::Result<_>>()
            .map_err(StoreError::sqlite("read hidden skills"))
    }

    pub fn pending_dream_tasks(&self, scope: &str) -> Result<Vec<TaskRecord>> {
        let mut stmt=self.conn.prepare("SELECT t.id FROM tasks t LEFT JOIN learning_runs r ON r.task_id=t.id
            WHERE coalesce(r.scope,'')=?1 AND ((t.state='succeeded' AND t.outcome='proven') OR t.state='failed')
            AND NOT EXISTS(SELECT 1 FROM memory_episodes e WHERE e.task_id=t.id AND e.kind=
                CASE t.state WHEN 'failed' THEN 'task_failure' ELSE 'task_success' END)
            AND NOT EXISTS(SELECT 1 FROM learning_steps s WHERE s.proof_task=t.id)
            ORDER BY t.created_at_ms,t.id LIMIT 50").map_err(StoreError::sqlite("pending dream tasks"))?;
        let ids = stmt
            .query_map([scope], |r| r.get::<_, String>(0))
            .map_err(StoreError::sqlite("pending task IDs"))?;
        ids.map(|id| self.require_task(&id.map_err(StoreError::sqlite("pending task ID"))?))
            .collect()
    }

    /// Persist the first observation even when its matching run arrives days later.
    pub fn matching_runs(&self, task: &TaskRecord, scope: &str) -> Result<Vec<String>> {
        let intent = super::memory::normalize_for_comparison(&task.goal);
        let tool = task.tool_id.as_deref().unwrap_or("task");
        self.conn.execute("INSERT OR IGNORE INTO dream_candidates
            SELECT t.id,coalesce(r.root_id,t.id),?2,?3,?4,coalesce(r.verifier,'legacy-proven')
            FROM tasks t LEFT JOIN learning_runs r ON r.task_id=t.id
            WHERE t.id=?1 AND t.state='succeeded' AND t.outcome='proven' AND (r.scope IS NULL OR r.scope=?2)
            AND NOT EXISTS(SELECT 1 FROM learning_steps s WHERE s.proof_task=t.id)",
            params![task.id,scope,intent,tool]).map_err(StoreError::sqlite("queue evidence"))?;
        let mut stmt = self
            .conn
            .prepare(
                "SELECT d.task_id FROM dream_candidates d JOIN dream_candidates c
            USING(scope,intent,target_type,verifier) WHERE c.task_id=?1 AND c.scope=?2
            ORDER BY d.task_id",
            )
            .map_err(StoreError::sqlite("match runs"))?;
        let rows = stmt
            .query_map(params![task.id, scope], |r| r.get(0))
            .map_err(StoreError::sqlite("read matches"))?;
        rows.collect::<rusqlite::Result<Vec<_>>>()
            .map_err(StoreError::sqlite("collect matches"))
    }

    pub fn dream_decision(&self, episode: &str, cycle: &str, reason: &str) -> Result<()> {
        self.conn
            .execute(
                "INSERT INTO dream_decisions VALUES(?1,?2,?3) ON CONFLICT(episode_id) DO UPDATE SET reason=excluded.reason,cycle_id=excluded.cycle_id",
                params![episode, cycle, reason],
            )
            .map_err(StoreError::sqlite("dream decision"))?;
        Ok(())
    }
}

pub struct LearningBatch<'a>(LearningWrite<'a>);
impl LearningBatch<'_> {
    pub fn commit(self) -> Result<()> {
        self.0
            .commit()
            .map_err(StoreError::sqlite("commit learning batch"))
    }
}
impl Store {
    pub fn learning_batch(&self) -> Result<LearningBatch<'_>> {
        self.learning_write().map(LearningBatch)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn task(id: &str) -> TaskRecord {
        TaskRecord::new(
            id.into(),
            "Check inventory".into(),
            Some("inventory".into()),
            "{}".into(),
        )
    }
    fn verified(db: &Store, id: &str) {
        db.insert_task(&task(id)).unwrap();
        for state in [
            TaskState::Running,
            TaskState::Verifying,
            TaskState::Succeeded,
        ] {
            db.transition(id, state, None).unwrap();
        }
        db.set_outcome(id, "proven", "confirmed").unwrap();
    }
    #[test]
    fn every_step_needs_distinct_proof_and_retries_share_credit() {
        let db = Store::open_in_memory().unwrap();
        let targets = [
            ("A".into(), "file-match".into()),
            ("B".into(), "file-match".into()),
        ];
        for (run, parent) in [("one", None), ("two", Some("one")), ("three", Some("two"))] {
            db.begin_learning_run(&task(run), "demo", &targets, None, parent)
                .unwrap();
            for i in 0..2 {
                let id = format!("{run}-{i}");
                verified(&db, &id);
                db.check_learning_step(run, i, &id, run != "one" || i == 0)
                    .unwrap();
                db.check_learning_step(run, i, &id, true).unwrap();
            }
            let ok = db.finish_learning_run(run, true, "checked").unwrap();
            assert_eq!(ok, run == "two");
            assert_eq!(db.finish_learning_run(run, true, "duplicate").unwrap(), ok);
        }
        assert!(db
            .begin_learning_run(&task("bad"), "elsewhere", &targets, None, Some("two"))
            .is_err());
        assert!(db.task("bad").unwrap().is_none());
        assert!(db.pending_dream_tasks("").unwrap().is_empty());
        assert_eq!(db.pending_dream_tasks("demo").unwrap().len(), 1);
    }
}
