//! Local reminders, countdown timers, and recurring companion notifications (`jean remind ...`).

use std::process::ExitCode;

use anyhow::{bail, ensure};
use clap::Subcommand;
use jean_core::Context;
use jean_store::format_ms;

use crate::memory::terminal;

#[derive(Subcommand)]
#[command(
    after_help = "Examples:\n  jean remind add \"Stretch and hydrate\" --in 20m\n  jean remind add \"Pasta timer\" --in 8m --kind timer\n  jean remind add \"Standup\" --at \"09:30\"\n  jean remind add \"Drink water\" --every 1h\n  jean remind list\n  jean remind due --notify --json"
)]
pub enum RemindCommand {
    /// Add a reminder, countdown timer, or recurring companion alert.
    Add {
        message: String,
        /// Relative duration (`30s`, `5m`, `1h30m`, `2 hours`, `half an hour`).
        #[arg(long = "in", conflicts_with = "at")]
        in_dur: Option<String>,
        /// Next local wall-clock time (`14:30`, `2:30 pm`, `9 am`).
        #[arg(long, conflicts_with = "in_dur")]
        at: Option<String>,
        /// Repeat interval (`30m`, `1h`, `2 hours`). Sets initial due time too if `--in`/`--at` omitted.
        #[arg(long)]
        every: Option<String>,
        /// Kind override (`reminder`, `timer`, `recurring`).
        #[arg(long)]
        kind: Option<String>,
        #[arg(long)]
        json: bool,
    },
    /// List pending (or all) reminders and timers.
    List {
        #[arg(long)]
        all: bool,
        #[arg(long, default_value_t = 25)]
        limit: usize,
        #[arg(long)]
        json: bool,
    },
    /// Cancel a pending reminder or timer by ID, prefix, or matching text.
    Cancel {
        target: String,
        #[arg(long)]
        json: bool,
    },
    /// Atomically claim and print all reminders due now.
    Due {
        /// Also deliver a Windows desktop toast notification for each due reminder.
        #[arg(long)]
        notify: bool,
        #[arg(long)]
        json: bool,
    },
}

pub fn parse_duration_secs(raw: &str) -> anyhow::Result<i64> {
    let cleaned = raw
        .trim()
        .to_ascii_lowercase()
        .replace("half an hour", "30m")
        .replace("an hour", "1h")
        .replace("a minute", "1m")
        .replace("a second", "1s");
    let cleaned = cleaned.trim();
    ensure!(!cleaned.is_empty(), "duration must not be empty");

    let mut total_secs: i64 = 0;
    let mut matched_any = false;
    let bytes = cleaned.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        while i < bytes.len() && (bytes[i].is_ascii_whitespace() || bytes[i] == b',') {
            i += 1;
        }
        if i >= bytes.len() {
            break;
        }
        if cleaned[i..].starts_with("and")
            && bytes.get(i + 3).is_some_and(|c| c.is_ascii_whitespace())
        {
            i += 3;
            continue;
        }
        let num_start = i;
        while i < bytes.len() && bytes[i].is_ascii_digit() {
            i += 1;
        }
        if num_start == i {
            bail!("expected a number in duration {raw:?}");
        }
        let qty: i64 = cleaned[num_start..i].parse()?;
        ensure!(qty > 0, "duration value must be greater than zero");
        while i < bytes.len() && bytes[i].is_ascii_whitespace() {
            i += 1;
        }
        let unit_start = i;
        while i < bytes.len() && bytes[i].is_ascii_alphabetic() {
            i += 1;
        }
        let unit = &cleaned[unit_start..i];
        let mult = match unit {
            "s" | "sec" | "secs" | "second" | "seconds" => 1,
            "m" | "min" | "mins" | "minute" | "minutes" | "" => 60,
            "h" | "hr" | "hrs" | "hour" | "hours" => 3600,
            "d" | "day" | "days" => 86400,
            other => bail!("unknown time unit {other:?} in duration {raw:?}"),
        };
        total_secs = total_secs
            .checked_add(qty.saturating_mul(mult))
            .ok_or_else(|| anyhow::anyhow!("duration is too large"))?;
        matched_any = true;
    }
    ensure!(matched_any && total_secs > 0, "invalid duration {raw:?}");
    Ok(total_secs)
}

