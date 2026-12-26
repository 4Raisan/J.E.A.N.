//! A browser J.E.A.N. starts, owns and closes — decision D-046.
//!
//! ## What this crate is, in one sentence
//!
//! It launches the Chrome (or Edge, or Brave) that is **already installed** as a supervised child of
//! J.E.A.N., with a profile of its own that it created and an empty beginning, on a debugging endpoint
//! bound to loopback, and it speaks CDP to that process and no other.
//!
//! ## What it refuses to be
//!
//! * **Not an attachment.** There is no code path here that connects to a browser somebody else started.
//!   A running Chrome's debugging port, if it has one, belongs to that person's session, cookies and
//!   signed-in accounts; driving it would act *as* them. The endpoint this crate dials is one this crate
//!   caused to exist, on a port it chose, on a profile it made.
//! * **Not a second execution path.** The child is spawned by [`jean_process::piped`], so it is born
//!   inside a kill-on-close job object like every other worker in this project: its renderers and GPU
//!   process are contained with it, [`Control::terminate`] reaches all of them, and a panic in the middle
//!   of a workflow cannot leave a browser running on the operator's desktop. `headless_chrome` could
//!   spawn this process itself; it is used only as the CDP client, because a browser J.E.A.N. did not
//!   start is a browser J.E.A.N. cannot be trusted to stop.
//! * **Not a downloader.** The `fetch` feature of that crate — which installs a Chromium build — is not
//!   enabled and must stay that way. Detection that finds nothing is a reported blocker.
//! * **Not unlimited.** Every read goes through [`BrowserConfig`]: `max_page_bytes` bounds what a page
//!   can hand back, `startup_timeout_secs` bounds how long the endpoint may take to appear, and
//!   `action_timeout_secs` is passed to the CDP client as its default call timeout.
//!
//! ## The endpoint is validated before it is dialled
//!
//! Chrome prints `DevTools listening on ws://127.0.0.1:<port>/devtools/browser/<id>` on stderr. That
//! line is the only source of the URL, and the URL is checked — scheme `ws`, host loopback — before a
//! connection is attempted. A browser that printed a routable address would be refused rather than
//! followed, because the thing being dialled is a protocol with total control over the process.

use std::io::Read;
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::mpsc;
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use headless_chrome::Browser as CdpBrowser;
use headless_chrome::Tab;
use headless_chrome::protocol::cdp::Page;

use jean_process::piped::{Control, PipedChild};
use jean_process::spec::{LaunchSpec, TerminalMode};
use jean_protocol::config::BrowserConfig;

/// The flags this crate adds to the ones it needs, chosen for containment rather than for speed.
///
/// `--enable-automation` is deliberately absent from the usual set: it only draws a banner, and a banner
/// is a thing on the operator's screen that they did not ask for.
const SAFETY_ARGS: &[&str] = &[
    "--disable-background-networking",
    "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows",
    "--disable-breakpad",
    "--disable-client-side-phishing-detection",
    "--disable-default-apps",
    "--disable-dev-shm-usage",
    "--disable-extensions",
    "--disable-component-extensions-with-background-pages",
    "--disable-features=TranslateUI",
    "--disable-hang-monitor",
    "--disable-popup-blocking",
    "--disable-prompt-on-repost",
    "--disable-renderer-backgrounding",
    "--disable-sync",
    "--force-color-profile=srgb",
    "--metrics-recording-only",
    "--no-first-run",
    "--no-default-browser-check",
    "--hide-scrollbars",
    "--password-store=basic",
    "--use-mock-keychain",
];

#[derive(Debug, thiserror::Error)]
pub enum BrowserError {
    /// The child could not be started, or died before it spoke.
    #[error("the browser child could not be started: {reason}")]
    Launch { reason: String },
    /// The debugging endpoint never appeared, or appeared as something this crate will not dial.
    #[error("no usable loopback debugging endpoint: {reason}")]
    Endpoint { reason: String },
    /// The CDP call failed: a timeout, a missing element, a page that went away.
    #[error("the browser refused the action: {reason}")]
    Action { reason: String },
    /// The control rejected the action before any interaction was dispatched.
    #[error("the browser did not perform the action: {reason}")]
    ActionNotPerformed { reason: String },
    /// A navigation the configuration does not cover.
    #[error("{url} is not covered by browser.allowed_origins ({allowed:?})")]
    OriginDenied { url: String, allowed: String },
    #[error(
        "the browser profile {0} is not empty; J.E.A.N. only drives a profile it started itself"
    )]
    ProfileNotEmpty(PathBuf),
    #[error("the browser path {0} is not a file that exists")]
    MissingExecutable(PathBuf),
}

pub type Result<T> = std::result::Result<T, BrowserError>;

impl From<anyhow::Error> for BrowserError {
    fn from(e: anyhow::Error) -> Self {
        BrowserError::Action {
            reason: e.to_string(),
        }
    }
}

/// The scheme, host and port of a URL, as the allowlist knows them.
///
/// Parsed here rather than by `Url` because the answer is only ever compared against a small set of
/// strings, and a full parse would turn a rejected URL into an error path of its own.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Origin {
    pub scheme: String,
    pub host: String,
    pub port: Option<u16>,
}

fn split_host_port(authority: &str) -> Option<(String, Option<u16>)> {
    if let Some(rest) = authority.strip_prefix('[') {
        let (ipv6, tail) = rest.split_once(']')?;
        if ipv6.is_empty() {
            return None;
        }
        let host = format!("[{}]", ipv6.to_ascii_lowercase());
        if tail.is_empty() {
            return Some((host, None));
        }
        let port = tail.strip_prefix(':')?.parse::<u16>().ok()?;
        Some((host, Some(port)))
    } else {
        if authority.contains(']') {
            return None;
        }
        match authority.rsplit_once(':') {
            Some((h, p)) => {
                if h.contains(':') {
                    return None;
                }
                let port = p.parse::<u16>().ok()?;
                Some((h.to_ascii_lowercase(), Some(port)))
            }
            None => Some((authority.to_ascii_lowercase(), None)),
        }
    }
}

impl Origin {
    /// The origin of an absolute URL, or `None` when it has no scheme to ask about.
    pub fn of(url: &str) -> Option<Origin> {
        let (scheme, rest) = url.split_once("://")?;
        if scheme.is_empty() {
            return None;
        }
        let authority = rest
            .split(['/', '?', '#'])
            .next()
            .unwrap_or_default()
            .rsplit('@')
            .next()
            .unwrap_or_default();
        let (host, raw_port) = split_host_port(authority)?;
        let scheme = scheme.to_ascii_lowercase();
        let port = match (scheme.as_str(), raw_port) {
            ("http", Some(80)) | ("https", Some(443)) => None,
            _ => raw_port,
        };
        Some(Origin { scheme, host, port })
    }

    /// Canonical string representation of this origin (`scheme://host[:port]`).
    pub fn canonical(&self) -> String {
        match self.port {
            Some(port) => format!("{}://{}:{}", self.scheme, self.host, port),
            None => format!("{}://{}", self.scheme, self.host),
        }
    }

    /// Whether this origin uses `http` or `https` with a non-empty host.
    pub fn is_http_or_https(&self) -> bool {
        matches!(self.scheme.as_str(), "http" | "https") && !self.host.is_empty()
    }

