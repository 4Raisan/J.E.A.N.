//! Phase 3's browser workflow, run against a real installed Chrome over a real CDP session.
//!
//! [`browser.rs`](browser.rs) checks the gates, which is what makes them testable without a browser:
//! a disabled subsystem, an origin outside the allowlist, and a missing executable all refuse before a
//! process exists. This file does the opposite job. It starts the browser J.E.A.N. configures — the one
//! already installed, as a child, in a profile J.E.A.N. created, on a debugging endpoint J.E.A.N. chose
//! — opens a page J.E.A.N. wrote itself, and checks the four things the phase owes: that the page was
//! navigated, read, acted upon with a real input event, and **judged by a second read the page had to
//! satisfy**.
//!
//! The fixture is deliberately the least interesting page imaginable: one file, no network, a button
//! that writes text into a paragraph, and a guard that refuses to say anything was sent when the input
//! was left empty. That guard is what makes the second scenario mean something: the page can decline,
//! and J.E.A.N. reports the decline as `not_proven` rather than reporting that its own click worked.
//!
//! If this machine has no installed browser, every test here says so and passes without asserting —
//! detection is a blocker reported by the command, not a browser downloaded by a test.

use std::io::{Read, Write};
use std::net::{Shutdown, TcpListener};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::thread::JoinHandle;
use std::time::Duration;

use jean_core::browser::{run, run_interactive_goal, BrowserRequest};
use jean_core::{ChatReply, ChatRequest, Context, ModelClient, ModelError, ProviderInfo, TaskState};
use jean_policy::ScriptedPrompt;

static ENV_LOCK: Mutex<()> = Mutex::new(());

fn toml_path(path: &Path) -> String {
    format!("\"{}\"", path.display().to_string().replace('\\', "\\\\"))
}

fn posix(path: &Path) -> String {
    path.display().to_string().replace('\\', "/")
}

/// A page whose final text can only be produced by typing and then clicking.
const FIXTURE: &str = r#"<!doctype html>
<html lang="en">
  <head><meta charset="utf-8" /><title>J.E.A.N. browser fixture</title></head>
  <body>
    <h1 id="heading">Local fixture, nothing on the network</h1>
    <p>Status: <strong id="status">not sent</strong></p>
    <label for="name">Message</label>
    <input id="name" type="text" />
    <button id="send" type="button">Send</button>
    <script>
      document.getElementById("send").addEventListener("click", function () {
        var value = document.getElementById("name").value;
        document.getElementById("status").textContent = value.length
          ? "sent: " + value
          : "refused: nothing to send";
      });
    </script>
  </body>
</html>
"#;

/// One scenario: a data directory with `[browser] enabled`, a fixture page, and nothing else on it.
///
/// Returns `None` when no browser can be found, which the tests report rather than pretend around.
fn scenario(tag: &str) -> Option<(PathBuf, String, Context, MutexGuard<'static, ()>)> {
    let found = jean_core::browser::detected()?;
    let dir = std::env::temp_dir().join(format!(
        "jean-browser-live-{}-{}-{}",
        tag,
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .ok()?
            .as_nanos()
    ));
    std::fs::create_dir_all(&dir).expect("the data directory must be creatable");
    let page = dir.join("fixture.html");
    std::fs::write(&page, FIXTURE).expect("the fixture page must be writable");
    std::fs::write(
        dir.join("tools.toml"),
        "config_version = 1\n\n[[tool]]\nid = \"echo.tool\"\nkind = \"shell\"\ncommand = \"cmd.exe\"\
         \nverify = { method = \"none\" }\n",
    )
    .unwrap();
    std::fs::write(
        dir.join("jean.toml"),
        format!(
            "config_version = 1\n\n[workspace]\nroot = {}\n\n[browser]\nenabled = true\n\
             headless = true\nstartup_timeout_secs = 40\naction_timeout_secs = 30\n\
             max_page_bytes = 65536\nbrowser_path = {}\n\
             allowed_origins = [\"file\", \"http://127.0.0.1\"]\n",
            toml_path(&dir),
            toml_path(&found),
        ),
    )
    .expect("the configuration must be writable");

    let guard = ENV_LOCK
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner());
    std::env::set_var("JEAN_DATA_DIR", &dir);
    let ctx = Context::load(None).expect("a valid data directory must load");
    assert!(
        ctx.config.browser.enabled,
        "the fixture must be in the browser configuration"
    );
    let url = format!("file:///{}", posix(&page));
    Some((dir, url, ctx, guard))
}

fn cleanup(dir: &Path) {
    let _ = std::fs::remove_dir_all(dir);
}

