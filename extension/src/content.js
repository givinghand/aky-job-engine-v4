// On-demand content bridge injected into the active tab via chrome.scripting.executeScript.
// Uses dynamic import() of extension ES modules so MV3 classic script injection works without a bundler.

if (!window.__akyContentRegistered) {
  window.__akyContentRegistered = true;

  const modsPromise = Promise.all([
    import(chrome.runtime.getURL("src/extractor.js")),
    import(chrome.runtime.getURL("src/form_engine.js")),
  ]);

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    (async () => {
      const [extractor, formEngine] = await modsPromise;
      if (msg?.type === "AKY_EXTRACT_JOB") {
        const job = extractor.extractJobFromDocument(document, window.location.href);
        const receipt = extractor.detectReceipt(document, window.location.href);
        sendResponse({ ok: true, job, receipt });
        return;
      }
      if (msg?.type === "AKY_FILL_FORM") {
        const result = formEngine.fillFormFields(document, msg.candidateData || {});
        sendResponse({ ok: true, ...result });
        return;
      }
      if (msg?.type === "AKY_ATTACH_FILE") {
        const result = await formEngine.tryAttachFileToInput(document, msg.file || {});
        sendResponse({ ok: true, ...result });
        return;
      }
      if (msg?.type === "AKY_DETECT_RECEIPT") {
        sendResponse({ ok: true, receipt: extractor.detectReceipt(document, window.location.href) });
        return;
      }
      sendResponse({ ok: false, error: "UNKNOWN_MESSAGE" });
    })().catch((err) => sendResponse({ ok: false, error: String(err?.message || err) }));
    return true;
  });
}
