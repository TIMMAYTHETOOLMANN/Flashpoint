//! `submit` — the jobagent submission engine (real CDP browser automation).
//!
//! CLI contract with the Stealth dashboard:
//!
//!   submit --request <path.json> [--json-lines]
//!
//! Reads a `SubmitRequest` JSON doc (see model.rs) from a file (or `-` for
//! stdin), drives a real Chrome via CDP, and prints a `SubmitResult` JSON doc
//! that Stealth writes back to the application status.
//!
//! Exit codes:
//!   0 = produced a result (including manual/failed — check `result.status`)
//!   1 = hard error (could not produce a result)

use std::io::{self, Read};
use std::process::ExitCode;

use anyhow::{Context, Result};
use submit::appliers;
use submit::engine;
use submit::model::{ResultStatus, SubmissionMode, SubmitRequest, SubmitResult};

fn main() -> ExitCode {
    // Route ALL tracing/logging to stderr so that stdout carries ONLY the
    // JSON result envelope — the autopilot/runner and the CLI contract parse
    // stdout as pure JSON.
    tracing_subscriber::fmt()
        .with_writer(std::io::stderr)
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "info,headless_chrome=warn".into()),
        )
        .init();

    match real_main() {
        Ok(code) => code,
        Err(e) => {
            eprintln!("submit: fatal: {e:#}");
            ExitCode::from(1)
        }
    }
}

fn real_main() -> Result<ExitCode> {
    let args: Vec<String> = std::env::args().collect();
    let mut request_path: Option<String> = None;
    let mut json_lines = false;
    let mut i = 1;
    while i < args.len() {
        match args[i].as_str() {
            "--request" => {
                i += 1;
                request_path = args.get(i).cloned();
            }
            "--json-lines" => json_lines = true,
            "--help" | "-h" => {
                print_usage();
                return Ok(ExitCode::SUCCESS);
            }
            other => Err(anyhow::anyhow!("unknown argument: {other}"))?,
        }
        i += 1;
    }

    let request = load_request(request_path.as_deref())?;
    let result = run_submission(&request);
    emit(result, json_lines);
    Ok(ExitCode::SUCCESS)
}

fn load_request(path: Option<&str>) -> Result<SubmitRequest> {
    let mut raw = String::new();
    match path {
        Some("-") | None => {
            std::io::stdin().read_to_string(&mut raw).context("read request from stdin")?;
        }
        Some(p) => {
            raw = std::fs::read_to_string(p).with_context(|| format!("read request {p}"))?;
        }
    }
    if raw.trim().is_empty() {
        anyhow::bail!("no request payload provided");
    }
    serde_json::from_str(&raw).context("parse SubmitRequest JSON")
}

fn run_submission(req: &SubmitRequest) -> SubmitResult {
    // Validate inputs honestly before launching a browser.
    if req.job_url.is_empty() || !req.job_url.starts_with("http") {
        return SubmitResult::failed("job_url must be an absolute http(s) URL");
    }
    if req.name.trim().is_empty() || req.email.contains('@') == false {
        return SubmitResult::failed("a valid name and email are required");
    }
    if !std::path::Path::new(&req.resume_path).exists() {
        return SubmitResult::failed(&format!("resume_path not found: {}", req.resume_path));
    }

    // Human-like jitter delay before opening a browser (when configured).
    let jitter_ms = req.pacing.jitter_ms;
    if jitter_ms > 0 {
        let d = jitter_ms / 2 + rand::random::<u64>() % (jitter_ms + 1);
        std::thread::sleep(std::time::Duration::from_millis(d));
    }

    let mut driver = match engine::Driver::launch() {
        Ok(d) => d,
        Err(e) => {
            return SubmitResult {
                ok: false,
                status: ResultStatus::Failed,
                code: "failed".into(),
                message: format!("could not launch Chrome: {e}"),
                final_url: String::new(),
                actions: Vec::new(),
            };
        }
    };

    // Pacing: enforce a per-site cooldown ONLY in auto mode (autonomous loops),
    // so a single human click isn't held up. The overall wall-clock deadline is
    // enforced by the caller's exec timeout (keeps browser/process lifetime clean).
    if req.mode == SubmissionMode::Auto && req.pacing.site_cooldown_s > 0 {
        std::thread::sleep(std::time::Duration::from_secs(req.pacing.site_cooldown_s));
    }

    appliers::apply(&mut driver, req)
}

fn emit(r: SubmitResult, json_lines: bool) {
    if json_lines {
        for a in &r.actions {
            println!("{}", serde_json::to_string(a).unwrap());
        }
    } else {
        println!("{}", serde_json::to_string_pretty(&r).unwrap());
    }
}

fn print_usage() {
    println!(
        "submit — real CDP submission engine for jobagent

USAGE:
    submit --request <path.json> [--json-lines]

    Reads a SubmitRequest JSON doc, drives Chrome via CDP, prints SubmitResult JSON.
    Pass '-' as path to read the request from stdin.

    --json-lines   print one JSON action log line per browser action (no envelope).
    --help         this text.
"
    );
}