#[test]
fn a_page_is_navigated_read_acted_on_and_then_proven_by_a_second_read() {
    let Some((dir, url, mut ctx, _guard)) = scenario("proven") else {
        eprintln!("skipped: this machine has no installed browser for J.E.A.N. to own");
        return;
    };
    let typed = "hello from jean";
    let report = run(
        &mut ctx,
        &BrowserRequest {
            url: url.clone(),
            inspect: Some("#status".to_owned()),
            r#type: Some(("#name".to_owned(), typed.to_owned())),
            click: Some("#send".to_owned()),
            expect: Some(("#status".to_owned(), format!("sent: {typed}"))),
            ..Default::default()
        },
        &mut ScriptedPrompt::default(),
    )
    .expect("a workflow that completes is a report, not an error");

    // Navigate.
    assert_eq!(report.url, url);
    let pid = report.pid.expect("a browser process J.E.A.N. started");
    assert!(pid > 0);
    // Inspect: the baseline was read *before* anything was done to the page.
    assert_eq!(
        report.before.as_deref(),
        Some("not sent"),
        "the page said this before the interaction: {:?}",
        report.steps
    );
    assert!(!report.excerpt.is_empty(), "the page's own markup was read");
    assert!(!report.truncated, "a fixture this size is not capped");
    assert_eq!(report.title, "J.E.A.N. browser fixture");
    // Interact, then verify from a separate read.
    assert_eq!(
        report.after.as_deref(),
        Some(format!("sent: {typed}").as_str()),
        "the element was read back after the click"
    );
    assert_eq!(
        report.verdict.label(),
        "proven",
        "{}",
        report.verdict.detail()
    );
    assert_eq!(report.state, TaskState::Succeeded);
    // The second witness: the rendered page, kept where the operator can look at it.
    let shot = report.screenshot.clone().expect("a screenshot was taken");
    assert!(shot.is_file(), "{} was not written", shot.display());
    assert!(
        std::fs::metadata(&shot)
            .map(|m| m.len() > 1024)
            .unwrap_or(false),
        "a screenshot of a page with text in it is not tiny"
    );

    // Recorded, not merely returned.
    let events = ctx
        .store
        .events(&report.task_id)
        .expect("the task's events");
    let kinds: Vec<&str> = events.iter().map(|e| e.kind.as_str()).collect();
    assert!(
        kinds.contains(&"browser_action"),
        "each step is a task event: {kinds:?}"
    );
    assert!(
        kinds.contains(&"verification_recorded"),
        "the check is a task event: {kinds:?}"
    );
    let task = ctx.store.require_task(&report.task_id).unwrap();
    assert_eq!(task.state, TaskState::Succeeded);
    assert_eq!(task.outcome.as_deref(), Some("proven"));
    let audit = std::fs::read_to_string(&ctx.paths.audit).unwrap_or_default();
    assert!(
        audit.contains("drive_browser"),
        "the workflow is audited as its own kind of act: {audit}"
    );

    // The profile J.E.A.N. made is disposed of, and the artifact directory kept only the screenshot.
    let artifacts = dir.join("artifacts");
    let mut profiles = Vec::new();
    for entry in std::fs::read_dir(&artifacts).expect("the artifact directory exists") {
        let run = entry.expect("one artifact directory").path();
        if run.join("profile").exists() {
            profiles.push(run);
        }
    }
    assert!(
        profiles.is_empty(),
        "a disposable profile was left behind: {profiles:?}"
    );
    cleanup(&dir);
}

#[test]
fn a_page_that_declines_produces_not_proven_and_a_failed_task() {
    // The click is dispatched and the page *answers* it — by refusing, because nothing was typed. A
    // workflow that reported success because its own action returned OK would be worthless; this is the
    // case that shows the verdict comes from the page.
    let Some((dir, url, mut ctx, _guard)) = scenario("not-proven") else {
        eprintln!("skipped: this machine has no installed browser for J.E.A.N. to own");
        return;
    };
    let report = run(
        &mut ctx,
        &BrowserRequest {
            url,
            inspect: None,
            r#type: None,
            click: Some("#send".to_owned()),
            expect: Some(("#status".to_owned(), "sent: anything".to_owned())),
            ..Default::default()
        },
        &mut ScriptedPrompt::default(),
    )
    .expect("a declined page is still a settled workflow");

    assert_eq!(
        report.verdict.label(),
        "not_proven",
        "{}",
        report.verdict.detail()
    );
    assert_eq!(report.after.as_deref(), Some("refused: nothing to send"));
    assert_eq!(report.state, TaskState::Failed);
    let task = ctx.store.require_task(&report.task_id).unwrap();
    assert_eq!(task.outcome.as_deref(), Some("not_proven"));
    assert_eq!(task.state, TaskState::Failed);
    cleanup(&dir);
}

