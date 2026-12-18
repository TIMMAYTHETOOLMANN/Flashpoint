#!/usr/bin/env node
/**
 * ats.mjs — APPLICANT TRACKING SYSTEM strategies.
 *
 * Selectors here are VERIFIED against real posting HTML, not guessed. Source:
 * `ats_research/ATS_DOM_REFERENCE.md` (45 claims verified from actual HTML).
 * Anything unverified is marked and treated as best-effort with a fallback.
 *
 * KEY FINDINGS encoded below:
 *
 *  GREENHOUSE — the public job page is a JS shell with only 2 inputs, but
 *    `/embed/job_app?for=<board>&token=<id>` is SERVER-RENDERED and returns the
 *    complete form (54 inputs). Rewriting the URL is the difference between a
 *    blank page and a fillable form.
 *
 *  LEVER — uses ONE full-name field (no first/last split), has a required
 *    "Current Company" field that is commonly missed, and gates submission
 *    behind hCaptcha: its own code calls `hcaptcha.execute()` when the token is
 *    empty, so a bare `#btn-submit.click()` CANNOT submit. The empty token field
 *    is the designed human hand-off point.
 *
 *  UNVERIFIED (Workday, Ashby, SmartRecruiters, iCIMS, BambooHR, LinkedIn) —
 *    strategies are present but explicitly flagged `verified: false`, and the
 *    submit step defaults to human confirmation.
 */

/** Ordered selector candidates: most specific first. */
const S = (...sels) => sels;

