// A tela "Marcos" e o Gantt têm os seus módulos; aqui fica a tela "Portfólio": os números do store, os épicos numa tabela em ordem de prioridade (saúde, avanço, meta e próximo
// passo), cuja linha abre as ondas, e o que está fora de épico; e o Gantt do cronograma do store. Vistas: "portfolio"
// (padrão) e "gantt". As duas só leem. Datas vêm do cronograma, nunca inventadas. O Gantt fica em
// /static/screens/portfolio/ (a tela é servida em /screens/portfolio.js, então os imports são absolutos).
import {
  html, useState, useResource, ResourceView, Page, Kpi, Pill, Tag, TypeTag, LevelTag, SegBar, Segmented, SearchField,
  Select, StepPill, shortDate, dayMonth, waveName, may, RoleNote, HEALTH, byText, tr, trn,
} from "/static/js/kit.js";
import { GanttView } from "/static/screens/portfolio/gantt.js";
import { MarcosView } from "/static/screens/portfolio/marcos.js";
import { ProjetoView } from "/static/screens/portfolio/projeto.js";
import { BASE, write, FormDialog } from "/static/screens/portfolio/common.js";
const taskHref = (view) => "#/tarefas/" + encodeURIComponent(view);
const FIRST = 10;

const segments = (row) => [...["done", "build", "design", "blocked"].map((name) => [name, row.segments[name]]),
  ["unknown", row.segments.unread || 0]];
const unreadText = (row) => (row.segments.unread ? " · " + trn("{n} não lida", "{n} não lidas", row.segments.unread) : "");
const blockedText = (row) => (row.segments.blocked ? " · " + trn("{n} bloqueada", "{n} bloqueadas", row.segments.blocked) : "");
const total = (row) => Object.values(row.segments).reduce((n, x) => n + x, 0);
const isDone = (row) => total(row) > 0 && row.segments.done === total(row) && !row.open_releases;

function Waves({ row, span }) {
  return html`<tr class="pf-open"><td colspan=${span}><ul class="pf-waves">${row.waves.map((w) => html`<li data-wave=${w.wave}>
    <span>${waveName(w)}</span><${SegBar} parts=${segments(w)} /><span class="note" data-test="wave-numbers">${tr("{done} de {total}", { done: w.done, total: w.total })}${blockedText(w)}${unreadText(w)}</span></li>`)}</ul>
    ${row.at_risk.length ? html`<details data-test="at-risk"><summary>${trn("{n} spec em espera ou bloqueada", "{n} specs em espera ou bloqueadas", row.at_risk.length)}</summary>
      <ul>${row.at_risk.map((m) => html`<li data-risk=${m.label}>${m.title}: ${m.reason}</li>`)}</ul></details>` : null}</td></tr>`;
}

const sizeText = (row) => [row.size.features ? trn("{n} feature", "{n} features", row.size.features) : "",
  trn("{n} story", "{n} stories", row.size.stories), row.size.releases ? trn("{n} release", "{n} releases", row.size.releases) : "", ...row.types.filter((t) => ["hotfix", "defect", "bug"].includes(t.id)).map((t) => `${t.count} ${t.name.toLowerCase()}`)].filter(Boolean).join(" · ");

