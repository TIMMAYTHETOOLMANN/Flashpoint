#!/usr/bin/env node
/**
 * companies.mjs — Direct Employer Career-Site Probers (FLASHPOINT v4.0).
 *
 * Expands coverage across Ring 1–3 target employers using 43 verified zero-auth direct JSON boards
 * (Greenhouse, Ashby, Lever, Workday CXS) + verified SuccessFactors RMK RSS.
 */
import { stripHtml } from "./util.mjs";
import { VERIFIED_TARGET_BOARDS, probeBoard, probeAllBoards } from "./ats_recon_prober.mjs";

const UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

export const COMPANIES = {
  // 43 Verified Direct JSON Boards across PNW, Physical AI, Frontier AI
  ...Object.fromEntries(
    VERIFIED_TARGET_BOARDS.map((b) => {
      const key = b.ats === "workday" ? `${b.tenant}_${b.site}` : `${b.ats}_${b.slug}`;
      return [
        key,
        {
          kind: b.ats,
          boardConfig: b,
          company: b.company,
          attribution: `${b.company} Careers`,
          enabled: true,
        },
      ];
    })
  ),

  // Ring 2/3 SuccessFactors RMK Feeds
  oregontool_engineering: {
    kind: "sf-rss",
    url: "https://jobs.oregontool.com/services/rss/job/?locale=en_US&keywords=(engineer)",
    attribution: "Oregon Tool Careers",
    company: "Oregon Tool",
    enabled: true,
  },
  paccar_automation: {
    kind: "sf-rss",
    url: "https://jobs.paccar.com/services/rss/job/?locale=en_US&keywords=(automation)",
    attribution: "PACCAR Careers",
    company: "PACCAR",
    enabled: true,
  },
  adidas_automation: {
    kind: "sf-rss",
    url: "https://jobs.adidas-group.com/services/rss/job/?locale=en_US&keywords=(automation)",
    attribution: "adidas Careers",
    company: "adidas",
    enabled: true,
  },
};

export async function fetchCompany(name, opts = {}) {
  const src = typeof name === "string" ? COMPANIES[name] : name;
  if (!src) return { postings: [], error: `unknown company source: ${name}`, source: String(name) };

  if (src.boardConfig) {
    try {
      const jobs = await probeBoard(src.boardConfig);
      return {
        postings: jobs.map((j) => ({
          title: j.title,
          company: j.company,
          url: j.url,
          applyUrl: j.applyUrl,
          location: j.location,
          description: j.description,
          postedAt: j.postedAt,
          source: src.attribution || j.company,
          source_id: name,
          company_id: (j.company || name).toLowerCase().replace(/[^a-z0-9]/g, ""),
          ats_provider: j.ats,
          origin_url: j.url,
        })),
        source: name,
      };
    } catch (e) {
      return { postings: [], error: e.message, source: name };
    }
  }

  // SuccessFactors RMK RSS fallback
  if (src.kind === "sf-rss") {
    try {
      const ctl = new AbortController();
      const t = setTimeout(() => ctl.abort(), opts.timeoutMs ?? 25000);
      const res = await fetch(src.url, {
        signal: ctl.signal,
        headers: { accept: "application/rss+xml, application/xml, text/xml", "user-agent": UA },
      });
      clearTimeout(t);
      if (!res.ok) return { postings: [], error: `HTTP ${res.status}`, source: name };
      const xml = await res.text();
      const items = [...xml.matchAll(/<item>([\s\S]*?)<\/item>/g)];
      const postings = items
        .map((m) => {
          const chunk = m[1];
          const title = (chunk.match(/<title><!\[CDATA\[(.*?)\]\]><\/title>/) || chunk.match(/<title>(.*?)<\/title>/))?.[1] || "";
          const link = (chunk.match(/<link>(.*?)<\/link>/) || chunk.match(/<link><!\[CDATA\[(.*?)\]\]><\/link>/))?.[1] || "";
          const desc = (chunk.match(/<description><!\[CDATA\[(.*?)\]\]><\/description>/) || chunk.match(/<description>(.*?)<\/description>/))?.[1] || "";
          return {
            title: stripHtml(title),
            company: src.company || src.attribution,
            url: link.trim(),
            location: "Portland, OR / Remote",
            description: stripHtml(desc),
            postedAt: new Date().toISOString(),
            source: src.attribution,
            source_id: name,
            company_id: (src.company || name).toLowerCase().replace(/[^a-z0-9]/g, ""),
            ats_provider: "successfactors",
            origin_url: link.trim(),
          };
        })
        .filter((p) => p.title && p.url);

      return { postings, source: name };
    } catch (e) {
      return { postings: [], error: e.message, source: name };
    }
  }

  return { postings: [], error: `unsupported prober kind: ${src.kind}`, source: name };
}

export async function fetchAllCompanies(opts = {}) {
  const postings = [];
  const report = [];
  const entries = Object.entries(COMPANIES).filter(([, cfg]) => cfg.enabled !== false);

  const results = await Promise.all(
    entries.map(async ([name]) => {
      try {
        const res = await fetchCompany(name, opts);
        return { name, res };
      } catch (e) {
        return { name, res: { postings: [], error: e.message } };
      }
    })
  );

  for (const { name, res } of results) {
    const list = res.postings || [];
    postings.push(...list);
    report.push({ source: name, count: list.length, error: res.error || null });
  }

  return { postings, report };
}

export { VERIFIED_TARGET_BOARDS, probeBoard, probeAllBoards };
