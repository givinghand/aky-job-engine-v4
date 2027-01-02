// General TR/EN form field matcher and user-triggered safe filler for AKY V4 Chrome Extension.
// Rules:
// - Never overwrites fields manually edited by the user (tracked via data-aky-user-edited).
// - Never fills password fields or unapproved legal/privacy/conflict-of-interest declarations.
// - Never claims file upload succeeded without verifying input.files[0].name.

const FIELD_RULES = [
  { key: "first_name", source: "profile", rx: /\b(first[\s_-]*name|given[\s_-]*name|ad[ıi]n[ıi]z|^ad$)\b/i },
  { key: "last_name", source: "profile", rx: /\b(last[\s_-]*name|family[\s_-]*name|surname|soyad[ıi]n[ıi]z|soyad)\b/i },
  { key: "full_name", source: "profile", rx: /\b(full[\s_-]*name|your[\s_-]*name|ad[\s_-]*soyad)\b/i },
  { key: "email", source: "profile", rx: /\b(e-?mail|eposta|e-posta)\b/i },
  { key: "phone", source: "profile", rx: /\b(phone|mobile|tel(ephone|efon)?|cep|gsm)\b/i },
  { key: "address", source: "profile", rx: /\b(street|address|adres)\b/i },
  { key: "city", source: "profile", rx: /\b(city|town|[şs]ehir|il[çc]e)\b/i },
  { key: "country", source: "profile", rx: /\b(country|[üu]lke)\b/i },
  { key: "university", source: "profile", rx: /\b(university|school|college|[üu]niversite|okul)\b/i },
  { key: "department", source: "profile", rx: /\b(major|department|field[\s_-]*of[\s_-]*study|degree|b[öo]l[üu]m|fak[üu]lte)\b/i },
  { key: "graduation_year", source: "profile", rx: /\b(graduation|grad[\s_-]*year|mezuniyet)\b/i },
  { key: "current_company", source: "profile", rx: /\b(current[\s_-]*company|employer|[şs]irket|kurum)\b/i },
  { key: "current_title", source: "profile", rx: /\b(current[\s_-]*(title|role|position)|pozisyon|[üu]nvan)\b/i },
  { key: "languages", source: "profile", rx: /\b(language|yabanc[ıi][\s_-]*dil)\b/i },
  { key: "certifications", source: "profile", rx: /\b(certif|sertifika|lisans)\b/i },
  { key: "linkedin", source: "profile", rx: /\b(linkedin)\b/i },
  { key: "website", source: "profile", rx: /\b(website|portfolio|web[\s_-]*site)\b/i },
  { key: "relocation", source: "answer", rx: /\b(relocat|tasinma)/i },
  { key: "notice_period", source: "answer", rx: /\b(notice[\s_-]*period|ihbar[\s_-]*sure)/i },
  { key: "start_date", source: "answer", rx: /\b(start[\s_-]*date|availab|ise[\s_-]*baslama)/i },
  { key: "salary_expectation", source: "answer", rx: /\b(salary|compensation|expectation|maas|ucret[\s_-]*beklenti)/i },
  { key: "work_authorization_outside_turkiye", source: "answer", rx: /\b(work[\s_-]*auth|right[\s_-]*to[\s_-]*work|calisma[\s_-]*izni)/i },
  { key: "visa_sponsorship_needed", source: "answer", rx: /\b(sponsor|visa|vize)/i },
];

const NEVER_AUTOFILL_RX = /\b(password|passcode|otp|captcha|conflict[\s_-]*of[\s_-]*interest|privacy|consent|gdpr|kvkk|criminal|disability|gender|ethnic|religion|sexual|current[\s_-]*salary|recent[\s_-]*salary)\b/i;

export function labelForElement(doc, el) {
  const parts = [];
  if (el.id) {
    try {
      const lbl = doc.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lbl?.textContent) parts.push(lbl.textContent.trim());
    } catch {
      /* ignore invalid selector */
    }
  }
  const wrapping = el.closest?.("label");
  if (wrapping?.textContent) parts.push(wrapping.textContent.trim());
  for (const attr of ["aria-label", "placeholder", "name", "id", "autocomplete"]) {
    const v = el.getAttribute?.(attr);
    if (v) parts.push(v);
  }
  return parts.join(" ").replace(/\s+/g, " ").trim();
}

function normalizeLabel(text) {
  return String(text || "")
    .replace(/İ/g, "i")
    .replace(/I/g, "i")
    .toLowerCase()
    .replace(/ı/g, "i")
    .replace(/ğ/g, "g")
    .replace(/ü/g, "u")
    .replace(/ş/g, "s")
    .replace(/ö/g, "o")
    .replace(/ç/g, "c");
}