function EpicRow({ row, open, onToggle, team, person, pick, rankable, drag }) {
  const [word, tone] = HEALTH[row.health];
  const writes = (pick ? 1 : 0) + (rankable ? 1 : 0);   // as colunas de seleção e de mover
  const span = 7 + (team ? 1 : 0) + (person ? 1 : 0) + writes;
  const select = html`${pick ? html`<td><input type="checkbox" checked=${pick.on} aria-label=${tr("Selecionar {title}", { title: row.title })} onChange=${pick.toggle} /></td>` : null}
    ${rankable ? html`<td>${drag ? html`<button type="button" class="handle" draggable="true" aria-label=${tr("Mover {title}: arraste, ou Alt e as setas", { title: row.title })} title=${tr("Arraste para mudar a prioridade (Alt + ↑ ↓)")}
      onDragStart=${(e) => { e.dataTransfer.setData("text/plain", row.id); e.dataTransfer.effectAllowed = "move"; drag.start(row.id); }} onDragEnd=${drag.end}
      onKeyDown=${(e) => { if (e.altKey && ["ArrowUp", "ArrowDown"].includes(e.key)) { e.preventDefault(); drag.step(row.id, e.key === "ArrowUp" ? -1 : 1); } }}>⠿</button>` : null}</td>` : null}`;
  const over = drag ? { onDragOver: (e) => e.preventDefault(), onDrop: (e) => { e.preventDefault(); drag.drop(row.id); } } : {};
  const all = total(row);
  const name = html`<span class="pf-name"><a href=${taskHref("epic:" + row.id)}>${row.title}</a>
    <span class="pf-size">${row.tags.map((t) => html`<${Tag}>${t}<//>`)}<span>#${row.id}${row.error ? "" : ` · ${sizeText(row)}`}</span></span></span>`;
  if (row.error) {
    return html`<tr class="pf-row" data-epic=${row.id} ...${over}>${select}<td></td><td class="num">${String(row.position).padStart(2, "0")}</td><td>${name}</td>
      <td colspan=${span - 3 - writes}><${Pill} tone="attention" class="pill tone-attention wrap">${tr("Sem leitura: {error}", { error: row.error })}<//></td></tr>`;
  }
  return html`<tr class="pf-row" data-epic=${row.id} ...${over}>${select}
      <td><button type="button" class="fold" aria-expanded=${open} aria-label=${open ? tr("Recolher as ondas de {title}", { title: row.title }) : tr("Abrir as ondas de {title}", { title: row.title })} onClick=${onToggle}>${open ? "▾" : "▸"}</button></td>
      <td class="num"><strong>${String(row.shown || row.position).padStart(2, "0")}</strong></td>
      <td>${name}</td>
      ${team ? html`<td><strong>${row.team || "—"}</strong></td>` : null}
      ${person ? html`<td>${row.person || "—"}</td>` : null}
      <td><span class="pf-progress"><${SegBar} parts=${segments(row)} /><span data-test="epic-progress">${tr("{done} de {total} concluídas", { done: row.segments.done, total: all })}${blockedText(row)}${unreadText(row)}</span></span></td>
      <td data-test="epic-dates">${row.next_milestone ? html`<strong>${row.next_milestone.name}</strong><span class="sub num">${[dayMonth(row.next_milestone.due), row.next_milestone.more ? tr("e mais {more}", { more: row.next_milestone.more }) : ""].filter(Boolean).join(" · ")}</span>`
        : row.due ? html`<span class="muted">${tr("Sem marco")}</span><span class="sub num">${tr("previsto {date}", { date: shortDate(row.due) })}</span>` : html`<span class="muted">${tr("Sem marco")}</span>`}</td>
      <td><${Pill} tone=${tone} data-health=${row.health}>${word}<//><span class="sub" data-test="health-reason">${row.health_reason}</span></td>
      <td>${row.next.spec ? html`<a class="next" href=${taskHref("spec:" + row.next.spec)}>${row.next.text}</a>` : row.next.text || "—"}</td>
    </tr>${open ? html`<${Waves} row=${row} span=${span} />` : null}`;
}

