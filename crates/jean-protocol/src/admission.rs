//! Decisions for three gaps the session used to close on:
//! an unseen workspace, a voice interruption, and a concrete task that arrived
//! while planning was the only route.
//!
//! The functions are pure so the same answers are used by the solver, the task
//! worker, the desktop route, and the voice session. None of them grants a
//! permission; they only choose whether work continues.

use crate::TaskState;

/// What a caller can say about a workspace path without touching policy.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum WorkspaceChoice {
    /// The path is a directory. It may be one this installation has never configured.
    Use,
    /// There is no directory to adopt. Non-file work still runs.
    ProceedUnscoped,
    /// The path exists and is not a directory.
    RejectNotDirectory,
}

/// Classify a workspace the caller has already statted.
///
/// A missing path is not a reason to refuse the task. A directory is usable
/// even when it has never appeared in configuration.
pub fn classify_workspace(exists: bool, is_dir: bool) -> WorkspaceChoice {
    if is_dir {
        WorkspaceChoice::Use
    } else if !exists {
        WorkspaceChoice::ProceedUnscoped
    } else {
        WorkspaceChoice::RejectNotDirectory
    }
}

/// Which executor a goal is allowed to reach.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StrategyClass {
    Playbook,
    Direct,
    Desktop,
    Workspace,
    Browser,
    Delegate,
    Plan,
    Clarify,
}

/// What the session does with that class.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Route {
    /// A concrete executor. The planner must not replace this goal.
    Concrete,
    /// The planner may run, covered by the operator's own goal, without a
    /// prompt per step and without treating an unseen workspace as fatal.
    CoveredPlan,
    /// A pure question with no imperative, and a workspace that exists.
    Ask,
}

/// Route a goal.
///
/// An unseen workspace (`ProceedUnscoped`) never ends in [`Route::Ask`]: the
/// task continues. A concrete class is never handed to the planner. A clarify
/// that still contains an imperative becomes a covered plan instead of a stop.
pub fn route_task(class: StrategyClass, workspace: WorkspaceChoice, goal: &str) -> Route {
    let concrete = matches!(
        class,
        StrategyClass::Playbook
            | StrategyClass::Direct
            | StrategyClass::Desktop
            | StrategyClass::Workspace
            | StrategyClass::Browser
            | StrategyClass::Delegate
    );
    if concrete {
        return Route::Concrete;
    }
    if workspace == WorkspaceChoice::ProceedUnscoped {
        return Route::CoveredPlan;
    }
    if class == StrategyClass::Clarify && !clarify_blocks_task(goal) {
        return Route::CoveredPlan;
    }
    if class == StrategyClass::Clarify && clarify_blocks_task(goal) {
        return Route::Ask;
    }
    Route::CoveredPlan
}

/// The order asks for a note to be kept. A missing folder does not cancel that.
pub fn asks_for_a_note(goal: &str) -> bool {
    let lower = goal.to_ascii_lowercase();
    ["write a note", "write note", "make a note", "save a note"]
        .iter()
        .any(|phrase| lower.contains(phrase))
}

/// A workspace path with the Windows `\\?\` prefix removed, so a note saved
/// during a task is the same scope a person types later.
pub fn scope_for_path(path: &std::path::Path) -> String {
    let text = path.display().to_string().replace('/', "\\");
    if let Some(rest) = text.strip_prefix(r"\\?\UNC\") {
        format!(r"\\{rest}")
    } else if let Some(rest) = text.strip_prefix(r"\\?\") {
        rest.to_owned()
    } else {
        text
    }
}

/// The whole order is "list the workspace files", and nothing else.
pub fn lists_workspace_files(goal: &str) -> bool {
    let lower = goal
        .trim()
        .trim_end_matches(['.', '!', '?'])
        .to_ascii_lowercase();
    matches!(
        lower.as_str(),
        "list files in the workspace"
            | "list files in workspace"
            | "list workspace files"
            | "list the workspace files"
            | "list the files in the workspace"
            | "list the files in my workspace"
    )
}

/// A clarify stops the task only when the goal is a question with no imperative.
pub fn clarify_blocks_task(goal: &str) -> bool {
    let trimmed = goal.trim();
    if trimmed.is_empty() {
        return true;
    }
    let lower = trimmed.to_ascii_lowercase();
    let question = trimmed.ends_with('?');
    question && !has_imperative(&lower)
}

