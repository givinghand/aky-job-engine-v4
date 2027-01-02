// Postings brought in by hand. The list itself is the front page.
import { h, out } from "../ui.js";
import { importer } from "./import.js";

export const jobs = {
  path: "ilanlar", title: "İlan ekle", icon: "file",
  load: async () => ({ at: new Date(), data: null }),
  render: (_answer, _args, api) => [importer(api), h("p", {}, h("a", { href: "#/basvuru" }, "İlan listesine dön"))],
};

export const taskLink = (id) => (/^[A-Za-z0-9]+$/.test(id ?? "") ? out(`https://app.todoist.com/app/task/${id}`, "Todoist görevi") : h("small", {}, "Todoist görevi yok"));
