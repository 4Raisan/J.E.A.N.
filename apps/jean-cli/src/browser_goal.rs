//! Autonomous exploration & execution inside an unfamiliar or dynamic webpage.
//!
//! All control, origin, and DOM-observation policy checks live inside
//! `jean_core::browser::run_interactive_goal`.

use std::process::ExitCode;

use anyhow::ensure;
use jean_core::browser::run_interactive_goal;
use jean_core::{build_model, CancelFlag, Context, TaskState};
use jean_policy::Prompter;

pub(crate) fn run(
    ctx: &mut Context,
    url: &str,
    goal: &str,
    prompt: &mut dyn Prompter,
    cancel: &CancelFlag,
) -> anyhow::Result<ExitCode> {
    let url = url.trim();
    let goal = goal.trim();
    ensure!(
        url.starts_with("https://") || url.starts_with("http://") || url.starts_with("file://"),
        "Enter a full webpage URL starting with http:// or https://."
    );
    ensure!(!goal.is_empty(), "Enter what you want J.E.A.N. to accomplish on that page.");
    ensure!(
        ctx.config.browser.enabled,
        "[browser] enabled = false: enable [browser] enabled = true before running a web task."
    );
    ensure!(
        ctx.config.model.planning_enabled(),
        "Choose a main model before running an autonomous web task."
    );
    let client = build_model(&ctx.config.model)?;
    let configured_ws = ctx.config.workspace.root.trim().to_owned();
    let scope = (!configured_ws.is_empty()).then_some(configured_ws.as_str());

    let report = run_interactive_goal(
        ctx,
        client.as_ref(),
        url,
        goal,
        scope,
        prompt,
        cancel.atomic(),
    )?;

    if report.state == TaskState::Succeeded {
        println!("result: {}", report.summary);
        if !report.evidence.trim().is_empty() {
            println!("evidence: {}", report.evidence);
        }
        if !report.url.is_empty() {
            println!("url: {}", report.url);
        }
        if let Some(shot) = &report.screenshot {
            println!("Screenshot: {}", shot.display());
        }
        Ok(ExitCode::SUCCESS)
    } else {
        println!("result: {}", report.summary);
        if let Some(shot) = &report.screenshot {
            println!("Screenshot: {}", shot.display());
        }
        Ok(ExitCode::from(1))
    }
}
