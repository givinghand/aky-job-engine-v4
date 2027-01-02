"""Tests for the AKY V4 Chrome Extension (MV3 manifest, ZIP packaging, JS modules, and real Chromium DOM fill)."""

from __future__ import annotations

import json
import pathlib
import subprocess
import zipfile

from extension.package import INCLUDE, build

EXT = pathlib.Path(__file__).resolve().parents[2] / "extension"


def test_manifest_is_mv3_with_minimal_permissions():
    m = json.loads((EXT / "manifest.json").read_text())
    assert m["manifest_version"] == 3
    assert set(m["permissions"]) == {"activeTab", "sidePanel", "storage", "downloads", "scripting", "tabs"}
    assert "<all_urls>" not in m.get("host_permissions", [])
    assert "https://*/*" not in m["host_permissions"]  # a site is allowed by the owner, one at a time
    assert m["optional_host_permissions"] == ["https://*/*"]
    assert m["side_panel"]["default_path"] == "sidepanel.html"
    assert m["background"]["service_worker"] == "src/background.js"


def test_extension_zip_packaging(tmp_path):
    out = build(tmp_path / "aky-v4-chrome-extension.zip")
    assert out.is_file()
    with zipfile.ZipFile(out) as zf:
        names = set(zf.namelist())
        assert set(INCLUDE) <= names
        assert "package.py" not in names


def test_contract_and_field_matcher_via_node():
    script = f"""
    import assert from "node:assert/strict";
    import {{ ENDPOINTS, RESULT_STATUSES }} from "{(EXT / "src/contract.js").as_uri()}";
    import {{ detectPlatform, isRestrictedPlatform }} from "{(EXT / "src/extractor.js").as_uri()}";
    import {{ matchFieldKey }} from "{(EXT / "src/form_engine.js").as_uri()}";

    assert.equal(ENDPOINTS.jobs(), "/v4/assistant/jobs");
    assert.equal(ENDPOINTS.intake(), "/v4/assistant/intake");
    assert.equal(ENDPOINTS.match(), "/v4/assistant/match");
    assert.equal(ENDPOINTS.job(42), "/v4/assistant/jobs/42");
    assert.equal(ENDPOINTS.prepare(42), "/v4/assistant/jobs/42/prepare");
    assert.equal(ENDPOINTS.documents(42), "/v4/assistant/jobs/42/documents");
    assert.equal(ENDPOINTS.answers(42), "/v4/assistant/jobs/42/answers");
    assert.equal(ENDPOINTS.contacts(42), "/v4/assistant/jobs/42/contacts");
    assert.equal(ENDPOINTS.drafts(42), "/v4/assistant/jobs/42/drafts");
    assert.equal(ENDPOINTS.applicationResult(42), "/v4/assistant/jobs/42/application-result");
    assert.deepEqual(RESULT_STATUSES, ["USER_CONFIRMED", "RECEIPT_CONFIRMED", "SUBMITTED_UNVERIFIED", "SKIPPED"]);

    assert.equal(detectPlatform("https://www.linkedin.com/jobs/view/123"), "linkedin");
    assert.equal(isRestrictedPlatform("https://www.linkedin.com/jobs/view/123"), true);
    assert.equal(detectPlatform("https://www.kariyer.net/is-ilani/test-123"), "kariyer.net");
    assert.equal(isRestrictedPlatform("https://www.kariyer.net/is-ilani/test-123"), true);
    assert.equal(detectPlatform("https://www.yenibiris.com/ilan/1"), "yenibiris");
    assert.equal(detectPlatform("https://www.eleman.net/is-ilani/1"), "eleman.net");
    assert.equal(detectPlatform("https://acme.wd3.myworkdayjobs.com/en-US/Careers/job/1"), "workday");
    assert.equal(detectPlatform("https://www.haskoning.com/talentlinkrac/apply.html?jobId=1"), "talentlink");
    assert.equal(isRestrictedPlatform("https://www.haskoning.com/talentlinkrac/apply.html?jobId=1"), false);

    // TR & EN field matching
    assert.equal(matchFieldKey("Adınız first_name", "text").key, "first_name");
    assert.equal(matchFieldKey("Soyadınız", "text").key, "last_name");
    assert.equal(matchFieldKey("Maaş beklentisi", "text").key, "salary_expectation");
    assert.equal(matchFieldKey("İhbar süresi", "text").key, "notice_period");
    assert.equal(matchFieldKey("Are you willing to relocate?", "text").key, "relocation");
    assert.equal(matchFieldKey("Work authorization", "text").key, "work_authorization_outside_turkiye");
    assert.equal(matchFieldKey("Üniversite", "text").key, "university");

    // Safety: never autofill passwords, legal declarations, privacy consent, or current salary
    assert.equal(matchFieldKey("Password", "password"), null);
    assert.equal(matchFieldKey("Conflict of interest declaration", "text"), null);
    assert.equal(matchFieldKey("Data Privacy Statement consent", "text"), null);
    assert.equal(matchFieldKey("What is your current salary?", "text"), null);
    console.log("NODE_OK");
    """
    r = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=True)
    assert "NODE_OK" in r.stdout