pub fn parse_clock_hm(raw: &str) -> anyhow::Result<(u32, u32)> {
    let text = raw.trim().to_ascii_lowercase().replace('.', "");
    let (time_part, am_pm) = if let Some(rest) = text.strip_suffix("am") {
        (rest.trim(), Some(false))
    } else if let Some(rest) = text.strip_suffix("pm") {
        (rest.trim(), Some(true))
    } else {
        (text.as_str(), None)
    };
    let (h_str, m_str) = match time_part.split_once(':') {
        Some((h, m)) => (h.trim(), m.trim()),
        None => (time_part.trim(), "0"),
    };
    let mut hour: u32 = h_str
        .parse()
        .map_err(|_| anyhow::anyhow!("invalid clock hour in {raw:?}"))?;
    let minute: u32 = m_str
        .parse()
        .map_err(|_| anyhow::anyhow!("invalid clock minute in {raw:?}"))?;
    ensure!(minute < 60, "minute out of range in {raw:?}");
    if let Some(is_pm) = am_pm {
        ensure!((1..=12).contains(&hour), "12-hour clock hour out of range in {raw:?}");
        hour = match (hour, is_pm) {
            (12, false) => 0,
            (12, true) => 12,
            (h, true) => h + 12,
            (h, false) => h,
        };
    } else {
        ensure!(hour < 24, "24-hour clock hour out of range in {raw:?}");
    }
    Ok((hour, minute))
}

pub fn next_clock_due_ms(
    now_ms: i64,
    cur_hour: u32,
    cur_min: u32,
    cur_sec: u32,
    target_hour: u32,
    target_min: u32,
) -> i64 {
    let cur_sod = i64::from(cur_hour) * 3600 + i64::from(cur_min) * 60 + i64::from(cur_sec);
    let target_sod = i64::from(target_hour) * 3600 + i64::from(target_min) * 60;
    let delta_secs = if target_sod > cur_sod {
        target_sod - cur_sod
    } else {
        86400 - cur_sod + target_sod
    };
    now_ms.saturating_add(delta_secs.saturating_mul(1000))
}

#[cfg(windows)]
fn local_hms() -> (u32, u32, u32) {
    #[repr(C)]
    #[derive(Default)]
    struct WinSystemTime {
        year: u16,
        month: u16,
        day_of_week: u16,
        day: u16,
        hour: u16,
        minute: u16,
        second: u16,
        millis: u16,
    }
    #[link(name = "kernel32")]
    extern "system" {
        fn GetLocalTime(lp_system_time: *mut WinSystemTime);
    }
    let mut st = WinSystemTime::default();
    unsafe { GetLocalTime(&mut st) };
    (u32::from(st.hour), u32::from(st.minute), u32::from(st.second))
}

#[cfg(not(windows))]
fn local_hms() -> (u32, u32, u32) {
    let secs = (jean_store::now_ms() / 1000).rem_euclid(86400) as u32;
    (secs / 3600, (secs % 3600) / 60, secs % 60)
}

