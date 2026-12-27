// O shell do portal: a moldura (topo com marca, busca, avisos e tema; menu lateral com ícones e grupos que recolhem),
// a paleta Ctrl+K, rotas por hash "#/<painel>/<vista>", temas claro e escuro, e a tela de cada painel carregada de
// "/screens/<id>.js". Nada se atualiza sozinho: quem busca o que há de novo é a pessoa, em "Atualizar".
import {
  html, render, useState, useEffect, useLayoutEffect, useRef, useMemo, useCallback, useResource, Icon, StateBadge,
  Loading, Empty, ErrorState, Offline, ScreenFooter, ago, clock, daysSince, api, refusalText, retryFailed, may,
  useErrorBoundary, LANGUAGE, tr, trn, unreadPanels,
} from "./kit.js";

// Início abre o menu sem título; Suporte fica no pé; as seções de uma extensão ficam entre Specs e Suporte, com o título
// que ela declarou.
const SECTION_TITLES = { overview: tr("Início"), work: tr("Specs"), settings: tr("Suporte") };
const sectionTitle = (data, id) => SECTION_TITLES[id] || (data.section_titles || {})[id] || id;
const FOOT = "settings";

function parse() {
  const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
  return { panel: parts[0] || "", view: parts[1] || "", item: parts[2] || "" };
}
const link = (panel, view) => "#/" + [panel, view].filter(Boolean).map(encodeURIComponent).join("/");

function useRoute() {
  const [route, setRoute] = useState(parse());
  useEffect(() => {
    const change = () => setRoute((old) => {
      const now = parse();
      return now.panel === old.panel && now.view === old.view && now.item === old.item ? old : now;
    });
    window.addEventListener("hashchange", change);
    change(); // um hash que mudou entre o primeiro render e este efeito não disparou evento que ouvimos
    return () => window.removeEventListener("hashchange", change);
  }, []);
  return route;
}

function stored(key) { try { return localStorage.getItem(key); } catch { return null; } }
function store(key, value) { try { localStorage.setItem(key, value); } catch { /* uma janela privada guarda só para a página */ } }

