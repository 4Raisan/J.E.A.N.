//! Persisted local reminders, countdown timers, and recurring companion checks.

use rusqlite::{params, OptionalExtension};
use serde::Serialize;

use crate::{now_ms, Result, Store, StoreError};

pub const MAX_REMINDER_MESSAGE_CHARS: usize = 500;

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct ReminderRecord {
    pub id: String,
    pub message: String,
    pub kind: String,
    pub due_at_ms: i64,
    pub repeat_interval_secs: Option<i64>,
    pub status: String,
    pub created_at_ms: i64,
    pub fired_at_ms: Option<i64>,
}

fn row_to_reminder(row: &rusqlite::Row<'_>) -> rusqlite::Result<ReminderRecord> {
    Ok(ReminderRecord {
        id: row.get(0)?,
        message: row.get(1)?,
        kind: row.get(2)?,
        due_at_ms: row.get(3)?,
        repeat_interval_secs: row.get(4)?,
        status: row.get(5)?,
        created_at_ms: row.get(6)?,
        fired_at_ms: row.get(7)?,
    })
}

impl Store {
    pub fn add_reminder(
        &self,
        id: &str,
        message: &str,
        kind: &str,
        due_at_ms: i64,
        repeat_interval_secs: Option<i64>,
    ) -> Result<ReminderRecord> {
        let id = id.trim();
        if id.is_empty() || id.len() > 64 {
            return Err(StoreError::Memory {
                reason: "reminder id must be between 1 and 64 characters".to_owned(),
            });
        }
        let message = message.trim();
        let char_count = message.chars().count();
        if char_count == 0 || char_count > MAX_REMINDER_MESSAGE_CHARS {
            return Err(StoreError::Memory {
                reason: format!(
                    "reminder message must be between 1 and {MAX_REMINDER_MESSAGE_CHARS} characters"
                ),
            });
        }
        if !matches!(kind, "reminder" | "timer" | "recurring") {
            return Err(StoreError::Memory {
                reason: format!("invalid reminder kind {kind:?}"),
            });
        }
        if let Some(secs) = repeat_interval_secs {
            if secs <= 0 {
                return Err(StoreError::Memory {
                    reason: "repeat interval must be greater than zero seconds".to_owned(),
                });
            }
        } else if kind == "recurring" {
            return Err(StoreError::Memory {
                reason: "recurring reminders require repeat_interval_secs".to_owned(),
            });
        }

        let created_at_ms = now_ms();
        self.conn
            .execute(
                "INSERT INTO reminders
                 (id, message, kind, due_at_ms, repeat_interval_secs, status, created_at_ms, fired_at_ms)
                 VALUES (?1, ?2, ?3, ?4, ?5, 'pending', ?6, NULL)",
                params![id, message, kind, due_at_ms, repeat_interval_secs, created_at_ms],
            )
            .map_err(StoreError::sqlite("insert reminder"))?;

        Ok(ReminderRecord {
            id: id.to_owned(),
            message: message.to_owned(),
            kind: kind.to_owned(),
            due_at_ms,
            repeat_interval_secs,
            status: "pending".to_owned(),
            created_at_ms,
            fired_at_ms: None,
        })
    }