    /// Whether this origin is one the operator listed.
    ///
    /// An entry with no port covers every port on that host — a local fixture server does not get to
    /// choose a port the operator would have to predict. A bare scheme (`file`) covers the scheme,
    /// which is the only meaningful bound for a path the operator pointed at themselves.
    pub fn is_allowed_by(&self, allowed: &[String]) -> bool {
        allowed.iter().any(|entry| {
            let entry = entry.trim();
            if entry.contains("://") {
                let Some(want) = Self::of(entry) else {
                    return false;
                };
                self.scheme == want.scheme
                    && self.host == want.host
                    && want.port.is_none_or(|port| self.port == Some(port))
            } else {
                // A bare scheme (`file`): there is no host to check, so the scheme is the whole bound.
                self.scheme == entry.to_ascii_lowercase()
            }
        })
    }
}

/// Live playback telemetry read from an HTML5 `<video>` element in the active tab.
#[derive(Debug, Clone, PartialEq)]
pub struct MediaPlaybackState {
    pub has_video: bool,
    pub paused: bool,
    pub ended: bool,
    pub ready_state: u32,
    pub current_time: f64,
    pub duration: f64,
    pub muted: bool,
    pub video_width: u32,
    pub video_height: u32,
    pub title: String,
    pub ad_showing: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DomElement {
    pub id: usize,
    pub tag: String,
    pub role: String,
    pub kind: String,
    pub name: String,
    pub text: String,
    pub value: String,
    pub placeholder: String,
    pub href: String,
    pub disabled: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PageObservation {
    pub url: String,
    pub title: String,
    pub text_excerpt: String,
    pub elements: Vec<DomElement>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum WebAction {
    Click { id: usize },
    Type { id: usize, text: String, submit: bool },
    Select { id: usize, value: String },
    Scroll { direction: String },
    Wait { ms: u64 },
}

/// Whether `url` points to a YouTube host over HTTP(S).
pub fn is_youtube_url(url: &str) -> bool {
    Origin::of(url).is_some_and(|origin| {
        origin.is_http_or_https()
            && matches!(
                origin.host.as_str(),
                "www.youtube.com" | "youtube.com" | "m.youtube.com"
            )
    })
}

/// The debugging endpoint, once it has been read and checked.
fn endpoint_is_loopback(url: &str) -> bool {
    let Some(origin) = Origin::of(url) else {
        return false;
    };
    origin.scheme == "ws"
        && matches!(origin.host.as_str(), "127.0.0.1" | "localhost" | "[::1]")
}

/// A browser this process started, with the handles that make that claim true.
///
/// Dropping it ends the browser: the job object is kill-on-close and [`OwnedBrowser::close`] terminates
/// it explicitly so the exit code can be reported rather than inferred.
pub struct OwnedBrowser {
    child: Option<PipedChild>,
    control: Control,
    cdp: CdpBrowser,
    tab: Option<Arc<Tab>>,
    profile: PathBuf,
    action_timeout: Duration,
    ws_url: String,
    stderr_pump: Option<JoinHandle<()>>,
}

impl OwnedBrowser {
    /// Start the browser at `executable`, in `profile`, and connect to the endpoint it reports.
    ///
    /// `profile` must already exist and be **empty**: the check is what stops a mis-typed
    /// `browser_path`-adjacent setting from pointing J.E.A.N. at a real person's profile, which is the
    /// one mistake a browser driver must not be able to make.
    pub fn start(
        config: &BrowserConfig,
        executable: &Path,
        profile: &Path,
        extra_args: &[String],
    ) -> Result<Self> {
        Self::start_with_audio(config, executable, profile, extra_args, false)
    }

    /// Start the browser with explicit control over whether audio playback and autoplay are
    /// enabled (headless runs remain muted).
    pub fn start_with_audio(
        config: &BrowserConfig,
        executable: &Path,
        profile: &Path,
        extra_args: &[String],
        allow_audio: bool,
    ) -> Result<Self> {
        if !executable.is_file() {
            return Err(BrowserError::MissingExecutable(executable.to_path_buf()));
        }
        let not_empty = std::fs::read_dir(profile)
            .map(|mut entries| entries.next().is_some())
            .unwrap_or(true);
        if not_empty {
            return Err(BrowserError::ProfileNotEmpty(profile.to_path_buf()));
        }

        let port = free_loopback_port()?;
        let mut args: Vec<String> = vec![
            format!("--remote-debugging-port={port}"),
            format!("--user-data-dir={}", profile.display()),
            "--remote-debugging-address=127.0.0.1".to_owned(),
            "--window-size=1280,900".to_owned(),
        ];
        if config.headless {
            args.push("--headless=new".to_owned());
        }
        if config.headless || !allow_audio {
            args.push("--mute-audio".to_owned());
        }
        if allow_audio {
            args.push("--autoplay-policy=no-user-gesture-required".to_owned());
        }
        args.extend(SAFETY_ARGS.iter().map(|a| (*a).to_owned()));
        args.extend(extra_args.iter().cloned());

        let spec = LaunchSpec {
            executable: executable.to_path_buf(),
            args,
            working_dir: Some(profile.to_path_buf()),
            env: browser_environment(executable),
            timeout: None,
            output_cap_bytes: 1024 * 1024,
            stdout_path: None,
            stderr_path: None,
            terminal: TerminalMode::Pipes,
        };
        let child = jean_process::piped::spawn(&spec).map_err(|e| BrowserError::Launch {
            reason: e.to_string(),
        })?;
        let control = child.control();
        let stderr = child.stderr_file().map_err(|e| BrowserError::Launch {
            reason: format!("its stderr could not be read: {e}"),
        })?;

        let (tx, rx) = mpsc::channel::<String>();
        let pump = std::thread::spawn(move || pump_stderr(stderr, tx));
        let ws_url = match read_endpoint(&rx, Duration::from_secs(config.startup_timeout_secs)) {
            Some(url) if endpoint_is_loopback(&url) => url,
            Some(url) => {
                let _ = control.terminate();
                finish_stderr(pump);
                return Err(BrowserError::Endpoint {
                    reason: format!("{url} is not a loopback debugging address"),
                });
            }
            None => {
                let _ = control.terminate();
                finish_stderr(pump);
                return Err(BrowserError::Endpoint {
                    reason: format!(
                        "the browser printed no debugging endpoint within {} s",
                        config.startup_timeout_secs
                    ),
                });
            }
        };

        // The client is attached, not the launcher: `connect` takes an endpoint and spawns nothing, and
        // it does not close a browser it did not start — which is why `close` below has to.
        let cdp = match CdpBrowser::connect(ws_url.clone()) {
            Ok(browser) => browser,
            Err(e) => {
                let _ = control.terminate();
                finish_stderr(pump);
                return Err(BrowserError::Endpoint {
                    reason: format!("the endpoint refused the CDP handshake: {e}"),
                });
            }
        };
        let action_timeout = Duration::from_secs(config.action_timeout_secs);
        cdp.set_default_timeout(action_timeout);
        Ok(Self {
            child: Some(child),
            control,
            cdp,
            tab: None,
            profile: profile.to_path_buf(),
            action_timeout,
            ws_url,
            stderr_pump: Some(pump),
        })
    }

    pub fn pid(&self) -> u32 {
        self.control.pid()
    }

    /// The endpoint J.E.A.N. dialled, for the record. Never secrets, but never implied either.
    pub fn endpoint(&self) -> &str {
        &self.ws_url
    }

    pub fn profile_dir(&self) -> &Path {
        &self.profile
    }

    /// Whether the browser process is still alive.
    pub fn is_running(&self) -> bool {
        self.control.is_running()
    }

    /// The one tab this crate drives, created on first use and reused after.
    fn tab(&mut self) -> Result<Arc<Tab>> {
        if let Some(tab) = &self.tab {
            return Ok(tab.clone());
        }
        let tab = self.cdp.new_tab()?;
        tab.set_default_timeout(self.action_timeout);
        self.tab = Some(tab.clone());
        Ok(tab)
    }

    /// Enforce that `url` stays within `[browser] allowed_origins`.
    pub fn ensure_origin_allowed(config: &BrowserConfig, url: &str) -> Result<()> {
        if !origin_permitted(config, url) {
            return Err(BrowserError::OriginDenied {
                url: url.to_owned(),
                allowed: config.allowed_origins.join(", "),
            });
        }
        Ok(())
    }

    /// Verify that the browser's current URL is still within `[browser] allowed_origins`.
    ///
    /// Checks both CDP's target URL and `window.location.href` so neither HTTP redirects nor
    /// client-side SPA navigations can slip past the allowlist.
    pub fn revalidate_origin(&mut self, config: &BrowserConfig) -> Result<String> {
        let tab_url = self.current_url()?;
        Self::ensure_origin_allowed(config, &tab_url)?;
        if let Ok(val) = self.eval_json("String(window.location.href || '')") {
            if let Some(href) = val.as_str() {
                if !href.is_empty() && href != "about:blank" {
                    Self::ensure_origin_allowed(config, href)?;
                    return Ok(href.to_owned());
                }
            }
        }
        Ok(tab_url)
    }

    /// Navigate, and wait for the load event the page is expected to fire.
    ///
    /// The origin check happens **here**, on the URL string before CDP sees it, and again on the
    /// resulting tab URL after navigation so a redirect cannot escape the allowlist.
    pub fn navigate(&mut self, config: &BrowserConfig, url: &str) -> Result<()> {
        Self::ensure_origin_allowed(config, url)?;
        let tab = self.tab()?;
        tab.navigate_to(url)?;
        if let Err(err) = tab.wait_until_navigated() {
            // Heavy SPAs such as YouTube can keep `load` pending on background resources while
            // the document and video player are already active. Always revalidate the current
            // origin first so a slow redirect can never slip past the allowlist.
            let current = self.current_url().unwrap_or_default();
            if current.is_empty() || current == "about:blank" {
                return Err(BrowserError::from(err));
            }
            Self::ensure_origin_allowed(config, &current)?;
            let has_doc = self
                .eval_json("Boolean(document && document.documentElement)")
                .ok()
                .and_then(|v| v.as_bool())
                .unwrap_or(false);
            if !has_doc {
                return Err(BrowserError::from(err));
            }
        }
        self.revalidate_origin(config)?;
        Ok(())
    }

    /// Evaluate a read-only JS expression in the active tab and return its JSON value.
    pub fn eval_json(&mut self, expression: &str) -> Result<serde_json::Value> {
        // `headless_chrome::Tab::evaluate` does not set `returnByValue: true`, so JS objects come
        // back as `object_id` with `value: None`. Serializing to JSON inside the page guarantees a
        // primitive string result that always round-trips through `remote.value`.
        let wrapped = format!(
            "(() => {{ const __v = ({expression}); return __v === undefined ? 'null' : JSON.stringify(__v); }})()"
        );
        let remote = self
            .tab()?
            .evaluate(&wrapped, false)
            .map_err(|e| BrowserError::Action {
                reason: format!("page evaluation failed: {e}"),
            })?;
        let Some(raw) = remote.value.and_then(|v| v.as_str().map(str::to_owned)) else {
            return Ok(serde_json::Value::Null);
        };
        serde_json::from_str(&raw).map_err(|e| BrowserError::Action {
            reason: format!("page evaluation returned invalid JSON: {e}"),
        })
    }

    /// Click an element with a real pointer event, waiting up to `timeout` for it to appear.
    pub fn click_with_timeout(&mut self, selector: &str, timeout: Duration) -> Result<()> {
        let tab = self.tab()?;
        let element = tab
            .wait_for_element_with_custom_timeout(selector, timeout)
            .map_err(|e| BrowserError::Action {
                reason: format!("{selector} did not become clickable: {e}"),
            })?;
        element.click()?;
        Ok(())
    }

    /// Read live HTML5 `<video>` playback state directly from the DOM.
    pub fn probe_media_playback(&mut self) -> Result<MediaPlaybackState> {
        const JS: &str = r#"(() => {
            const videos = Array.from(document.querySelectorAll('video'));
            const v = videos.find(el => el.readyState > 0 || el.videoWidth > 0 || el.currentSrc || el.src) || videos[0];
            const ad = Boolean(document.querySelector('.ad-showing, .ytp-ad-player-overlay'));
            const titleEl = document.querySelector('h1.ytd-watch-metadata yt-formatted-string, ytd-watch-metadata h1, h1.title yt-formatted-string');
            const title = ((titleEl && titleEl.innerText) ? titleEl.innerText : (document.title || '')).trim();
            if (!v) {
                return {
                    has_video: false, paused: true, ended: false, ready_state: 0,
                    current_time: 0, duration: 0, muted: false, video_width: 0, video_height: 0,
                    title, ad_showing: ad
                };
            }
            return {
                has_video: true,
                paused: Boolean(v.paused),
                ended: Boolean(v.ended),
                ready_state: Number(v.readyState || 0),
                current_time: Number.isFinite(v.currentTime) ? Number(v.currentTime) : 0,
                duration: Number.isFinite(v.duration) ? Number(v.duration) : 0,
                muted: Boolean(v.muted),
                video_width: Number(v.videoWidth || 0),
                video_height: Number(v.videoHeight || 0),
                title,
                ad_showing: ad
            };
        })()"#;
        let val = self.eval_json(JS)?;
        Ok(MediaPlaybackState {
            has_video: val["has_video"].as_bool().unwrap_or(false),
            paused: val["paused"].as_bool().unwrap_or(true),
            ended: val["ended"].as_bool().unwrap_or(false),
            ready_state: val["ready_state"].as_u64().unwrap_or(0) as u32,
            current_time: val["current_time"].as_f64().unwrap_or(0.0),
            duration: val["duration"].as_f64().unwrap_or(0.0),
            muted: val["muted"].as_bool().unwrap_or(false),
            video_width: val["video_width"].as_u64().unwrap_or(0) as u32,
            video_height: val["video_height"].as_u64().unwrap_or(0) as u32,
            title: val["title"].as_str().unwrap_or_default().to_owned(),
            ad_showing: val["ad_showing"].as_bool().unwrap_or(false),
        })
    }

    /// Capture a structured, bounded observation of visible interactive elements and readable text.
    ///
    /// Strictly excludes password fields (`type="password"`, `autocomplete*="password"`), enforces
    /// origin revalidation before and after probing, and tags eligible interactive elements with
    /// sequential `data-jean-el` indices for subsequent [`OwnedBrowser::perform_web_action`] calls.
    pub fn observe_interactive_dom(
        &mut self,
        config: &BrowserConfig,
        max_elements: usize,
    ) -> Result<PageObservation> {
        let before_url = self.revalidate_origin(config)?;
        let cap = max_elements.clamp(1, 80);
        let js = format!(
            r#"(() => {{
                const cap = {cap};
                for (const prev of document.querySelectorAll('[data-jean-el]')) {{
                    prev.removeAttribute('data-jean-el');
                }}
                const isPassword = (el) => {{
                    if (!el || !el.tagName) return false;
                    const tag = el.tagName.toLowerCase();
                    if (tag === 'input') {{
                        const t = String(el.getAttribute('type') || el.type || '').toLowerCase();
                        if (t === 'password') return true;
                    }}
                    const ac = String(el.getAttribute('autocomplete') || '').toLowerCase();
                    return ac.includes('password');
                }};
                const isVisible = (el) => {{
                    if (!el || typeof el.getBoundingClientRect !== 'function') return false;
                    const style = window.getComputedStyle(el);
                    if (!style || style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity || '1') === 0) return false;
                    const rect = el.getBoundingClientRect();
                    return rect.width > 0 && rect.height > 0;
                }};
                const clip = (s, n) => String(s || '').replace(/\s+/g, ' ').trim().slice(0, n);
                const labelFor = (el) => {{
                    const aria = el.getAttribute('aria-label');
                    if (aria) return clip(aria, 80);
                    if (el.id) {{
                        const lbl = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
                        if (lbl) return clip(lbl.innerText, 80);
                    }}
                    const parentLbl = el.closest('label');
                    if (parentLbl) return clip(parentLbl.innerText, 80);
                    return clip(el.getAttribute('name') || el.getAttribute('title') || '', 80);
                }};
                const sel = 'a[href],button,input,select,textarea,[role="button"],[role="link"],[role="textbox"],[role="combobox"],[role="tab"],summary,[tabindex]';
                const nodes = Array.from(document.querySelectorAll(sel));
                const seen = new Set();
                const elements = [];
                for (const el of nodes) {{
                    if (elements.length >= cap) break;
                    if (seen.has(el)) continue;
                    seen.add(el);
                    if (isPassword(el) || !isVisible(el)) continue;
                    const tag = el.tagName.toLowerCase();
                    const kind = clip(el.getAttribute('type') || '', 24);
                    if (tag === 'input' && kind.toLowerCase() === 'hidden') continue;
                    const id = elements.length;
                    el.setAttribute('data-jean-el', String(id));
                    const text = clip(el.innerText || el.getAttribute('value') || '', 120);
                    const rawValue = (tag === 'input' || tag === 'textarea' || tag === 'select') ? String(el.value || '') : '';
                    const val = rawValue.length <= 120 ? rawValue : '';
                    elements.push({{
                        id,
                        tag,
                        role: clip(el.getAttribute('role') || '', 32),
                        kind,
                        name: labelFor(el),
                        text,
                        value: val,
                        placeholder: clip(el.getAttribute('placeholder') || '', 80),
                        href: tag === 'a' ? clip(el.href || '', 180) : '',
                        disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true')
                    }});
                }}
                const bodyText = document.body ? String(document.body.innerText || '') : '';
                const readable = bodyText.replace(/\n{{3,}}/g, '\n\n').trim();
                const bounded = readable.slice(0, 1800);
                const textExcerpt = readable.length <= bounded.length ? bounded : bounded.slice(0, Math.max(0, bounded.lastIndexOf('\n')));
                return {{
                    url: String(window.location.href || ''),
                    title: clip(document.title || '', 160),
                    text_excerpt: textExcerpt,
                    elements
                }};
            }})()"#
        );
        let val = self.eval_json(&js)?;
        let post_url = self.revalidate_origin(config)?;
        if before_url != post_url || val["url"].as_str() != Some(post_url.as_str()) {
            return Err(BrowserError::Action {
                reason: "page navigated while reading the DOM".to_owned(),
            });
        }
        let mut elements = Vec::new();
        if let Some(arr) = val["elements"].as_array() {
            for item in arr.iter().take(cap) {
                elements.push(DomElement {
                    id: item["id"].as_u64().unwrap_or(0) as usize,
                    tag: item["tag"].as_str().unwrap_or_default().to_owned(),
                    role: item["role"].as_str().unwrap_or_default().to_owned(),
                    kind: item["kind"].as_str().unwrap_or_default().to_owned(),
                    name: item["name"].as_str().unwrap_or_default().to_owned(),
                    text: item["text"].as_str().unwrap_or_default().to_owned(),
                    value: item["value"].as_str().unwrap_or_default().to_owned(),
                    placeholder: item["placeholder"].as_str().unwrap_or_default().to_owned(),
                    href: item["href"].as_str().unwrap_or_default().to_owned(),
                    disabled: item["disabled"].as_bool().unwrap_or(false),
                });
            }
        }
        Ok(PageObservation {
            url: post_url,
            title: val["title"].as_str().unwrap_or_default().to_owned(),
            text_excerpt: val["text_excerpt"].as_str().unwrap_or_default().to_owned(),
            elements,
        })
    }

    /// Perform one bounded action against a previously observed DOM element, enforcing origin
    /// revalidation before and after execution and refusing password fields.
    pub fn perform_web_action(
        &mut self,
        config: &BrowserConfig,
        action: &WebAction,
    ) -> Result<String> {
        let _ = self.revalidate_origin(config)?;
        let summary = match action {
            WebAction::Click { id } => {
                let sel = format!("[data-jean-el='{id}']");
                self.ensure_not_password_element(&sel)?;
                let _ = self.eval_json(&format!(
                    "(() => {{ const el = document.querySelector(\"{sel}\"); if (el) el.scrollIntoView({{block:'center',inline:'nearest'}}); return Boolean(el); }})()"
                ));
                self.click_with_timeout(&sel, Duration::from_secs(5))?;
                format!("clicked element #{id}")
            }
            WebAction::Type { id, text, submit } => {
                let sel = format!("[data-jean-el='{id}']");
                self.ensure_not_password_element(&sel)?;
                let ready = self.eval_json(&format!(
                    r#"(() => {{
                        const el = document.querySelector("{sel}");
                        if (!el || el.readOnly || el.disabled || el.getAttribute('aria-disabled') === 'true') return false;
                        el.scrollIntoView({{block:'center',inline:'nearest'}});
                        el.focus();
                        if ('value' in el && !el.readOnly && !el.disabled) {{
                            el.value = '';
                            el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                        }}
                        return true;
                    }})()"#
                ))?;
                match ready.as_bool() {
                    Some(true) => {}
                    Some(false) => return Err(BrowserError::ActionNotPerformed {
                        reason: format!("element #{id} was unavailable or read-only before typing"),
                    }),
                    None => return Err(BrowserError::Action {
                        reason: format!("element #{id} returned an unexpected result before typing"),
                    }),
                }
                let tab = self.tab()?;
                let el = tab
                    .wait_for_element_with_custom_timeout(&sel, Duration::from_secs(5))
                    .map_err(|e| BrowserError::Action {
                        reason: format!("element #{id} not interactable: {e}"),
                    })?;
                el.click()?;
                el.type_into(text)?;
                if *submit {
                    tab.press_key("Enter")?;
                }
                format!("typed {} char(s) into element #{id}", text.chars().count())
            }
            WebAction::Select { id, value } => {
                let sel = format!("[data-jean-el='{id}']");
                self.ensure_not_password_element(&sel)?;
                let val_json = serde_json::to_string(value).unwrap_or_else(|_| "\"\"".to_owned());
                let res = self.eval_json(&format!(
                    r#"(() => {{
                        const el = document.querySelector("{sel}");
                        if (!el || el.tagName.toLowerCase() !== 'select') return 'missing';
                        const want = {val_json};
                        const wantLow = want.toLowerCase();
                        for (const opt of Array.from(el.options)) {{
                            if (opt.value === want || (opt.text || '').trim().toLowerCase() === wantLow) {{
                                if (opt.disabled || opt.closest('optgroup:disabled')) return 'no_match';
                                el.value = opt.value;
                                el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                                el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                                return 'ok';
                            }}
                        }}
                        return 'no_match';
                    }})()"#
                ))?;
                match res.as_str() {
                    Some("ok") => format!("selected {value:?} on element #{id}"),
                    Some("no_match") => {
                        return Err(BrowserError::ActionNotPerformed {
                            reason: format!("option {value:?} was not found on select #{id}"),
                        });
                    }
                    Some("missing") => {
                        return Err(BrowserError::ActionNotPerformed {
                            reason: format!("select element #{id} was not found"),
                        });
                    }
                    _ => {
                        return Err(BrowserError::Action {
                            reason: format!("select element #{id} returned an unexpected result"),
                        });
                    }
                }
            }
            WebAction::Scroll { direction } => {
                let dir = direction.trim().to_ascii_lowercase();
                let script = match dir.as_str() {
                    "up" => "window.scrollBy(0, -500); true",
                    "top" => "window.scrollTo(0, 0); true",
                    "bottom" => "window.scrollTo(0, document.body.scrollHeight); true",
                    _ => "window.scrollBy(0, 500); true",
                };
                let _ = self.eval_json(script)?;
                format!("scrolled {dir}")
            }
            WebAction::Wait { ms } => {
                let capped = (*ms).clamp(50, 5000);
                std::thread::sleep(Duration::from_millis(capped));
                format!("waited {capped}ms")
            }
        };
        std::thread::sleep(Duration::from_millis(150));
        let post_url = self.revalidate_origin(config)?;
        Ok(format!("{summary} (at {post_url})"))
    }

    fn ensure_not_password_element(&mut self, selector: &str) -> Result<()> {
        let sel_json = serde_json::to_string(selector).unwrap_or_else(|_| "\"\"".to_owned());
        let status = self.eval_json(&format!(
            r#"(() => {{
                const el = document.querySelector({sel_json});
                if (!el) return 'missing';
                const tag = el.tagName.toLowerCase();
                const typeAttr = String(el.getAttribute('type') || el.type || '').toLowerCase();
                const ac = String(el.getAttribute('autocomplete') || '').toLowerCase();
                if ((tag === 'input' && typeAttr === 'password') || ac.includes('password')) return 'password';
                return 'ok';
            }})()"#
        ))?;
        match status.as_str() {
            Some("ok") => Ok(()),
            Some("password") => Err(BrowserError::ActionNotPerformed {
                reason: "refusing to interact with a password field".to_owned(),
            }),
            Some("missing") => Err(BrowserError::ActionNotPerformed {
                reason: format!("target element {selector} is not currently present on the page"),
            }),
            _ => Err(BrowserError::Action {
                reason: format!("could not inspect target element {selector}"),
            }),
        }
    }

    /// When positioned on a YouTube search or homepage, locate the best organic playable video
    /// link staying on an allowed origin, click it with a real pointer event, and wait for the
    /// `/watch?v=` route while revalidating the origin.
    pub fn select_youtube_video(
        &mut self,
        config: &BrowserConfig,
        query: Option<&str>,
        timeout: Duration,
    ) -> Result<Option<(String, String)>> {
        let current = self.revalidate_origin(config)?;
        if !is_youtube_url(&current) || current.contains("/watch?") {
            return Ok(None);
        }
        let query_json = serde_json::to_string(query.unwrap_or("")).unwrap_or_else(|_| "\"\"".to_owned());
        let find_js = format!(
            r#"(() => {{
                const q = {query_json}.toLowerCase().split(/\s+/).filter(w => w.length > 2);
                const selectors = [
                    'ytd-video-renderer a#video-title[href*="/watch?v="]',
                    'ytd-rich-item-renderer a#video-title-link[href*="/watch?v="]',
                    'a#video-title[href*="/watch?v="]',
                    'a[href*="/watch?v="]'
                ];
                let candidates = [];
                for (const sel of selectors) {{
                    const found = Array.from(document.querySelectorAll(sel)).filter(a =>
                        a.href && a.href.includes('/watch?v=') &&
                        !a.closest('ytd-ad-slot-renderer, ytd-in-feed-ad-layout-renderer, ytd-promoted-video-renderer') &&
                        a.offsetWidth > 0 && a.offsetHeight > 0 &&
                        ((a.innerText || a.title || a.getAttribute('aria-label') || '').trim().length > 0)
                    );
                    if (found.length > 0) {{ candidates = found; break; }}
                }}
                if (!candidates.length) return null;
                let chosen = candidates[0];
                if (q.length > 0) {{
                    let bestScore = -1;
                    for (const a of candidates.slice(0, 8)) {{
                        const text = ((a.innerText || a.title || a.getAttribute('aria-label') || '')).toLowerCase();
                        let score = 0;
                        for (const tok of q) {{ if (text.includes(tok)) score += 1; }}
                        if (score > bestScore) {{ bestScore = score; chosen = a; }}
                    }}
                }}
                for (const old of document.querySelectorAll('[data-jean-video-target]')) {{
                    old.removeAttribute('data-jean-video-target');
                }}
                chosen.setAttribute('data-jean-video-target', '1');
                chosen.scrollIntoView({{ block: 'center', inline: 'nearest' }});
                return {{
                    href: chosen.href,
                    title: (chosen.innerText || chosen.title || chosen.getAttribute('aria-label') || '').trim()
                }};
            }})()"#
        );

        let deadline = Instant::now() + timeout;
        let mut selected: Option<(String, String)> = None;
        while Instant::now() < deadline {
            self.revalidate_origin(config)?;
            if let Ok(val) = self.eval_json(&find_js) {
                if let Some(href) = val["href"].as_str() {
                    if !href.is_empty() {
                        let title = val["title"].as_str().unwrap_or_default().to_owned();
                        selected = Some((href.to_owned(), title));
                        break;
                    }
                }
            }
            std::thread::sleep(Duration::from_millis(350));
        }

        let Some((href, title)) = selected else {
            return Err(BrowserError::Action {
                reason: "no playable YouTube video link appeared on the page before timeout"
                    .to_owned(),
            });
        };
        Self::ensure_origin_allowed(config, &href)?;
        self.click_with_timeout("a[data-jean-video-target='1']", Duration::from_secs(5))?;

        let nav_deadline = Instant::now() + Duration::from_secs(12);
        while Instant::now() < nav_deadline {
            let now_url = self.revalidate_origin(config)?;
            if now_url.contains("/watch?") {
                return Ok(Some((now_url, title)));
            }
            std::thread::sleep(Duration::from_millis(250));
        }
        let final_url = self.revalidate_origin(config)?;
        Ok(Some((final_url, title)))
    }

    /// Click YouTube's skip-ad button if visible, or start playback if the video is paused.
    pub fn try_start_video_playback(&mut self) -> Result<bool> {
        let skip_visible = self
            .eval_json(
                r#"(() => {
                    const btn = document.querySelector('.ytp-skip-ad-button, .ytp-ad-skip-button-modern');
                    if (!btn) return false;
                    const style = getComputedStyle(btn);
                    return btn.offsetWidth > 0 && btn.offsetHeight > 0 && style.visibility !== 'hidden' && style.display !== 'none';
                })()"#,
            )
            .ok()
            .and_then(|v| v.as_bool())
            .unwrap_or(false);
        if skip_visible {
            let _ = self.click_with_timeout(
                ".ytp-skip-ad-button, .ytp-ad-skip-button-modern",
                Duration::from_secs(2),
            );
            return Ok(true);
        }
        let state = self.probe_media_playback()?;
        if state.has_video && state.paused && !state.ended {
            let mut acted = false;
            if self
                .click_with_timeout(".ytp-play-button", Duration::from_secs(1))
                .is_ok()
            {
                acted = true;
            } else if self
                .click_with_timeout("video", Duration::from_secs(1))
                .is_ok()
            {
                acted = true;
            }
            // Fallback for plain HTML5 <video> elements where clicking the surface does not toggle play.
            let _ = self.eval_json(
                r#"(() => {
                    const v = document.querySelector('video');
                    if (v && v.paused && !v.ended && typeof v.play === 'function') {
                        try { const p = v.play(); if (p && typeof p.catch === 'function') p.catch(() => {}); } catch (_) {}
                        return true;
                    }
                    return false;
                })()"#,
            );
            return Ok(acted || state.has_video);
        }
        Ok(false)
    }

    /// The document's own title.
    pub fn title(&mut self) -> Result<String> {
        Ok(self.tab()?.get_title()?)
    }

    /// The visible text of one element — what a person reading the page would say it says.
    pub fn text_of(&mut self, selector: &str) -> Result<String> {
        let tab = self.tab()?;
        let element = tab
            .wait_for_element(selector)
            .map_err(|e| BrowserError::Action {
                reason: format!("{selector} never appeared: {e}"),
            })?;
        element.get_inner_text().map_err(|e| BrowserError::Action {
            reason: format!("{selector} has no readable text: {e}"),
        })
    }

    /// The whole page, capped: a page may not decide how much of this process's memory it uses.
    ///
    /// Returns the retained text and whether more existed.
    pub fn content(&mut self, max_bytes: usize) -> Result<(String, bool)> {
        let html = self.tab()?.get_content()?;
        let truncated = html.len() > max_bytes;
        let mut kept = if truncated {
            let mut cut = max_bytes;
            while cut > 0 && !html.is_char_boundary(cut) {
                cut -= 1;
            }
            html[..cut].to_owned()
        } else {
            html
        };
        if truncated {
            kept.push_str("…[truncated]");
        }
        Ok((kept, truncated))
    }

    /// A real click: scroll it into view, move the pointer, press and release at its midpoint.
    ///
    /// Not `element.click()` in JavaScript. The workflow this crate exists to demonstrate is that a
    /// person's action changed the page, and a synthesized DOM event proves less than an input event
    /// the page had to respond to.
    pub fn click(&mut self, selector: &str) -> Result<()> {
        let tab = self.tab()?;
        let element = tab.wait_for_element(selector)?;
        element.click()?;
        Ok(())
    }

    /// Focus one element and type into it, as keystrokes rather than as a value assignment.
    pub fn fill(&mut self, selector: &str, text: &str) -> Result<()> {
        let tab = self.tab()?;
        let element = tab.wait_for_element(selector)?;
        element.type_into(text)?;
        Ok(())
    }

    /// A PNG of the page as it now renders, written to `path`, returning the byte count.
    ///
    /// This is the second witness: the DOM read and the rendered surface are produced by different
    /// parts of the browser, and a page that lied about its own text still has to draw the pixels.
    pub fn screenshot(&mut self, path: &Path) -> Result<u64> {
        let bytes = self.tab()?.capture_screenshot(
            Page::CaptureScreenshotFormatOption::Png,
            None,
            None,
            true,
        )?;
        let len = bytes.len() as u64;
        std::fs::write(path, bytes).map_err(|e| BrowserError::Action {
            reason: format!("the screenshot could not be written: {e}"),
        })?;
        Ok(len)
    }

    /// The URL the tab is actually showing, which is not necessarily the one that was asked for.
    pub fn current_url(&mut self) -> Result<String> {
        Ok(self.tab()?.get_url())
    }

    /// End the session: close the CDP connection, end the process tree, and report the exit code.
    ///
    /// `Browser.close` is not sent — the client was attached, and it is the polite option for a browser
    /// it does not own. The job object is what owns this one, and a job object has no graceful variant:
    /// closing it takes the browser, its renderers and its GPU process together, which is the guarantee
    /// the operator was given when the profile was made disposable.
    pub fn close(mut self) -> Result<Option<i32>> {
        let code = self.shutdown();
        self.child = None;
        Ok(code)
    }

    fn shutdown(&mut self) -> Option<i32> {
        // Drop the client first: it owns the websocket, and the reader thread on the other end of the
        // stderr pump has to see the process go away to finish.
        self.tab = None;
        let until = Instant::now() + self.action_timeout.min(Duration::from_secs(5));
        let _ = self.control.terminate();
        while !self.control.tree_empty().unwrap_or(false) && Instant::now() < until {
            std::thread::sleep(Duration::from_millis(20));
        }
        let code = self.control.exit_code_if_settled();
        if let Some(pump) = self.stderr_pump.take() {
            finish_stderr(pump);
        }
        code
    }
}

