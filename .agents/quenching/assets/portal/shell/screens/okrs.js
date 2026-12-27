// A tela "OKRs": os objetivos, cada resultado-chave com o que as specs registraram, e os formulários que gravam. Vistas:
// "" (a lista) e "<id>" (um objetivo com a tabela de contribuições). Todo número é o que `cq specs okrs` respondeu: a
// tela não soma, não divide e não conta. Medido e estimado são sempre dois números e duas barras; o que não é contado
// aparece com o motivo, sempre em palavras.
import {
  html, useState, useEffect, api, useResource, ResourceView, Page, Card, Pill, Tag, StepPill, FormDialog, shortDate,
  formatNumber, understood, whyNoBar, may, RoleNote, tr, trn,
} from "/static/js/kit.js";

const BASE = "/api/panels/okrs";
const write = (name, body) => api(`${BASE}/${name}`, { method: "POST", body });
const href = (id) => "#/okrs/" + encodeURIComponent(id);
const specHref = (id) => "#/tarefas/" + encodeURIComponent("spec:" + id);

const BASIS = { measured: tr("medido"), estimated: tr("estimado") };
const STATUS = { planned: tr("prevista"), linked: tr("participa"), pending: tr("medição pendente"), valued: tr("com valor") };
const LEFT = {
  abandoned: tr("a spec foi abandonada"), noEvidence: tr("valor sem evidência"), outOfRange: tr("valor fora do limite ou sem número"),
  otherUnit: tr("unidade diferente da do resultado"),
};
const DIRECTION = { up: tr("aumentar"), down: tr("diminuir") };
const COMBINE = { sum: tr("soma das specs"), average: tr("média das specs"), latest: tr("o valor mais recente") };
const ROWS = 50;

const number = (value) => formatNumber(value) || "—";
const amount = (value, unit) => `${number(value)}${unit ? " " + unit : ""}`;
const period = (p) => (p && (p.start || p.end) ? tr("{start} a {end}", { start: p.start ? shortDate(p.start) : "…", end: p.end ? shortDate(p.end) : "…" }) : tr("sem período"));

function Bars({ result }) {
  const totals = result.totals;
  if (!totals) return null;
  const of = result.baseline === undefined && result.target === undefined ? tr("sem linha de base nem meta")
    : tr("linha de base {baseline} → meta {target}", { baseline: number(result.baseline), target: amount(result.target, result.unit) });
  return html`<div class="okr-bars">
    <p class="note">${of} · ${DIRECTION[result.direction] || "—"} · ${COMBINE[result.combine] || "—"}</p>
    ${["measured", "estimated"].map((basis) => {
      const share = totals.progress && totals.progress[basis];
      const text = totals[basis] === null || totals[basis] === undefined ? tr("nenhum valor {basis}", { basis: BASIS[basis] }) : `${BASIS[basis]}: ${amount(totals[basis], result.unit)}`;
      return html`<div class="okr-bar" data-basis=${basis} key=${basis}>
        <span class="okr-bar-text">${text}</span>
        ${share === null || share === undefined ? html`<span class="note">${totals[basis] === null || totals[basis] === undefined ? "" : tr("sem barra: {reason}", { reason: whyNoBar(result) })}</span>`
          : html`<span class="okr-track" role="img" aria-label=${tr("{basis}: {amount}, da linha de base até a meta", { basis: BASIS[basis], amount: amount(totals[basis], result.unit) })}>
              <span class=${"okr-fill okr-" + basis} style=${{ width: `${share * 100}%` }}></span></span>`}
      </div>`;
    })}</div>`;
}

// O que um resultado pede atenção: sem spec, medição pendente e o que ficou fora das contas.
function Warnings({ result }) {
  const totals = result.totals;
  if (!totals) return null;
  const rows = result.contributions || [];
  const left = rows.filter((r) => r.left);
  const none = !totals.specs.length;
  return html`${none ? html`<p class="notice okr-warn" data-test="kr-empty"><strong>${tr("Atenção")}</strong> <span>${totals.planned.length
      ? tr("Nenhuma spec contribui ainda: há só contribuições previstas.") : tr("Nenhuma spec contribui para este resultado.")}</span></p>` : null}
    ${totals.pending.length ? html`<p class="notice okr-warn" data-test="kr-pending"><strong>${tr("Medição pendente")}</strong>
      <span>${totals.pending.map((id) => html`<a key=${id} href=${specHref(id)}>#${id}</a> `)}</span></p>` : null}
    ${left.length ? html`<div class="notice okr-warn" data-test="kr-left"><strong>${tr("Fora das contas")}</strong>
      <ul>${left.map((r) => html`<li key=${r.spec}><a href=${specHref(r.spec)}>#${r.spec}</a>
        ${"value" in r ? ` ${amount(r.value, r.unit)}` : ""}: ${LEFT[r.left]}</li>`)}</ul></div>` : null}`;
}