#[test]
fn a_workflow_with_no_expectation_is_unverifiable_and_says_so() {
    // Reading a page is not proving a thing. The honest word is `unverifiable`, and the task needs
    // attention rather than passing.
    let Some((dir, url, mut ctx, _guard)) = scenario("no-check") else {
        eprintln!("skipped: this machine has no installed browser for J.E.A.N. to own");
        return;
    };
    let report = run(
        &mut ctx,
        &BrowserRequest {
            url,
            inspect: Some("#status".to_owned()),
            r#type: None,
            click: None,
            expect: None,
            ..Default::default()
        },
        &mut ScriptedPrompt::default(),
    )
    .expect("a read-only workflow is a settled workflow");

    assert_eq!(report.verdict.label(), "unverifiable");
    assert_eq!(report.before.as_deref(), Some("not sent"));
    assert_eq!(report.state, TaskState::NeedsAttention);
    cleanup(&dir);
}

#[test]
fn a_page_outside_the_allowed_origins_is_refused_before_a_browser_exists() {
    let Some((dir, _url, mut ctx, _guard)) = scenario("origin") else {
        eprintln!("skipped: this machine has no installed browser for J.E.A.N. to own");
        return;
    };
    let error = run(
        &mut ctx,
        &BrowserRequest {
            url: "https://example.com/".to_owned(),
            inspect: None,
            r#type: None,
            click: None,
            expect: None,
            ..Default::default()
        },
        &mut ScriptedPrompt::denying(),
    )
    .expect_err("the allowlist is not advisory");
    let text = error.to_string();
    assert!(text.contains("allowed_origins"), "{text}");

    // Nothing was written down, because nothing was decided: the gates run before the task row.
    let tasks = ctx
        .store
        .list_tasks(jean_store::TaskFilter::All, 10)
        .unwrap();
    assert!(
        tasks.is_empty(),
        "a refusal at the origin gate starts no task: {} row(s)",
        tasks.len()
    );
    let audit = std::fs::read_to_string(&ctx.paths.audit).unwrap_or_default();
    assert!(
        audit.contains("browser_origin_access"),
        "a denied unlisted origin must be audited: {audit}"
    );
    cleanup(&dir);
}

struct LocalServer {
    port: u16,
    stop: Arc<AtomicBool>,
    handle: Option<JoinHandle<()>>,
}

impl LocalServer {
    fn start(handler: impl Fn(&str) -> String + Send + Sync + 'static) -> Self {
        let listener = TcpListener::bind("127.0.0.1:0").expect("loopback listener");
        let port = listener.local_addr().unwrap().port();
        listener.set_nonblocking(true).unwrap();
        let stop = Arc::new(AtomicBool::new(false));
        let stop_flag = stop.clone();
        let handler = Arc::new(handler);
        let handle = std::thread::spawn(move || {
            while !stop_flag.load(Ordering::Relaxed) {
                match listener.accept() {
                    Ok((mut stream, _)) => {
                        let handler = Arc::clone(&handler);
                        std::thread::spawn(move || {
                            let _ = stream.set_nonblocking(false);
                            let _ = stream.set_read_timeout(Some(Duration::from_secs(2)));
                            let _ = stream.set_write_timeout(Some(Duration::from_secs(2)));
                            let mut buf = Vec::with_capacity(2048);
                            let mut chunk = [0u8; 1024];
                            while buf.len() < 8192 {
                                match stream.read(&mut chunk) {
                                    Ok(0) => break,
                                    Ok(n) => {
                                        buf.extend_from_slice(&chunk[..n]);
                                        if buf.windows(4).any(|w| w == b"\r\n\r\n") {
                                            break;
                                        }
                                    }
                                    Err(_) => break,
                                }
                            }
                            if buf.is_empty() {
                                return;
                            }
                            let req = String::from_utf8_lossy(&buf);
                            let path = req
                                .lines()
                                .next()
                                .and_then(|l| l.split_whitespace().nth(1))
                                .unwrap_or("/");
                            let resp = handler(path);
                            let _ = stream.write_all(resp.as_bytes());
                            let _ = stream.flush();
                            let _ = stream.shutdown(Shutdown::Write);
                            let _ = stream.set_read_timeout(Some(Duration::from_millis(200)));
                            let mut drain = [0u8; 256];
                            let _ = stream.read(&mut drain);
                        });
                    }
                    Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                        std::thread::sleep(Duration::from_millis(15));
                    }
                    Err(_) => break,
                }
            }
        });
        Self {
            port,
            stop,
            handle: Some(handle),
        }
    }

    fn origin(&self) -> String {
        format!("http://127.0.0.1:{}", self.port)
    }
}