impl Drop for OwnedBrowser {
    fn drop(&mut self) {
        // The path a `?` takes on the way out. A browser left running because a page did not contain
        // what was expected is the exact failure this crate promises the operator it cannot have.
        if let Some(pump) = self.stderr_pump.take() {
            // The main process can exit while descendants still own the pipe.
            let _ = self.control.terminate();
            finish_stderr(pump);
        }
    }
}

fn finish_stderr(pump: JoinHandle<()>) {
    let until = Instant::now() + Duration::from_secs(1);
    while !pump.is_finished() && Instant::now() < until {
        std::thread::sleep(Duration::from_millis(20));
    }
    if pump.is_finished() {
        let _ = pump.join();
    }
}

/// The port Chrome will listen on, chosen by the OS and then let go of again.
///
/// Chrome refuses a port already in use, and a fixed guess is a collision waiting for the next
/// application on this machine. There is a window between binding and releasing and handing the number
/// to Chrome — the same window `headless_chrome` lives in — and a browser that fails to bind says so on
/// stderr, which the pump below reports as its own error rather than as a timeout.
fn free_loopback_port() -> Result<u16> {
    let listener = TcpListener::bind("127.0.0.1:0").map_err(|e| BrowserError::Launch {
        reason: format!("no loopback port could be reserved: {e}"),
    })?;
    let port = listener
        .local_addr()
        .map_err(|e| BrowserError::Launch {
            reason: format!("the reserved port is unknown: {e}"),
        })?
        .port();
    drop(listener);
    Ok(port)
}