function Epics({ rows, milestones, rankable, teamable, allTeams, version, onDone }) {
  const [picked, setPicked] = useState([]);
  const [dragged, setDragged] = useState("");
  const [shutGroups, setShut] = useState([]);
  const [error, setError] = useState("");
  const [text, setText] = useState("");
  const [health, setHealth] = useState("");
  const [team, setTeam] = useState("");
  const [kind, setKind] = useState("");
  const [group, setGroup] = useState("none");
  const [hideDone, setHideDone] = useState(true);
  const [open, setOpen] = useState([]);
  const q = text.trim().toLowerCase();
  const base = rows.filter((r) => (!hideDone || !isDone(r)) && (!team || r.team === team) && (!kind || (r.types || []).some((t) => t.id === kind)));
  const shown = base.filter((r) => (!health || r.health === health) && (!q || r.title.toLowerCase().includes(q) || `#${r.id}`.includes(q)));
  const teams = [...new Set(rows.map((r) => r.team).filter(Boolean))].sort(byText);
  const types = [...new Map(rows.flatMap((r) => (r.types || []).map((t) => [t.id, t.name])))];
  const people = rows.some((r) => r.person);
  const chips = [["", tr("Todos"), base.length], ...Object.entries(HEALTH).map(([id, [word]]) => [id, word, base.filter((r) => r.health === id).length])];
  const modes = [["none", tr("Prioridade")], ...(teams.length ? [["team", tr("Time")]] : []), ...(milestones.length ? [["milestone", tr("Marco")]] : [])];
  const sections = group === "team" ? [...teams, ""].map((t) => ({ key: t || "-", title: t || tr("Sem time"), list: shown.filter((r) => (r.team || "") === t) }))
    : group === "milestone" ? [...milestones.map((m) => ({ key: m.id, title: m.name, note: dayMonth(m.due), list: shown.filter((r) => (r.milestones || []).includes(m.id)) })),
      { key: "-", title: tr("Sem marco"), list: shown.filter((r) => !(r.milestones || []).length) }]
    : [{ key: "all", title: "", list: shown }];
  const run = async (name, body) => {
    setError("");
    try {
      await write(name, body);
      setPicked([]);
    } catch (e) {
      setError(e.message);
    }
    onDone();
  };
  const move = (id, target, place) => run("rank", { spec: id, [place]: target, version });
  // Arrastar muda a prioridade, então só vale com a tabela na ordem do ranking.
  const drag = rankable && group === "none" ? {
    start: setDragged, end: () => setDragged(""),
    drop: (target) => {
      if (!dragged || dragged === target) return;
      const order = shown.map((r) => r.id);
      move(dragged, target, order.indexOf(dragged) < order.indexOf(target) ? "after" : "before");
    },
    step: (id, delta) => { const target = shown[shown.findIndex((r) => r.id === id) + delta]; if (target) move(id, target.id, delta < 0 ? "before" : "after"); },
  } : null;
  const pickable = (id) => (teamable ? { on: picked.includes(id), toggle: () => setPicked(picked.includes(id) ? picked.filter((x) => x !== id) : [...picked, id]) } : null);
  const columns = 9 + (teamable ? 1 : 0) + (rankable ? 1 : 0);
  const line = (r) => html`<${EpicRow} key=${r.id} row=${r} open=${open.includes(r.id)} team=${teams.length > 0} person=${people} pick=${pickable(r.id)} rankable=${rankable} drag=${drag}
    onToggle=${() => setOpen(open.includes(r.id) ? open.filter((x) => x !== r.id) : [...open, r.id])} />`;
  return html`<section class="card card-flush" aria-label=${tr("Épicos")} data-test="epics">
    <div class="toolbar table-bar">
      <${SearchField} label=${tr("Filtrar épicos por nome")} value=${text} onInput=${setText} test="pf-text" />
      ${modes.length > 1 ? html`<span class="field">${tr("Agrupar")} <${Segmented} label=${tr("Agrupar")} options=${modes} value=${group} onPick=${setGroup} test="pf-group" /></span>` : null}
      <${Segmented} label=${tr("Saúde")} options=${chips} value=${health} onPick=${setHealth} test="pf-health" />
      ${teams.length ? html`<${Select} label=${tr("Time")} value=${team} all=${tr("Todos")} options=${teams.map((t) => [t, t])} onPick=${setTeam} />` : null}
      ${types.length ? html`<${Select} label=${tr("Tipo")} value=${kind} all=${tr("Todos")} options=${types} onPick=${setKind} />` : null}
      <label class="field"><input type="checkbox" checked=${hideDone} onChange=${(e) => setHideDone(e.target.checked)} /> ${tr("Ocultar concluídos")}</label>
      <span class="note end" data-test="pf-shown">${trn("{shown} de {n} épico", "{shown} de {n} épicos", rows.length, { shown: shown.length })}</span></div>
    ${picked.length ? html`<div class="filter-note" role="status"><span>${trn("{n} épico selecionado", "{n} épicos selecionados", picked.length)}</span>
      ${allTeams.length ? html`<label class="field">${tr("Trocar de time")} <select value="" onChange=${(e) => e.target.value && run("epic-team", { specs: picked, team: e.target.value,
        shown: Object.fromEntries(picked.map((id) => [id, (rows.find((r) => r.id === id) || {}).team_id || ""])) })}>
        <option value="">${tr("Escolha…")}</option>${allTeams.map((t) => html`<option value=${t.id}>${t.name}</option>`)}</select></label>` : null}
      <button type="button" class="btn btn-small" onClick=${() => setPicked([])}>${tr("Limpar seleção")}</button></div>` : null}
    ${error ? html`<p class="notice notice-error" role="alert">${error}</p>` : null}
    <div class="scroll-x"><table class="table pf-table"><thead><tr>${teamable ? html`<th><span class="sr-only">${tr("Selecionar")}</span></th>` : null}${rankable ? html`<th><span class="sr-only">${tr("Mover")}</span></th>` : null}<th><span class="sr-only">${tr("Ondas")}</span></th><th>#</th><th>${tr("Épico")}</th>${teams.length ? html`<th>${tr("Time")}</th>` : null}${people ? html`<th>${tr("Responsável")}</th>` : null}
        <th>${tr("Progresso")}</th><th>${tr("Próximo marco")}</th><th>${tr("Saúde")}</th><th>${tr("Próximo passo")}</th></tr></thead>
      <tbody>${sections.filter((s) => s.list.length).map((s) => {
        const shut = shutGroups.includes(s.key);
        return html`${s.title ? html`<tr class="pf-group" key=${"g" + s.key}><td colspan=${columns}><button type="button" class="fold" aria-expanded=${!shut} aria-label=${shut ? tr("Abrir {title}", { title: s.title }) : tr("Recolher {title}", { title: s.title })}
            onClick=${() => setShut(shut ? shutGroups.filter((k) => k !== s.key) : [...shutGroups, s.key])}>${shut ? "▸" : "▾"}</button>
          <span class="mark mark-review" aria-hidden="true"></span><strong>${s.title}</strong> <span class="muted">${s.note || ""}</span></td></tr>` : null}${shut ? null : s.list.map((r, i) => line(s.title ? { ...r, shown: i + 1 } : r))}`;
      })}
        ${shown.length ? null : html`<tr><td colspan=${columns} class="muted">${rows.length ? tr("Nenhum épico com os filtros atuais.") : tr("Nenhum épico aberto neste store.")}</td></tr>`}</tbody></table></div>
    <div class="legend"><span><span class="swatch seg-done"></span>${tr("Stories concluídas")}</span><span><span class="swatch seg-build"></span>${tr("Execução e revisão")}</span>
      <span><span class="swatch seg-design"></span>${tr("Desenho e triagem")}</span><span><span class="swatch seg-blocked"></span>${tr("Bloqueada")}</span>
      <span class="end">${tr("A ordem é o ranking que a triagem e os agentes seguem.")}</span></div></section>`;
}