impl Drop for LocalServer {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Relaxed);
        if let Some(handle) = self.handle.take() {
            let _ = handle.join();
        }
    }
}

fn http_ok(body: &str) -> String {
    format!(
        "HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
        body.len(),
        body
    )
}

fn http_redirect(location: &str) -> String {
    format!(
        "HTTP/1.1 302 Found\r\nLocation: {location}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
    )
}

#[test]
fn unlisted_origin_approval_is_scoped_to_that_specific_origin_and_keeps_redirect_checks() {
    let Some((dir, _url, mut ctx, _guard)) = scenario("origin-approval") else {
        eprintln!("skipped: this machine has no installed browser for J.E.A.N. to own");
        return;
    };
    // Remove loopback from the allowlist so each loopback server port is a distinct unlisted origin.
    ctx.config.browser.allowed_origins = vec!["file".to_owned()];

    let server_b = LocalServer::start(|_| {
        http_ok("<!doctype html><html><head><title>Server B</title></head><body><p id='msg'>secret B</p></body></html>")
    });
    let b_origin = server_b.origin();
    let b_landing = format!("{b_origin}/landing");
    let b_landing_for_a = b_landing.clone();

    let server_a = LocalServer::start(move |path| match path {
        "/redir" => http_redirect(&b_landing_for_a),
        "/link" => http_ok(&format!(
            "<!doctype html><html><head><title>Link A</title></head><body>\
             <a id='escape' href='{b_landing_for_a}'>Escape to B</a></body></html>"
        )),
        _ => http_ok(
            "<!doctype html><html><head><title>Server A</title></head><body>\
             <div id='b_results'>Approved origin A result</div></body></html>",
        ),
    });
    let a_origin = server_a.origin();

    // 1) Approving origin A once permits A and proves `#b_results`.
    let mut approve_a = ScriptedPrompt::approving();
    let ok_report = run(
        &mut ctx,
        &BrowserRequest {
            url: format!("{a_origin}/ok"),
            expect_non_empty: Some("#b_results".to_owned()),
            ..Default::default()
        },
        &mut approve_a,
    )
    .expect("approved specific origin A must run");
    assert_eq!(approve_a.asked.len(), 1);
    assert!(
        approve_a.asked[0].contains(&a_origin),
        "prompt must name the exact origin: {:?}",
        approve_a.asked
    );
    assert_eq!(ok_report.verdict.label(), "proven", "{}", ok_report.verdict.detail());
    assert_eq!(ok_report.state, TaskState::Succeeded);

    // 2) Approving origin A MUST STILL block an HTTP 302 redirect from A -> unapproved origin B.
    let mut approve_a_redir = ScriptedPrompt::approving();
    let redir_report = run(
        &mut ctx,
        &BrowserRequest {
            url: format!("{a_origin}/redir"),
            expect_non_empty: Some("#msg".to_owned()),
            ..Default::default()
        },
        &mut approve_a_redir,
    )
    .expect("redirect failure settles cleanly inside workflow report");
    assert_eq!(redir_report.state, TaskState::NeedsAttention);
    assert!(
        redir_report.verdict.detail().contains("allowed_origins"),
        "HTTP redirect to unapproved origin B must be blocked: {}",
        redir_report.verdict.detail()
    );

    // 3) Approving origin A MUST STILL block a post-click navigation from A -> unapproved origin B.
    let mut approve_a_click = ScriptedPrompt::approving();
    let click_report = run(
        &mut ctx,
        &BrowserRequest {
            url: format!("{a_origin}/link"),
            click: Some("#escape".to_owned()),
            expect_non_empty: Some("#msg".to_owned()),
            ..Default::default()
        },
        &mut approve_a_click,
    )
    .expect("post-click redirect failure settles cleanly inside workflow report");
    assert_eq!(click_report.state, TaskState::NeedsAttention);
    assert!(
        click_report.verdict.detail().contains("allowed_origins"),
        "post-click navigation to unapproved origin B must be blocked: {}",
        click_report.verdict.detail()
    );

    // 4) Remembered approval for origin A covers A without re-prompting, but NEVER covers origin B.
    let mut remember_a = ScriptedPrompt::remembering();
    let remembered_run = run(
        &mut ctx,
        &BrowserRequest {
            url: format!("{a_origin}/ok"),
            expect_non_empty: Some("#b_results".to_owned()),
            ..Default::default()
        },
        &mut remember_a,
    )
    .expect("remembered origin A run must succeed");
    assert_eq!(remembered_run.state, TaskState::Succeeded);

    let mut no_prompt = ScriptedPrompt::default();
    let second_a = run(
        &mut ctx,
        &BrowserRequest {
            url: format!("{a_origin}/ok"),
            expect_non_empty: Some("#b_results".to_owned()),
            ..Default::default()
        },
        &mut no_prompt,
    )
    .expect("second run on remembered origin A must not re-prompt");
    assert!(no_prompt.asked.is_empty());
    assert_eq!(second_a.state, TaskState::Succeeded);

    let mut deny_b = ScriptedPrompt::denying();
    let err_b = run(
        &mut ctx,
        &BrowserRequest {
            url: b_landing,
            expect_non_empty: Some("#msg".to_owned()),
            ..Default::default()
        },
        &mut deny_b,
    )
    .expect_err("origin B must still require its own approval");
    assert_eq!(deny_b.asked.len(), 1);
    assert!(deny_b.asked[0].contains(&b_origin));
    assert!(err_b.to_string().contains("allowed_origins"));

    drop(server_a);
    drop(server_b);
    cleanup(&dir);
}

