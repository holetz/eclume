/* Markdown seguro do detalhe da spec: o subconjunto do componente Markdown do design system (títulos,
   listas, caixas de tarefa, código, citações, tabelas, réguas, links http(s), negrito, itálico,
   tachado), montado nó a nó pelo h() que o ui.js passa; o texto da spec nunca é lido como markup.
   `render(src, h)` não toca o DOM por conta própria, então o teste roda em node com um h falso. */
(function (root) {
  "use strict";

  function safeHref(url) { return typeof url === "string" && /^https?:\/\//i.test(url) ? url : ""; }

  /* `_x_` só vira itálico fora de palavra: foo_bar_baz fica literal (D4 do componente). */
  const INLINE = /(`[^`]+`)|(\[[^\]]+\]\([^)\s]+\))|(\*\*[^*]+\*\*)|(~~[^~]+~~)|(\*[^*\s][^*]*\*)|((?<![\p{L}\p{N}_])_[^_\s][^_]*_(?![\p{L}\p{N}_]))/gu;

  function inline(text, h) {
    const out = [];
    const re = new RegExp(INLINE.source, INLINE.flags);
    let last = 0, m;
    while ((m = re.exec(text))) {
      if (m.index > last) out.push(text.slice(last, m.index));
      const t = m[0];
      if (m[1]) out.push(h("code", {}, t.slice(1, -1)));
      else if (m[2]) {
        const [, label, url] = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(t);
        const href = safeHref(url);
        out.push(href ? h("a", { href, target: "_blank", rel: "noopener noreferrer" }, label) : label);
      } else if (m[3]) out.push(h("strong", {}, t.slice(2, -2)));
      else if (m[4]) out.push(h("del", {}, t.slice(2, -2)));
      else out.push(h("em", {}, t.slice(1, -1)));
      last = m.index + t.length;
    }
    if (last < text.length) out.push(text.slice(last));
    return out;
  }

  function cells(line) {
    return line.replace(/^\s*\|/, "").replace(/\|\s*$/, "").split("|").map((c) => c.trim());
  }

  function render(src, h) {
    const md = h("div", { class: "md" });
    const lines = String(src || "").replace(/\r/g, "").split("\n");
    let list = null, listTag = "", para = [], i = 0;
    const flushPara = () => { if (para.length) { md.append(h("p", {}, inline(para.join(" "), h))); para = []; } };
    const flushList = () => { list = null; listTag = ""; };
    while (i < lines.length) {
      const line = lines[i];
      if (/^```/.test(line)) {
        flushPara(); flushList();
        const code = []; i++;
        while (i < lines.length && !/^```/.test(lines[i])) code.push(lines[i++]);
        md.append(h("pre", {}, h("code", {}, code.join("\n"))));
        i++; continue;
      }
      let m;
      if ((m = /^(#{1,6})\s+(.*)$/.exec(line))) {
        flushPara(); flushList();
        md.append(h("h" + Math.min(5, m[1].length + 1), {}, inline(m[2], h)));
      } else if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
        flushPara(); flushList();
        md.append(h("hr", {}));
      } else if (/^\s*\|.*\|\s*$/.test(line) && i + 1 < lines.length && /^\s*\|?\s*:?-{3,}/.test(lines[i + 1])) {
        flushPara(); flushList();
        const head = cells(line); i += 2;
        const rows = [];
        while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) rows.push(cells(lines[i++]));
        md.append(h("table", {},
          h("thead", {}, h("tr", {}, head.map((c) => h("th", { scope: "col" }, inline(c, h))))),
          h("tbody", {}, rows.map((r) => h("tr", {}, r.map((c) => h("td", {}, inline(c, h))))))));
        continue;
      } else if (/^>\s?/.test(line)) {
        flushPara(); flushList();
        const buf = [];
        while (i < lines.length && /^>\s?/.test(lines[i])) buf.push(lines[i++].replace(/^>\s?/, ""));
        md.append(h("blockquote", {}, h("p", {}, inline(buf.join(" "), h))));
        continue;
      } else if ((m = /^\s*[-*+]\s+(?:\[([ xX!])\]\s+)?(.*)$/.exec(line)) || (m = /^\s*\d+[.)]\s+(.*)$/.exec(line))) {
        flushPara();
        const ordered = /^\s*\d/.test(line);
        const tag = ordered ? "ol" : "ul";
        if (!list || listTag !== tag) { list = h(tag, {}); listTag = tag; md.append(list); }
        const box = ordered ? undefined : m[1];
        const check = box === undefined ? null
          : h("input", { type: "checkbox", disabled: true, checked: /[xX]/.test(box),
            "aria-label": box === "!" ? "bloqueada" : /[xX]/.test(box) ? "feita" : "aberta" });
        list.append(h("li", { class: check ? "task" : null }, check, check ? " " : null, inline(ordered ? m[1] : m[2], h)));
      } else if (!line.trim()) { flushPara(); flushList(); }
      else { flushList(); para.push(line.trim()); }
      i++;
    }
    flushPara();
    return md;
  }

  const api = { render, safeHref };
  root.QMarkdown = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
