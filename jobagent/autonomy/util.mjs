#!/usr/bin/env node
/**
 * jobagent — shared helpers (no dependencies).
 */

/** Strip HTML tags/entities down to readable plain text, preserving breaks. */
export function stripHtml(html) {
  if (!html) return "";
  return String(html)
    .replace(/<script[\s\S]*?<\/script>/gi, " ")
    .replace(/<style[\s\S]*?<\/style>/gi, " ")
    .replace(/<br\s*\/?>/gi, "\n")
    .replace(/<\/(p|div|li|h[1-6]|tr)>/gi, "\n")
    .replace(/<li[^>]*>/gi, "- ")
    .replace(/<[^>]+>/g, " ")
    .replace(/&nbsp;/g, " ")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;|&apos;/g, "'")
    .replace(/&#(\d+);/g, (_, d) => String.fromCharCode(Number(d)))
    .replace(/&amp;/g, "&")
    .replace(/[ \t\u00a0]+/g, " ")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

/**
 * Tolerant JSON object-array extraction from a messy string (handles feeds
 * whose descriptions contain newlines/HTML). Returns [] on failure.
 */
export function extractJsonObjects(text) {
  const out = [];
  const chars = String(text || "").split("");
  for (let i = 0; i < chars.length; i++) {
    if (chars[i] !== "{") continue;
    let depth = 0, inStr = false, esc = false, end = -1;
    for (let j = i; j < chars.length; j++) {
      const c = chars[j];
      if (inStr) {
        if (esc) esc = false;
        else if (c === "\\") esc = true;
        else if (c === '"') inStr = false;
      } else if (c === '"') inStr = true;
      else if (c === "{") depth++;
      else if (c === "}") { depth--; if (depth === 0) { end = j; break; } }
    }
    if (end > i) {
      try { out.push(JSON.parse(text.slice(i, end + 1))); } catch { /* fragment */ }
      i = end;
    }
  }
  return out;
}

/**
 * Simple argv parser: --key value | --flag | --key=value.
 * Positional (non-flag) arguments are collected into `_` in order, so
 * `pipeline.mjs tailor <jobId>` exposes the id as args._[0].
 */
export function parseArgs(argv) {
  const out = { _: [] };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (!a.startsWith("--")) {
      // First bare token is the command; the rest are positionals.
      if (out._.length === 0 && !out.__command) {
        out.__command = a;
      } else {
        out._.push(a);
      }
      continue;
    }
    let key = a.slice(2);
    let val;
    const eq = key.indexOf("=");
    if (eq !== -1) {
      val = key.slice(eq + 1);
      key = key.slice(0, eq);
    } else {
      const next = argv[i + 1];
      if (next !== undefined && !next.startsWith("--")) {
        val = next;
        i++;
      } else {
        val = true;
      }
    }
    if (typeof val === "string" && /^\d+(\.\d+)?$/.test(val)) val = parseFloat(val);
    out[key] = val;
  }
  return out;
}

/** Stable, filesystem-safe slug. */
export function slugify(s, max = 60) {
  return String(s || "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, max);
}