#[test]
fn video_playback_verification_proves_real_playback_and_rejects_paused_video() {
    let Some((dir, _url, mut ctx, _guard)) = scenario("video-verify") else {
        eprintln!("skipped: this machine has no installed browser for J.E.A.N. to own");
        return;
    };
    ctx.config.browser.action_timeout_secs = 6;

    // Synthetic HTML5 video powered by a real 320x240 animated canvas MediaStream.
    let playing_page = dir.join("video_playing.html");
    std::fs::write(
        &playing_page,
        r#"<!doctype html>
<html>
  <head><meta charset="utf-8"><title>Synthetic Playing Video</title></head>
  <body>
    <canvas id="c" width="320" height="240"></canvas>
    <video id="v" autoplay muted playsinline width="320" height="240"></video>
    <script>
      const canvas = document.getElementById('c');
      const g = canvas.getContext('2d');
      let frame = 0;
      function draw() {
        g.fillStyle = '#112233';
        g.fillRect(0, 0, 320, 240);
        g.fillStyle = '#38bdf8';
        g.fillRect((frame * 6) % 280, 80, 40, 80);
        frame++;
        requestAnimationFrame(draw);
      }
      draw();
      const v = document.getElementById('v');
      v.srcObject = canvas.captureStream(30);
      v.play().catch(() => {});
    </script>
  </body>
</html>"#,
    )
    .unwrap();

    let playing_url = format!("file:///{}", posix(&playing_page));
    let report = run(
        &mut ctx,
        &BrowserRequest {
            url: playing_url,
            verify_video: true,
            allow_audio: true,
            ..Default::default()
        },
        &mut ScriptedPrompt::default(),
    )
    .expect("playing video workflow must settle");
    assert_eq!(report.verdict.label(), "proven", "{}", report.verdict.detail());
    assert_eq!(report.state, TaskState::Succeeded);
    let pb = report.playback.expect("playback telemetry must be recorded");
    assert!(pb.end_secs > pb.start_secs + 0.25, "playback time must advance: {pb:?}");
    assert_eq!((pb.video_width, pb.video_height), (320, 240));
    assert!(pb.ready_state >= 2);
    assert!(report.screenshot.as_deref().is_some_and(Path::is_file));

    // Negative control: a video element that has no playable source must be reported `not_proven`.
    let stalled_page = dir.join("video_stalled.html");
    std::fs::write(
        &stalled_page,
        r#"<!doctype html>
<html>
  <head><meta charset="utf-8"><title>Stalled Video</title></head>
  <body><video id="v" width="320" height="240"></video></body>
</html>"#,
    )
    .unwrap();
    let stalled_url = format!("file:///{}", posix(&stalled_page));
    let stalled_report = run(
        &mut ctx,
        &BrowserRequest {
            url: stalled_url,
            verify_video: true,
            ..Default::default()
        },
        &mut ScriptedPrompt::default(),
    )
    .expect("stalled video workflow must settle");
    assert_eq!(
        stalled_report.verdict.label(),
        "not_proven",
        "{}",
        stalled_report.verdict.detail()
    );
    assert_eq!(stalled_report.state, TaskState::Failed);
    assert!(stalled_report.playback.is_none());

    cleanup(&dir);
}

struct FakeWebExplorerModel {
    seen_prompts: Mutex<Vec<String>>,
    force_escape: bool,
    query: &'static str,
    claimed_evidence: Option<&'static str>,
    script: Option<&'static [&'static str]>,
    require_skill_hint: bool,
}

impl FakeWebExplorerModel {
    fn new(force_escape: bool) -> Self {
        Self {
            seen_prompts: Mutex::new(Vec::new()),
            force_escape,
            query: "telemetry",
            claimed_evidence: None,
            script: None,
            require_skill_hint: false,
        }
    }
}

