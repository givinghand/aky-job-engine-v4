import * as api from "./api.js";
import { BUILD } from "./config.js";
import { h, hour, icon, note } from "./ui.js";
import overview from "./views/overview.js";
import { jobs } from "./views/jobs.js";
import posting from "./views/posting.js";
import { companies, company } from "./views/companies.js";
import motors from "./views/motors.js";
import cvs from "./views/cvs.js";
import inbox from "./views/inbox.js";
import operations from "./views/operations.js";
import settings from "./views/settings.js";
import queue from "./views/queue.js";

// A new page of the panel is one entry here: {path, title, icon, load, render}, and `live` if it renews itself. Pages with an icon stand in the menu.
const PAGES = [queue, overview, inbox, operations, companies, motors, cvs, jobs, settings, posting, company];
const PRIMARY = new Set(["basvuru", "ozet", "mudahale"]); // on a phone the rest stands behind one button
const REFRESH_MS = 5 * 60_000;
const app = document.getElementById("app");
const seen = new Map(); // last answer of every page, in memory only
let turn = 0, shell = null, invite = null;

const MESSAGES = {
  OFFLINE: "Sunucuya ulaşılamadı. İnternet bağlantını kontrol et.",
  invalid_credentials: "E-posta veya şifre yanlış.",
  over_request_rate_limit: "Çok fazla deneme yapıldı. Birkaç dakika sonra yeniden dene.",
  otp_expired: "Bu bağlantı kullanılmış veya süresi dolmuş. GitHub'da Manual operation içinden dashboard-invite ile yenisini iste.",
  weak_password: "Şifre yeterince güçlü değil. Daha uzun ve daha karışık bir şifre seç.",
  same_password: "Yeni şifre eskisinden farklı olmalı.",
  NOT_ALLOWED: "Bu oturum panele erişemiyor. Yeniden giriş yap.",
};
const say = (e) => MESSAGES[e.code] ?? `İşlem tamamlanamadı (${e.code ?? "HATA"}).`;