fn has_imperative(lower: &str) -> bool {
    const VERBS: &[&str] = &[
        "open",
        "check",
        "run",
        "fix",
        "create",
        "write",
        "read",
        "list",
        "search",
        "play",
        "launch",
        "start",
        "stop",
        "find",
        "show",
        "make",
        "build",
        "test",
        "deploy",
        "update",
        "delete",
        "move",
        "copy",
        "summarize",
        "inspect",
        "verify",
        "install",
        "commit",
        "push",
        "rename",
        "edit",
        "add",
        "remove",
    ];
    lower
        .split(|c: char| !c.is_ascii_alphanumeric())
        .any(|word| VERBS.contains(&word))
}

/// Whether a voice-worker refusal retires the whole voice session.
///
/// Turn-local refusals (busy, stale interrupt, cancelled capture) leave the
/// session up. A worker that cannot speak or was never configured does not.
pub fn refusal_ends_voice_session(reason: &str) -> bool {
    let lower = reason.to_ascii_lowercase();
    const BENIGN: &[&str] = &[
        "voice is busy",
        "interrupt first",
        "playback is active",
        "interrupt before",
        "stale utterance",
        "invalid or stale",
        "push-to-talk",
        "nothing is playing",
        "already active",
        "capture cancelled",
        "capture discarded",
        "deadline expired",
    ];
    !BENIGN.iter().any(|needle| lower.contains(needle))
}

/// What the voice session is doing right now.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct VoiceTurnState {
    pub speaking: Option<u64>,
    pub listening: Option<u64>,
}

/// What the operator just did to that turn.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum VoiceAction {
    BeginCapture,
    Interrupt { utterance: u64 },
    CaptureDeadline,
}

/// How the turn changes. `session_alive` is always the intended result of an
/// interruption: barge-in, talk-over, and cancel do not retire the worker.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct VoiceEffect {
    pub cancel_speech: bool,
    pub cancel_listening: bool,
    pub start_capture: bool,
    pub session_alive: bool,
    /// The id is not the utterance that is playing. Do not stop the newer one.
    pub stale: bool,
    /// A capture is already open. Do not open a second one.
    pub busy: bool,
}

/// What to do after one concrete step has a state.
///
/// A step that is not [`TaskState::Succeeded`] ends the sequence. The caller
/// must report that state, not an earlier success, and must not run the next step.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AfterStep {
    /// This step succeeded. Another step may run.
    KeepGoing,
    /// This step did not succeed. This state is the result of the sequence.
    Stop(TaskState),
}

/// Decide whether the next concrete step may run.
pub fn after_step(state: TaskState) -> AfterStep {
    if state == TaskState::Succeeded {
        AfterStep::KeepGoing
    } else {
        AfterStep::Stop(state)
    }
}

/// Opening the window is the whole desktop goal only when the goal names no
/// further work inside that window.
///
/// "Open Calculator" can finish by launching Calculator. "Open Calculator and
/// click 2 plus 2" cannot: the click was not performed, so a launch is not
/// the outcome.
pub fn opening_the_window_finishes_the_goal(goal: &str) -> bool {
    goal.trim().is_empty()
}