/// The environment the browser child gets.
///
/// Deliberately not inherited: J.E.A.N. runs a browser, not the operator's shell, and a child that sees
/// a credential the configuration never mentioned is a leak with a pid.
fn browser_environment(executable: &Path) -> std::collections::BTreeMap<String, String> {
    let root = std::env::var("SystemRoot").unwrap_or_else(|_| String::from("C:\\Windows"));
    let system = Path::new(&root).join("System32");
    let mut env = std::collections::BTreeMap::new();
    env.insert("SystemRoot".to_owned(), root.clone());
    env.insert(
        "PATH".to_owned(),
        match executable.parent() {
            Some(dir) => format!("{};{};{}", system.display(), root, dir.display()),
            None => format!("{};{}", system.display(), root),
        },
    );
    env.insert(
        "COMSPEC".to_owned(),
        system.join("cmd.exe").to_string_lossy().into_owned(),
    );
    env.insert(
        "TEMP".to_owned(),
        std::env::var("TEMP").unwrap_or_else(|_| root.clone()),
    );
    env.insert(
        "TMP".to_owned(),
        std::env::var("TMP").unwrap_or_else(|_| root.clone()),
    );
    env.insert("LANG".to_owned(), "C.UTF-8".to_owned());
    env
}

/// Read stderr until the endpoint line appears, then keep draining without forwarding.
///
/// Draining is not optional: the pipe is 64 KiB, and a browser that writes diagnostics nobody reads
/// blocks on its next write and looks exactly like a browser that stopped working.
fn pump_stderr(mut stderr: std::fs::File, tx: mpsc::Sender<String>) {
    let mut buf = [0u8; 4096];
    let mut line: Vec<u8> = Vec::new();
    let mut announced = false;
    loop {
        match stderr.read(&mut buf) {
            Ok(0) | Err(_) => return,
            Ok(n) => {
                for byte in &buf[..n] {
                    if *byte == b'\n' {
                        let raw = std::mem::take(&mut line);
                        let text = String::from_utf8_lossy(&raw).into_owned();
                        if !text.trim().is_empty() {
                            if !announced {
                                if let Some(url) = endpoint_in(&text) {
                                    announced = true;
                                    if tx.send(url).is_err() {
                                        return;
                                    }
                                }
                            }
                            tracing::debug!(line = text.trim(), "browser stderr");
                        }
                    } else {
                        line.push(*byte);
                        if line.len() > 4096 {
                            line.clear();
                        }
                    }
                }
            }
        }
    }
}

