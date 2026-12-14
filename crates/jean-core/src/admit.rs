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
    let scope = workspace.as_ref().map(|p| p.display().to_string());
    if let Some(matched) = playbooks::match_known_task(ctx, goal, scope.as_deref())? {
        return run_actions(ctx, &actions_from_steps(&matched.steps), prompter);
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
    run_actions(ctx, &actions_from_strategy(&strategy), prompter)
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
        TaskStrategy::Browser { .. } => StrategyClass::Browser,
        TaskStrategy::Delegate { .. } => StrategyClass::Delegate,
        TaskStrategy::StructuredPlan { .. } => StrategyClass::Plan,
        TaskStrategy::Clarify { .. } => StrategyClass::Clarify,
    }
}

enum Action {
    Intent(Intent),
    Browser(BrowserRequest),
    Delegate {
        goal: String,
        worker: Option<String>,
    },
}

fn actions_from_strategy(strategy: &TaskStrategy) -> Vec<Action> {
    match strategy {
        TaskStrategy::DirectSteps { steps, .. } => actions_from_steps(steps),
        TaskStrategy::DesktopApp { window, launch, .. } => {
            if *launch || !window.trim().is_empty() {
                vec![Action::Intent(Intent::Launch(LaunchRequest {
                    query: window.clone(),
                    expect_window: true,
                    ..LaunchRequest::default()
                }))]
            } else {
                Vec::new()
            }
        }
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
            PlaybookStep::DesktopGoal { window, launch, .. } => {
                Some(Action::Intent(Intent::Launch(LaunchRequest {
                    query: window.clone(),
                    expect_window: *launch,
                    ..LaunchRequest::default()
                })))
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
) -> Result<Option<TaskState>> {
    if actions.is_empty() {
        return Ok(None);
    }
    let mut last = None;
    for action in actions {
        // A later error used to be thrown away when an earlier step had
        // already succeeded. The sequence then reported that success.
        let state = run_action(ctx, action, prompter)?;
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
) -> Result<TaskState> {
    match action {
        Action::Intent(intent) => Ok(intent::execute(ctx, intent, prompter)?.state),
        Action::Browser(request) => Ok(browser::run(ctx, request, prompter)?.state),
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
