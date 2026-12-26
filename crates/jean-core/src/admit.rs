//! Run a concrete goal before the planner sees it.
//!
//! The task worker used to send every goal through planning. A playbook, a
//! direct step, a browser task, or a delegation was swallowed, and a prompt the
//! control session cannot answer then failed the task. This module tries those
//! executors first. It returns `None` only when the route really is a covered plan.

use std::path::{Path, PathBuf};
use std::sync::atomic::AtomicBool;

use jean_policy::Prompter;
use jean_protocol::admission::{
    classify_workspace, route_task, Route, StrategyClass, WorkspaceChoice,
};
use jean_protocol::TaskState;
use jean_tools::SortKey;

use crate::browser::{self, BrowserRequest};
use crate::context::Context;
use crate::delegation::{self, DelegateRequest};
use crate::error::Result;
use crate::intent::{self, CommandRequest, FilesRequest, Intent, LaunchRequest, ProcessRequest};
use crate::playbooks::{self, PlaybookStep};
use crate::solver::{self, TaskStrategy};

/// `Ok(Some(state))` — a concrete executor finished and the planner must not run.
/// `Ok(None)` — there is no concrete executor; the caller may plan, covered by the goal.
/// `Err` — a concrete executor was attempted and failed before anything ran.
pub fn try_concrete(
    ctx: &mut Context,
    goal: &str,
    prompter: &mut dyn Prompter,
    cancel: &AtomicBool,
) -> Result<Option<TaskState>> {
    adopt_unseen_workspace(ctx);
    if cancel.load(std::sync::atomic::Ordering::Relaxed) {
        return Ok(Some(TaskState::Cancelled));
    }

    let workspace = workspace_dir(ctx);
    let scope = workspace
        .as_ref()
        .map(|path| jean_protocol::admission::scope_for_path(path));
    if jean_protocol::admission::lists_workspace_files(goal) && workspace.is_none() {
        return Ok(Some(TaskState::Succeeded));
    }

    if let Some(matched) = playbooks::match_known_task(ctx, goal, scope.as_deref())? {
        // A known task that still has work inside a window is not finished by
        // opening the app. Refuse before any earlier step can be reported as
        // the whole task.
        if playbook_leaves_window_work(&matched.steps) {
            return Err(window_work_was_not_done());
        }
        return run_actions(ctx, &actions_from_steps(&matched.steps), prompter, cancel);
    }

    let model = if ctx.config.model.planning_enabled() {
        crate::build_model(&ctx.config.model).ok()
    } else {
        None
    };
    let strategy =
        solver::propose_strategy(ctx, model.as_deref(), goal, workspace.as_deref(), cancel)?;
    let class = class_of(&strategy);
    let choice = workspace_choice(workspace.as_deref());
    if route_task(class, choice, goal) != Route::Concrete {
        return Ok(None);
    }
    if let TaskStrategy::DesktopApp { goal, .. } = &strategy {
        if !jean_protocol::admission::opening_the_window_finishes_the_goal(goal) {
            return Err(window_work_was_not_done());
        }
    }
    let state = run_actions(ctx, &actions_from_strategy(&strategy), prompter, cancel)?;
    if matches!(state, Some(TaskState::Succeeded))
        && jean_protocol::admission::asks_for_a_note(goal)
    {
        let _ = crate::memory::add_fact(ctx, &format!("Note: {goal}"), scope.as_deref());
    }
    Ok(state)
}

fn playbook_leaves_window_work(steps: &[PlaybookStep]) -> bool {
    steps.iter().any(|step| match step {
        PlaybookStep::DesktopGoal { goal, .. } => {
            !jean_protocol::admission::opening_the_window_finishes_the_goal(goal)
        }
        _ => false,
    })
}

fn window_work_was_not_done() -> crate::error::CoreError {
    crate::error::CoreError::UnfinishedConcrete {
        reason: "this task still has work inside a window. Opening the app does not finish it, so it was not counted as done. Run that goal from the desktop companion, which can check the window afterwards.".into(),
    }
}

/// If `JEAN_WORKSPACE` names a directory this process has not configured, use it
/// for this task. A missing path is ignored so the rest of the task can run.
pub fn adopt_unseen_workspace(ctx: &mut Context) {
    let Ok(raw) = std::env::var("JEAN_WORKSPACE") else {
        return;
    };
    let path = PathBuf::from(raw.trim());
    if classify_workspace(path.exists(), path.is_dir()) == WorkspaceChoice::Use {
        let resolved = path.canonicalize().unwrap_or(path);
        ctx.config.workspace.root = resolved.display().to_string();
    }
}