/// The `ws://…/devtools/browser/…` URL inside one stderr line, if this is that line.
fn endpoint_in(line: &str) -> Option<String> {
    let at = line.find("listening on ")?;
    let rest = &line[at + "listening on ".len()..];
    let url = rest.split_whitespace().next()?;
    (url.starts_with("ws://") || url.starts_with("wss://")).then(|| url.to_owned())
}

/// One bounded wait for the endpoint. The pump only forwards lines that already parse as one, so a
/// timeout and a closed stderr are the same answer here: the browser did not say where it was listening.
fn read_endpoint(rx: &mpsc::Receiver<String>, budget: Duration) -> Option<String> {
    rx.recv_timeout(budget).ok()
}

/// The browsers this project knows how to find, in the order the decision lists them.
pub const KNOWN_BROWSERS: &[&str] = &[
    r"Google\Chrome\Application\chrome.exe",
    r"Microsoft\Edge\Application\msedge.exe",
    r"BraveSoftware\Brave-Browser\Application\brave.exe",
];

/// Where an installed browser lives on this machine, or `None`.
///
/// Reads the standard installation directories only. Finding nothing is reported by the caller as a
/// blocker; nothing here downloads or installs a browser, which is the difference between a driver and
/// an installer.
pub fn detect_browser() -> Option<PathBuf> {
    detect_browser_with(|key| std::env::var_os(key).map(PathBuf::from))
}