function Loose({ specs, epics, writable, onDone }) {
  const [all, setAll] = useState(false);
  const [linking, setLinking] = useState(null);
  if (!specs.length && !linking) return null;   // a escolha aberta fica quando a última sai da lista
  const shown = all ? specs : specs.slice(0, FIRST);
  const team = specs.some((s) => s.team || s.person);
  const features = specs.filter((s) => s.level === "feature").length;
  const releases = specs.filter((s) => s.level === "release").length, stories = specs.length - features - releases;
  const counts = [features ? trn("{n} feature", "{n} features", features) : "", stories ? trn("{n} story", "{n} stories", stories) : "", releases ? trn("{n} release", "{n} releases", releases) : ""].filter(Boolean).join(" · ");
  return html`<section class="card card-flush" aria-label=${tr("Fora de épico")} data-test="loose">
    <header class="card-head start"><h2>${tr("Fora de épico")}</h2><span class="note">${tr("{counts} · trabalho pequeno não precisa de épico nem de feature", { counts })}</span></header>
    <div class="scroll-x"><table class="table"><thead><tr><th>${tr("Nível")}</th><th>${tr("Tipo")}</th><th>${tr("Título")}</th><th>${tr("Etapa")}</th>${team ? html`<th>${tr("Time")}</th>` : null}<th>${tr("Marco")}</th><th><span class="sr-only">${tr("Ações")}</span></th></tr></thead>
      <tbody>${shown.map((s) => html`<tr data-loose=${s.id} key=${s.id}><td><${LevelTag} level=${s.level} /></td><td><${TypeTag} id=${s.type_id} name=${s.type} /></td>
        <td><a href=${taskHref("spec:" + s.id)}>${s.title}</a><span class="sub">${s.stories !== null ? [trn("{n} story", "{n} stories", s.stories), s.releases ? trn("{n} release", "{n} releases", s.releases) : ""].filter(Boolean).join(" · ") : `${s.id} · ${s.tasks.total ? trn("{done} de {total} tasks@@one", "{done} de {total} tasks", s.tasks.total, { done: s.tasks.done, total: s.tasks.total }) : tr("sem tasks ainda")}`}</span></td>
        <td><${StepPill} step=${s.lane} /></td>${team ? html`<td><strong>${s.team || "—"}</strong><span class="sub">${s.person || ""}</span></td>` : null}
        <td>${s.milestone ? html`${s.milestone.name}<span class="sub num">${dayMonth(s.milestone.due)}</span>` : html`<span class="muted">${tr("Sem marco")}</span>`}</td>
        <td>${writable && epics.length ? html`<button type="button" class="btn btn-small" onClick=${() => setLinking(s)}>${tr("Ligar a um épico")}</button>` : null}</td></tr>`)}</tbody></table></div>
    ${shown.length < specs.length ? html`<button type="button" class="more" onClick=${() => setAll(true)}>${tr("Mostrar as {n}", { n: specs.length })}</button>` : null}
    ${linking ? html`<${FormDialog} title=${tr("Ligar a #{id} a um épico", { id: linking.id })} action=${tr("Ligar")} onClose=${() => setLinking(null)}
      onSubmit=${async (v) => { await write("epic-link", { spec: linking.id, ...v }); onDone(); }}
      fields=${[{ name: "epic", label: tr("Épico"), options: epics.map((e) => [e.id, e.title]) }]} />` : null}</section>`;
}