function Participation({ result }) {
  const totals = result.totals;
  if (!totals) return null;
  const rows = (result.contributions || []).filter((r) => !r.left);
  return html`<div class="okr-share">
    <p>${trn("{n} spec participa", "{n} specs participam", totals.count)}${result.target ? " · " + trn("meta {n} spec", "meta {n} specs", result.target) : ""}</p>
    ${rows.length ? html`<ul class="okr-specs">${rows.slice(0, ROWS).map((r) => html`<li key=${r.spec}><a href=${specHref(r.spec)}>#${r.spec} ${r.title}</a>
      <${StepPill} step=${r.step} />${r.status === "planned" ? html`<${Tag} tone="outline">${tr("prevista")}<//>` : null}</li>`)}</ul>` : null}
    ${rows.length > ROWS ? html`<p class="note">${tr("Mostrando {shown} de {total}; o objetivo lista todas.", { shown: ROWS, total: rows.length })}</p>` : null}</div>`;
}

function Result({ result, detail }) {
  return html`<div class="okr-result" data-kr=${result.id}>
    <div class="okr-result-head"><h3 tabindex="-1">${result.name || result.id}</h3><${Tag} tone="outline">${result.kind === "measure" ? tr("medida") : tr("participação")}<//></div>
    ${result.kind === "measure" ? html`<${Bars} result=${result} />` : detail ? html`<p>${result.totals ? trn("{n} spec participa", "{n} specs participam", result.totals.count) : ""}${result.target ? " · " + trn("meta {n} spec", "meta {n} specs", result.target) : ""}</p>`
      : html`<${Participation} result=${result} />`}
    ${result.totals ? html`<${Warnings} result=${result} />` : html`<p class="note">${tr("Este store não guarda contribuições.")}</p>`}</div>`;
}

function Header({ item }) {
  return html`<span class="okr-facts">${item.state === "closed" ? html`<${Pill} tone="attention">${tr("Encerrado")}<//>` : html`<${Pill} tone="accent">${tr("Ativo")}<//>`}
    <span>${period(item.period)}</span><span>${item.ownerName ? tr("Dono: {name}", { name: item.ownerName }) : tr("sem dono")}</span></span>`;
}

// ---- formulários ------------------------------------------------------------------------------------------------

function objectiveFields(item, people) {
  const period = (item && item.period) || {};
  return [
    { name: "name", label: tr("Nome"), value: item && item.name },
    { name: "start", label: tr("Começa em"), type: "date", value: period.start, optional: true },
    { name: "end", label: tr("Termina em"), type: "date", value: period.end, optional: true },
    { name: "owner", label: tr("Dono"), value: item && item.owner, optional: true, ...(people.length ? { options: people.map((p) => [p.id, p.name]) } : {}) },
    { name: "state", label: tr("Situação"), value: (item && item.state) || "active", options: [["active", tr("Ativo")], ["closed", tr("Encerrado")]] },
    { name: "text", label: tr("Texto"), type: "textarea", value: item && item.text, optional: true },
    ...(item ? [{ name: "why", label: tr("Motivo da mudança"), optional: true }] : []),
  ];
}

// Um campo de número mostra, ao lado, como foi entendido.
const numeric = (field) => ({ ...field, hint: understood });
// O que mudou desde que o diálogo abriu: é só isso que se manda gravar.
const changed = (fields, values) => Object.fromEntries(fields.filter((f) => values[f.name] !== (f.value || "")).map((f) => [f.name, values[f.name]]));

function resultFields(kind, result) {
  const held = result || {};
  const text = (name) => formatNumber(held[name]);
  return [
    { name: "name", label: tr("Nome"), value: text("name") },
    { name: "when", label: tr("Quando uma spec conta"), type: "textarea", value: text("when") },
    ...(kind === "measure" ? [
      { name: "unit", label: tr("Unidade (ex.: min/mês)"), value: text("unit") },
      { name: "direction", label: tr("Direção"), value: text("direction"), options: Object.entries(DIRECTION) },
      { name: "combine", label: tr("Como juntar as specs"), value: text("combine"), options: Object.entries(COMBINE) },
      numeric({ name: "baseline", label: tr("Linha de base"), value: text("baseline"), optional: true }),
      numeric({ name: "target", label: tr("Meta"), value: text("target"), optional: true }),
      { name: "how", label: tr("Como medir"), type: "textarea", value: text("how"), optional: true },
    ] : [numeric({ name: "target", label: tr("Meta (número de specs)"), value: text("target"), optional: true })]),
  ];
}

function contributionFields(result, row) {
  const text = (name) => formatNumber(row[name]);
  const statuses = (result.kind === "measure" ? ["valued", "pending", "planned"] : ["linked", "planned"]).map((s) => [s, STATUS[s]]);
  return [
    { name: "status", label: tr("Situação"), value: row.status, options: statuses },
    ...(result.kind === "measure" ? [
      numeric({ name: "value", label: tr("Valor ({unit}), só com \"com valor\"", { unit: result.unit }), value: text("value"), optional: true }),
      { name: "basis", label: tr("Origem"), value: text("basis"), optional: true, options: Object.entries(BASIS) },
      { name: "evidence", label: tr("Evidência"), type: "textarea", value: text("evidence"), optional: true },
    ] : []),
    { name: "why", label: tr("O que é a parcela desta spec"), value: text("why") },
    { name: "motive", label: tr("Motivo da correção") },
  ];
}

// Uma escrita: `ask` diz qual diálogo está aberto. Uma corrida perdida (409) fecha o diálogo, recarrega e diz o que houve.
function useWrites(reload) {
  const [asking, setAsking] = useState(null);
  const [notice, setNotice] = useState("");
  const [landing, setLanding] = useState("");   // o resultado cujo título recebe o foco depois de uma retirada
  useEffect(() => {
    if (!landing || asking) return;
    const heading = document.querySelector(`[data-kr="${landing}"] h3`);
    if (heading) heading.focus();
    setLanding("");
  }, [landing, asking]);
  const run = async (name, body, land = "") => {
    try {
      await write(name, body);
      setNotice("");
    } catch (error) {
      if (error.status !== 409) throw error;
      setNotice(error.message);
    }
    setLanding(land);
    reload();
  };
  return { asking, setAsking, notice, run };
}

function Forms({ writes, people }) {
  const { asking, setAsking, run } = writes;
  if (!asking) return null;
  const close = () => setAsking(null);
  const { kind, item, result, row } = asking;
  if (kind === "objective") {
    const fields = objectiveFields(item, people);
    return html`<${FormDialog} title=${item ? tr("Editar objetivo") : tr("Novo objetivo")} action=${item ? tr("Gravar") : tr("Criar")} onClose=${close}
      fields=${fields} onSubmit=${(v) => run("objective", item ? { ...changed(fields, v), id: item.id, version: item.version } : { ...v, create: true })} />`;
  }
  if (kind === "result") {
    const krKind = result ? result.kind : asking.krKind;
    const fields = resultFields(krKind, result);
    return html`<${FormDialog} title=${result ? tr("Editar {name}", { name: result.name }) : krKind === "measure" ? tr("Novo resultado de medida") : tr("Novo resultado de participação")}
      action=${result ? tr("Gravar") : tr("Criar")} onClose=${close} fields=${fields}
      onSubmit=${(v) => run("result", result ? { ...changed(fields, v), objective: item.id, version: item.version, id: result.id }
        : { ...v, kind: krKind, objective: item.id, version: item.version, create: true })} />`;
  }
  const target = { spec: row.spec, objective: item.id, result: result.id, version: row.version };
  if (kind === "retire") {
    return html`<${FormDialog} title=${tr("Retirar a contribuição da #{spec}", { spec: row.spec })} action=${tr("Retirar")} onClose=${close}
      note=${tr("A contribuição sai das contas; o histórico da spec guarda o que havia e o motivo.")}
      fields=${[{ name: "motive", label: tr("Motivo") }]} onSubmit=${(v) => run("contribution", { ...target, ...v, remove: true }, result.id)} />`;
  }
  const fields = contributionFields(result, row);
  return html`<${FormDialog} title=${tr("Corrigir a contribuição da #{spec}", { spec: row.spec })} action=${tr("Gravar")} onClose=${close} fields=${fields}
    onSubmit=${(v) => {
      const delta = changed(fields, v);
      // A unidade só vai junto de um valor digitado agora: nada é convertido nem renomeado em silêncio.
      const unit = "value" in delta || delta.status === "valued" ? { unit: result.unit } : {};
      return run("contribution", { ...target, ...delta, ...unit });
    }} />`;
}

// ---- telas -------------------------------------------------------------------------------------------------------

function Alerts({ data, notice }) {
  return html`${notice ? html`<p class="notice notice-error" role="alert" data-test="conflict">${notice}</p>` : null}
    ${data.unreadable.length ? html`<p class="notice notice-error" role="alert" data-test="unreadable">${tr("Objetivo que não se lê no store: {list}. O arquivo não é um objeto JSON; rode {command}.",
        { list: data.unreadable.join(", "), command: html`<code>cq specs doctor</code>` })}</p>` : null}
    ${data.unreadableContributions.length ? html`<p class="notice notice-error" role="alert" data-test="unreadable-contributions"><span>${tr("O {file} destas specs não se lê, e o que elas registraram não está em nenhum total: {specs}",
        { file: html`<code>okr.json</code>`, specs: data.unreadableContributions.map((id) => html`<a key=${id} href=${specHref(id)}>#${id}</a> `) })}</span></p>` : null}
    ${data.storeRead ? html`<p class="notice notice-error" role="alert" data-test="store-read">${tr("Parte do store não pôde ser lida: o que aparece pode estar incompleto.")}</p>` : null}`;
}

function Intro({ data, writes }) {
  return html`<${Card} data-test="okrs-empty"><div class="okr-intro">
    <h2>${data.unreadable.length || data.storeRead ? tr("Nenhum objetivo pôde ser lido") : tr("Nenhum objetivo cadastrado")}</h2>
    <p>${tr("Um objetivo tem um período e resultados-chave. Cada resultado diz quando uma spec conta: uma {measure} (um número, numa unidade) ou uma {participation} (só o vínculo). Ao concluir a spec, o agente registra a contribuição, e aqui cada número leva às specs e à evidência.",
      { measure: html`<strong>${tr("medida")}</strong>`, participation: html`<strong>${tr("participação")}</strong>` })}</p>
    ${!data.writable ? html`<p class="note">${tr("O portal está só em leitura.")}</p>`
      : may(data, "okrs/objective") ? html`<p><button type="button" class="btn primary" onClick=${() => writes.setAsking({ kind: "objective" })}>${tr("Criar o primeiro objetivo")}</button></p>` : null}</div><//>`;
}

function List({ data, writes }) {
  if (!data.objectives.length) return html`<${Intro} data=${data} writes=${writes} />`;
  return html`${data.objectives.map((item) => html`<section class="card okr-objective" key=${item.id} data-objective=${item.id}>
    <header class="okr-head"><h2><a href=${href(item.id)}>${item.name || item.id}</a></h2><${Header} item=${item} /></header>
    ${item.keyResults.length ? item.keyResults.map((r) => html`<${Result} key=${r.id} result=${r} />`)
      : html`<p class="muted">${tr("Sem resultado-chave ainda.")}</p>`}</section>`)}`;
}

function Table({ item, result, data, writes }) {
  const [shown, setShown] = useState(ROWS);
  const rows = result.contributions || [];
  if (!rows.length) return null;
  let held = null;
  const fixes = data.writable && may(data, "okrs/contribution");
  return html`<div class="scroll-x" tabindex="0" role="group" aria-label=${tr("Contribuições de {name}", { name: result.name })}><table class="table okr-table">
    <thead><tr><th>${tr("Spec")}</th><th>${tr("Valor")}</th><th>${tr("Origem")}</th><th>${tr("Evidência e parcela")}</th><th>${tr("Data")}</th>${fixes ? html`<th><span class="sr-only">${tr("Ações")}</span></th>` : null}</tr></thead>
    <tbody>${rows.slice(0, shown).map((row) => {
      const epic = row.epic ? row.epic.id : "";
      const head = epic !== held;
      held = epic;
      return html`${head ? html`<tr class="okr-epic" key=${"e" + epic}><td colspan=${fixes ? 6 : 5}><strong>${row.epic ? tr("Épico · {title}", { title: row.epic.title }) : tr("Sem épico")}</strong></td></tr>` : null}
        <tr key=${row.spec} data-spec=${row.spec}>
          <td><a href=${specHref(row.spec)}>#${row.spec} ${row.title}</a><span class="sub"><${StepPill} step=${row.step} /></span></td>
          <td class="num">${"value" in row ? amount(row.value, row.unit) : "—"}</td>
          <td>${BASIS[row.basis] || STATUS[row.status] || row.status}${row.left ? html`<span class="sub"><${Pill} tone="attention" class="pill tone-attention wrap">${tr("Não contado: {reason}", { reason: LEFT[row.left] })}<//></span>` : null}</td>
          <td>${row.evidence ? html`<span>${row.evidence}</span>` : null}<span class="sub">${row.why}</span></td>
          <td class="num">${row.at ? shortDate(row.at) : "—"}<span class="sub">${row.by || ""}</span></td>
          ${fixes ? html`<td><span class="okr-actions">
            <button type="button" class="btn btn-small" aria-label=${tr("Corrigir a contribuição da #{spec}", { spec: row.spec })} onClick=${() => writes.setAsking({ kind: "correct", item, result, row })}>${tr("Corrigir")}</button>
            <button type="button" class="btn btn-small" aria-label=${tr("Retirar a contribuição da #{spec}", { spec: row.spec })} onClick=${() => writes.setAsking({ kind: "retire", item, result, row })}>${tr("Retirar")}</button></span></td>` : null}
        </tr>`;
    })}</tbody></table></div>
    ${rows.length > shown ? html`<button type="button" class="more" onClick=${() => setShown(shown + ROWS)}>${tr("Mostrar mais ({shown} de {n})", { shown: Math.min(shown, rows.length), n: rows.length })}</button>` : null}`;
}

function Detail({ item, data, writes }) {
  const add = (krKind) => writes.setAsking({ kind: "result", item, krKind });
  return html`
    <${Card}><${Header} item=${item} />${item.text ? html`<p class="okr-text">${item.text}</p>` : null}
      ${data.writable ? html`<div class="page-actions">
        ${may(data, "okrs/objective") ? html`<button type="button" class="btn" onClick=${() => writes.setAsking({ kind: "objective", item })}>${tr("Editar objetivo")}</button>` : null}
        ${may(data, "okrs/result") ? html`<button type="button" class="btn" onClick=${() => add("measure")}>${tr("Novo resultado de medida")}</button>
        <button type="button" class="btn" onClick=${() => add("participation")}>${tr("Novo resultado de participação")}</button>` : null}</div>` : null}<//>
    ${item.keyResults.length ? null : html`<${Card}><p class="muted">${tr("Sem resultado-chave ainda.")}</p><//>`}
    ${item.keyResults.map((result) => html`<section class="card okr-objective" key=${result.id}>
      <${Result} result=${result} detail />
      <p class="note"><strong>${tr("Quando conta:")}</strong> ${result.when}${result.how ? html` · <strong>${tr("Como medir:")}</strong> ${result.how}` : null}</p>
      <${Table} item=${item} result=${result} data=${data} writes=${writes} />
      ${data.writable && may(data, "okrs/result") ? html`<p><button type="button" class="btn btn-small" onClick=${() => writes.setAsking({ kind: "result", item, result })}>${tr("Editar este resultado")}</button></p>` : null}</section>`)}`;
}

export default function OkrsScreen({ view, tick }) {
  const res = useResource(`${BASE}/okrs`, tick);
  const writes = useWrites(res.reload);
  const data = res.data;
  const item = data && view ? data.objectives.find((o) => o.id === view) : null;
  const crumbs = [{ text: tr("Specs") }, { text: tr("OKRs"), href: "#/okrs" }, ...(view ? [{ text: (item && item.name) || view }] : [])];
  return html`<div class="page" data-test="okrs"><${Page} crumbs=${crumbs} title=${view ? (item && item.name) || view : tr("OKRs")}
      lead=${view ? null : tr("O que cada objetivo pede das specs e o que elas registraram. Medido e estimado nunca se somam.")}
      actions=${!view && data && data.writable && may(data, "okrs/objective") && data.objectives.length
        ? html`<button type="button" class="btn primary" onClick=${() => writes.setAsking({ kind: "objective" })}>${tr("Novo objetivo")}</button>` : null}>
    <${ResourceView} resource=${res}>${(d) => html`<${Alerts} data=${d} notice=${writes.notice} />
      ${d.writable ? html`<${RoleNote} data=${d} writes=${[["okrs/objective", view ? tr("editar o objetivo") : tr("criar objetivo")],
        ...(view ? [["okrs/result", tr("criar ou editar resultado")], ["okrs/contribution", tr("corrigir contribuição")]] : [])]} />` : null}
      ${!view ? html`<${List} data=${d} writes=${writes} />` : item ? html`<${Detail} item=${item} data=${d} writes=${writes} />`
        : html`<${Card}><p data-test="unknown-okr">${tr("Não há objetivo {id}.", { id: html`<code>${view}</code>` })} <a href="#/okrs">${tr("Ver todos")}</a></p><//>`}
      <${Forms} writes=${writes} people=${d.people} />`}<//><//></div>`;
}