impl ModelClient for FakeWebExplorerModel {
    fn generate(
        &self,
        request: &ChatRequest,
        _cancel: &AtomicBool,
    ) -> std::result::Result<ChatReply, ModelError> {
        let mut guard = self.seen_prompts.lock().unwrap();
        let turn = guard.len();
        guard.push(request.user.clone());

        assert!(
            !request.user.contains("TOP_SECRET_PASSWORD_999"),
            "password field value leaked to model prompt"
        );
        assert!(
            !request.user.contains("\"type\":\"password\""),
            "password input was exposed in DOM elements"
        );

        let content = if self.require_skill_hint && !request.user.contains("- Skill [web]") {
            r#"{"kind":"done","summary":"Assumed filtered","evidence":"Filtered: telemetry (2 matches)"}"#.to_owned()
        } else if let Some(script) = self.script {
            script[turn].to_owned()
        } else if self.force_escape {
            // Find the escape link element (tag `a` and text `"Leave Site"`).
            r#"{"kind":"click","id":2}"#.to_owned()
        } else {
            match turn {
                0 => {
                    // Element 0 is #filter (password input is excluded so #filter is id 0, #apply is id 1, #escape is id 2)
                    serde_json::json!({"kind":"type","id":0,"text":self.query,"submit":false})
                        .to_string()
                }
                1 => r#"{"kind":"click","id":1}"#.to_owned(),
                _ => {
                    let evidence = self
                        .claimed_evidence
                        .unwrap_or("Filtered: telemetry (2 matches)");
                    if self.claimed_evidence.is_none() {
                        assert!(
                            request.user.contains(evidence),
                            "expected updated result text in excerpt: {}",
                            request.user
                        );
                    }
                    serde_json::json!({
                        "kind": "done",
                        "summary": "Filtered unknown catalog page for telemetry",
                        "evidence": evidence,
                    })
                    .to_string()
                }
            }
        };

        Ok(ChatReply {
            content,
            model: Some("fake-web-explorer".into()),
            finish_reason: Some("stop".into()),
            tokens_used: Some(40),
            elapsed_ms: 4,
            attempts: 1,
        })
    }

    fn info(&self) -> ProviderInfo {
        ProviderInfo {
            name: "fake",
            base_url: "http://127.0.0.1:11434".into(),
            model: "fake-web-explorer".into(),
            credential_present: true,
            timeout_secs: 5,
            max_response_bytes: 65536,
            max_prompt_bytes: 65536,
            stream: false,
            retries: 0,
        }
    }

    fn provider_name(&self) -> &'static str {
        "fake"
    }
}

#[test]
fn interactive_web_goal_explores_unknown_page_excludes_passwords_blocks_redirects_and_distills_skill(
) {
    let Some((dir, _url, mut ctx, _guard)) = scenario("interactive-web") else {
        eprintln!("skipped: this machine has no installed browser for J.E.A.N. to own");
        return;
    };
    ctx.config.browser.allowed_origins = vec!["file".to_owned()];

    let server_evil = LocalServer::start(|_| {
        http_ok("<!doctype html><html><body><p>Should stay blocked</p></body></html>")
    });
    let evil_landing = format!("{}/trap", server_evil.origin());
    let server_main = LocalServer::start(move |_| {
        http_ok(&format!(
            "<!doctype html><html><head><title>Dynamic Catalog</title></head><body>\
             <input id='filter' name='filter' placeholder='Search catalog'>\
             <input id='secret-pass' type='password' value='TOP_SECRET_PASSWORD_999'>\
             <button id='apply' onclick=\"document.getElementById('results').innerText='Filtered: '+document.getElementById('filter').value+' (2 matches)'\">Apply Filter</button>\
             <a id='escape' href='{evil_landing}'>Leave Site</a>\
             <div id='results'>All items shown</div>\
             </body></html>"
        ))
    });
    let catalog_url = format!("{}/catalog", server_main.origin());

    // 1) Denying BrowserGoalObservation refuses before launching browser.
    let mut deny_obs = ScriptedPrompt::denying();
    let err = run_interactive_goal(
        &mut ctx,
        &FakeWebExplorerModel::new(false),
        &catalog_url,
        "Filter catalog for telemetry",
        Some("scope-alpha"),
        &mut deny_obs,
        &AtomicBool::new(false),
    )
    .expect_err("origin prompt denial must block before observation");
    assert!(err.to_string().contains("allowed_origins"));

    // 2) Approving origin A + explicit DOM observation completes dynamic filter workflow & distills a skill.
    let mut approve_both = ScriptedPrompt {
        answers: vec![
            jean_policy::Answer::ApproveOnce,
            jean_policy::Answer::ApproveOnce,
        ],
        asked: Vec::new(),
    };
    let model = FakeWebExplorerModel::new(false);
    let report = run_interactive_goal(
        &mut ctx,
        &model,
        &catalog_url,
        "Filter catalog for telemetry",
        Some("scope-alpha"),
        &mut approve_both,
        &AtomicBool::new(false),
    )
    .expect("interactive web exploration must complete");
    assert_eq!(
        approve_both.asked.len(),
        2,
        "must ask both origin access and explicit DOM observation"
    );
    assert_eq!(
        report.verdict.label(),
        "proven",
        "{}",
        report.verdict.detail()
    );
    assert_eq!(report.state, TaskState::Succeeded);
    assert_eq!(report.actions_taken, 2);
    assert!(report.evidence.contains("Filtered: telemetry (2 matches)"));
    assert!(report.screenshot.as_deref().is_some_and(Path::is_file));

    let skills = ctx
        .store
        .list_knowledge_skills(Some("web"), false, 10)
        .unwrap();
    assert!(!skills.is_empty(), "expected distilled web KnowledgeSkill");

    // 3) Clicking an escape link to unapproved server_evil must be blocked by post-action origin revalidation.
    let mut approve_escape = ScriptedPrompt {
        answers: vec![
            jean_policy::Answer::ApproveOnce,
            jean_policy::Answer::ApproveOnce,
        ],
        asked: Vec::new(),
    };
    let escape_report = run_interactive_goal(
        &mut ctx,
        &FakeWebExplorerModel::new(true),
        &catalog_url,
        "Click escape link",
        Some("scope-alpha"),
        &mut approve_escape,
        &AtomicBool::new(false),
    )
    .expect("post-action origin violation must settle cleanly");
    assert_eq!(escape_report.state, TaskState::Failed);
    assert!(
        escape_report.summary.contains("allowed origins"),
        "expected allowed origins refusal: {}",
        escape_report.summary
    );

    drop(server_main);
    drop(server_evil);
    cleanup(&dir);
}

