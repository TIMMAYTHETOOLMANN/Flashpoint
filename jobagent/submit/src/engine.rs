//! Real Chrome DevTools Protocol browser driver.
//!
//! Drives an actual Chrome/Chromium via the `headless_chrome` crate over CDP.
//! Every navigation, click, fill and upload is a REAL browser action. Nothing is
//! simulated; steps that cannot complete (login wall, CAPTCHA) are reported
//! honestly as `manual`.

use std::sync::Arc;
use std::thread;
use std::time::Duration;

use anyhow::{Context, Result};
use headless_chrome::{Browser, LaunchOptions, Tab};

use crate::model::ActionResult;

pub struct Driver {
    // Keep the Browser alive for the driver's lifetime: dropping it kills the
    // Chrome subprocess and closes the CDP connection.
    _browser: Browser,
    tab: Arc<Tab>,
    pub actions: Vec<ActionResult>,
}

impl Driver {
    /// Launch a real Chrome via CDP.
    ///
    /// Robber behavior defaults:
    ///   * `headless=on` for reliable unattended runs (override: SUBMIT_HEADLESS=0)
    ///   * a fresh temp profile each run so launch never fails on a locked
    ///     profile (override to persist logins: SUBMIT_PROFILE_DIR=<dir>)
    pub fn launch() -> Result<Self> {
        let mut opts = LaunchOptions::default();
        // headless: default true (stable). Set SUBMIT_HEADLESS=0 for a visible
        // browser window (human-in-the-loop / CAPTCHA interaction).
        opts.headless = std::env::var("SUBMIT_HEADLESS")
            .map(|v| v != "0" && v.to_lowercase() != "false")
            .unwrap_or(true);
        // Persistent profile only when explicitly requested; otherwise a fresh
        // temp profile (crate default) avoids "connection closed" from a locked
        // or stale user data dir.
        if let Ok(dir) = std::env::var("SUBMIT_PROFILE_DIR") {
            opts.user_data_dir = Some(std::path::PathBuf::from(dir));
        }
        let browser = Browser::new(opts).context("launch Chrome via CDP")?;
        let tab = browser
            .new_tab()
            .context("open a new tab")?;
        Ok(Self {
            _browser: browser,
            tab,
            actions: Vec::new(),
        })
    }

    pub fn navigate(&mut self, url: &str) -> Result<String> {
        self.tab
            .navigate_to(url)
            .with_context(|| format!("navigate to {url}"))?;
        sleep(2500);
        let url = self.tab.get_url();
        let title = self.tab.get_title().unwrap_or_default();
        self.push("navigate", &url, true, &format!("title={title:?}"));
        Ok(url)
    }

    pub fn current_url(&self) -> String {
        self.tab.get_url()
    }

    /// Real element find + type into `input`/`textarea`.
    pub fn fill(&mut self, label: &str, selectors: &[&str], value: &str) -> bool {
        if let Some(el) = self.first_found(selectors) {
            let cleared = el
                .call_js_fn("function(){ this.focus(); this.value=''; }", vec![], false)
                .is_ok();
            let _ = el.focus();
            let typed = self.tab.type_str(value).is_ok();
            let ok = cleared && typed;
            self.push("fill", label, ok, &format!("value={value:?} sel={}", selectors[0]));
            return ok;
        }
        self.push("fill", label, false, &format!("selectors={selectors:?}"));
        false
    }

    /// Real click on the first matching element.
    pub fn click(&mut self, label: &str, selectors: &[&str]) -> bool {
        if let Some(el) = self.first_found(selectors) {
            let ok = el.click().is_ok();
            self.push("click", label, ok, &format!("sel={}", selectors[0]));
            if ok {
                sleep(1200);
            }
            return ok;
        }
        self.push("click", label, false, &format!("selectors={selectors:?}"));
        false
    }

    /// Real click on the first clickable element whose text contains `text`
    /// (case-insensitive). Uses JS so it works for `button`/`a`/`input`.
    pub fn click_by_text(&mut self, label: &str, text: &str) -> bool {
        let needle = text.to_lowercase();
        let js = format!(
            r#"(() => {{
                const needle = {needle:?};
                const els = Array.from(document.querySelectorAll('button, a, [role="button"], input[type=submit], input[type=button]'));
                const el = els.find(e => (e.textContent||'').toLowerCase().includes(needle) || (e.value||'').toLowerCase().includes(needle));
                if (!el) return false;
                if (el.getAttribute('type') === 'file') return false;
                el.scrollIntoView();
                el.click();
                return true;
            }})()"#,
            needle = needle
        );
        match self.tab.evaluate(&js, false) {
            Ok(v) => {
                let clicked = v.value.and_then(|x| x.as_bool()).unwrap_or(false);
                self.push("click", label, clicked, &format!("by text {text:?}"));
                if clicked {
                    sleep(1200);
                }
                clicked
            }
            Err(e) => {
                self.push("click", label, false, &format!("by text {text:?}: {e}"));
                false
            }
        }
    }

    /// Real file upload via CDP `DOM.setFileInputFiles`.
    pub fn upload(&mut self, label: &str, selectors: &[&str], path: &str) -> bool {
        if let Some(el) = self.first_found(selectors) {
            let ok = el.set_input_files(&[path]).is_ok();
            self.push("upload", label, ok, &format!("file={path} sel={}", selectors[0]));
            return ok;
        }
        self.push("upload", label, false, &format!("selectors={selectors:?}"));
        false
    }

    /// Visible text of the current page — used to sniff login walls, CAPTCHA
    /// prompts and submitted confirmation (honest detection).
    pub fn page_text(&self) -> String {
        match self
            .tab
            .evaluate("document.body ? document.body.innerText : ''", false)
        {
            Ok(v) => v.value.and_then(|x| x.as_str().map(String::from)).unwrap_or_default(),
            Err(_) => String::new(),
        }
    }

    pub fn contains_any(&self, needles: &[&str]) -> bool {
        let text = self.page_text().to_lowercase();
        needles.iter().any(|n| text.contains(n))
    }

    fn first_found(&self, selectors: &[&str]) -> Option<headless_chrome::Element<'_>> {
        for sel in selectors {
            if let Ok(el) = self.tab.find_element(sel) {
                return Some(el);
            }
        }
        None
    }

    fn push(&mut self, action: &str, step: &str, ok: bool, detail: &str) {
        self.actions.push(ActionResult::new(step, action, ok, detail));
    }
}

fn sleep(ms: u64) {
    thread::sleep(Duration::from_millis(ms));
}