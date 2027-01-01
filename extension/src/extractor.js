// Page job extractor & receipt detector for AKY V4 Chrome Extension.
// Works on LinkedIn, Kariyer.net, Indeed, Glassdoor, Yenibiriş, Eleman.net, and Generic ATS / schema.org JobPosting.
// Pure DOM read-only helper — never modifies pages or bypasses access gates.

export const RESTRICTED_HOSTS = [
  "linkedin.com",
  "kariyer.net",
  "indeed.com",
  "glassdoor.com",
];

export function detectPlatform(urlString) {
  let host = "";
  try {
    host = new URL(urlString).hostname.toLowerCase();
  } catch {
    return "company_site";
  }
  if (host.includes("linkedin.com")) return "linkedin";
  if (host.includes("kariyer.net")) return "kariyer.net";
  if (host.includes("indeed.com")) return "indeed";
  if (host.includes("glassdoor.com")) return "glassdoor";
  if (host.includes("yenibiris.com")) return "yenibiris";
  if (host.includes("eleman.net")) return "eleman.net";
  if (host.includes("greenhouse.io")) return "greenhouse";
  if (host.includes("lever.co")) return "lever";
  if (host.includes("ashbyhq.com")) return "ashby";
  if (host.includes("workable.com")) return "workable";
  if (host.includes("personio.")) return "personio";
  if (host.includes("smartrecruiters.com")) return "smartrecruiters";
  if (host.includes("myworkdayjobs.com") || host.includes("myworkdaysite.com")) return "workday";
  if (host.includes("successfactors.") || host.includes("sapsf.")) return "successfactors";
  if (host.includes("teamtailor.com")) return "teamtailor";
  if (host.includes("talentlink") || urlString.toLowerCase().includes("talentlink")) return "talentlink";
  return "company_site";
}

export function isRestrictedPlatform(urlString) {
  try {
    const host = new URL(urlString).hostname.toLowerCase();
    return RESTRICTED_HOSTS.some((h) => host === h || host.endsWith(`.${h}`));
  } catch {
    return false;
  }
}

function firstText(doc, selectors) {
  for (const sel of selectors) {
    const el = doc.querySelector(sel);
    const txt = el?.innerText?.trim() || el?.textContent?.trim();
    if (txt) return txt;
  }
  return "";
}

function parseJsonLdJob(doc) {
  const scripts = Array.from(doc.querySelectorAll('script[type="application/ld+json"]'));
  for (const s of scripts) {
    try {
      const parsed = JSON.parse(s.textContent || "");
      const nodes = Array.isArray(parsed) ? parsed : parsed["@graph"] || [parsed];
      for (const n of nodes) {
        const t = n?.["@type"];
        const isJob = t === "JobPosting" || (Array.isArray(t) && t.includes("JobPosting"));
        if (isJob) {
          const loc = n.jobLocation?.address || (Array.isArray(n.jobLocation) ? n.jobLocation[0]?.address : null);
          const locStr = [loc?.addressLocality, loc?.addressRegion, loc?.addressCountry].filter(Boolean).join(", ");
          const rawDesc = String(n.description || "").replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
          return {
            title: String(n.title || "").trim(),
            company: String(n.hiringOrganization?.name || "").trim(),
            location: locStr,
            description: rawDesc,
            external_id: String(n.identifier?.value || n.identifier || "").trim(),
          };
        }
      }
    } catch {
      /* ignore malformed JSON-LD */
    }
  }
  return null;
}

export function extractJobFromDocument(doc, urlString) {
  const platform = detectPlatform(urlString);
  const jsonLd = parseJsonLdJob(doc);

  let title = jsonLd?.title || "";
  let company = jsonLd?.company || "";
  let location = jsonLd?.location || "";
  let description = jsonLd?.description || "";
  const external_id = jsonLd?.external_id || "";

  if (platform === "linkedin") {
    title = title || firstText(doc, [".job-details-jobs-unified-top-card__job-title h1", "h1.top-card-layout__title", "h1"]);
    company = company || firstText(doc, [".job-details-jobs-unified-top-card__company-name a", ".topcard__org-name-link"]);
    location = location || firstText(doc, [".job-details-jobs-unified-top-card__primary-description-container span", ".topcard__flavor--bullet"]);
    description = description || firstText(doc, ["#job-details", ".jobs-description__content", ".show-more-less-html__markup"]);
  } else if (platform === "kariyer.net") {
    title = title || firstText(doc, ["h1.job-title", "[data-test='job-title']", "h1"]);
    company = company || firstText(doc, [".company-name", "[data-test='company-name']", "a[href*='/firma/']"]);
    location = location || firstText(doc, [".company-location", "[data-test='job-location']"]);
    description = description || firstText(doc, [".job-detail-qualifications", "[data-test='job-description']", "main"]);
  } else {
    title = title || firstText(doc, ["h1", "[data-automation-id='jobPostingHeader']"]);
    company = company || firstText(doc, ["meta[property='og:site_name']", ".company-name", "[itemprop='hiringOrganization']"]) || (doc.querySelector("meta[property='og:site_name']")?.content || "");
    location = location || firstText(doc, ["[data-automation-id='locations']", ".location", "[itemprop='jobLocation']"]);
    description = description || firstText(doc, ["[data-automation-id='jobPostingDescription']", ".job-description", "article", "main"]);
  }

  return {
    url: urlString,
    platform,
    restricted: isRestrictedPlatform(urlString),
    title: title.slice(0, 240),
    company: company.slice(0, 160),
    location: location.slice(0, 160),
    description: description.slice(0, 12000),
    external_id,
    extracted_at: new Date().toISOString(),
  };
}

const RECEIPT_PATTERNS = [
  /application\s+(?:submitted|received|confirmed)/i,
  /thank\s+you\s+for\s+applying/i,
  /başvurunuz\s+(?:alındı|tamamlandı|iletildi|onaylandı)/i,
  /reference\s*(?:id|number|code|#)\s*[:#-]?\s*([A-Z0-9-]{4,32})/i,
  /confirmation\s*(?:id|number|code|#)\s*[:#-]?\s*([A-Z0-9-]{4,32})/i,
  /başvuru\s*(?:no|numarası|kodu)\s*[:#-]?\s*([A-Z0-9-]{4,32})/i,
];

export function detectReceipt(doc, urlString) {
  const text = (doc.body?.innerText || "").slice(0, 6000);
  let matched = false;
  let ref = null;
  for (const rx of RECEIPT_PATTERNS) {
    const m = text.match(rx);
    if (m) {
      matched = true;
      if (m[1]) ref = m[1].trim();
    }
  }
  if (!matched) return null;
  return {
    detected: true,
    reference: ref || `PAGE_CONFIRM:${new URL(urlString).hostname}`,
    url: urlString,
    detected_at: new Date().toISOString(),
  };
}