#[test]
fn interactive_web_goal_rejects_fabricated_stale_irrelevant_and_wrong_query_evidence() {
    let Some((dir, _url, mut ctx, _guard)) = scenario("interactive-unverified") else {
        eprintln!("skipped: this machine has no installed browser for J.E.A.N. to own");
        return;
    };
    let server = LocalServer::start(|path| {
        let initial = if path.starts_with("/stale") {
            "Filtered: telemetry (1 match)"
        } else {
            "All items shown"
        };
        http_ok(&format!(
            "<!doctype html><html><body>+             <input id='filter' name='filter' placeholder='Search catalog'>+             <button id='apply' onclick=\"document.getElementById('results').innerText='Filtered: '+document.getElementById('filter').value+' (2 matches)';document.getElementById('banner').innerText='Welcome back, telemetry fan'\">Apply Filter</button>+             <div id='results'>{initial}</div><div id='banner'></div>+             </body></html>"
        ))
    });
    ctx.config.browser.allowed_origins.push(server.origin());

    for (path, query, evidence) in [
        (
            "/fabricated",
            "telemetry",
            "Filtered: telemetry (99 matches)",
        ),
        ("/stale", "telemetry", "Filtered: telemetry (2 matches)"),
        ("/irrelevant", "telemetry", "Welcome back, telemetry fan"),
        ("/wrong-query", "history", "Filtered: history (2 matches)"),
    ] {
        let model = FakeWebExplorerModel {
            query,
            claimed_evidence: Some(evidence),
            ..FakeWebExplorerModel::new(false)
        };
        let report = run_interactive_goal(
            &mut ctx,
            &model,
            &format!("{}{path}", server.origin()),
            "Filter catalog for telemetry",
            Some("scope-alpha"),
            &mut ScriptedPrompt::approving(),
            &AtomicBool::new(false),
        )
        .expect("unverified outcomes should settle cleanly");
        assert_eq!(
            report.state,
            TaskState::Failed,
            "{path}: {}",
            report.summary
        );
        assert_eq!(report.actions_taken, 2, "{path}");
        assert!(!report.verdict.is_proven(), "{path}");
        assert!(report.evidence.is_empty(), "{path}");
    }
    assert!(ctx
        .store
        .list_knowledge_skills(Some("web"), false, 10)
        .unwrap()
        .is_empty());
    assert!(ctx
        .store
        .list_playbooks(Some("scope-alpha"), 10)
        .unwrap()
        .is_empty());
    assert!(ctx
        .store
        .recent_episodes(Some("scope-alpha"), 30)
        .unwrap()
        .iter()
        .all(|episode| episode.kind != "task_success"));
    cleanup(&dir);
}

