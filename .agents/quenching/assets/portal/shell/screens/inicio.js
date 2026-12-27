// A tela "Início": os números de cada painel em cartões, com a fonte de cada um, a "Minha fila" (a caixa de entrada de
// todos os painéis numa lista só, com a ação primária de cada item) e o que o store registrou hoje. A ação é a escrita
// do painel dono, que continua passando pela política de papéis. O dado é o que o shell já serve em "/api/shell".
import {
  html, useResource, ResourceView, useState, Empty, api, Page, Card, Kpi, Tag, Select, ago, daysSince, clock, longDate,
  RoleNote, StateBadge, tr, trn, unreadPanels,
} from "/static/js/kit.js";

const WEEKDAY = [tr("Domingo"), tr("Segunda"), tr("Terça"), tr("Quarta"), tr("Quinta"), tr("Sexta"), tr("Sábado")];
const KIND = { approval: [tr("Aprovar"), "accent"], decision: [tr("Decidir"), "accent"], note: [tr("Notas"), "accent"], step: [tr("Etapa humana"), "neutral"] };
const STATE = { critical: [tr("Crítico"), "critical"], attention: [tr("Atenção"), "attention"], running: [tr("Em curso"), "neutral"] };
const FIRST = 8;

function Item({ item, readOnly, done }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // Recusada por ter mudado: a fila não mostra o texto, então a linha passa a levar à spec em vez de aprovar de novo.
  const [changed, setChanged] = useState(false);
  const action = item.action && item.action.write ? item.action : null;
  const [word, tone] = item.unread ? [tr("Não lido"), "neutral"] : KIND[item.kind] || STATE[item.state] || [tr("Ver"), "neutral"];
  const run = async () => {
    setBusy(true);
    setError("");
    try {
      await api(`/api/panels/${encodeURIComponent(item.panel)}/${encodeURIComponent(action.write)}`, { method: "POST", body: action.body || {} });
      done();
    } catch (e) {
      setError(e.message);
      if (e.status === 409 && action.write === "approve") setChanged(true);
    } finally {
      setBusy(false);
    }
  };
  const href = item.href || "#/" + item.panel;
  return html`<li data-item=${item.id} data-panel-of=${item.panel}>
    <${Tag} tone=${tone}>${word}<//>
    <div class="queue-text"><a href=${href}>${item.title}</a><span class="note">${item.text}</span></div>
    <span class="note">${ago(daysSince(item.since))}</span>
    ${changed ? html`<a class="btn btn-small btn-accent" data-test="item-read" href=${href}>${tr("Ler a spec")}</a>`
      : action ? html`<button type="button" class="btn btn-small btn-accent" data-test="item-action" disabled=${busy || readOnly}
      title=${readOnly ? tr("O portal está em modo só leitura.") : undefined} onClick=${run}>${action.label || action.write}</button>`
      : html`<a class="btn btn-small btn-accent" href=${href}>${item.kind === "decision" && !item.unread ? tr("Decidir") : tr("Ver")}</a>`}
    ${error ? html`<span class="action-error" role="alert" data-test="action-error">${tr("Não feito: {error}", { error })}</span>` : null}
  </li>`;
}

function Queue({ panels, items, readOnly, done }) {
  const lost = unreadPanels(panels).join(", ");
  const [panel, setPanel] = useState("");
  const [all, setAll] = useState(false);
  const titles = Object.fromEntries(panels.map((p) => [p.id, p.title]));
  const named = [...new Set(items.map((i) => i.panel))];
  const chosen = items.filter((i) => !panel || i.panel === panel);
  // o portal só lê o store, mas a escrita de uma extensão pode estar ligada: a que não está já veio sem ação
  const own = new Set(panels.filter((p) => p.extension).map((p) => p.id));
  // o que não se leu fica na fila, depois do que espera, e não entra em conta nenhuma
  const waiting = chosen.filter((i) => !i.unread);
  const shown = [...(all ? waiting : waiting.slice(0, FIRST)), ...chosen.filter((i) => i.unread)];
  const note = named.length > 1
    ? html`<${Select} label=${tr("Painel")} value=${panel} onPick=${setPanel} all=${tr("Todos")} options=${named.map((id) => [id, titles[id] || id])} test="filter-panel" />`
    : tr("ordenada por gravidade e idade");
  return html`<${Card} title=${tr("Minha fila")} note=${note} flush data-test="queue">
    ${!items.length ? html`<${Empty} text=${lost ? tr("Não foi lido: {panels}.", { panels: lost }) : tr("Nada espera por você.")} />`
      : html`<ul class="queue">${shown.map((i) => html`<${Item} key=${i.panel + "/" + i.id} item=${i} readOnly=${readOnly && !own.has(i.panel)} done=${done} />`)}</ul>`}
    ${!all && waiting.length > FIRST ? html`<button type="button" class="more" onClick=${() => setAll(true)}>${tr("Mostrar os {n}", { n: waiting.length })}</button>` : null}
  <//>`;
}