pub fn run_command(ctx: &mut Context, action: Option<RemindCommand>) -> anyhow::Result<ExitCode> {
    ctx.prepare_for_writing()?;
    let command = action.unwrap_or(RemindCommand::List {
        all: false,
        limit: 25,
        json: false,
    });
    match command {
        RemindCommand::Add {
            message,
            in_dur,
            at,
            every,
            kind,
            json,
        } => {
            let now = jean_store::now_ms();
            let repeat_secs = every.as_deref().map(parse_duration_secs).transpose()?;
            let due_at_ms = if let Some(dur) = in_dur.as_deref() {
                let secs = parse_duration_secs(dur)?;
                now.saturating_add(secs.saturating_mul(1000))
            } else if let Some(clock) = at.as_deref() {
                let (th, tm) = parse_clock_hm(clock)?;
                let (ch, cm, cs) = local_hms();
                next_clock_due_ms(now, ch, cm, cs, th, tm)
            } else if let Some(secs) = repeat_secs {
                now.saturating_add(secs.saturating_mul(1000))
            } else {
                bail!("specify --in <duration>, --at <time>, or --every <interval>");
            };
            let resolved_kind = match kind.as_deref() {
                Some(k) => k,
                None if repeat_secs.is_some() => "recurring",
                None => "reminder",
            };
            let id = format!("rem-{}", jean_protocol::ipc::new_task_id());
            let clean_msg = ctx.redactor.redact(message.trim());
            let record = ctx.store.add_reminder(
                &id,
                &clean_msg,
                resolved_kind,
                due_at_ms,
                repeat_secs,
            )?;
            if json {
                println!("{}", serde_json::to_string(&record)?);
            } else {
                println!(
                    "result: scheduled {} {} at {} — {}",
                    terminal(&record.kind),
                    terminal(&record.id),
                    format_ms(record.due_at_ms),
                    terminal(&record.message),
                );
            }
            Ok(ExitCode::SUCCESS)
        }
        RemindCommand::List { all, limit, json } => {
            let rows = ctx.store.list_reminders(all, limit)?;
            if json {
                println!("{}", serde_json::to_string(&rows)?);
            } else if rows.is_empty() {
                println!("No pending reminders or timers.");
            } else {
                for r in rows {
                    let repeat = r
                        .repeat_interval_secs
                        .map(|s| format!(" every {s}s"))
                        .unwrap_or_default();
                    println!(
                        "{}\t[{} · {}{}]\tdue={}\t{}",
                        terminal(&r.id),
                        terminal(&r.kind),
                        terminal(&r.status),
                        repeat,
                        format_ms(r.due_at_ms),
                        terminal(&r.message),
                    );
                }
            }
            Ok(ExitCode::SUCCESS)
        }
        RemindCommand::Cancel { target, json } => {
            let Some(cancelled) = ctx.store.cancel_reminder(&target)? else {
                anyhow::bail!("no pending reminder matched {target:?}");
            };
            if json {
                println!("{}", serde_json::to_string(&cancelled)?);
            } else {
                println!(
                    "result: cancelled {} — {}",
                    terminal(&cancelled.id),
                    terminal(&cancelled.message),
                );
            }
            Ok(ExitCode::SUCCESS)
        }
        RemindCommand::Due { notify, json } => {
            let due = ctx.store.claim_due_reminders(jean_store::now_ms())?;
            if notify {
                for r in &due {
                    let title = if r.kind == "timer" {
                        "J.E.A.N. Timer Done"
                    } else {
                        "J.E.A.N. Reminder"
                    };
                    let _ = jean_core::notify::deliver(&ctx.config.ui, title, &r.message);
                }
            }
            if json {
                println!("{}", serde_json::to_string(&due)?);
            } else if due.is_empty() {
                println!("no reminders due");
            } else {
                for r in due {
                    println!(
                        "due\t{}\t[{}]\t{}",
                        terminal(&r.id),
                        terminal(&r.kind),
                        terminal(&r.message),
                    );
                }
            }
            Ok(ExitCode::SUCCESS)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn duration_and_clock_parsers_handle_common_companion_phrases() {
        assert_eq!(parse_duration_secs("30s").unwrap(), 30);
        assert_eq!(parse_duration_secs("5m").unwrap(), 300);
        assert_eq!(parse_duration_secs("1h 30m").unwrap(), 5400);
        assert_eq!(parse_duration_secs("2 hours and 10 minutes").unwrap(), 7800);
        assert_eq!(parse_duration_secs("half an hour").unwrap(), 1800);
        assert!(parse_duration_secs("0m").is_err());

        assert_eq!(parse_clock_hm("14:30").unwrap(), (14, 30));
        assert_eq!(parse_clock_hm("2:30 pm").unwrap(), (14, 30));
        assert_eq!(parse_clock_hm("12 am").unwrap(), (0, 0));
        assert_eq!(parse_clock_hm("12:15 pm").unwrap(), (12, 15));

        let t0 = 1_700_000_000_000i64;
        // Same day 300s later
        assert_eq!(next_clock_due_ms(t0, 10, 0, 0, 10, 5), t0 + 300_000);
        // Past time rolls to tomorrow
        assert_eq!(
            next_clock_due_ms(t0, 10, 5, 0, 10, 0),
            t0 + (86400 - 300) * 1000
        );
    }
}