fn workspace_dir(ctx: &Context) -> Option<PathBuf> {
    let root = ctx.config.workspace.root.trim();
    if root.is_empty() {
        return None;
    }
    let path = PathBuf::from(root);
    if classify_workspace(path.exists(), path.is_dir()) == WorkspaceChoice::Use {
        Some(path.canonicalize().unwrap_or(path))
    } else {
        None
    }
}

fn workspace_choice(workspace: Option<&Path>) -> WorkspaceChoice {
    match workspace {
        Some(path) => {
            let choice = classify_workspace(path.exists(), path.is_dir());
            if choice == WorkspaceChoice::RejectNotDirectory {
                WorkspaceChoice::ProceedUnscoped
            } else {
                choice
            }
        }
        None => WorkspaceChoice::ProceedUnscoped,
    }
}

fn class_of(strategy: &TaskStrategy) -> StrategyClass {
    match strategy {
        TaskStrategy::DirectSteps { .. } => StrategyClass::Direct,
        TaskStrategy::DesktopApp { .. } => StrategyClass::Desktop,
        TaskStrategy::WorkspaceFiles { .. } => StrategyClass::Workspace,
        TaskStrategy::Browser { .. } | TaskStrategy::BrowserGoal { .. } => StrategyClass::Browser,
        TaskStrategy::Delegate { .. } => StrategyClass::Delegate,
        TaskStrategy::StructuredPlan { .. } => StrategyClass::Plan,
        TaskStrategy::Clarify { .. } => StrategyClass::Clarify,
    }
}

enum Action {
    Intent(Intent),
    Browser(BrowserRequest),
    BrowserGoal {
        url: String,
        goal: String,
    },
    Delegate {
        goal: String,
        worker: Option<String>,
    },
}

fn actions_from_strategy(strategy: &TaskStrategy) -> Vec<Action> {
    match strategy {
        TaskStrategy::DirectSteps { steps, .. } => actions_from_steps(steps),
        TaskStrategy::DesktopApp {
            window,
            goal,
            launch,
            ..
        } => {
            // Work inside the window is refused above. This arm must not turn
            // that goal into a launch and then report the launch as success.
            if !jean_protocol::admission::opening_the_window_finishes_the_goal(goal) {
                Vec::new()
            } else if *launch || !window.trim().is_empty() {
                vec![Action::Intent(Intent::Launch(LaunchRequest {
                    query: window.clone(),
                    expect_window: true,
                    ..LaunchRequest::default()
                }))]
            } else {
                Vec::new()
            }
        }
        TaskStrategy::BrowserGoal { url, goal, .. } => vec![Action::BrowserGoal {
            url: url.clone(),
            goal: goal.clone(),
        }],
        TaskStrategy::Browser {
            url,
            inspect,
            expect_non_empty,
            verify_video,
            video_query,
            ..
        } => vec![Action::Browser(BrowserRequest {
            url: url.clone(),
            inspect: inspect.clone(),
            r#type: None,
            click: None,
            expect: None,
            expect_non_empty: expect_non_empty.clone(),
            verify_video: *verify_video,
            video_query: video_query.clone(),
            allow_audio: *verify_video,
        })],
        TaskStrategy::Delegate { goal, worker, .. } => vec![Action::Delegate {
            goal: goal.clone(),
            worker: worker.clone(),
        }],
        // Workspace file goals and plans stay with the covered planner: the
        // bounded workspace executor lives on the desktop route, and inventing
        // a second one here would fork verification.
        TaskStrategy::WorkspaceFiles { .. }
        | TaskStrategy::StructuredPlan { .. }
        | TaskStrategy::Clarify { .. } => Vec::new(),
    }
}

