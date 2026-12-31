// Bars with one series each: value on hover, focus or tap, and the same numbers as a table.
import { h, num } from "./ui.js";

const W = innerWidth < 720 ? 330 : 560, H = 170, LEFT = 34, BOTTOM = 22, TOP = 14;

function nice(max) {
  if (max <= 4) return 4;
  const p = 10 ** Math.floor(Math.log10(max));
  return [1, 2, 2.5, 5, 10].map((m) => m * p).find((m) => m >= max && Number.isInteger(m / 2)) ?? 10 * p;
}

export function bars(title, points, unit) {
  const top = nice(Math.max(0, ...points.map((p) => p.value)));
  const step = (W - LEFT) / points.length, wide = Math.min(24, step - 4), y = (v) => TOP + (H - TOP - BOTTOM) * (1 - v / top);
  const tip = h("output", { class: "tip", hidden: true });
  const show = (p, i) => {
    tip.replaceChildren(h("strong", {}, `${num(p.value)} ${unit}`), " ", p.full ?? p.name);
    tip.hidden = false;
    tip.style.left = `${Math.min(80, Math.max(20, ((LEFT + step * (i + 0.5)) / W) * 100))}%`;
  };
  const hide = () => { tip.hidden = true; };
  const best = points.reduce((a, p, i) => (p.value > points[a].value ? i : a), 0);
  const every = Math.ceil(points.length / 7);
  const svg = h("svg", { viewBox: `0 0 ${W} ${H}`, role: "group", "aria-label": title, class: "chart" },
    [0, top / 2, top].map((v) => [h("line", { x1: LEFT, x2: W, y1: y(v), y2: y(v), class: v ? "grid" : "base" }), h("text", { x: LEFT - 6, y: y(v) + 4, class: "tick end" }, num(v))]),
    points.map((p, i) => {
      const x = LEFT + step * i + (step - wide) / 2, hgt = Math.max(0, y(0) - y(p.value)), r = Math.min(4, hgt);
      return h("g", { class: "hit", tabindex: "0", role: "img", "aria-label": `${p.full ?? p.name}: ${num(p.value)} ${unit}`, onpointerenter: () => show(p, i), onpointerdown: () => show(p, i), onpointerleave: hide, onfocus: () => show(p, i), onblur: hide },
        h("rect", { x: LEFT + step * i, y: TOP, width: step, height: H - TOP - BOTTOM, class: "area" }),
        hgt > 0 && h("path", { class: "bar", d: `M${x} ${y(0)}v${-(hgt - r)}q0 ${-r} ${r} ${-r}h${wide - 2 * r}q${r} 0 ${r} ${r}v${hgt - r}z` }),
        i === best && p.value > 0 && h("text", { x: x + wide / 2, y: y(p.value) - 4, class: "value" }, num(p.value)),
        i % every === 0 && h("text", { x: x + wide / 2, y: H - 6, class: "tick" }, p.name));
    }));
  return h("figure", {}, h("div", { class: "plot" }, svg, tip),
    h("details", {}, h("summary", {}, "Tablo olarak göster"), h("table", { class: "mini" }, h("tbody", {}, points.map((p) => h("tr", {}, h("th", { scope: "row" }, p.full ?? p.name), h("td", { class: "num" }, num(p.value))))))));
}

// Parts of a whole as rows: name, bar, value. Every value is written out, so it needs no hover.
export function rows(items, format = num) {
  const max = Math.max(1, ...items.map((i) => i.value));
  return h("ul", { class: "rows" }, items.map((i) => {
    const bar = h("i", {});
    bar.style.width = `${(i.value / max) * 100}%`;
    return h("li", {}, i.href ? h("a", { href: i.href }, i.name) : h("span", {}, i.name), h("span", { class: "track" }, bar), h("b", {}, format(i.value)));
  }));
}