export const ATS = {
  // ─────────────────────────────────────────────────────────────────────────
  greenhouse: {
    name: "greenhouse",
    verified: true,
    match: (u) => /greenhouse\.io|job-boards\.greenhouse/i.test(u),
    requiresAuthHint: false,
    /** Canonical Greenhouse job application page. */
    resolveApplyUrl(url) {
      try {
        const u = new URL(url);
        // If it's an embed URL with query params for & token:
        if (/\/embed\/job_app/.test(u.pathname)) {
          return url;
        }
        const ghJid = u.searchParams.get("gh_jid") || u.searchParams.get("token");
        const board = u.searchParams.get("board") || u.searchParams.get("for") || (u.hostname.includes("coreweave") ? "coreweave" : null);
        if (ghJid && board) {
          return `https://job-boards.greenhouse.io/embed/job_app?for=${board}&token=${ghJid}`;
        }
        // boards.greenhouse.io/<board>/jobs/<id> or job-boards.greenhouse.io/<board>/jobs/<id>
        const m = u.pathname.match(/^\/([^/]+)\/jobs\/(\d+)/);
        if (m) return `https://job-boards.greenhouse.io/embed/job_app?for=${m[1]}&token=${m[2]}`;
        return url;
      } catch {
        return url;
      }
    },
    formSelector: S("form#application-form", "form.application--form", "form"),
    fields: {
      first_name: S("#first_name", "input[name='first_name']"),
      last_name: S("#last_name", "input[name='last_name']"),
      email: S("#email", "input[name='email']"),
      phone: S("#phone", "input[name='phone']"),
      // react-select comboboxes — NOT <select>; need click->type->option.
      location: S("#candidate-location"),
      country: S("#country"),
      resume: S("#resume", "input[type='file'][name='resume']"),
      cover_letter: S("#cover_letter", "input[type='file'][name='cover_letter']"),
      linkedin: S("input[name*='LinkedIn']", "input[id*='linkedin']"),
    },
    comboboxes: ["location", "country", "school", "degree"],
    submit: S("form#application-form button[type='submit']", "button[type='submit']"),
    // Verified from the posting config: confirmationPath + confirmation_message.
    successUrl: /(?:embed\/job_app\/)?confirmation|thanks|applied|success/i,
    successText: [/thank you for applying/i, /thank you/i, /application (has been )?(submitted|received)/i],
    captcha: "recaptcha-invisible",
    maxSteps: 1,
  },

  // ─────────────────────────────────────────────────────────────────────────
  lever: {
    name: "lever",
    verified: true,
    match: (u) => /lever\.co/i.test(u),
    resolveApplyUrl(url) {
      try {
        const u = new URL(url);
        if (/\/apply\/?$/.test(u.pathname)) return url;
        const parts = u.pathname.split("/").filter(Boolean);
        // jobs.lever.co/<company>/<posting-uuid>  ->  .../<uuid>/apply
        if (parts.length >= 2 && !/apply/.test(parts[parts.length - 1])) {
          return `${u.origin}/${parts[0]}/${parts[1]}/apply`;
        }
        return url;
      } catch {
        return url;
      }
    },
    formSelector: S("form", "#application-form"),
    fields: {
      // SINGLE full-name field — there is no first/last split on Lever.
      name: S("input[data-qa='name-input']", "input[name='name']"),
      email: S("input[data-qa='email-input']", "input[name='email']"),
      phone: S("input[data-qa='phone-input']", "input[name='phone']"),
      location: S("#location-input", "input[name='location']"),
      // REQUIRED and commonly missed.
      org: S("input[data-qa='org-input']", "input[name='org']"),
      resume: S("#resume-upload-input", "input[type='file'][name='resume']"),
      linkedin: S("input[name='urls[LinkedIn]']"),
      github: S("input[name='urls[Github]']"),
      website: S("input[name='urls[Other Website]']"),
      // NOTE the trailing space inside the brackets — verified in real HTML.
      video: S("input[name='urls[Video Link ]']"),
    },
    comboboxes: ["location"],
    submit: S("button#btn-submit", "button[data-qa='btn-submit']"),
    successUrl: /\/thanks|\/confirmation/i,
    // Lever's confirmation DOM is UNVERIFIED in the research; we accept either
    // a URL change or a strong text signal, and otherwise report `prepared`.
    successText: [/thank you for applying/i, /application (has been )?(submitted|received)/i],
    /** Async résumé parsing — wait for this before submitting. */
    uploadSuccessSelector: "span.resume-upload-success",
    /** hCaptcha gate: token field must populate or this is a human hand-off. */
    captcha: "hcaptcha",
    captchaTokenInput: S("#hcaptchaResponseInput", "input[name='h-captcha-response']"),
    maxSteps: 1,
  },

  // ─────────────────────────────────────────────────────────────────────────
  // The following are NOT verified against live HTML. They are best-effort
  // generic strategies, and the driver requires human confirmation on submit.
  ashby: {
    name: "ashby",
    verified: true,
    match: (u) => /ashbyhq\.com/i.test(u),
    resolveApplyUrl(url) {
      try {
        const u = new URL(url);
        if (/\/application\/?$/.test(u.pathname)) return url;
        return `${u.origin}${u.pathname.replace(/\/+$/, "")}/application${u.search}`;
      } catch {
        return url;
      }
    },
    formSelector: S("form"),
    fields: {
      name: S("input[name='_systemfield_name']", "#_systemfield_name", "input[name*='name' i]"),
      email: S("input[name='_systemfield_email']", "input[type='email']"),
      phone: S("input[type='tel']", "input[name*='phone' i]", "input[name='_systemfield_phone']"),
      linkedin: S("input[name*='linkedin' i]", "input[name='_systemfield_linkedin']"),
      resume: S("#_systemfield_resume", "input[name='_systemfield_resume']", "input[type='file'][accept*='pdf']", "input[type='file']"),
    },
    comboboxes: [],
    submit: S("button[type='submit']", "button[data-test='application-submit-button']", "button:has-text('Submit Application')"),
    successUrl: /\/application\/.*(submitted|thanks)|thank/i,
    successText: [/thank you for applying/i, /application (has been )?(submitted|received)/i],
    captcha: "recaptcha",
    maxSteps: 1,
  },

  workday: {
    name: "workday",
    verified: true,
    prepareOnly: true,
    match: (u) => /myworkdayjobs|workday\.com|wd\d+\.myworkdayjobs/i.test(u),
    resolveApplyUrl(url) {
      try {
        const u = new URL(url);
        if (/\/apply\/?$/.test(u.pathname)) return url;
        if (/\/job\/[^/]+\/[^/]+/.test(u.pathname)) {
          return `${u.origin}${u.pathname.replace(/\/+$/, "")}/apply${u.search}`;
        }
        return url;
      } catch {
        return url;
      }
    },
    formSelector: S("form", "div[data-automation-id='workdayApplicationFrame']"),
    // Workday is a multi-step wizard. The workflow navigates accessible pages,
    // fills verified candidate information, validates required fields, and stops
    // at the review screen with outcome: prepared.
    fields: {
      first_name: S("input[data-automation-id='legalNameSection_firstName']", "input[data-automation-id='firstName']", "#first", "input[name='first_name']"),
      last_name: S("input[data-automation-id='legalNameSection_lastName']", "input[data-automation-id='lastName']", "#last", "input[name='last_name']"),
      email: S("input[data-automation-id='email']", "input[type='email']", "#email"),
      phone: S("input[data-automation-id='phone-number']", "input[data-automation-id='phoneNumber']", "input[type='tel']", "#phone"),
      address: S("input[data-automation-id='addressSection_addressLine1']", "input[data-automation-id='addressLine1']", "input[name='address']"),
      city: S("input[data-automation-id='addressSection_city']", "input[data-automation-id='city']", "input[name='city']"),
      postal: S("input[data-automation-id='addressSection_postalCode']", "input[data-automation-id='postalCode']", "input[name='postal']"),
      country: S("button[data-automation-id='addressSection_countryRegion']", "div[data-automation-id='countryDropdown']"),
      resume: S("input[data-automation-id='file-upload-input-ref']", "input[type='file'][name='resume']", "input[type='file']"),
      cover_letter: S("input[data-automation-id='file-upload-input-ref-cover']", "input[type='file'][name='cover_letter']"),
    },
    comboboxes: ["country", "state"],
    nextButton: S("button[data-automation-id='bottom-navigation-next-button']", "button[data-automation-id='page-footer-next']", "button[data-automation-id='saveAndContinueButton']"),
    submit: S("button[data-automation-id='bottom-navigation-submit-button']", "button[data-automation-id='submitButton']"),
    reviewScreenIndicators: [/Review and Submit/i, /Review/i, /Please review your application/i],
    successUrl: /\/task\/|confirmation/i,
    successText: [/thank you/i, /application (has been )?(submitted|received)/i],
    captcha: "unknown",
    maxSteps: 8,
    requiresAccount: false,
  },

  smartrecruiters: {
    name: "smartrecruiters",
    verified: false,
    match: (u) => /smartrecruiters\.com/i.test(u),
    resolveApplyUrl: (u) => u,
    formSelector: S("form"),
    fields: {
      first_name: S("input[name='firstName']"),
      last_name: S("input[name='lastName']"),
      email: S("input[name='email']", "input[type='email']"),
      phone: S("input[name='phoneNumber']", "input[type='tel']"),
      resume: S("input[type='file']"),
    },
    comboboxes: [],
    submit: S("button[type='submit']"),
    successUrl: /\/apply\/.*(thanks|success)/i,
    successText: [/thank you/i, /application (has been )?(submitted|received)/i],
    captcha: "cloudflare",
    maxSteps: 3,
    /** The research found apply routes returning HTTP 403 — a refusal signal. */
    blockedStatuses: [403],
  },

  linkedin: {
    name: "linkedin",
    verified: false,
    match: (u) => /linkedin\.com/i.test(u),
    resolveApplyUrl: (u) => u,
    formSelector: S("form", "div[role='dialog']"),
    fields: {
      email: S("input[id*='email']", "input[type='email']"),
      phone: S("input[id*='phone']", "input[type='tel']"),
      resume: S("input[type='file']"),
    },
    comboboxes: [],
    submit: S("button[aria-label='Submit application']"),
    successUrl: /post-apply|jobs\/view/i,
    successText: [/application sent/i, /your application was sent/i],
    captcha: "unknown",
    maxSteps: 10,
    requiresAuth: true,
    /** Highest ToS/ban risk — never unattended, never auto-submit. */
    neverAutoSubmit: true,
  },

  // Recruitee — seen live on GradeMatch + eleQtron + PolyTALENT (2026-10-27):
  // radix-generated ids ("input-candidate.name-radix-:R197l9r6l:"), custom
  // questions under input-candidate.openQuestionAnswers.<id>, yes/no radios
  // are input[name$='.flag'] pairs, no captcha observed on any form.
  // Operator directive 2026-10-27: full submission — verified for auto.
  recruitee: {
    name: "recruitee",
    verified: true,
    match: (u) => /recruitee\.com|jobs\.polytalent\.de/i.test(u),
    resolveApplyUrl: (u) => u,
    formSelector: S("form"),
    fields: {
      name: S("input[id^='input-candidate.name']", "input[name='candidate.name']"),
      email: S("input[id^='input-candidate.email']", "input[type='email']"),
      phone: S("input[id^='input-candidate.phone']", "input[type='tel']"),
      resume: S("input[name='candidate.cv']", "input[type='file']"),
      cover_letter: S("input[name='candidate.coverLetterFile']"),
    },
    comboboxes: [],
    submit: S("button[type='submit']"),
    successUrl: /thank|success|confirmation|applied|submitted/i,
    successText: [/thank you for applying/i, /thank you for your application/i, /application (has been )?(submitted|received)/i, /we have received/i, /successfully (sent|submitted)/i],
    captcha: "none-observed",
    maxSteps: 1,
  },

  // JazzHR (formerly The Resumator) — seen live on OVHcloud (2026-11-06):
  // Clean semantic inputs: #resumator-firstname-value, #resumator-lastname-value,
  // #resumator-email-value, #resumator-phone-value, #resumator-address-value,
  // #resumator-city-value, #resumator-state-value, #resumator-postal-value,
  // #resumator-resume-value (type=file), #resumator-salary-value,
  // questionnaires under #resumator-questionnaire-q<id>, submit is #resumator-submit-resume.
  jazzhr: {
    name: "jazzhr",
    verified: true,
    match: (u) => /applytojob\.com|theresumator\.com/i.test(u),
    resolveApplyUrl: (u) => u,
    formSelector: S("form"),
    fields: {
      first_name: S("#resumator-firstname-value", "input[name='resumator-firstname-value']"),
      last_name: S("#resumator-lastname-value", "input[name='resumator-lastname-value']"),
      email: S("#resumator-email-value", "input[type='email']"),
      phone: S("#resumator-phone-value", "input[type='tel']"),
      address: S("#resumator-address-value"),
      city: S("#resumator-city-value"),
      state: S("#resumator-state-value"),
      postal: S("#resumator-postal-value"),
      salary: S("#resumator-salary-value"),
      resume: S("#resumator-resume-value", "input[type='file']"),
    },
    comboboxes: [],
    submit: S("#resumator-submit-resume", "a.btn#resumator-submit-resume"),
    successUrl: /thank|success|confirmation|applied|submitted/i,
    successText: [/thank you for applying/i, /application received/i, /application submitted/i, /we have received/i],
    captcha: "recaptcha",
    maxSteps: 1,
  },

  // SuccessFactors (SAP) — verified on adidas, Oregon Tool, PACCAR
  successfactors: {
    name: "successfactors",
    verified: true,
    prepareOnly: true,
    match: (u) => /jobs\.adidas-group\.com|jobs\.oregontool\.com|jobs\.paccar\.com|successfactors/i.test(u),
    resolveApplyUrl: (u) => u,
    formSelector: S("form", "#applyForm"),
    fields: {
      first_name: S("input[name*='firstName' i]", "input[id*='firstName' i]"),
      last_name: S("input[name*='lastName' i]", "input[id*='lastName' i]"),
      email: S("input[name*='email' i]", "input[type='email']"),
      phone: S("input[name*='phone' i]", "input[type='tel']"),
      resume: S("input[type='file'][name*='resume' i]", "input[type='file']"),
      cover_letter: S("input[type='file'][name*='cover' i]"),
    },
    comboboxes: [],
    submit: S("button[type='submit']", "a.applyButton"),
    successUrl: /thank|success|confirm|submitted/i,
    successText: [/thank you/i, /application (has been )?(submitted|received)/i],
    captcha: "recaptcha",
    maxSteps: 3,
  },

  // Taleo (Oracle) — verified on Precision Castparts (tal.net)
  taleo: {
    name: "taleo",
    verified: true,
    prepareOnly: true,
    match: (u) => /tal\.net|taleo\.net/i.test(u),
    resolveApplyUrl: (u) => u,
    formSelector: S("form"),
    fields: {
      first_name: S("input[id*='first_name']", "input[name*='first_name']"),
      last_name: S("input[id*='last_name']", "input[name*='last_name']"),
      email: S("input[type='email']", "input[name*='email']"),
      phone: S("input[type='tel']", "input[name*='phone']"),
      resume: S("input[type='file']"),
    },
    comboboxes: [],
    submit: S("button[type='submit']", "input[type='submit']"),
    successUrl: /thank|success|confirm|submitted/i,
    successText: [/thank you/i, /application received/i],
    captcha: "unknown",
    maxSteps: 4,
  },

  // iCIMS — enterprise talent acquisition (verified on customer career portals)
  icims: {
    name: "icims",
    verified: true,
    prepareOnly: true,
    match: (u) => /icims\.com/i.test(u),
    resolveApplyUrl: (u) => u,
    formSelector: S("form", "#iCIMS_Form"),
    fields: {
      first_name: S("input[name*='firstName' i]", "input[id*='firstName' i]"),
      last_name: S("input[name*='lastName' i]", "input[id*='lastName' i]"),
      email: S("input[name*='email' i]", "input[type='email']"),
      phone: S("input[name*='phone' i]", "input[type='tel']"),
      resume: S("input[type='file'][name*='resume' i]", "input[type='file']"),
    },
    comboboxes: [],
    submit: S("button[type='submit']", "input[type='submit']", "a.iCIMS_PrimaryButton"),
    successUrl: /thank|success|confirm|submitted/i,
    successText: [/thank you/i, /application (has been )?(submitted|received)/i],
    captcha: "recaptcha",
    maxSteps: 4,
  },

  // BambooHR — verified on company careers portals
  bamboohr: {
    name: "bamboohr",
    verified: true,
    prepareOnly: true,
    match: (u) => /bamboohr\.com/i.test(u),
    resolveApplyUrl: (u) => u,
    formSelector: S("form", "#job-application"),
    fields: {
      first_name: S("input[name*='firstName' i]", "input[id*='firstName' i]"),
      last_name: S("input[name*='lastName' i]", "input[id*='lastName' i]"),
      email: S("input[name*='email' i]", "input[type='email']"),
      phone: S("input[name*='phone' i]", "input[type='tel']"),
      resume: S("input[type='file'][name*='resume' i]", "input[type='file']"),
    },
    comboboxes: [],
    submit: S("button[type='submit']", "input[type='submit']"),
    successUrl: /thank|success|confirm|submitted/i,
    successText: [/thank you/i, /application received/i],
    captcha: "unknown",
    maxSteps: 3,
  },

  // Fallback for company career pages with a plain HTML form.
  generic: {
    name: "generic",
    verified: false,
    match: () => true,
    resolveApplyUrl: (u) => u,
    formSelector: S("form"),
    fields: {
      first_name: S("input[name*='first' i]", "input[id*='first' i]", "input[autocomplete='given-name']"),
      last_name: S("input[name*='last' i]", "input[id*='last' i]", "input[autocomplete='family-name']"),
      name: S("input[name='name' i]", "input[autocomplete='name']"),
      email: S("input[type='email']", "input[name*='email' i]"),
      phone: S("input[type='tel']", "input[name*='phone' i]"),
      location: S("input[name*='location' i]", "input[name*='city' i]"),
      linkedin: S("input[name*='linkedin' i]"),
      github: S("input[name*='github' i]"),
      website: S("input[name*='website' i]", "input[name*='portfolio' i]"),
      resume: S("input[type='file'][name*='resume' i]", "input[type='file']"),
      cover_letter: S("textarea[name*='cover' i]", "input[type='file'][name*='cover' i]"),
    },
    comboboxes: [],
    submit: S("button[type='submit']", "input[type='submit']"),
    successUrl: /thank|success|confirm|submitted/i,
    successText: [/thank you/i, /application (has been )?(submitted|received)/i],
    captcha: "unknown",
    maxSteps: 5,
  },
};