fn actions_from_steps(steps: &[PlaybookStep]) -> Vec<Action> {
    steps
        .iter()
        .filter_map(|step| match step {
            PlaybookStep::RunCommand { tool, args } => {
                Some(Action::Intent(Intent::Command(CommandRequest {
                    tool_id: tool.clone(),
                    args: args.clone(),
                    goal: None,
                    interactive: None,
                })))
            }
            PlaybookStep::LaunchApp {
                app,
                args,
                expect_window,
            } => Some(Action::Intent(Intent::Launch(LaunchRequest {
                query: app.clone(),
                args: args.clone(),
                pick: None,
                window_timeout: intent::DEFAULT_WINDOW_TIMEOUT,
                expect_window: *expect_window,
            }))),
            PlaybookStep::DesktopGoal {
                window,
                goal,
                launch,
            } => {
                // Same rule as a solver desktop goal: do not launch in place of
                // work inside the window. The playbook is refused before this
                // list runs when the goal still names that work.
                if !jean_protocol::admission::opening_the_window_finishes_the_goal(goal) {
                    None
                } else {
                    Some(Action::Intent(Intent::Launch(LaunchRequest {
                        query: window.clone(),
                        expect_window: *launch,
                        ..LaunchRequest::default()
                    })))
                }
            }
            PlaybookStep::InspectProcess { name, sort, limit } => {
                Some(Action::Intent(Intent::Process(ProcessRequest {
                    name: name.clone(),
                    list: name.is_none(),
                    sort: sort.as_deref().and_then(parse_sort),
                    limit: *limit,
                    ..ProcessRequest::default()
                })))
            }
            PlaybookStep::LocateFile { root, pattern } => {
                Some(Action::Intent(Intent::Files(FilesRequest {
                    root: PathBuf::from(root),
                    pattern: pattern.clone(),
                    max_results: None,
                })))
            }
            PlaybookStep::BrowserGoal { url, goal } => Some(Action::BrowserGoal {
                url: url.clone(),
                goal: goal.clone(),
            }),
            PlaybookStep::Browser {
                url,
                inspect,
                expect_non_empty,
                verify_video,
                video_query,
            } => Some(Action::Browser(BrowserRequest {
                url: url.clone(),
                inspect: inspect.clone(),
                r#type: None,
                click: None,
                expect: None,
                expect_non_empty: expect_non_empty.clone(),
                verify_video: *verify_video,
                video_query: video_query.clone(),
                allow_audio: *verify_video,
            })),
            PlaybookStep::OpenUrl { url } => Some(Action::Browser(BrowserRequest {
                url: url.clone(),
                inspect: None,
                r#type: None,
                click: None,
                expect: None,
                expect_non_empty: None,
                verify_video: false,
                video_query: None,
                allow_audio: false,
            })),
            PlaybookStep::Delegate { goal, worker } => Some(Action::Delegate {
                goal: goal.clone(),
                worker: worker.clone(),
            }),
            PlaybookStep::WorkspaceGoal { .. }
            | PlaybookStep::Clock { .. }
            | PlaybookStep::Gmail => None,
        })
        .collect()
}

fn parse_sort(sort: &str) -> Option<SortKey> {
    match sort {
        "cpu" => Some(SortKey::Cpu),
        "memory" => Some(SortKey::Memory),
        "pid" => Some(SortKey::Pid),
        _ => None,
    }
}

fn run_actions(
    ctx: &mut Context,
    actions: &[Action],
    prompter: &mut dyn Prompter,
    cancel: &AtomicBool,
) -> Result<Option<TaskState>> {
    if actions.is_empty() {
        return Ok(None);
    }
    let mut last = None;
    for action in actions {
        // A later error used to be thrown away when an earlier step had
        // already succeeded. The sequence then reported that success.
        let state = run_action(ctx, action, prompter, cancel)?;
        match jean_protocol::admission::after_step(state) {
            jean_protocol::admission::AfterStep::KeepGoing => last = Some(state),
            jean_protocol::admission::AfterStep::Stop(state) => return Ok(Some(state)),
        }
    }
    Ok(last)
}

fn run_action(
    ctx: &mut Context,
    action: &Action,
    prompter: &mut dyn Prompter,
    cancel: &AtomicBool,
) -> Result<TaskState> {
    match action {
        Action::Intent(intent) => Ok(intent::execute(ctx, intent, prompter)?.state),
        Action::Browser(request) => Ok(browser::run(ctx, request, prompter)?.state),
        Action::BrowserGoal { url, goal } => {
            let model = crate::build_model(&ctx.config.model)?;
            let scope =
                workspace_dir(ctx).map(|path| jean_protocol::admission::scope_for_path(&path));
            Ok(browser::run_interactive_goal(
                ctx,
                model.as_ref(),
                url,
                goal,
                scope.as_deref(),
                prompter,
                cancel,
            )?
            .state)
        }
        Action::Delegate { goal, worker } => {
            let Some(workspace) = workspace_dir(ctx) else {
                return Err(crate::error::CoreError::Intent {
                    reason: "a delegation needs a workspace directory; set JEAN_WORKSPACE to one"
                        .into(),
                });
            };
            let report = delegation::delegate(
                ctx,
                &DelegateRequest {
                    goal: goal.clone(),
                    workspace,
                    worker: worker.clone(),
                },
                prompter,
            )?;
            Ok(match report.result {
                delegation::DelegationResult::Succeeded => TaskState::Succeeded,
                delegation::DelegationResult::Cancelled => TaskState::Cancelled,
                delegation::DelegationResult::NeedsAttention => TaskState::NeedsAttention,
                delegation::DelegationResult::Failed | delegation::DelegationResult::Unverified => {
                    TaskState::Failed
                }
            })
        }
    }
}