export function matchFieldKey(labelText, inputType = "text") {
  if (inputType === "password" || inputType === "hidden" || inputType === "submit" || inputType === "button") {
    return null;
  }
  const normalized = normalizeLabel(labelText);
  if (!normalized || NEVER_AUTOFILL_RX.test(normalized)) return null;
  if (inputType === "email") return { key: "email", source: "profile" };
  if (inputType === "tel") return { key: "phone", source: "profile" };
  for (const rule of FIELD_RULES) {
    if (rule.rx.test(normalized)) {
      return { key: rule.key, source: rule.source };
    }
  }
  return null;
}

export function attachManualEditGuards(doc) {
  if (doc.__akyEditGuardAttached) return;
  doc.__akyEditGuardAttached = true;
  const mark = (ev) => {
    const t = ev.target;
    if (t && ev.isTrusted && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT")) {
      t.dataset.akyUserEdited = "true";
    }
  };
  doc.addEventListener("input", mark, true);
  doc.addEventListener("change", mark, true);
}

function resolveValue(match, data) {
  const profile = data?.profile || {};
  const answersMap = Object.fromEntries((data?.answers || []).map((a) => [a.key, a.value]));
  if (match.key === "full_name") {
    return profile.full_name || [profile.first_name, profile.last_name].filter(Boolean).join(" ").trim() || "";
  }
  if (match.source === "profile") return String(profile[match.key] || "").trim();
  return String(answersMap[match.key] || "").trim();
}

function setElementValue(el, value) {
  if (el.tagName === "SELECT") {
    const low = value.toLowerCase();
    const opt = Array.from(el.options).find(
      (o) => o.value.toLowerCase() === low || o.text.trim().toLowerCase() === low || o.text.trim().toLowerCase().startsWith(low.slice(0, 3)),
    );
    if (!opt) return false;
    el.value = opt.value;
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return true;
  }
  const proto = el.tagName === "TEXTAREA" ? window.HTMLTextAreaElement?.prototype : window.HTMLInputElement?.prototype;
  const setter = proto && Object.getOwnPropertyDescriptor(proto, "value")?.set;
  if (setter) setter.call(el, value);
  else el.value = value;
  el.dispatchEvent(new Event("input", { bubbles: true }));
  el.dispatchEvent(new Event("change", { bubbles: true }));
  return true;
}

export function fillFormFields(doc, candidateData) {
  attachManualEditGuards(doc);
  const elements = Array.from(doc.querySelectorAll("input, textarea, select"));
  const filled = [];
  const skipped = [];

  for (const el of elements) {
    if (el.disabled || el.readOnly) continue;
    const type = (el.type || "text").toLowerCase();
    if (type === "file" || type === "hidden" || type === "checkbox" || type === "radio") continue;
    if (el.dataset?.akyUserEdited === "true") {
      skipped.push({ name: el.name || el.id || "field", reason: "USER_EDITED" });
      continue;
    }
    const label = labelForElement(doc, el);
    const match = matchFieldKey(label, type);
    if (!match) continue;
    const val = resolveValue(match, candidateData);
    if (!val) {
      skipped.push({ key: match.key, reason: "NO_APPROVED_VALUE" });
      continue;
    }
    if (setElementValue(el, val)) {
      filled.push({ key: match.key, label: label.slice(0, 60) });
    } else {
      skipped.push({ key: match.key, reason: "OPTION_NOT_MATCHED" });
    }
  }
  return { filled, skipped };
}

export async function tryAttachFileToInput(doc, { filename, base64Data, mimeType = "application/pdf", kind = "cv" }) {
  const inputs = Array.from(doc.querySelectorAll('input[type="file"]')).filter((i) => !i.disabled);
  if (!inputs.length) return { attached: false, reason: "NO_FILE_INPUT" };

  // A letter never lands in the CV field or the other way round: without a field of its own kind nothing is attached,
  // except a CV into the page's only, unnamed file field.
  const coverRx = /cover|letter|ön\s*yazı|motivation/i;
  const cvRx = /(^|[^a-z])(cv|resume|résumé|özgeçmiş|curriculum)([^a-z]|$)/i;
  const named = (i) => labelForElement(doc, i).replace(/[_-]+/g, " ");
  const target =
    kind === "cover_letter"
      ? inputs.find((i) => coverRx.test(named(i)))
      : inputs.find((i) => cvRx.test(named(i)) && !coverRx.test(named(i))) ||
        (inputs.length === 1 && !coverRx.test(named(inputs[0])) ? inputs[0] : undefined);
  if (!target) return { attached: false, reason: "NO_MATCHING_FILE_INPUT" };

  try {
    const bin = atob(base64Data);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const file = new File([bytes], filename, { type: mimeType });
    const dt = new DataTransfer();
    dt.items.add(file);
    target.files = dt.files;
    target.dispatchEvent(new Event("change", { bubbles: true }));
    const verified = Boolean(target.files && target.files.length > 0 && target.files[0].name === filename);
    return verified
      ? { attached: true, filename, inputName: target.name || target.id || "file" }
      : { attached: false, reason: "VERIFICATION_FAILED" };
  } catch {
    return { attached: false, reason: "BROWSER_BLOCKED_FILE_ASSIGN" };
  }
}