function route() {
  const [path, query] = location.hash.replace(/^#\/?/, "").split("?");
  const [name, id] = path.split("/");
  const args = Object.fromEntries(new URLSearchParams(query));
  if (id) args.id = decodeURIComponent(id);
  return { page: PAGES.find((p) => p.path === name) ?? queue, args, key: location.hash };
}

function build() {
  const main = h("main", { id: "main", tabindex: "-1" }), stamp = h("span", { class: "stamp", role: "status" });
  const again = h("button", { class: "tool", title: "Yenile", "aria-label": "Yenile", onclick: () => show(true) }, icon("refresh"));
  const theme = h("button", { class: "tool", title: "Açık veya koyu tema", "aria-label": "Açık veya koyu tema", onclick: () => {
    const dark = document.documentElement.dataset.theme ? document.documentElement.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
    localStorage.setItem("aky-panel-theme", document.documentElement.dataset.theme = dark ? "light" : "dark");
  } }, icon("moon"));
  const leave = h("button", { class: "tool", title: "Oturumu kapat", "aria-label": "Oturumu kapat", onclick: () => end() }, icon("exit"));
  const links = PAGES.filter((p) => p.icon).map((p) => [p, h("a", { href: `#/${p.path}`, class: PRIMARY.has(p.path) ? null : "extra", onclick: () => fold() }, icon(p.icon), h("span", {}, p.title))]);
  const more = h("button", { class: "fold", type: "button", "aria-expanded": "false", onclick: () => fold(more.getAttribute("aria-expanded") !== "true") }, icon("more"), h("span", {}, "Diğer"));
  const menu = h("nav", { class: "menu", "aria-label": "Bölümler" }, links.map((x) => x[1]), more);
  const fold = (open = false) => { menu.classList.toggle("open", open); more.setAttribute("aria-expanded", String(open)); };
  const title = h("strong", {});
  app.replaceChildren(h("header", {}, title, stamp, again, theme, leave), menu, main);
  shell = { main, stamp, again, title, links };
}

async function show(force = false) {
  if (!api.signedIn()) return login();
  if (!shell) build();
  const { page, args, key } = route(), mine = ++turn, old = seen.get(key);
  const here = page.parent ?? page.path;
  shell.title.textContent = page.title;
  document.title = `${page.title} | AKY Kontrol Paneli`;
  for (const [p, a] of shell.links) p.path === here ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current");
  const draw = (answer, trouble) => {
    shell.main.replaceChildren(...[page.parent && h("a", { class: "up", href: `#/${page.parent}` }, icon("back"), "Listeye dön"), trouble, ...page.render(answer, args, api)].flat().filter(Boolean));
    shell.stamp.textContent = `Veri: ${hour(answer.at)}`;
  };
  if (old && !force) draw(old);
  if (old && !force && Date.now() - old.got < 60_000) return;
  if (!old) { shell.main.replaceChildren(h("p", { class: "boot" }, "Yükleniyor…")); shell.stamp.textContent = ""; }
  shell.again.classList.add("busy");
  try {
    const answer = { ...(await page.load(api, args)), got: Date.now() };
    if (mine !== turn) return;
    seen.set(key, answer);
    if (seen.size > 30) seen.delete(seen.keys().next().value);
    draw(answer);
  } catch (e) {
    if (mine !== turn) return;
    if (e.code === "SIGNED_OUT" || e.code === "NOT_ALLOWED") return end(e.code === "NOT_ALLOWED" ? say(e) : "Oturumun süresi doldu. Yeniden giriş yap.");
    const box = h("div", { class: "trouble", role: "alert" }, h("span", {}, say(e), old && ` Gösterilen veri ${hour(old.at)} tarihli.`), h("button", { class: "plain", onclick: () => show(true) }, "Yeniden dene"));
    old ? draw(old, box) : shell.main.replaceChildren(box);
  } finally { if (mine === turn) shell?.again.classList.remove("busy"); }
}

// Nothing of the session or the data is left in the page.
async function end(message) {
  seen.clear();
  turn++;
  shell = null;
  const done = api.signOut();
  login(message);
  await done;
}

function form(title, text, fields, button, work, message) {
  const say_ = h("p", { class: "error", role: "alert" }, message ?? ""), go = h("button", { class: "main" }, button);
  const f = h("form", { onsubmit: async (e) => {
    e.preventDefault();
    go.disabled = true;
    say_.textContent = "";
    try { await work(f); } catch (x) { say_.textContent = x.text ?? say(x); go.disabled = false; }
  } }, h("h1", {}, title), text && note(text), fields, go, say_);
  app.replaceChildren(h("main", { class: "door" }, h("section", { class: "card" }, f), h("small", {}, `Sürüm ${BUILD}`)));
}
const input = (title, attrs) => h("label", { class: "field" }, h("span", {}, title), h("input", { required: true, ...attrs }));

function login(message) {
  document.title = "Giriş | AKY Kontrol Paneli";
  if (invite) return welcome();
  form("AKY Kontrol Paneli", null, [
    input("E-posta", { type: "email", name: "email", autocomplete: "username" }), input("Şifre", { type: "password", name: "password", autocomplete: "current-password" }),
    h("label", { class: "check" }, h("input", { type: "checkbox", name: "keep" }), h("span", {}, "Bu cihazda oturumu açık tut")),
  ], "Giriş yap", async (f) => { await api.signIn(f.email.value.trim(), f.password.value, f.keep.checked); await show(); }, message);
}

function welcome() {
  let opened = false; // the code works once, a refused password must not use a second one
  form("Şifreni belirle", "En az 12 karakter. Bundan sonra e-posta adresin ve bu şifreyle giriş yaparsın.", [
    input("Yeni şifre", { type: "password", name: "password", autocomplete: "new-password", minlength: "12" }), input("Yeni şifre, tekrar", { type: "password", name: "again", autocomplete: "new-password", minlength: "12" }),
  ], "Şifreyi kaydet", async (f) => {
    if (f.password.value !== f.again.value) throw { text: "İki şifre aynı değil." };
    if (!opened) { await api.acceptInvite(invite); opened = true; }
    await api.setPassword(f.password.value);
    invite = null;
    await show();
  });
}

const code = /^#davet=([A-Za-z0-9_-]{20,200})$/.exec(location.hash)?.[1];
if (code) {
  invite = code;
  history.replaceState(null, "", location.pathname); // the code does not stay in the address bar or the history
  await api.signOut();
}
for (const e of ["pointerdown", "keydown"]) addEventListener(e, api.touch, { passive: true });
addEventListener("hashchange", () => { scrollTo(0, 0); show().then(() => shell?.main.focus({ preventScroll: true })); });
addEventListener("online", () => shell && show(true));
addEventListener("aky-refresh", () => shell && show(true));
addEventListener("storage", (e) => { if (e.key === "aky-panel-session" && !e.newValue && shell && !api.signedIn()) end(); });
const typing = () => [...app.querySelectorAll("input:not([type=checkbox]), textarea")].some((e) => (e.tagName === "TEXTAREA" ? e.value !== e.defaultValue : e.value)); // a redraw would wipe it
const tick = () => {
  if (api.idle()) return end("30 dakika işlem yapılmadığı için oturum kapatıldı.");
  if (document.visibilityState === "visible" && shell && !typing() && route().page.live && Date.now() - (seen.get(location.hash)?.got ?? Date.now()) > REFRESH_MS) show();
};
setInterval(tick, 30_000);
document.addEventListener("visibilitychange", tick);
show();
if ("serviceWorker" in navigator) {
  const url = globalThis.trustedTypes ? trustedTypes.createPolicy("aky-sw", { createScriptURL: () => "sw.js" }).createScriptURL("") : "sw.js";
  navigator.serviceWorker.register(url).catch(() => {});
}
