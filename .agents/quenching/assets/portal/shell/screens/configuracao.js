// A tela "Configuração": cada chave do `cq config`, o valor em vigor e a edição nas camadas projeto e local. Lê
// `schema` e só escreve por `set`: primeiro a prévia (sem `confirm`, nada é gravado), depois a gravação com
// `confirm: true`, que o servidor passa pelo próprio `cq config set|unset`.
import { html, api, useState, useRef, useResource, ResourceView, Page, SearchField, Tag, LANGUAGE, tr, trn } from "/static/js/kit.js";

const SOURCES = { default: tr("padrão"), user: tr("usuário"), repository: tr("projeto"), local: tr("local"), branch: "branch" };
const LAYERS = { project: tr("projeto (.agents/quenching.json)"), local: tr("local (este checkout)") };
const fmt = (v) => (v === null || v === undefined ? "—" : typeof v === "string" ? v : JSON.stringify(v));

// O valor tipado que a linha do registro pede; o texto que não é JSON vale como texto.
function typed(row, text, flag) {
  if (row.type === "boolean") return flag;
  if (row.type === "enum" || row.type === "string" || row.type === "prose") return text;
  try { return JSON.parse(text); } catch { return text; }
}

const refusal = (e) => tr("Recusado: {reason}", { reason: e.message || e.code }) + (e.body && e.body.remedy ? " — " + e.body.remedy : "");

const LOGO = "shared.portal.brand.logo";

// A logo em vigor sobre o grafite do topo, onde ela precisa ser legível; sem uma que o portal possa servir, diz isso.
function LogoPreview({ stamp }) {
  const [broken, setBroken] = useState(null);
  return html`<div class="logo-preview" data-test="logo-preview">${broken === stamp
    ? html`<span>${tr("Nenhuma logo em vigor: o portal mostra o nome. Se há uma declarada, o cq doctor diz por que foi recusada.")}</span>`
    : html`<img src=${"/brand/logo?v=" + encodeURIComponent(stamp)} loading="lazy" alt=${tr("A logo em vigor sobre o fundo do topo")} onError=${() => setBroken(stamp)} />`}</div>`;
}

function Editor({ panel, row, got, onWritten, onStale }) {
  const layers = row.scope === "project" ? ["project"] : row.scope === "private" ? ["local"] : ["project", "local"];
  const [layer, setLayer] = useState(layers[0]);
  const [text, setText] = useState(got && got.value !== undefined && got.value !== null ? fmt(got.value) : "");
  const [flag, setFlag] = useState(Boolean(got && got.value));
  const [pending, setPending] = useState(null);
  const [message, setMessage] = useState("");
  const asked = useRef(0);      // a prévia que ainda vale: editar o campo, ou pedir outra, a deixa para trás
  const path = `/api/panels/${encodeURIComponent(panel.id)}/set`;

  const body = (action) => {
    const base = { key: row.key, layer, action };
    return action === "unset" ? base : { ...base, value: typed(row, text, flag) };
  };
  const drop = () => { asked.current += 1; setPending(null); setMessage(""); };
  const edit = (set, value) => { drop(); set(value); };
  const preview = async (action) => {
    setPending(null);
    const mine = ++asked.current;
    try {
      const r = await api(path, { method: "POST", body: body(action) });
      if (mine !== asked.current) return;
      if (!r.changed) { setMessage(tr("Nada a mudar nesta camada.")); return; }
      setPending({ ...body(action), expected: r.previous });
      setMessage(r.action === "unset"
        ? tr("Remover {key} em {path}: {before} → valor da camada abaixo. Nada foi escrito ainda.", { key: r.key, path: r.path, before: fmt(r.previous) })
        : tr("Gravar {key} em {path}: {before} → {after}. Nada foi escrito ainda.", { key: r.key, path: r.path, before: fmt(r.previous), after: fmt(r.value) }));
    } catch (e) { if (mine === asked.current) setMessage(refusal(e)); }
  };
  const confirm = async () => {
    const sent = pending;
    setPending(null);
    try {
      const r = await api(path, { method: "POST", body: { ...sent, confirm: true } });
      setMessage(tr("Gravado em {path}. Confira o diff no git antes de commitar.", { path: r.path }));
      onWritten(tr("{key} atualizada; o valor em vigor já está na lista.", { key: r.key }));
    } catch (e) { setMessage(refusal(e)); if (e.status === 409) onStale(); }
  };

  let input;
  if (row.type === "enum") {
    input = html`<select aria-label=${tr("Valor")} value=${text} onChange=${(e) => edit(setText, e.target.value)}>
      ${(row.choices || []).map((c) => html`<option value=${c}>${c}</option>`)}</select>`;
  } else if (row.type === "boolean") {
    input = html`<input type="checkbox" aria-label=${tr("Valor")} checked=${flag} onChange=${(e) => edit(setFlag, e.target.checked)} />`;
  } else {
    input = html`<input type="text" aria-label=${tr("Valor")} value=${text} onInput=${(e) => edit(setText, e.target.value)} />`;
  }
  return html`<div class="cfg-edit">
    <select aria-label=${tr("Camada")} value=${layer} onChange=${(e) => edit(setLayer, e.target.value)}>
      ${layers.map((l) => html`<option value=${l}>${LAYERS[l]}</option>`)}</select>
    ${input}
    <button type="button" class="btn" onClick=${() => preview("set")}>${tr("Ver prévia")}</button>
    <button type="button" class="btn" onClick=${() => preview("unset")}>${tr("Remover da camada")}</button>
    <button type="button" class="btn primary" disabled=${!pending} onClick=${confirm}>${tr("Confirmar e gravar")}</button>
    <p class="meta cfg-preview" role="status" data-test="preview">${message}</p>
    ${row.key === LOGO ? html`<${LogoPreview} stamp=${message} />` : null}
  </div>`;
}

