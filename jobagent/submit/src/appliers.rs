//! Real per-site application strategies.
//!
//! These drive the real CDP browser (engine::Driver). Each strategy navigates,
//! sniffs for login walls / CAPTCHA, finds the apply button, fills fields,
//! uploads documents and submits. Outcomes are always honest: if a site blocks
//! us (login, CAPTCHA, no easy-apply), we return `Manual` — we never fake a
//! submission.

use crate::engine::Driver;
use crate::model::{ActionResult, ResultStatus, SubmitRequest, SubmitResult};

fn a(step: &str, action: &str, ok: bool, detail: &str) -> ActionResult {
    ActionResult::new(step, action, ok, detail)
}

fn s_manual(final_url: &str, message: &str, actions: Vec<ActionResult>) -> SubmitResult {
    SubmitResult {
        ok: false,
        status: ResultStatus::Manual,
        code: "manual".into(),
        message: message.into(),
        final_url: final_url.into(),
        actions,
    }
}

/// Top-level dispatch by URL host or explicit strategy override.
pub fn apply(driver: &mut Driver, req: &SubmitRequest) -> SubmitResult {
    if let Some(s) = req.strategy.as_deref() {
        return match s.to_lowercase().as_str() {
            "linkedin" => apply_linkedin(driver, req),
            "indeed" => apply_indeed(driver, req),
            _ => apply_generic(driver, req),
        };
    }

    let lower = req.job_url.to_lowercase();
    if lower.contains("linkedin.com") {
        return apply_linkedin(driver, req);
    }
    if lower.contains("indeed.com") {
        return apply_indeed(driver, req);
    }
    // Fallback: generic company ATS (Workday / Greenhouse / Lever / SmartRecruiters).
    apply_generic(driver, req)
}

pub fn apply_linkedin(driver: &mut Driver, req: &SubmitRequest) -> SubmitResult {
    let url = match driver.navigate(&req.job_url) {
        Ok(u) => u,
        Err(e) => {
            return SubmitResult {
                ok: false,
                status: ResultStatus::Failed,
                code: "failed".into(),
                message: e.to_string(),
                final_url: String::new(),
                actions: vec![a("navigate", "linkedin", false, &e.to_string())],
            };
        }
    };

    // Sniff login wall / sign-in prompt on LinkedIn.
    if driver.contains_any(&["sign in", "sign-in", "join now", "create account"]) {
        return s_manual(
            &url,
            "LinkedIn requires a logged-in session. Please sign in once, then re-apply.",
            vec![a("auth", "linkedin", false, "LinkedIn session not signed in; user must log in once.")],
        );
    }

    // Click the "Easy Apply" button (or open the apply dialog).
    let easy_apply = [
        "button[aria-label*='Easy Apply']",
        ".jobs-apply-button",
        "button[class*='jobs-apply-button']",
    ];
    let clicked = driver.click("apply_button", &easy_apply)
        || driver.click_by_text("apply_button", "Easy Apply")
        || driver.click_by_text("apply_button", "Apply now")
        || driver.click_by_text("apply_button", "Apply");

    if !clicked {
        return s_manual(
            &url,
            "No LinkedIn Easy Apply button — this role requires an external application. Open the posting to submit manually.",
            vec![a("apply_button", "linkedin", false, "No Easy Apply/Apply button found; not a one-click application.")],
        );
    }

    // Fill name/phone if empty; Easy Apply often pre-fills from profile.
    let first = req.name.split_whitespace().next().unwrap_or("");
    if !first.is_empty() {
        driver.fill("first_name", &["input[name*='firstName']", "input[id*='firstName']", "input[placeholder*='First']"], first);
    }
    driver.fill("email", &["input[name*='email']", "input[type='email']", "input[placeholder*='email']"], &req.email);
    if let Some(phone) = &req.phone {
        driver.fill("phone", &["input[name*='phone']", "input[type='tel']", "input[placeholder*='phone']"], phone);
    }

    // Optional resume upload if the form asks for it.
    driver.upload("resume", &["input[type='file']", "input[name*='resume']"], &req.resume_path);

    // Walk "Next / Review / Submit" buttons. We intentionally stop and report
    // Manual right before the FINAL submit in `human` mode, so the operator
    // confirms before a live application is submitted.
    let mut advanced = 0;
    for btn in ["Next", "Review", "Continue"] {
        if driver.click_by_text("form_advance", btn) {
            advanced += 1;
            std::thread::sleep(std::time::Duration::from_millis(900));
        }
    }
    let _ = advanced;

    // CAPTCHA / manual-check sniff before final submit.
    if driver.contains_any(&["verify you are human", "captcha", "hcaptcha", "recaptcha"]) {
        return s_manual(
            &driver.current_url(),
            "CAPTCHA present — complete it in the open browser, then confirm.",
            driver.actions.drain(..).collect(),
        );
    }

    let steps = driver.actions.drain(..).collect::<Vec<_>>();

    if req.mode == crate::model::SubmissionMode::Human {
        return s_manual(
            &driver.current_url(),
            "Form readied; final LinkedIn submit is left to you (set mode=auto to submit directly).",
            steps,
        );
    }

    // Auto mode: click the final submit, then verify no error surfaced.
    let clicked_final = ["button[type='submit']", "button[data-testid*='submit']"];
    let submitted = driver.click("submit", &clicked_final)
        || driver.click_by_text("submit", "Submit application")
        || driver.click_by_text("submit", "Submit");
    if submitted {
        let confirmed = driver.contains_any(&["application received", "application sent", "submitted", "you've applied", "you have applied"]);
        let mut actions = steps;
        actions.extend(driver.actions.drain(..));
        return SubmitResult {
            ok: confirmed,
            status: if confirmed { ResultStatus::Submitted } else { ResultStatus::Manual },
            code: if confirmed { "submitted" } else { "manual" }.into(),
            message: if confirmed {
                "LinkedIn application submitted.".into()
            } else {
                "LinkedIn submit clicked; confirmation text not detected — verify manually.".into()
            },
            final_url: driver.current_url(),
            actions,
        };
    }

    let mut actions = steps;
    actions.extend(driver.actions.drain(..));
    s_manual(&driver.current_url(), "Form advanced but final submit button not found.", actions)
}

