// A tela "Projeto": os épicos, marcos e specs de um projeto numa linha do tempo construída sobre os marcos. Cada marco é
// um losango na sua data, com as specs que faltam abaixo; só uma spec com data ganha barra; as sem marco ficam num grupo
// à parte. O endereço é "#/portfolio/projeto/<id>". As contagens são as do `cq specs projects` e `milestones`.
import {
  html, useState, useResource, ResourceView, Page, Card, Kpi, Select, dayMonth, EffortTotals, NotesCard, tr, trn,
} from "/static/js/kit.js";
import { BASE } from "/static/screens/portfolio/common.js";
import { scale, Frame, GroupRow, SpecRow, StepGroup, Keys, STATE } from "/static/screens/portfolio/gantt.js";

const span = (items) => {
  const dated = items.filter((i) => i.start);
  return dated.length ? { start: dated.map((i) => i.start).sort()[0], end: dated.map((i) => i.end).sort().pop() } : null;
};
const barOf = (items, share) => {
  const range = span(items);
  return range && { ...range, share };
};
const rowOf = (item) => ({ item, say: true, sub: [item.type, STATE[item.state], item.person].filter(Boolean).join(" · ") });

// Os grupos da linha do tempo: um por marco, as specs sem marco e os épicos com as features.
function groupsOf(p) {
  const groups = p.milestones.map((m) => ({
    key: "m-" + m.id, date: dayMonth(m.due) || tr("sem data"), title: m.name, due: m.due, href: "#/portfolio/marcos/" + encodeURIComponent(m.id),
    tone: m.situation && m.situation.tone, shut: Boolean(m.delivered),
    sub: [m.totals.remaining ? trn("faltam {left} de {n} story", "faltam {left} de {n} stories", m.totals.total, { left: m.totals.remaining }) : trn("entregue · {n} story", "entregue · {n} stories", m.totals.total),
      m.situation && m.totals.remaining ? m.situation.word.toLowerCase() : "", m.outside ? tr("{outside} fora deste projeto", { outside: m.outside }) : ""].filter(Boolean).join(" · "),
    bar: barOf(m.specs, m.totals.total ? m.totals.done / m.totals.total : 0),
    rows: m.specs.map(rowOf),
  }));
  if (p.loose.length) {
    groups.push({ key: "loose", title: tr("Sem marco"), sub: trn("{n} story em aberto", "{n} stories em aberto", p.loose.length),
      bar: barOf(p.loose, 0), rows: p.loose.map(rowOf) });
  }
  if (p.composites.length) {
    groups.push({ key: "composites", title: tr("Épicos e features"), sub: trn("{n} item", "{n} itens", p.composites.length), bar: barOf(p.composites, 0),
      rows: p.composites.map((c) => ({ item: { ...c, tasks: c.progress }, say: true,
        sub: [c.level === "epic" ? tr("Épico") : tr("Feature"), tr("{done} de {total} concluídas", { done: c.progress.done, total: c.progress.total })].join(" · ") })) });
  }
  return groups;
}

function Timeline({ project, today }) {
  const [toggled, setToggled] = useState([]);
  const groups = groupsOf(project);
  const specs = groups.flatMap((g) => g.rows.map((r) => r.item));
  const dates = [...specs.flatMap((i) => (i.start ? [i.start, i.end] : [])), ...project.milestones.map((m) => m.due).filter(Boolean),
    ...project.steps.map((s) => s.day).filter(Boolean)];
  const axis = scale(dates, today, "week");
  if (!groups.length && !project.steps.length) return html`<${Card}><p data-test="project-empty">${tr("Este projeto não tem marco, etapa nem spec em aberto.")}</p><//>`;
  const flip = (key) => setToggled(toggled.includes(key) ? toggled.filter((k) => k !== key) : [...toggled, key]);
  return html`<section class="card card-flush gantt-project" aria-label=${tr("Linha do tempo do projeto")}>
    <${Frame} data=${{ today, zoom: "week" }} axis=${axis} head=${tr("Marco e specs")} sub=${trn("{n} marco", "{n} marcos", project.milestones.length)}>
      <${StepGroup} steps=${project.steps} axis=${axis} open=${!toggled.includes("steps")} onToggle=${() => flip("steps")} />
      ${groups.map((g) => {
        const open = Boolean(g.shut) === toggled.includes(g.key);
        return html`<${GroupRow} key=${g.key} group=${g} axis=${axis} open=${open}
            onToggle=${() => flip(g.key)} />
          ${open ? g.rows.map((r) => html`<${SpecRow} key=${g.key + "/" + r.item.id} row=${r} axis=${axis} zoom="week" />`) : null}`;
      })}<//>
    <div class="legend"><${Keys} group=${tr("Marco")} /></div></section>`;
}