    pub fn list_reminders(&self, include_all: bool, limit: usize) -> Result<Vec<ReminderRecord>> {
        let limit = limit.clamp(1, 200) as i64;
        let sql = if include_all {
            "SELECT id, message, kind, due_at_ms, repeat_interval_secs, status, created_at_ms, fired_at_ms
             FROM reminders
             ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'fired' THEN 1 ELSE 2 END,
                      due_at_ms ASC
             LIMIT ?1"
        } else {
            "SELECT id, message, kind, due_at_ms, repeat_interval_secs, status, created_at_ms, fired_at_ms
             FROM reminders
             WHERE status = 'pending'
             ORDER BY due_at_ms ASC
             LIMIT ?1"
        };
        let mut stmt = self
            .conn
            .prepare(sql)
            .map_err(StoreError::sqlite("prepare list reminders"))?;
        let rows = stmt
            .query_map(params![limit], row_to_reminder)
            .map_err(StoreError::sqlite("query list reminders"))?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row.map_err(StoreError::sqlite("read reminder row"))?);
        }
        Ok(out)
    }

    pub fn cancel_reminder(&self, id_or_query: &str) -> Result<Option<ReminderRecord>> {
        let needle = id_or_query.trim();
        if needle.is_empty() {
            return Err(StoreError::Memory {
                reason: "enter a reminder ID or matching text to cancel".to_owned(),
            });
        }
        let tx = self
            .conn
            .unchecked_transaction()
            .map_err(StoreError::sqlite("begin cancel reminder"))?;

        let exact = tx
            .query_row(
                "SELECT id, message, kind, due_at_ms, repeat_interval_secs, status, created_at_ms, fired_at_ms
                 FROM reminders WHERE id = ?1 AND status = 'pending'",
                params![needle],
                row_to_reminder,
            )
            .optional()
            .map_err(StoreError::sqlite("lookup exact reminder"))?;

        let target = if let Some(found) = exact {
            found
        } else {
            let mut stmt = tx
                .prepare(
                    "SELECT id, message, kind, due_at_ms, repeat_interval_secs, status, created_at_ms, fired_at_ms
                     FROM reminders WHERE status = 'pending' ORDER BY due_at_ms ASC",
                )
                .map_err(StoreError::sqlite("prepare pending reminders for cancel"))?;
            let rows = stmt
                .query_map([], row_to_reminder)
                .map_err(StoreError::sqlite("query pending reminders for cancel"))?;
            let lower = needle.to_ascii_lowercase();
            let mut matches = Vec::new();
            for row in rows {
                let r = row.map_err(StoreError::sqlite("read reminder for cancel"))?;
                if r.id.to_ascii_lowercase().starts_with(&lower)
                    || r.message.to_ascii_lowercase().contains(&lower)
                {
                    matches.push(r);
                }
            }
            drop(stmt);
            match matches.len() {
                0 => return Ok(None),
                1 => matches.into_iter().next().expect("checked len"),
                n => {
                    return Err(StoreError::Memory {
                        reason: format!(
                            "{n} pending reminders matched {needle:?}; specify the exact reminder ID"
                        ),
                    });
                }
            }
        };

        let changed = tx
            .execute(
                "UPDATE reminders SET status = 'cancelled' WHERE id = ?1 AND status = 'pending'",
                params![target.id],
            )
            .map_err(StoreError::sqlite("update cancelled reminder"))?;
        tx.commit()
            .map_err(StoreError::sqlite("commit cancel reminder"))?;
        if changed == 0 {
            return Ok(None);
        }
        Ok(Some(ReminderRecord {
            status: "cancelled".to_owned(),
            ..target
        }))
    }

    /// Atomically claim all pending reminders whose `due_at_ms <= at_ms`.
    ///
    /// One-shot reminders/timers transition to `fired`; recurring reminders advance to their
    /// next future interval so no reminder ever double-fires.
    pub fn claim_due_reminders(&self, at_ms: i64) -> Result<Vec<ReminderRecord>> {
        let tx = self
            .conn
            .unchecked_transaction()
            .map_err(StoreError::sqlite("begin claim due reminders"))?;
        let due_rows = {
            let mut stmt = tx
                .prepare(
                    "SELECT id, message, kind, due_at_ms, repeat_interval_secs, status, created_at_ms, fired_at_ms
                     FROM reminders
                     WHERE status = 'pending' AND due_at_ms <= ?1
                     ORDER BY due_at_ms ASC",
                )
                .map_err(StoreError::sqlite("prepare due reminders"))?;
            let rows = stmt
                .query_map(params![at_ms], row_to_reminder)
                .map_err(StoreError::sqlite("query due reminders"))?;
            let mut collected = Vec::new();
            for row in rows {
                collected.push(row.map_err(StoreError::sqlite("read due reminder"))?);
            }
            collected
        };

        let mut claimed = Vec::new();
        for mut row in due_rows {
            if let Some(interval_secs) = row.repeat_interval_secs.filter(|s| *s > 0) {
                let step_ms = interval_secs.saturating_mul(1000).max(1);
                let mut next_due = row.due_at_ms.saturating_add(step_ms);
                while next_due <= at_ms {
                    next_due = next_due.saturating_add(step_ms);
                }
                let changed = tx
                    .execute(
                        "UPDATE reminders
                         SET due_at_ms = ?2, fired_at_ms = ?3
                         WHERE id = ?1 AND status = 'pending' AND due_at_ms = ?4",
                        params![row.id, next_due, at_ms, row.due_at_ms],
                    )
                    .map_err(StoreError::sqlite("advance recurring reminder"))?;
                if changed == 1 {
                    row.due_at_ms = next_due;
                    row.fired_at_ms = Some(at_ms);
                    claimed.push(row);
                }
            } else {
                let changed = tx
                    .execute(
                        "UPDATE reminders
                         SET status = 'fired', fired_at_ms = ?2
                         WHERE id = ?1 AND status = 'pending'",
                        params![row.id, at_ms],
                    )
                    .map_err(StoreError::sqlite("mark reminder fired"))?;
                if changed == 1 {
                    row.status = "fired".to_owned();
                    row.fired_at_ms = Some(at_ms);
                    claimed.push(row);
                }
            }
        }
        tx.commit()
            .map_err(StoreError::sqlite("commit claim due reminders"))?;
        Ok(claimed)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reminders_fire_once_advance_when_recurring_and_cancel_by_id_or_query() {
        let store = Store::open_in_memory().unwrap();
        let t0 = 1_700_000_000_000i64;

        store
            .add_reminder("r-one", "Check build results", "reminder", t0 + 1000, None)
            .unwrap();
        store
            .add_reminder(
                "r-rec",
                "Drink water",
                "recurring",
                t0 + 1000,
                Some(60),
            )
            .unwrap();
        store
            .add_reminder("r-later", "Call Alex", "timer", t0 + 120_000, None)
            .unwrap();

        // Before due time: nothing fires.
        assert!(store.claim_due_reminders(t0).unwrap().is_empty());

        // At t0 + 1500: both r-one and r-rec fire.
        let due = store.claim_due_reminders(t0 + 1500).unwrap();
        assert_eq!(due.len(), 2);
        assert_eq!(due[0].id, "r-one");
        assert_eq!(due[0].status, "fired");
        assert_eq!(due[1].id, "r-rec");
        assert_eq!(due[1].status, "pending");
        assert_eq!(due[1].due_at_ms, t0 + 61_000);

        // Calling again immediately must NOT double-fire either one.
        assert!(store.claim_due_reminders(t0 + 1500).unwrap().is_empty());

        // Pending list excludes fired r-one and keeps r-rec + r-later.
        let pending = store.list_reminders(false, 20).unwrap();
        assert_eq!(
            pending.iter().map(|r| r.id.as_str()).collect::<Vec<_>>(),
            vec!["r-rec", "r-later"]
        );

        // Cancel by keyword substring.
        let cancelled = store.cancel_reminder("Alex").unwrap().unwrap();
        assert_eq!(cancelled.id, "r-later");
        assert_eq!(cancelled.status, "cancelled");

        // Cancel recurring by id.
        let cancelled_rec = store.cancel_reminder("r-rec").unwrap().unwrap();
        assert_eq!(cancelled_rec.status, "cancelled");
        assert!(store.list_reminders(false, 20).unwrap().is_empty());
    }
}
