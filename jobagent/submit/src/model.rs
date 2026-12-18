//! JSON contract between the Stealth dashboard and the Rust submission engine.
//!
//! Works like a tiny RPC: Stealth CLI-invokes `submit` with a request payload and
//! parses the JSON response. All outcomes are honest — no simulated success.

use serde::{Deserialize, Serialize};

/// Input payload produced by the Stealth dashboard (brain).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SubmitRequest {
    /// The job-posting URL to apply at.
    pub job_url: String,
    /// Applicant identity (from the canonical profile).
    pub name: String,
    pub email: String,
    pub phone: Option<String>,
    /// Absolute path to the tailored resume PDF.
    pub resume_path: String,
    /// Absolute path to the tailored cover letter (PDF or text).
    pub cover_letter_path: Option<String>,
    /// Optional company/role hints to aid selectors when the page is noisy.
    pub company: Option<String>,
    pub title: Option<String>,
    /// `human` = prefer to stop and hand control to the user at decision points
    /// (login wall, CAPTCHA, final submit). `auto` = proceed where safe.
    #[serde(default = "default_mode")]
    pub mode: SubmissionMode,
    /// Optional per-site strategy override ("linkedin" | "indeed" | "generic").
    /// Leave null/absent to auto-detect from the URL.
    #[serde(default)]
    pub strategy: Option<String>,
    /// Pacing / safety policy for autonomous runs.
    #[serde(default)]
    pub pacing: Pacing,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub struct Pacing {
    /// Site-level cooldown in seconds between submissions (anti-ban).
    #[serde(default = "default_site_cooldown_s")]
    pub site_cooldown_s: u64,
    /// Milliseconds of random human-like delay inserted before page actions.
    #[serde(default = "default_jitter_ms")]
    pub jitter_ms: u64,
    /// Max seconds to allow the whole submission before giving up.
    #[serde(default = "default_timeout_s")]
    pub timeout_s: u64,
}

fn default_site_cooldown_s() -> u64 { 45 }
fn default_jitter_ms() -> u64 { 0 }
fn default_timeout_s() -> u64 { 120 }

impl Default for Pacing {
    fn default() -> Self {
        Self {
            site_cooldown_s: default_site_cooldown_s(),
            jitter_ms: default_jitter_ms(),
            timeout_s: default_timeout_s(),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum SubmissionMode {
    Human,
    Auto,
}

fn default_mode() -> SubmissionMode {
    SubmissionMode::Human
}

/// Machine outcome written back into the Stealth `Application.status`.
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "snake_case")]
pub struct SubmitResult {
    pub ok: bool,
    pub status: ResultStatus,
    /// Stable code for the dashboard to map (`submitted` / `manual` / `failed`).
    pub code: String,
    /// Human-friendly summary for the application timeline.
    pub message: String,
    /// The URL we actually ended up on (real post-action URL).
    pub final_url: String,
    /// Log of the real CDP actions performed.
    pub actions: Vec<ActionResult>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ResultStatus {
    Submitted,
    Manual,
    Failed,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "snake_case")]
pub struct ActionResult {
    pub step: String,
    pub action: String,
    pub ok: bool,
    pub detail: String,
}

impl ActionResult {
    pub fn new(step: impl Into<String>, action: impl Into<String>, ok: bool, detail: impl Into<String>) -> Self {
        Self {
            step: step.into(),
            action: action.into(),
            ok,
            detail: detail.into(),
        }
    }
}

impl SubmitResult {
    pub fn failed(message: &str) -> Self {
        Self {
            ok: false,
            status: ResultStatus::Failed,
            code: "failed".into(),
            message: message.into(),
            final_url: String::new(),
            actions: Vec::new(),
        }
    }
}