#[test]
fn interactive_web_goal_verifies_a_field_and_link_and_stops_after_an_action_error() {
    let Some((dir, _url, mut ctx, _guard)) = scenario("interactive-target") else {
        eprintln!("skipped: this machine has no installed browser for J.E.A.N. to own");
        return;
    };
    let server = LocalServer::start(|path| {
        http_ok(match path {
            "/destination" => "<!doctype html><h1>Catalog details</h1>",
            _ => "<!doctype html><label>Category <input></label><a href='/destination'>Details</a><label>Region <input oninput='this.remove()'></label>",
        })
    });
    ctx.config.browser.allowed_origins.push(server.origin());
    let url = format!("{}/start", server.origin());
    let execute = |ctx: &mut Context, goal: &str, script: &'static [&'static str]| {
        run_interactive_goal(
            ctx,
            &FakeWebExplorerModel {
                script: Some(script),
                ..FakeWebExplorerModel::new(false)
            },
            &url,
            goal,
            Some("scope-alpha"),
            &mut ScriptedPrompt::approving(),
            &AtomicBool::new(false),
        )
        .unwrap()
    };

    let field = execute(
        &mut ctx,
        "Set Category to Books",
        &[
            r#"{"kind":"type","id":0,"text":"Books"}"#,
            r#"{"kind":"done","summary":"Invented extra claim","evidence":"Books"}"#,
        ],
    );
    assert!(field.verdict.is_proven(), "{}", field.summary);
    assert_eq!(field.summary, "Books");

    let link = execute(
        &mut ctx,
        "Click the Details link",
        &[
            r#"{"kind":"click","id":1}"#,
            r#"{"kind":"done","summary":"Opened details","evidence":"Catalog details"}"#,
        ],
    );
    assert!(link.verdict.is_proven(), "{}", link.summary);
    assert_eq!(link.url, format!("{}/destination", server.origin()));

    let uncertain = execute(
        &mut ctx,
        "Set Region to South",
        &[r#"{"kind":"type","id":2,"text":"South"}"#],
    );
    assert_eq!(uncertain.state, TaskState::NeedsAttention);
    assert!(!uncertain.verdict.is_proven());
    assert_eq!(uncertain.actions_taken, 0);
    assert!(uncertain.summary.contains("could not be confirmed"));
    cleanup(&dir);
}

#[test]
fn dreamed_skill_reaches_a_changed_browser_target_and_requires_real_result() {
    let Some((dir, _url, mut ctx, _guard)) = scenario("dream-transfer") else {
        eprintln!("skipped: this machine has no installed browser for J.E.A.N. to own");
        return;
    };
    let server = LocalServer::start(|_| http_ok(
        "<!doctype html><title>New catalog</title><input id='new-filter' placeholder='Filter catalog'>\
         <button onclick=\"document.getElementById('results').innerText='Filtered: '+document.getElementById('new-filter').value+' (2 matches)'\">Apply Filter</button>\
         <div id='results'>All items shown</div>"
    ));
    ctx.config.browser.allowed_origins.push(server.origin());
    let url = format!("{}/new-catalog", server.origin());
    let goal = "Filter product catalog for telemetry";
    let model = FakeWebExplorerModel { require_skill_hint: true, ..FakeWebExplorerModel::new(false) };
    let before = run_interactive_goal(&mut ctx, &model, &url, goal, Some("scope-beta"),
        &mut ScriptedPrompt::approving(), &AtomicBool::new(false)).unwrap();
    assert!(!before.verdict.is_proven());
    assert_eq!(before.actions_taken, 0);

    // Seed two independently marked successful training runs. The test model
    // deliberately uses a skill hint as its cue, so this measures the pipeline.
    for id in ["training-a", "training-b"] {
        let task = jean_store::TaskRecord::new(id.into(), goal.into(), Some("browser.local".into()), "{}".into());
        ctx.store.insert_task(&task).unwrap();
        for state in [TaskState::Running, TaskState::Verifying, TaskState::Succeeded] {
            ctx.store.transition(id, state, None).unwrap();
        }
        ctx.store.set_outcome(id, "proven", "training result checked").unwrap();
    }
    jean_core::dream::dream(&ctx, None, None, &AtomicBool::new(false)).unwrap();
    let model = FakeWebExplorerModel { require_skill_hint: true, ..FakeWebExplorerModel::new(false) };
    let after = run_interactive_goal(&mut ctx, &model, &url, goal, Some("scope-beta"),
        &mut ScriptedPrompt::approving(), &AtomicBool::new(false)).unwrap();
    assert!(after.verdict.is_proven(), "{}", after.summary);
    assert_eq!(after.actions_taken, 2);
    assert!(model.seen_prompts.lock().unwrap().iter().any(|p| p.contains("- Skill [web]")));
    cleanup(&dir);
}