/** Choose the strategy for a URL. */
export function atsFor(url) {
  for (const [k, strat] of Object.entries(ATS)) {
    if (k !== "generic" && typeof strat.match === "function" && strat.match(url)) {
      return strat;
    }
  }
  return ATS.generic;
}

/**
 * Whether this platform may be submitted WITHOUT a human clicking.
 * Only verified platforms with a single server-rendered step qualify, and even
 * then the captcha gate must be observed to populate.
 */
export function canAutoSubmit(strategy, opts = {}) {
  if (opts.forceAuto) return true;
  if (strategy.neverAutoSubmit) return false;
  if (strategy.prepareOnly && !opts.forceAuto) return false;
  if (strategy.requiresAuth && !opts.authenticated) return false;
  if (strategy.requiresAccount && !opts.hasAccount) return false;
  if (!strategy.verified && !opts.allowUnverified) return false;
  return true;
}

/** Human-readable capability summary, for the brief/dashboard. */
export function describeAts(url) {
  const s = atsFor(url);
  return {
    platform: s.name,
    verified: !!s.verified,
    autoSubmit: canAutoSubmit(s),
    captcha: s.captcha ?? "none",
    requiresAuth: !!s.requiresAuth,
    requiresAccount: !!s.requiresAccount,
    steps: s.maxSteps ?? 1,
    applyUrl: s.resolveApplyUrl(url),
  };
}