def test_real_browser_dom_extraction_fill_and_file_upload():
    from playwright.sync_api import sync_playwright

    extractor_src = (EXT / "src/extractor.js").read_text()
    form_src = (EXT / "src/form_engine.js").read_text()

    html = """<!doctype html><html><head>
    <script type="application/ld+json">
    {"@type":"JobPosting","title":"Project Controls Manager","hiringOrganization":{"name":"Acme EPC"},
     "jobLocation":{"address":{"addressLocality":"Istanbul","addressCountry":"TR"}},
     "description":"EPC project controls and cost management role.","identifier":{"value":"REQ-77"}}
    </script></head><body>
    <form>
      <label for="fn">Adınız</label><input id="fn" name="first_name" type="text" />
      <label for="ln">Soyadınız</label><input id="ln" name="last_name" type="text" />
      <label for="em">E-posta</label><input id="em" name="email" type="email" />
      <label for="sal">Maaş beklentisi</label><input id="sal" name="salary" type="text" />
      <label for="pw">Password</label><input id="pw" name="password" type="password" />
      <label for="cv">Upload CV</label><input id="cv" name="resume" type="file" />
    </form>
    <p>Application submitted. Confirmation number: CONF-9988</p>
    </body></html>"""

    with sync_playwright() as p:
        launch_kwargs = {"headless": True, "args": ["--no-sandbox", "--disable-dev-shm-usage"]}
        try:
            browser = p.chromium.launch(channel="chrome", **launch_kwargs)
        except Exception:
            browser = p.chromium.launch(**launch_kwargs)
        page = browser.new_page()
        page.set_content(html)

        # Strip ES module exports for inline evaluation in page context
        clean_ext = extractor_src.replace("export const ", "const ").replace("export function ", "function ")
        clean_form = form_src.replace("export function ", "function ").replace(
            "export async function ", "async function "
        )
        res = page.evaluate(
            f"""async () => {{
                {clean_ext}
                {clean_form}
                const extracted = extractJobFromDocument(document, "https://careers.acme-epc.example/jobs/77");
                const receipt = detectReceipt(document, "https://careers.acme-epc.example/jobs/77");
                // Simulate a manual user edit on first_name that must NOT be overwritten
                const fn = document.getElementById("fn");
                fn.value = "ManualName";
                fn.dataset.akyUserEdited = "true";

                const filled = fillFormFields(document, {{
                  profile: {{ first_name: "AutoName", last_name: "Candidate", email: "demo@example.invalid" }},
                  answers: [{{ key: "salary_expectation", value: "Negotiable" }}]
                }});
                const upload = await tryAttachFileToInput(document, {{
                  filename: "AKY_V18_CV.pdf",
                  base64Data: btoa("%PDF-1.4 mock"),
                  kind: "cv"
                }});
                return {{
                  extracted,
                  receipt,
                  fnVal: document.getElementById("fn").value,
                  lnVal: document.getElementById("ln").value,
                  emVal: document.getElementById("em").value,
                  salVal: document.getElementById("sal").value,
                  pwVal: document.getElementById("pw").value,
                  filledCount: filled.filled.length,
                  upload
                }};
            }}"""
        )
        browser.close()

    assert res["extracted"]["title"] == "Project Controls Manager"
    assert res["extracted"]["company"] == "Acme EPC"
    assert res["extracted"]["external_id"] == "REQ-77"
    assert res["receipt"]["detected"] is True
    assert res["receipt"]["reference"] == "CONF-9988"
    assert res["fnVal"] == "ManualName"  # user edit preserved!
    assert res["lnVal"] == "Candidate"
    assert res["emVal"] == "demo@example.invalid"
    assert res["salVal"] == "Negotiable"
    assert res["pwVal"] == ""  # password never touched!
    assert res["upload"]["attached"] is True
    assert res["upload"]["filename"] == "AKY_V18_CV.pdf"