function useTheme() {
  const [theme, setTheme] = useState(stored("portal-theme") || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"));
  useLayoutEffect(() => { document.documentElement.setAttribute("data-theme", theme); }, [theme]);
  const toggle = () => {
    const next = theme === "dark" ? "light" : "dark";
    store("portal-theme", next);
    setTheme(next);
  };
  return [theme, toggle];
}

// A atualização pedida pela pessoa: o servidor busca o store no remoto e só então as telas releem (`tick`). Enquanto
// isso a navegação segue sobre o que já se tem. `error` diz por que a última não trouxe nada.
function useRefresh() {
  const [state, setState] = useState({ tick: 0, busy: false, error: "" });
  const running = useRef(false);
  const refresh = useCallback(async () => {
    if (running.current) return;
    running.current = true;
    setState((old) => ({ ...old, busy: true }));
    let error = "";
    try {
      const done = await api("/api/refresh", { method: "POST", body: {}, quiet: true });
      if (done.storeRead) error = refusalText(done.storeRead.refusal, "") || tr("O store não pôde ser atualizado; veja o terminal do `cq portal serve`.");
    } catch (e) { error = e.message; }
    running.current = false;
    setState((old) => ({ tick: old.tick + 1, busy: false, error }));
  }, []);
  const reread = useCallback(() => setState((old) => ({ ...old, tick: old.tick + 1 })), []);
  return { ...state, refresh, reread };
}

function useOnline() {
  const [online, setOnline] = useState(navigator.onLine);
  useEffect(() => {
    const on = () => setOnline(true);
    const off = () => setOnline(false);
    window.addEventListener("online", on);
    window.addEventListener("offline", off);
    return () => { window.removeEventListener("online", on); window.removeEventListener("offline", off); };
  }, []);
  return online;
}

// Desde quando (ms) algo falha, contado da primeira falha vista; 0 quando não falha.
function useSince(failing) {
  const at = useRef(0);
  if (!failing) at.current = 0;
  else if (!at.current) at.current = Date.now();
  return at.current;
}

// O item do menu que a rota acende: um épico é do Portfólio, qualquer outra vista sem item é do primeiro do painel.
function activeLink(route, panels) {
  const panel = panels.find((p) => p.id === route.panel) || panels[0];
  if (/^epics?(:|$)/.test(route.view) && !(panel && panel.extension) && panels.some((p) => p.id === "portfolio")) return "portfolio/";
  if (!panel) return "";
  const found = panel.links.find((l) => l.view === route.view) || panel.links[0];
  return `${panel.id}/${found.view}`;
}

// ---- menu ----------------------------------------------------------------------------------------------------

// Quando o store foi buscado pela última vez, e o botão que busca de novo.
function Fresh({ at, offline, busy, error, refresh }) {
  const [, beat] = useState(0);
  useEffect(() => { const timer = setInterval(() => beat((n) => n + 1), 30_000); return () => clearInterval(timer); }, []); // só a idade
  const age = at ? Math.max(0, Math.round((Date.now() - at) / 60_000)) : 0;
  const read = !at ? tr("Ainda não atualizado") : age < 1 ? tr("Atualizado agora") : age < 60 ? tr("Atualizado há {age} min", { age }) : tr("Atualizado há {n} h", { n: Math.round(age / 60) });
  return html`<div class="fresh">
    <button type="button" class="fresh-button" onClick=${refresh} data-test="refresh" aria-busy=${busy} aria-disabled=${busy}
      title=${tr("Busca no remoto o que mudou no store e relê a tela")}><${Icon} name="refresh" size=${14} width=${2} />${busy ? tr("Atualizando…") : tr("Atualizar")}</button>
    <span class="fresh-state" role="status" data-test="freshness"><span class=${"dot " + (offline || error ? "dot-critical" : "dot-ok")} aria-hidden="true"></span>
      <span>${offline ? tr("Sem conexão") : read}</span></span>
    ${error && !offline ? html`<span class="fresh-error" role="alert" data-test="refresh-error">${error}</span>` : null}</div>`;
}

function Nav({ data, active, status, open, onPick }) {
  const [closed, setClosed] = useState((stored("portal-nav-closed") || "").split(",").filter(Boolean));
  const toggle = (id) => {
    const next = closed.includes(id) ? closed.filter((c) => c !== id) : [...closed, id];
    store("portal-nav-closed", next.join(","));
    setClosed(next);
  };
  const awaited = new Set(data.inbox.filter((i) => !i.unread).map((i) => i.panel));
  const capture = data.panels.some((p) => p.writes.includes("capture")) && !data.read_only && may(data, "tarefas/capture");
  const groups = data.sections.map((id) => {
    const items = data.panels.filter((p) => p.section === id).flatMap((p) => p.links.map((l, i) => ({
      ...l, key: `${p.id}/${l.view}`, panel: p.id, waiting: i ? 0 : p.summary.waiting, overlap: i ? 0 : p.summary.overlap || 0, hot: awaited.has(p.id),
      down: p.summary.state === "unknown" && p.summary.reason, unset: p.summary.unset, partial: !i && p.summary.partial,
    })));
    return { id, items, open: id === "overview" || !closed.includes(id) || items.some((i) => i.key === active) };
  }).filter((g) => g.items.length);
  // Uma contagem parcial é um piso: "3+", e nunca silêncio quando nada foi contado.
  const badge = (n, hot, partial) => html`<span class=${"count" + (hot ? " count-hot" : "")} role="img"
    aria-label=${trn("{n} item pede atenção", "{n} itens pedem atenção", n, { n: partial ? tr("ao menos {n}", { n }) : n })}>${n}${partial ? "+" : ""}</span>`;
  const mark = (i) => (i.down ? (i.unset ? null : html`<span class="nav-down" role="img" aria-label=${tr("indisponível")}>!</span>`)
    : i.partial && !i.waiting ? html`<span class="nav-down" role="img" aria-label=${tr("não se sabe se algo espera")}>?</span>` : null);
  // Uma tela escolhida fecha o menu da tela estreita; abrir numa outra aba não escolhe nada aqui.
  const pick = (event) => { if (!(event.ctrlKey || event.metaKey || event.shiftKey)) onPick(); };
  const group = (g) => {
    const sum = g.items.reduce((n, i) => n + i.waiting - i.overlap, 0);
    return html`<div class="nav-group" data-section=${g.id} key=${g.id}>
      ${g.id === "overview" ? null : html`<button type="button" class="nav-label" aria-expanded=${g.open} onClick=${() => toggle(g.id)}>
        <span>${sectionTitle(data, g.id)}</span><span class="nav-fold">${!g.open && sum ? badge(sum, false, g.items.some((i) => i.partial)) : null}
        <${Icon} name="chevron" size=${12} width=${2.4} /></span></button>`}
      ${g.open ? html`${g.id === "work" && capture ? html`<a class="nav-new" href="#/tarefas/new" data-test="nav-new" onClick=${pick}><${Icon} name="plus" width=${2.4} />${tr("Nova story")}</a>` : null}
        <ul>${g.items.map((i) => html`<li key=${i.key}><a href=${link(i.panel, i.view)} data-panel=${i.panel} data-view=${i.view} onClick=${pick}
          aria-current=${i.key === active ? "page" : undefined} title=${i.down ? (i.unset ? tr("Não configurado: {reason}", { reason: i.down }) : tr("Indisponível: {reason}", { reason: i.down })) : undefined}>
          <${Icon} name=${i.icon} /><span class="nav-title">${i.title}</span>${mark(i)}
          ${i.waiting ? badge(i.waiting, i.hot, i.partial) : null}</a></li>`)}</ul>` : null}</div>`;
  };
  return html`<nav class=${"side" + (open ? " open" : "")} id="side-menu" aria-label=${tr("Navegação principal")}>
    ${groups.filter((g) => g.id !== FOOT).map(group)}
    <div class="spacer"></div>
    ${groups.filter((g) => g.id === FOOT).map(group)}
    <div class="nav-foot">
      <div><span>${tr("Projeto")}</span><strong title=${data.root}>${data.project}</strong></div>
      ${data.store ? html`<div><span>${tr("Store")}</span><strong>${data.store}</strong></div>` : null}
      <div><span>${tr("Escritas")}</span><strong data-test=${data.read_only ? "read-only" : undefined}>${data.read_only ? tr("só leitura") : tr("ligadas")}</strong></div>
      ${status}
    </div>
  </nav>`;
}

// ---- topo ----------------------------------------------------------------------------------------------------

function Brand({ data }) {
  const [broken, setBroken] = useState(false);
  const brand = (data && data.brand) || { name: tr("Portal do projeto"), logo: "" };
  return html`<a class="brand" href="#/" title=${tr("Volta ao Início")}>${brand.logo && !broken
    ? html`<img src=${brand.logo} alt=${brand.name} data-test="logo" onError=${() => setBroken(true)} />`
    : html`<span data-test="brand-name">${brand.name}</span>`}</a>`;
}

const DOT = { critical: "dot-critical", attention: "dot-accent", ok: "dot-ok" };

function Notices({ items, panels, counted, failed }) {
  const lost = unreadPanels(panels);
  const missing = lost.length ? tr("Não foi lido: {panels}.", { panels: lost.join(", ") }) : "";
  const none = failed ? tr("Avisos: os avisos não foram lidos") : missing ? tr("Avisos: {missing}", { missing })
    : counted ? tr("Avisos: nada espera por você") : tr("Avisos: lendo o store");
  const [open, setOpen] = useState(false);
  const box = useRef(null);
  useEffect(() => {
    if (!open) return undefined;
    const away = (event) => { if (box.current && !box.current.contains(event.target)) setOpen(false); };
    const keys = (event) => { if (event.key === "Escape") { setOpen(false); box.current.querySelector("button").focus(); } };
    window.addEventListener("pointerdown", away);
    window.addEventListener("keydown", keys);
    return () => { window.removeEventListener("pointerdown", away); window.removeEventListener("keydown", keys); };
  }, [open]);
  const shown = items.slice(0, 6);
  return html`<div class="notices" ref=${box}>
    <button type="button" class="top-btn" aria-expanded=${open} onClick=${() => setOpen(!open)} data-test="notices"
      aria-label=${items.length ? [trn("Avisos: {n} item espera por você", "Avisos: {n} itens esperam por você", items.length), missing].filter(Boolean).join(". ") : none}>
      <${Icon} name="bell" size=${18} />${items.length ? html`<span class="top-count">${items.length > 99 ? "99+" : items.length + (missing ? "+" : "")}</span>`
        : missing ? html`<span class="top-count">?</span>` : null}</button>
    ${open ? html`<div class="top-menu" data-test="notices-menu"><strong class="menu-title">${tr("Avisos")}</strong>
      ${shown.length ? shown.map((i) => html`<a href=${i.href || link(i.panel)} onClick=${() => setOpen(false)}>
        <span class=${"dot " + (DOT[i.state] || "")} aria-hidden="true"></span>
        <span class="menu-text"><strong>${i.title}</strong><span>${i.text}</span></span>
        <span class="menu-age">${ago(daysSince(i.since))}</span></a>`) : missing ? null : html`<p>${failed ? tr("Os avisos não foram lidos.") : counted ? tr("Nada espera por você.") : tr("Lendo o store…")}</p>`}
      ${missing ? html`<p data-test="not-read">${missing}</p>` : null}
      ${items.length ? html`<a class="menu-all" href="#/tarefas/decide" onClick=${() => setOpen(false)}>${tr("Ver tudo o que espera ({n})", { n: items.length })}</a>` : null}
    </div>` : null}</div>`;
}

// ---- paleta --------------------------------------------------------------------------------------------------

const plain = (text) => String(text).toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");
const MAX_FOUND = 12;

function Palette({ data, close }) {
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const input = useRef(null);
  const tarefas = data.panels.find((p) => p.id === "tarefas");
  const board = useResource(tarefas && !tarefas.summary.reason ? "/api/panels/tarefas/board" : "", 0);
  const panels = useResource("/api/search", 0);    // o que os painéis listam para a busca, pedido ao abrir
  // antes do paint: nenhuma tecla se perde; ao fechar, o foco volta para onde estava
  useLayoutEffect(() => {
    const before = document.activeElement;
    if (input.current) input.current.focus();
    return () => { if (before && before.isConnected && typeof before.focus === "function") before.focus(); };
  }, []);
  const entries = useMemo(() => {
    const pages = data.panels.flatMap((p) => p.links.map((l) => ({
      id: `${p.id}-${l.view || "home"}`, title: l.title, text: l.view === p.links[0].view ? p.summary.text : "", group: sectionTitle(data, p.section),
      href: link(p.id, l.view),
    })));
    const cards = board.data ? board.data.columns.flatMap((c) => c.cards) : [];
    const epics = board.data ? board.data.epics : [];
    const listed = panels.data ? panels.data.items.map((i) => ({
      id: `found-${i.panel}-${i.id}`, title: i.title, text: i.text, group: i.kind || (data.panels.find((p) => p.id === i.panel) || {}).title || i.panel,
      href: i.href || link(i.panel),
    })) : [];
    return { pages, listed, specs: [
      ...epics.map((e) => ({ id: "epic-" + e.id, title: e.title, text: "#" + e.id, group: tr("Épico"), href: link("tarefas", "epic:" + e.id) })),
      ...cards.map((c) => ({ id: "spec-" + c.id, title: c.title, text: "#" + c.id, group: tr("Spec"), href: link("tarefas", "spec:" + c.id) })),
    ] };
  }, [data, board.data, panels.data]);
  const matched = useMemo(() => {
    const q = plain(query.trim());
    if (!q) return entries.pages;
    return [...entries.pages, ...entries.specs, ...entries.listed].filter((e) => plain(`${e.title} ${e.text} ${e.group}`).includes(q));
  }, [query, entries]);
  const typed = Boolean(query.trim());
  const found = typed ? matched.slice(0, MAX_FOUND) : matched;
  // as specs que não se leram não são "nada encontrado": a busca diz que não as procurou, e por quê
  const unread = typed && tarefas ? tarefas.summary.reason || (board.error && board.error.message) : "";
  const missed = !typed ? "" : panels.error ? panels.error.message
    : ((panels.data && panels.data.unread) || []).map((u) => (u.why ? `${u.what} (${u.why})` : u.what)).join("; ");
  const loading = board.loading || panels.loading;
  const go = (entry) => { if (entry) { location.hash = entry.href; close(); } };
  const keys = (event) => {
    if (event.key === "Escape") { event.preventDefault(); close(); }
    else if (event.key === "ArrowDown") { event.preventDefault(); setIndex((i) => Math.min(i + 1, found.length - 1)); }
    else if (event.key === "ArrowUp") { event.preventDefault(); setIndex((i) => Math.max(i - 1, 0)); }
    else if (event.key === "Enter") { event.preventDefault(); go(found[index]); }
    else if (event.key === "Tab") { event.preventDefault(); } // o input é a única parada: o diálogo prende o foco
  };
  const domId = (entry) => "palette-" + entry.id.replace(/[^\w-]/g, "-");
  return html`<div class="palette-backdrop" onClick=${(e) => { if (e.target === e.currentTarget) close(); }}>
    <div class="palette" role="dialog" aria-modal="true" aria-label=${tr("Buscar telas e specs")} data-test="palette">
      <input ref=${input} type="search" placeholder=${tr("Buscar telas e specs…")} aria-label=${tr("Buscar telas e specs")} value=${query}
        role="combobox" aria-expanded="true" aria-controls="palette-list" aria-autocomplete="list"
        aria-activedescendant=${found[index] ? domId(found[index]) : undefined}
        onInput=${(e) => { setQuery(e.target.value); setIndex(0); }} onKeyDown=${keys} />
      <ul role="listbox" id="palette-list" aria-label=${tr("Resultados da busca")}>
        ${found.length ? found.map((e, i) => html`<li role="option" id=${domId(e)} aria-selected=${i === index} key=${e.id}
            class=${i === index ? "active" : ""} onClick=${() => go(e)} onMouseEnter=${() => setIndex(i)}>
            <span class="menu-text"><strong>${e.title}</strong>${e.text ? html`<span>${e.text}</span>` : null}</span><span class="menu-age">${e.group}</span></li>`)
          : html`<li class="none" role="option" aria-disabled="true">${loading ? tr("Buscando…")
            : unread ? tr("Nenhuma tela encontrada para “{query}”.", { query })
            : missed ? tr("Nada no que foi buscado para “{query}”.", { query }) : tr("Nada encontrado para “{query}”.", { query })}</li>`}
      </ul>
      ${found.length < matched.length ? html`<p class="palette-note" role="status" data-test="palette-more">${tr("Mostrando {shown} de {total}", { shown: found.length, total: matched.length })}</p>` : null}
      ${unread ? html`<p class="palette-note" role="status" data-test="palette-unread">${tr("As specs não foram buscadas: {unread}", { unread })}</p>` : null}
      ${missed ? html`<p class="palette-note" role="status" data-test="palette-missed">${tr("Não foi buscado: {what}", { what: missed })}</p>` : null}
    </div></div>`;
}

// ---- tela ----------------------------------------------------------------------------------------------------

const modules = new Map();

// A folha de estilo da tela de uma extensão: entra com a tela e deixa de valer quando ela sai, para que o estilo de uma
// não alcance as outras. `media` a desliga sem pedir o arquivo de novo.
const sheets = new Map();
function sheet(href) {
  if (!sheets.has(href)) {
    const link = document.createElement("link");
    link.setAttribute("rel", "stylesheet");
    link.setAttribute("href", href);
    // uma folha que não veio não impede a tela: ela abre sem o estilo próprio
    const ready = new Promise((done) => { link.addEventListener("load", done); link.addEventListener("error", done); });
    sheets.set(href, { link, ready });
    document.head.appendChild(link);
  }
  return sheets.get(href);
}
const wear = (href, on) => { if (href) sheet(href).link.setAttribute("media", on ? "all" : "not all"); };

// Uma tela que falha ao desenhar mostra o motivo no lugar dela; o menu e as outras telas seguem.
function Guarded({ title, children }) {
  const [error, again] = useErrorBoundary();
  if (!error) return children;
  return html`<div class="alone"><${ErrorState} error=${tr("A tela {title} falhou: {reason}", { title, reason: (error && error.message) || error })} retry=${again} /></div>`;
}

// Uma leitura do portal que falhou com a tela aberta: a tela fica, e o aviso diz o que falhou, desde quando e por quê.
function Failed({ test, what, reason, retry }) {
  return html`<div class="notice notice-unsent" role="status" data-test=${test}>
    <p><strong>${what}</strong> ${tr("A tela continua com o que já foi lido. Motivo: {reason}", { reason })}</p>
    <button type="button" class="btn btn-small" onClick=${retry}>${tr("Tentar de novo")}</button></div>`;
}

function Screen({ panel, view, item, tick, data, retry }) {
  const [loaded, setLoaded] = useState({ id: "", component: null, error: null });
  useEffect(() => {
    if (!panel.screen) return undefined;
    let live = true;
    const load = modules.get(panel.id) || import(panel.screen);
    modules.set(panel.id, load);
    wear(panel.style, true);
    Promise.all([load, panel.style && sheet(panel.style).ready]).then(([m]) => { if (live) setLoaded({ id: panel.id, component: m.default, error: null }); })
      .catch((error) => { modules.delete(panel.id); if (live) setLoaded({ id: panel.id, component: null, error }); });
    return () => { live = false; wear(panel.style, false); };
  }, [panel.id]);
  const summary = panel.summary;
  const down = summary.state === "unknown" && Boolean(summary.reason);
  const since = useSince(down);
  // A tela já desenhada fica quando o resumo falha. Um painel que ninguém configurou não é falha: ele só fica se já teve
  // um resumo bom aqui.
  const drawn = useRef(false);
  const good = useRef(false);
  if (summary.state !== "unknown") good.current = true;
  const kept = down && drawn.current && (!summary.unset || good.current);
  let body;
  if (down && !kept) {
    body = html`<div class="alone"><div class="state-view unavailable" role="status" data-test="unavailable">
      <span class="state-text"><span><${StateBadge} state="unknown" /> ${summary.unset ? tr("{panel} não está configurado neste projeto: {reason}", { panel: panel.title, reason: summary.reason })
        : tr("{panel} está indisponível: {reason}", { panel: panel.title, reason: summary.reason })}</span></span>
      ${summary.unset ? null : html`<button type="button" class="btn" onClick=${retry}>${tr("Tentar de novo")}</button>`}</div></div>`;
  } else if (!panel.screen) {
    body = html`<div class="alone"><${Empty} text=${tr("Este painel não tem tela.")} /></div>`;
  } else if (loaded.id !== panel.id) {
    body = html`<div class="alone"><${Loading} /></div>`;
  } else if (loaded.error || typeof loaded.component !== "function") {
    body = html`<div class="alone"><${ErrorState} error=${tr("A tela não carregou: {reason}", { reason: loaded.error ? loaded.error.message : tr("sem export default") })} /></div>`;
  } else {
    const Component = loaded.component;
    drawn.current = true;
    body = html`<${Guarded} title=${panel.title}><${Component} panel=${panel} view=${view} item=${item} tick=${tick} project=${data.project} /><//>`;
  }
  return html`<article class="screen" data-test="screen" data-panel=${panel.id}>
    ${kept ? html`<${Failed} test="summary-failed" reason=${summary.reason} retry=${retry}
      what=${summary.unset ? tr("{panel} não está mais configurado desde as {time}.", { panel: panel.title, time: clock(since) })
        : tr("O resumo de {panel} não pôde ser lido desde as {time}.", { panel: panel.title, time: clock(since) })} />` : null}
    ${body}
    <${ScreenFooter} panel=${panel} />
  </article>`;
}

// O menu da tela estreita, fechado até o botão: Esc o fecha e devolve o foco ao botão, escolher uma tela o fecha e leva
// o foco ao conteúdo, e uma troca de rota também o fecha. Um Esc que é de um diálogo aberto não mexe nele.
function useMenu(route, main) {
  const [open, setOpen] = useState(false);
  const button = useRef(null);
  useEffect(() => { setOpen(false); }, [route.panel, route.view, route.item]);
  useEffect(() => {
    if (!open) return undefined;
    const keys = (event) => {
      if (event.key !== "Escape" || event.defaultPrevented || document.querySelector("[aria-modal=true]")) return;
      setOpen(false);
      button.current.focus();
    };
    window.addEventListener("keydown", keys);
    return () => window.removeEventListener("keydown", keys);
  }, [open]);
  const toggle = () => {
    if (!open) window.scrollTo(0, 0);   // o menu abre acima do conteúdo
    setOpen(!open);
  };
  const pick = () => {
    if (!open) return;
    setOpen(false);
    if (main.current) main.current.focus({ preventScroll: true });
  };
  return { open, button, toggle, pick };
}

// Numa troca de rota (não no primeiro render) a página volta ao topo, o foco vai para o landmark principal e a tela
// nova é anunciada.
function useRouteFocus(route, title, main) {
  const [message, setMessage] = useState("");
  const first = useRef(true);
  useEffect(() => {
    if (first.current) { first.current = false; return; }
    window.scrollTo(0, 0);
    if (main.current) main.current.focus({ preventScroll: true });
    setMessage(title ? tr("Aberto: {title}", { title }) : "");
  }, [route.panel, route.view]);
  return message;
}

// As escritas que só este clone tem. Enquanto o servidor envia, só esse estado é lido de novo a cada segundo; o primeiro
// envio só aparece se demorar; depois, o que falhou ou ficou para trás.
function Unsent({ given, main }) {
  const [live, setLive] = useState({ state: given });
  useEffect(() => { setLive({ state: given }); }, [given]);
  const state = live.state;
  const [error, setError] = useState("");
  const sending = Boolean(state && state.sending);
  const shown = Boolean(state && (!state.sending || state.code || state.slow));
  useEffect(() => {
    if (!sending) return undefined;
    let here = true;
    const timer = setTimeout(async () => {
      let next = state;
      try { next = (await api("/api/send")).unsent; } catch { /* sem resposta: pergunta de novo */ }
      if (here) setLive({ state: next });
    }, 1000);
    return () => { here = false; clearTimeout(timer); };
  }, [live]);
  // o aviso some depois de "Tentar enviar": o foco vai para o conteúdo, não para o `body`
  const asked = useRef(false);
  useEffect(() => {
    if (shown || !asked.current) return;
    asked.current = false;
    if (main.current && document.activeElement === document.body) main.current.focus({ preventScroll: true });
  }, [shown]);
  if (!shown) return null;
  const retry = async () => {
    if (sending) return;
    asked.current = true;
    setError("");
    // o shell pode responder o mesmo de uma tentativa anterior: o estado desta vem de quem envia
    try {
      await api("/api/send", { method: "POST", body: {} });
      setLive({ state: (await api("/api/send")).unsent });
    } catch (e) { setError(e.message); }
  };
  // o motivo vem do `code`: o texto do remoto não vai para a tela
  const why = state.sending && state.slow ? tr("Enviando ao remoto…")
    : state.code === "sp-git-stale-write"
    ? tr("A mesma spec mudou aqui e no remoto. `--drop <id>` apaga o que você gravou nesta spec e não foi enviado; copie antes o texto que `cq specs push` indica.")
    : state.code ? refusalText(state.code, "") || tr("O envio falhou; veja o motivo com `cq specs push` no terminal.") : tr("O envio não foi feito.");
  return html`<div class="notice notice-unsent" role="status" data-test="unsent">
    <p><strong>${state.code === "sp-git-pending-unclosed" ? tr("Envio não fechado:") : tr("Escritas só neste clone:")}</strong> ${state.code === "sp-git-pending-unclosed"
      ? trn("{n} escrita segue marcada como pendente.", "{n} escritas seguem marcadas como pendentes.", state.writes)
      : trn("{n} escrita ainda não chegou ao remoto.", "{n} escritas ainda não chegaram ao remoto.", state.writes)} <span data-test="unsent-why">${error || why}</span></p>
    <button type="button" class="btn btn-small" aria-disabled=${sending} data-test="unsent-retry"
      onClick=${retry}>${sending ? tr("Enviando…") : tr("Tentar enviar")}</button></div>`;
}

// O idioma vale até a página ser recarregada: se o projeto declara outro, o aviso oferece recarregar. Um idioma que o
// portal não fala também é dito aqui, e não só no `cq doctor`.
function Spoken({ language }) {
  if (!language || (language.code === LANGUAGE && !language.refused)) return null;
  const changed = language.code !== LANGUAGE;
  return html`<div class="notice notice-unsent" role="status" data-test="language">
    <p>${language.refused ? tr("O idioma declarado em `shared.portal.language` não é um dos que o portal fala, e ele usa {language}; o `cq doctor` diz quais são.", { language: language.code })
      : tr("O idioma do portal mudou para {language}.", { language: language.code })}</p>
    ${changed ? html`<button type="button" class="btn btn-small" onClick=${() => location.reload()}>${tr("Recarregar a página")}</button>` : null}</div>`;
}

function isTyping(target) {
  return target instanceof Element && (target.closest("input, textarea, select, [contenteditable=\"true\"]") !== null);
}

function App() {
  const route = useRoute();
  const mainRef = useRef(null);
  const [theme, toggle] = useTheme();
  const online = useOnline();
  const { tick, busy, error, refresh, reread } = useRefresh();
  const [palette, setPalette] = useState(false);
  const menu = useMenu(route, mainRef);
  const shell = useResource("/api/shell", tick);
  const frame = useResource("/api/frame", 0);    // o menu, sem contagens, até a primeira leitura boa do store
  const data = shell.data || frame.data;
  // O "Tentar de novo" da moldura pede tudo o que falhou, dela e da tela; o `tick` avisa a tela que lê por conta própria.
  const retry = () => {
    retryFailed();
    if (data) reread();
  };
  // Uma tela que gravou pede a leitura do shell: o que ele conta mudou.
  useEffect(() => {
    window.addEventListener("portal:changed", shell.reload);
    return () => window.removeEventListener("portal:changed", shell.reload);
  }, []);
  useEffect(() => {
    if (!data) return;
    document.title = `${data.brand.name} · ${tr("Portal do projeto")}`;
  }, [data]);
  // O servidor busca o store uma vez ao subir: a página que abriu antes do fim espera por essa busca e relê.
  useEffect(() => { if (data && data.refreshing && !tick) refresh(); }, [Boolean(data)]);
  useEffect(() => {
    const keys = (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") { event.preventDefault(); setPalette((open) => !open); return; }
      if (event.ctrlKey || event.metaKey || event.altKey || isTyping(event.target) || document.querySelector("[aria-modal=true]")) return;
      if (event.key === "/") { event.preventDefault(); setPalette(true); }
    };
    window.addEventListener("keydown", keys);
    return () => window.removeEventListener("keydown", keys);
  }, []);
  const list = data ? data.panels : [];
  const current = list.find((p) => p.id === route.panel) || list[0];
  const active = data ? activeLink(route, list) : "";
  const shownTitle = list.flatMap((p) => p.links.map((l) => [`${p.id}/${l.view}`, l.title])).find(([key]) => key === active);
  const announced = useRouteFocus(route, shownTitle ? shownTitle[1] : "", mainRef);
  const offline = !online || Boolean(shell.error && shell.error.offline);
  const since = useSince(offline || Boolean(shell.error));
  const old = !shell.error ? "" : shell.data ? tr("As contagens do menu podem estar desatualizadas. {reason}", { reason: shell.error.message })
    : tr("As contagens do menu não foram lidas. {reason}", { reason: shell.error.message });
  const hidden = !offline && Boolean(error || old);   // o aviso que o menu fechado esconde marca o botão

  let main;
  if (!data) {
    main = html`<div class="alone">${shell.loading ? html`<${Loading} text=${tr("Carregando o portal…")} />`
      : offline ? html`<${Offline} retry=${retry} />`
      : html`<${ErrorState} error=${shell.error} retry=${retry} />`}</div>`;
  } else if (!current) {
    main = html`<div class="alone"><${Empty} text=${tr("Nenhum painel está ligado neste projeto.")} /></div>`;
  } else if (route.panel && route.panel !== current.id) {
    main = html`<div class="alone"><${ErrorState} error=${tr("Não há painel chamado \"{panel}\".", { panel: route.panel })} /></div>`;
  } else {
    main = html`<${Screen} panel=${current} view=${route.view} item=${route.item} tick=${tick} data=${data} retry=${retry} key=${current.id} />`;
  }

  return html`
    <a class="skip-link" href="#main-content" data-test="skip-link"
      onClick=${(event) => { event.preventDefault(); if (mainRef.current) mainRef.current.focus(); }}>${tr("Pular para o conteúdo")}</a>
    <div class="sr-only" role="status" aria-live="polite" data-test="announce">${announced}</div>
    <header class="top">
      ${data ? html`<button type="button" class="top-btn menu-btn" ref=${menu.button} onClick=${menu.toggle} data-test="menu"
        aria-expanded=${menu.open} aria-controls="side-menu" title=${tr("Menu")}
        aria-label=${hidden ? tr("Menu: há um aviso sobre a atualização") : tr("Menu")}><${Icon} name="menu" size=${18} width=${2} />
        ${hidden ? html`<span class="dot dot-critical menu-alert" aria-hidden="true"></span>` : null}</button>` : null}
      <${Brand} data=${data} />
      <div class="top-search"><button type="button" class="top-field" onClick=${() => setPalette(true)} data-test="open-palette"
        aria-keyshortcuts="Control+K Slash"><${Icon} name="search" size=${15} width=${2} /><span>${tr("Buscar telas e specs…")}</span><kbd>CTRL + K</kbd></button></div>
      <${Notices} items=${data ? data.inbox.filter((i) => !i.unread) : []} panels=${data ? data.panels : []} counted=${Boolean(shell.data)} failed=${Boolean(shell.error && !shell.data)} />
      <button type="button" class="top-btn" onClick=${toggle} data-test="theme" title=${theme === "dark" ? tr("Tema claro") : tr("Tema escuro")}
        aria-label=${theme === "dark" ? tr("Usar o tema claro") : tr("Usar o tema escuro")}><${Icon} name=${theme === "dark" ? "sun" : "moon"} size=${18} /></button>
    </header>
    <div class="layout">
      ${data ? html`<${Nav} data=${data} active=${active} open=${menu.open} onPick=${menu.pick} status=${html`<${Fresh} at=${data.refreshedAt} offline=${offline} busy=${busy} error=${error || old} refresh=${refresh} />`} />`
        : html`<div class="side"></div>`}
      <main class="content" id="main-content" tabindex="-1" ref=${mainRef}>
        ${data && offline ? html`<div class="alone"><${Offline} retry=${retry} />
          <p class="note" data-test="offline-since">${tr("Sem resposta desde as {time}.", { time: clock(since) })}</p></div>` : null}
        ${data && shell.error && !offline ? html`<${Failed} test="shell-failed" reason=${shell.error.message} retry=${retry}
          what=${tr("As contagens do portal não puderam ser lidas desde as {time}.", { time: clock(since) })} />` : null}
        ${data ? html`<${Spoken} language=${data.language} />` : null}
        ${data ? html`<${Unsent} given=${data.unsent} main=${mainRef} />` : null}
        ${main}
      </main>
    </div>
    ${palette && data ? html`<${Palette} data=${data} close=${() => setPalette(false)} />` : null}`;
}

const root = document.getElementById("root");
root.textContent = "";
render(html`<${App} />`, root);
