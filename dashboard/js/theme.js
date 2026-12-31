// Runs before the first paint. "auto" follows the device.
(() => {
  if (top !== self) { document.documentElement.hidden = true; throw new Error("FRAMED"); } // no embedding in other pages
  const t = localStorage.getItem("aky-panel-theme");
  if (t === "light" || t === "dark") document.documentElement.dataset.theme = t;
})();