function Project({ p, today, tick }) {
  return html`<${Card} data-test="project-head"><h2>${p.name}</h2>
      ${p.goal ? html`<p>${p.goal}</p>` : null}
      <span class="note">${[p.owner ? tr("Dono {owner}", { owner: p.owner }) : "", p.state === "paused" ? tr("Pausado") : p.state === "done" ? tr("Concluído") : tr("Ativo")].filter(Boolean).join(" · ")}</span><//>
    <div class="kpis" data-test="project-progress">
      <${Kpi} label=${tr("Stories")} value=${p.totals.total} text=${tr("{done} concluídas", { done: p.totals.done })} bar=${[["done", p.totals.done], ["blocked", p.totals.blocked], ["design", p.totals.remaining - p.totals.blocked]]} />
      <${Kpi} label=${tr("Falta")} value=${p.totals.remaining} text=${trn("{n} bloqueada", "{n} bloqueadas", p.totals.blocked)} />
      <${Kpi} label=${tr("Avanço")} value=${p.totals.total ? `${Math.round((p.totals.done / p.totals.total) * 100)}%` : "—"} /></div>
    <${EffortTotals} path=${`${BASE}/effort-project?id=${encodeURIComponent(p.id)}`} tick=${tick} key=${"effort-" + p.id} />
    <${Timeline} project=${p} today=${today} key=${p.id} />
    <${NotesCard} kind="project" id=${p.id} tick=${tick} key=${"notes-" + p.id} />
    ${p.unresolved.length ? html`<p class="notice" role="status">${tr("Não estão no store: {list}", { list: p.unresolved.join(", ") })}</p>` : null}
    ${p.foreign.length ? html`<p class="notice" role="status">${tr("De outro repositório, fora das contagens: {list}", { list: p.foreign.join(", ") })}</p>` : null}`;
}

export function ProjetoView({ tick, item }) {
  const res = useResource(`${BASE}/projeto${item ? "?id=" + encodeURIComponent(item) : ""}`, tick);
  const [held, setHeld] = useState(null);
  const data = res.data || (res.loading ? held : null);
  if (res.data && res.data !== held) setHeld(res.data);
  const pick = (id) => { location.hash = "#/portfolio/projeto/" + encodeURIComponent(id); };
  return html`<${Page} crumbs=${[{ text: tr("Specs") }, { text: tr("Projeto") }]} title=${tr("Projeto")}
      lead=${tr("Os épicos, marcos e specs de um projeto numa linha do tempo, com o que já foi feito e o que falta.")}
      actions=${data && data.projects.length > 1 && data.selected
        ? html`<${Select} label=${tr("Projeto")} value=${data.selected.id} options=${data.projects.map((p) => [p.id, p.name])} onPick=${pick} test="project-pick" />` : null}>
    <${ResourceView} resource=${{ ...res, data }}>${(d) => (d.selected ? html`<${Project} p=${d.selected} today=${d.today} tick=${tick} />`
      : html`<${Card} data-test="no-project"><h2>${tr("Nenhum projeto declarado")}</h2>
          <p>${tr("Um projeto liga épicos, features, marcos e specs.")} ${tr("Crie um com {command}.", { command: html`<code>cq specs project-set</code>` })}</p><//>`)}<//><//>`;
}