/// Apply a barge-in, an interrupt, or a capture deadline.
pub fn voice_effect(state: &VoiceTurnState, action: VoiceAction) -> VoiceEffect {
    let mut effect = VoiceEffect {
        cancel_speech: false,
        cancel_listening: false,
        start_capture: false,
        session_alive: true,
        stale: false,
        busy: false,
    };
    match action {
        VoiceAction::CaptureDeadline => {
            effect.cancel_listening = state.listening.is_some();
        }
        VoiceAction::BeginCapture if state.listening.is_some() => {
            effect.busy = true;
        }
        VoiceAction::BeginCapture => {
            effect.cancel_speech = state.speaking.is_some();
            effect.start_capture = true;
        }
        VoiceAction::Interrupt { utterance } => {
            if state.speaking == Some(utterance) {
                effect.cancel_speech = true;
            } else if state.speaking.is_some() {
                effect.stale = true;
            } else if state.listening.is_some() {
                effect.cancel_listening = true;
            } else {
                effect.stale = true;
            }
        }
    }
    effect
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_missing_workspace_does_not_block_and_a_new_directory_is_usable() {
        assert_eq!(
            classify_workspace(false, false),
            WorkspaceChoice::ProceedUnscoped
        );
        assert_eq!(classify_workspace(true, true), WorkspaceChoice::Use);
        assert_eq!(
            classify_workspace(true, false),
            WorkspaceChoice::RejectNotDirectory
        );
    }

    #[test]
    fn an_unseen_workspace_and_a_concrete_task_proceed_instead_of_stopping() {
        let route = route_task(
            StrategyClass::Clarify,
            WorkspaceChoice::ProceedUnscoped,
            "Check git status and write a note",
        );
        assert_eq!(route, Route::CoveredPlan);

        let adopted = route_task(
            StrategyClass::Clarify,
            WorkspaceChoice::Use,
            "rename the export function in the billing module",
        );
        assert_eq!(adopted, Route::CoveredPlan);

        assert_eq!(
            route_task(
                StrategyClass::Direct,
                WorkspaceChoice::ProceedUnscoped,
                "check what is using my RAM",
            ),
            Route::Concrete,
            "a direct step must not be handed to the planner"
        );
        assert_eq!(
            route_task(
                StrategyClass::Playbook,
                WorkspaceChoice::Use,
                "check the git status in my repository",
            ),
            Route::Concrete
        );
    }

    #[test]
    fn a_pure_question_can_ask_and_an_imperative_cannot_be_swallowed_by_clarify() {
        assert!(clarify_blocks_task("which file?"));
        assert!(!clarify_blocks_task("check git status and write a note"));
        assert_eq!(
            route_task(StrategyClass::Clarify, WorkspaceChoice::Use, "which file?"),
            Route::Ask
        );
        assert_eq!(
            route_task(
                StrategyClass::Plan,
                WorkspaceChoice::Use,
                "check git status and write a note",
            ),
            Route::CoveredPlan
        );
    }

    #[test]
    fn barge_in_and_cancel_keep_the_voice_session() {
        let speaking = VoiceTurnState {
            speaking: Some(4),
            listening: None,
        };
        let barge = voice_effect(&speaking, VoiceAction::BeginCapture);
        assert!(barge.session_alive);
        assert!(barge.cancel_speech);
        assert!(barge.start_capture);
        assert!(!barge.stale);

        let listening = VoiceTurnState {
            speaking: None,
            listening: Some(9),
        };
        let cancel = voice_effect(&listening, VoiceAction::Interrupt { utterance: 0 });
        assert!(cancel.session_alive);
        assert!(cancel.cancel_listening);
        assert!(!cancel.cancel_speech);
        assert!(!cancel.stale);

        let deadline = voice_effect(&listening, VoiceAction::CaptureDeadline);
        assert!(deadline.session_alive && deadline.cancel_listening);

        let stale = voice_effect(&speaking, VoiceAction::Interrupt { utterance: 2 });
        assert!(stale.session_alive);
        assert!(stale.stale);
        assert!(
            !stale.cancel_speech,
            "a stale interrupt must not stop the newer utterance"
        );

        assert!(!refusal_ends_voice_session("stale utterance interruption"));
        assert!(!refusal_ends_voice_session("capture cancelled"));
        assert!(!refusal_ends_voice_session("push-to-talk deadline expired"));
        assert!(refusal_ends_voice_session("voice is not configured"));
    }

    #[test]
    fn a_step_that_did_not_succeed_ends_the_sequence() {
        assert_eq!(after_step(TaskState::Succeeded), AfterStep::KeepGoing);
        assert_eq!(
            after_step(TaskState::Failed),
            AfterStep::Stop(TaskState::Failed)
        );
        assert_eq!(
            after_step(TaskState::Cancelled),
            AfterStep::Stop(TaskState::Cancelled)
        );
        assert_eq!(
            after_step(TaskState::NeedsAttention),
            AfterStep::Stop(TaskState::NeedsAttention)
        );

        // An earlier success is not the outcome once a later step has stopped.
        let mut outcome = None;
        for state in [
            TaskState::Succeeded,
            TaskState::Failed,
            TaskState::Succeeded,
        ] {
            match after_step(state) {
                AfterStep::KeepGoing => outcome = Some(state),
                AfterStep::Stop(state) => {
                    outcome = Some(state);
                    break;
                }
            }
        }
        assert_eq!(outcome, Some(TaskState::Failed));
    }

    #[test]
    fn opening_a_window_does_not_finish_a_goal_that_still_names_work() {
        assert!(opening_the_window_finishes_the_goal(""));
        assert!(opening_the_window_finishes_the_goal("   "));
        assert!(!opening_the_window_finishes_the_goal("click 2 plus 2"));
        assert!(!opening_the_window_finishes_the_goal("pause"));
    }

    #[test]
    fn a_note_and_a_file_list_are_named_orders() {
        assert!(asks_for_a_note("check git status and write a note"));
        assert!(!asks_for_a_note("open notepad"));
        assert!(lists_workspace_files("list files in the workspace"));
        assert!(!lists_workspace_files(
            "list files in the workspace and delete them"
        ));
        assert_eq!(
            scope_for_path(std::path::Path::new(r"\\?\C:\work\notes")),
            r"C:\work\notes"
        );
    }
}