// O cartão de um painel: o shell desenha as linhas, e nada do painel é marcação. O estado vai em palavra, nunca só em cor.
function PanelCard({ card }) {
  return html`<${Card} title=${card.title} data-test="panel-card" data-panel-of=${card.panel}>
    ${card.unread ? html`<p class="notice notice-error">${tr("Não foi lido: {panels}.", { panels: card.unread })}</p>` : null}
    ${card.rows.length ? html`<ul class="card-rows">${card.rows.map((r, n) => html`<li key=${n}>
      <div>${r.href ? html`<a href=${r.href}>${r.text}</a>` : html`<span>${r.text}</span>`}<span class="note">${r.detail}</span></div>
      ${r.state === "ok" ? null : html`<${StateBadge} state=${r.state} />`}</li>`)}</ul>` : null}
    ${card.note ? html`<p class="note">${card.note}</p>` : null}
  <//>`;
}

function Today({ events }) {
  const today = longDate(new Date());
  const mine = events.filter((e) => longDate(new Date(e.at)) === today);
  const dot = { ok: "dot-ok", critical: "dot-critical", running: "dot-running" };
  return html`<${Card} title=${tr("Hoje")} data-test="today">${mine.length
    ? html`<ul class="events">${mine.map((e) => html`<li key=${e.at + e.title}><time datetime=${e.at}>${clock(e.at)}</time>
        <span class=${"dot " + (dot[e.state] || "")} aria-hidden="true"></span>
        <a href=${e.href}><strong>${e.title}</strong><span class="note">${e.text}</span></a></li>`)}</ul>`
    : html`<p class="muted">${tr("Nenhum registro do store hoje.")}</p>`}<//>`;
}

export default function Inicio({ tick }) {
  const shell = useResource("/api/shell", tick);
  const now = new Date();
  const hello = now.getHours() < 5 ? tr("Boa noite") : now.getHours() < 12 ? tr("Bom dia") : now.getHours() < 18 ? tr("Boa tarde") : tr("Boa noite");
  const waiting = shell.data ? shell.data.inbox.filter((i) => !i.unread).length : 0;
  const lost = shell.data ? unreadPanels(shell.data.panels).join(", ") : "";
  const said = [waiting ? trn("{n} item espera por você", "{n} itens esperam por você", waiting) : lost ? "" : tr("nada espera por você"),
    lost ? tr("não foi lido: {panels}", { panels: lost }) : ""].filter(Boolean).join(" · ");
  const lead = `${WEEKDAY[now.getDay()]}, ${longDate(now)}${shell.data ? " · " + said : ""}`;
  return html`<div class="home-screen" data-test="home"><${Page} crumbs=${[{ text: tr("Início") }]} title=${hello} lead=${lead}>
    <${ResourceView} resource=${shell}>${(data) => html`
      ${lost ? html`<p class="notice notice-error" data-test="numbers-missing">${tr("Faltam números de: {panels}.", { panels: lost })}</p>` : null}
      <div class="kpis kpis-large" data-test="cards">${[...data.panels].sort((a, b) => b.order - a.order)
        .flatMap((p) => (p.summary.metrics || []).map((m) => html`<${Kpi} key=${p.id + m.label} ...${m} />`))}</div>
      ${!data.read_only && data.inbox.some((i) => i.kind === "approval") ? html`<${RoleNote} data=${data} writes=${[["tarefas/approve", tr("aprovar")]]} />` : null}
      <div class="columns-2">
        <div class="wide"><${Queue} panels=${data.panels} items=${data.inbox} readOnly=${data.read_only} done=${shell.reload} /></div>
        <div class="narrow">${(data.cards || []).map((c) => html`<${PanelCard} key=${c.panel} card=${c} />`)}<${Today} events=${data.today || []} /></div>
      </div>`}<//>
  <//></div>`;
}