fn detect_browser_with(lookup: impl Fn(&str) -> Option<PathBuf>) -> Option<PathBuf> {
    KNOWN_BROWSERS.iter().find_map(|relative| {
        for key in ["PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"] {
            let Some(root) = lookup(key) else {
                continue;
            };
            let candidate = root.join(relative);
            if candidate.is_file() {
                return Some(candidate);
            }
        }
        None
    })
}

/// Whether `url` may be opened under `allowed` — the check [`OwnedBrowser::navigate`] runs, exposed so a
/// caller can refuse before it starts a browser, a task row, or an audit line.
pub fn origin_permitted(config: &BrowserConfig, url: &str) -> bool {
    Origin::of(url).is_some_and(|origin| origin.is_allowed_by(&config.allowed_origins))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn config_with(origins: &[&str]) -> BrowserConfig {
        BrowserConfig {
            enabled: true,
            browser_path: String::new(),
            headless: true,
            startup_timeout_secs: 5,
            action_timeout_secs: 5,
            max_page_bytes: 4096,
            allowed_origins: origins.iter().map(|s| (*s).to_owned()).collect(),
        }
    }

    fn origin(url: &str) -> Origin {
        Origin::of(url).unwrap_or_else(|| panic!("{url} has no origin to read"))
    }

    #[test]
    fn an_origin_is_its_scheme_host_and_port_and_nothing_else() {
        // The path, the query and the fragment must not reach the allowlist comparison: a token in a
        // query string is the reason `allowed_origins` names origins rather than URLs.
        let page = origin("https://example.com:8443/a/b?token=secret#frag");
        assert_eq!(page.scheme, "https");
        assert_eq!(page.host, "example.com");
        assert_eq!(page.port, Some(8443));

        let plain = origin("http://127.0.0.1:9/open");
        assert_eq!(
            (plain.scheme.as_str(), plain.host.as_str()),
            ("http", "127.0.0.1")
        );
        assert_eq!(plain.port, Some(9));

        // A `file:` URL has no authority at all — and that is what the bare `file` entry is for.
        let local = origin("file:///C:/Users/jean/fixture.html");
        assert_eq!(local.scheme, "file");
        assert!(local.host.is_empty(), "host was {:?}", local.host);
        assert_eq!(local.port, None);

        assert!(
            Origin::of(r"C:\Users\jean\fixture.html").is_none(),
            "no scheme, no origin"
        );
    }

    #[test]
    fn a_listed_host_without_a_port_covers_any_port_on_that_host() {
        let allowed = config_with(&["file", "http://127.0.0.1"]);
        assert!(origin_permitted(&allowed, "file:///C:/any/where.html"));
        assert!(origin_permitted(&allowed, "http://127.0.0.1:43100/fixture"));
        assert!(
            origin_permitted(&allowed, "http://127.0.0.1/fixture"),
            "and the default port"
        );

        // The scheme is part of the match, not a decoration: `https` is a different promise.
        assert!(!origin_permitted(&allowed, "https://127.0.0.1/fixture"));
        assert!(!origin_permitted(&allowed, "http://example.com/"));
        assert!(
            !origin_permitted(&allowed, "http://10.0.0.1/x"),
            "loopback means loopback"
        );
        // A bare `file` entry binds the scheme, and a `file:` URL's host is not a destination.
        assert!(origin_permitted(&allowed, "file://localhost/C:/x.html"));
    }

    #[test]
    fn a_pinned_port_does_not_open_the_host() {
        let allowed = config_with(&["http://127.0.0.1:8080"]);
        assert!(origin_permitted(&allowed, "http://127.0.0.1:8080/x"));
        assert!(
            !origin_permitted(&allowed, "http://127.0.0.1:9999/x"),
            "an operator who pinned a port meant that port"
        );
    }

    #[test]
    fn only_a_loopback_endpoint_is_dialled() {
        // The URL Chrome prints is the one this process connects to, with total control on the other
        // end. Anything that is not loopback is refused by shape, not by preference.
        assert!(endpoint_is_loopback(
            "ws://127.0.0.1:9222/devtools/browser/abc"
        ));
        assert!(endpoint_is_loopback(
            "ws://localhost:9222/devtools/browser/abc"
        ));
        assert!(endpoint_is_loopback("ws://[::1]:9222/devtools/browser/abc"));
        assert!(!endpoint_is_loopback(
            "ws://10.0.0.5:9222/devtools/browser/abc"
        ));
        assert!(!endpoint_is_loopback(
            "ws://attacker.example/devtools/browser/abc"
        ));
        // `http://` would be a different protocol; `wss://` would be somebody else's certificate.
        assert!(!endpoint_is_loopback(
            "http://127.0.0.1:9222/devtools/browser/abc"
        ));
        assert!(!endpoint_is_loopback(""));
    }

    #[test]
    fn the_endpoint_is_read_from_the_line_chrome_actually_prints() {
        let line = "DevTools listening on ws://127.0.0.1:65123/devtools/browser/6a1c-4d2e";
        assert_eq!(
            endpoint_in(line).as_deref(),
            Some("ws://127.0.0.1:65123/devtools/browser/6a1c-4d2e")
        );
        assert_eq!(
            endpoint_in("ERROR:bind() failed"),
            None,
            "an error is not an endpoint"
        );
        assert_eq!(endpoint_in("[1234:5678] some other diagnostic"), None);
    }

    #[test]
    fn a_missing_executable_is_refused_before_anything_is_spawned() {
        let dir = std::env::temp_dir().join(format!("jean-browser-empty-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).expect("an empty profile directory");
        let error = OwnedBrowser::start(&config_with(&["file"]), &dir.join("nope.exe"), &dir, &[])
            .err()
            .expect("a path that does not exist is not an executable");
        assert!(
            matches!(error, BrowserError::MissingExecutable(_)),
            "{error}"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_profile_that_already_holds_something_is_refused() {
        // This is the gate that makes "never the operator's browser" a property of the code rather than
        // a promise: J.E.A.N. starts on an empty profile it made, or it does not start.
        let dir = std::env::temp_dir().join(format!("jean-browser-used-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).expect("a profile directory");
        std::fs::write(dir.join("Preferences"), b"{}").expect("something already in it");

        let fake = std::env::current_exe().expect("this test's own executable");
        let error = OwnedBrowser::start(&config_with(&["file"]), &fake, &dir, &[])
            .err()
            .expect("a profile that already holds something must be refused");
        assert!(matches!(error, BrowserError::ProfileNotEmpty(_)), "{error}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn browser_discovery_continues_when_earlier_environment_variables_are_missing() {
        let dir = std::env::temp_dir().join(format!("jean-browser-detect-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let chrome = dir.join(r"Google\Chrome\Application\chrome.exe");
        std::fs::create_dir_all(chrome.parent().unwrap()).unwrap();
        std::fs::write(&chrome, b"stub").unwrap();

        let found = detect_browser_with(|key| match key {
            "PROGRAMFILES" | "PROGRAMFILES(X86)" => None,
            "LOCALAPPDATA" => Some(dir.clone()),
            _ => None,
        });
        assert_eq!(found.as_deref(), Some(chrome.as_path()));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn bracketed_ipv6_urls_and_origin_revalidation_are_enforced() {
        let ipv6_no_port = origin("http://[::1]/fixture?x=1");
        assert_eq!(ipv6_no_port.scheme, "http");
        assert_eq!(ipv6_no_port.host, "[::1]");
        assert_eq!(ipv6_no_port.port, None);

        let ipv6_with_port = origin("http://[2001:DB8::1]:8080/path");
        assert_eq!(ipv6_with_port.scheme, "http");
        assert_eq!(ipv6_with_port.host, "[2001:db8::1]");
        assert_eq!(ipv6_with_port.port, Some(8080));

        assert!(Origin::of("http://::1/unbracketed").is_none());
        assert!(Origin::of("http://[::1]:notaport/x").is_none());

        let allowed = config_with(&["http://[::1]"]);
        assert!(origin_permitted(&allowed, "http://[::1]/fixture"));
        assert!(origin_permitted(&allowed, "http://[::1]:43100/fixture"));
        assert!(!origin_permitted(&allowed, "http://[2001:db8::1]/fixture"));

        let pinned_ipv6 = config_with(&["http://[::1]:8080"]);
        assert!(origin_permitted(&pinned_ipv6, "http://[::1]:8080/fixture"));
        assert!(!origin_permitted(&pinned_ipv6, "http://[::1]:9090/fixture"));
        assert!(!origin_permitted(&pinned_ipv6, "http://[::1]/fixture"));

        assert!(OwnedBrowser::ensure_origin_allowed(&allowed, "http://[::1]:3000/ok").is_ok());
        let denied = OwnedBrowser::ensure_origin_allowed(&allowed, "https://evil.example/landing")
            .expect_err("redirect to unlisted origin must be denied");
        assert!(matches!(denied, BrowserError::OriginDenied { .. }));
    }

    #[test]
    fn default_ports_normalize_canonically_without_relaxing_non_default_ports() {
        let bing_default = origin("https://www.bing.com:443/?toWww=1");
        assert_eq!(bing_default.port, None);
        assert_eq!(bing_default.canonical(), "https://www.bing.com");
        assert!(bing_default.is_http_or_https());

        let http_default = origin("http://example.com:80/page");
        assert_eq!(http_default.port, None);
        assert_eq!(http_default.canonical(), "http://example.com");

        let allowed = config_with(&["https://www.bing.com"]);
        assert!(origin_permitted(&allowed, "https://www.bing.com:443/search?q=rust"));
        assert!(origin_permitted(&allowed, "https://www.bing.com/search?q=rust"));
        assert!(!origin_permitted(&allowed, "https://bing.com/search?q=rust"));
        assert!(!origin_permitted(&allowed, "https://www.youtube.com/"));

        let pinned = config_with(&["https://www.bing.com:8443"]);
        assert!(origin_permitted(&pinned, "https://www.bing.com:8443/"));
        assert!(!origin_permitted(&pinned, "https://www.bing.com/"));
        assert!(!origin_permitted(&pinned, "https://www.bing.com:443/"));

        assert!(is_youtube_url("https://www.youtube.com/watch?v=jNQXAC9IVRw"));
        assert!(is_youtube_url("https://youtube.com/"));
        assert!(is_youtube_url("https://m.youtube.com/results?search_query=test"));
        assert!(!is_youtube_url("https://www.bing.com/search?q=youtube"));
        assert!(!is_youtube_url("file:///C:/youtube.html"));
    }
}