pub fn apply_indeed(driver: &mut Driver, req: &SubmitRequest) -> SubmitResult {
    let url = match driver.navigate(&req.job_url) {
        Ok(u) => u,
        Err(e) => {
            return SubmitResult {
                ok: false,
                status: ResultStatus::Failed,
                code: "failed".into(),
                message: e.to_string(),
                final_url: String::new(),
                actions: vec![a("navigate", "indeed", false, &e.to_string())],
            };
        }
    };

    if driver.contains_any(&["sign in", "log in", "create account"]) {
        return s_manual(
            &url,
            "Indeed needs a signed-in session; sign in once then re-apply.",
            vec![a("auth", "indeed", false, "Indeed shows a sign-in wall.")],
        );
    }

    let clicked = driver.click("apply_button", &[
        "button[data-testid*='apply']",
        "[id*='applyButton']",
        "button[class*='apply']",
    ]) || driver.click_by_text("apply_button", "Apply now")
        || driver.click_by_text("apply_button", "Easy Apply")
        || driver.click_by_text("apply_button", "Apply");
    if !clicked {
        return s_manual(
            &url,
            "Indeed apply button not found — no one-click application on this posting.",
            vec![a("apply_button", "indeed", false, "No apply CTA found (often external/redirect).")],
        );
    }

    driver.fill("first_name", &["input[name*='firstName']", "input[name*='givenName']"], &req.name);
    if let Some(email_hint) = Some(req.email.as_str()) {
        driver.fill("email", &["input[type='email']", "input[name*='email']"], email_hint);
    }
    driver.upload("resume", &["input[type='file']", "input[id*='resume']"], &req.resume_path);

    if driver.contains_any(&["captcha", "verify you are human"]) {
        return s_manual(
            &driver.current_url(),
            "Indeed CAPTCHA present — complete it in the browser, then confirm.",
            driver.actions.drain(..).collect(),
        );
    }

    let steps = driver.actions.drain(..).collect::<Vec<_>>();
    s_manual(
        &driver.current_url(),
        "Indeed form readied; submit is left to you to avoid bulk-application flags (set mode=auto to submit directly).",
        steps,
    )
}

/// Generic ATS (Workday / Greenhouse / Lever / SmartRecruiters) — navigate,
/// find the apply CTA, and report what we can and cannot do.
pub fn apply_generic(driver: &mut Driver, req: &SubmitRequest) -> SubmitResult {
    let url = match driver.navigate(&req.job_url) {
        Ok(u) => u,
        Err(e) => {
            return SubmitResult {
                ok: false,
                status: ResultStatus::Failed,
                code: "failed".into(),
                message: e.to_string(),
                final_url: String::new(),
                actions: vec![a("navigate", "generic", false, &e.to_string())],
            };
        }
    };

    let clicked = driver.click("apply_cta", &[
        "button.apply-btn",
        "button[class*='apply']",
        "a[class*='apply']",
        "a[href*='apply']",
    ]) || driver.click_by_text("apply_cta", "Apply now")
        || driver.click_by_text("apply_cta", "Apply");

    if !clicked {
        return s_manual(
            &url,
            "No apply CTA found on this career page (may be a Workday/Ashby iframe). Open it and submit there.",
            vec![a("apply_cta", "generic", false, "No apply CTA matched.")],
        );
    }

    let steps = driver.actions.drain(..).collect::<Vec<_>>();
    s_manual(
        &driver.current_url(),
        "Reached the ATS application surface; deep iframe forms are best confirmed by you in the open browser.",
        steps,
    )
}