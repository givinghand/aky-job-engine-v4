// Manifest V3 Service Worker for AKY V4 Chrome Extension.
// Handles Side Panel activation and safe downloads (CV / Cover Letter).

chrome.runtime.onInstalled.addListener(() => {
  if (chrome.sidePanel?.setPanelBehavior) {
    chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});
  }
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg?.type === "AKY_DOWNLOAD_FILE" && msg.url && msg.filename) {
    chrome.downloads.download(
      {
        url: msg.url,
        filename: msg.filename,
        saveAs: false,
      },
      (downloadId) => {
        if (chrome.runtime.lastError || !downloadId) {
          sendResponse({ ok: false, error: chrome.runtime.lastError?.message || "DOWNLOAD_FAILED" });
        } else {
          sendResponse({ ok: true, downloadId });
        }
      },
    );
    return true;
  }
  return false;
});