function PortfolioView({ tick }) {
  const [project, setProject] = useState("");
  const res = useResource(`${BASE}/portfolio${project ? "?project=" + encodeURIComponent(project) : ""}`, tick);
  const [held, setHeld] = useState(null);   // a última leitura, para trocar de projeto sem apagar a tabela
  const data = res.data || (res.loading ? held : null);
  if (res.data && res.data !== held) setHeld(res.data);
  const [creating, setCreating] = useState("");   // a chave do formulário aberto; reenviar não cria outro
  return html`<${Page} crumbs=${[{ text: tr("Specs") }, { text: tr("Portfólio") }]} title=${tr("Portfólio")}
      lead=${tr("Épicos em ordem de prioridade, por time ou marco. O épico organiza uma frente de trabalho e recebe features e stories a qualquer momento. Quem não precisa de épico aparece em Fora de épico, no fim da página.")}
      actions=${html`<a class="btn" href="#/portfolio/gantt">${tr("Ver no Gantt")}</a>
        ${res.data && res.data.writable && may(res.data, "portfolio/epic-new") ? html`<button type="button" class="btn primary" onClick=${() => setCreating(crypto.randomUUID())}>${tr("Novo épico")}</button>` : null}`}>
    ${creating && res.data ? html`<${FormDialog} title=${tr("Novo épico")} action=${tr("Criar")} onClose=${() => setCreating("")}
      onSubmit=${async (v) => { await write("epic-new", { ...v, form_key: creating }); res.reload(); }}
      fields=${[{ name: "title", label: tr("Nome") }, { name: "problem", label: tr("Problema"), type: "textarea" },
        ...(res.data.subjects.length ? [{ name: "subject", label: tr("Assunto"), value: res.data.default_subject, options: res.data.subjects.map((s) => [s.id, s.name]) }] : [])]} />` : null}
    <${ResourceView} resource=${{ ...res, data }}>${(d) => html`
      ${d.projects.length ? html`<div class="toolbar"><${Select} label=${tr("Projeto")} value=${project} all=${tr("Todos")} options=${d.projects.map((p) => [p.id, p.name])} onPick=${setProject} test="pf-project" /></div>` : null}
      <div class="kpis" data-test="indicators">${d.indicators.map((i) => html`<${Kpi} key=${i.label} ...${i} />`)}</div>
      ${d.checking ? html`<p class="notice" role="status" data-test="checking">${trn("Consultando {n} PR no provedor: as specs sem resposta aparecem como não verificadas e o número em risco ainda pode cair.",
        "Consultando {n} PRs no provedor: as specs sem resposta aparecem como não verificadas e o número em risco ainda pode cair.", d.checking)}</p>` : null}
      ${d.writable ? html`<${RoleNote} data=${d} writes=${[["portfolio/epic-new", tr("criar épico")], ["portfolio/rank", tr("mudar a ordem")],
        ["portfolio/epic-team", tr("trocar o time")], ["portfolio/epic-link", tr("ligar a um épico")]]} />` : null}
      <${Epics} rows=${d.rows} milestones=${d.milestones} rankable=${d.writable && may(d, "portfolio/rank")} teamable=${d.writable && may(d, "portfolio/epic-team")} allTeams=${d.teams} version=${d.version} onDone=${res.reload} />
      <${Loose} specs=${d.loose} epics=${d.epics} writable=${d.writable && may(d, "portfolio/epic-link")} onDone=${res.reload} />`}<//><//>`;
}

export default function PortfolioScreen({ view, item, tick }) {
  const name = ["gantt", "marcos", "projeto"].includes(view) ? view : "portfolio";
  return html`<div class="page" data-test="portfolio" data-view=${name}>
    ${name === "gantt" ? html`<${GanttView} tick=${tick} />` : name === "marcos" ? html`<${MarcosView} tick=${tick} item=${item} />`
      : name === "projeto" ? html`<${ProjetoView} tick=${tick} item=${item} />`
      : html`<${PortfolioView} tick=${tick} />`}</div>`;
}