function KeyRow({ panel, row, got, canWrite, onWritten, onStale }) {
  const copy = (row.copy && (row.copy[LANGUAGE] || row.copy.en)) || { title: "", summary: "" };
  const source = got ? got.source : "default";
  return html`<li class="cfg-row" data-key=${row.key}>
    <div class="cfg-head"><code>${row.key}</code><${Tag} tone="outline">${row.type}<//><${Tag}>${tr("escopo: {scope}", { scope: row.scope })}<//></div>
    <p class="cfg-title">${copy.title}</p>
    <p class="meta">${copy.summary}</p>
    <p class="meta">${tr("Em vigor: {value} · origem: {source} · padrão: {default}", { value: fmt(got ? got.value : row.default), source: SOURCES[source] || source, default: fmt(row.default) })}</p>
    ${row.editable && canWrite
      ? html`<${Editor} panel=${panel} row=${row} got=${got} onWritten=${onWritten} onStale=${onStale} />`
      : html`<p class="meta">${row.editable ? tr("Escrita desligada neste servidor.") : tr("Somente leitura.")}</p>`}
  </li>`;
}

export default function Configuracao({ panel, tick }) {
  const schema = useResource(`/api/panels/${encodeURIComponent(panel.id)}/schema`, tick);
  const shell = useResource("/api/shell", tick);
  const [query, setQuery] = useState("");
  const [notice, setNotice] = useState("");
  const canWrite = !(shell.data && shell.data.read_only);
  const q = query.trim().toLowerCase();
  const matches = (row) => {
    const copy = (row.copy && (row.copy[LANGUAGE] || row.copy.en)) || { title: "", summary: "" };
    return !q || [row.key, copy.title, copy.summary].join(" ").toLowerCase().includes(q);
  };
  const written = (text) => { setNotice(text); schema.reload(); };
  return html`<${Page} crumbs=${[{ text: tr("Suporte") }, { text: tr("Configuração") }]} title=${tr("Configuração")}
      lead=${tr("As chaves do cq config e o valor em vigor de cada uma. Toda gravação mostra a prévia antes, e o portal não faz commit do arquivo.")}>
    <section class="cfg" data-test="configuracao">
    <${ResourceView} resource=${schema}>${(data) => html`
      ${canWrite ? null : html`<p class="notice" role="status">${tr("Somente leitura: o portal foi aberto sem escritas.")}</p>`}
      <div class="toolbar"><${SearchField} label=${tr("Buscar por chave ou título")} value=${query} onInput=${setQuery} test="cfg-search" />
        <span class="note end">${trn("{n} chave", "{n} chaves", data.keys.length)}</span></div>
      <p class=${notice ? "notice notice-ok" : "sr-only"} role="status" data-test="notice">${notice}</p>
      ${data.categories.map((cat) => {
        const rows = data.keys.filter((k) => k.category === cat.id && matches(k));
        if (!rows.length) return null;
        return html`<details class="card cfg-cat" open=${Boolean(q)} key=${cat.id}>
          <summary>${(cat.title && (cat.title[LANGUAGE] || cat.title.en)) || cat.id} <span class="note">${rows.length}</span></summary>
          <ul class="cfg-list">${rows.map((r) => html`<${KeyRow} key=${r.key} panel=${panel} row=${r}
            got=${(data.values || {})[r.key]} canWrite=${canWrite} onWritten=${written} onStale=${schema.reload} />`)}</ul>
        </details>`;
      })}`}<//>
  </section><//>`;
}
