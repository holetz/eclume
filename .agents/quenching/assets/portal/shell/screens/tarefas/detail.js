// As vistas de uma spec e de Esperando, e as peças que o board e o épico dividem com elas: os links das vistas, o diálogo
// de confirmação, a linha de aviso e o auxiliar de escrita.
import {
  html, useState, useRef, useKeptFocus, api, useResource, ResourceView, NotRead, Page, Card, Pill, Tag, TypeTag,
  LevelTag, StepPill, Dialog, LEVEL_WORD, ago, shortDate, dayMonth, longDate, daysSince, NotesCard, Effort,
  minutesText, NO_BASIS, FormDialog, writeNote, useSendKey, UNSURE, may, RoleNote, tr, trn, formatNumber,
} from "/static/js/kit.js";
import { Markdown, inline, safeHref } from "/static/screens/tarefas/markdown.js";

const BASE = "/api/panels/tarefas";
export const read = (name, params = {}) => {
  const query = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== "" && v != null)).toString();
  return `${BASE}/${name}${query ? "?" + query : ""}`;
};
export const write = (name, body) => api(`${BASE}/${name}`, { method: "POST", body });
export const viewHref = (view) => "#/tarefas" + (view ? "/" + encodeURIComponent(view) : "");
export { Dialog, LEVEL_WORD };

// Uma linha dizendo o que aconteceu: "ok" ou "error" (um conflito é um erro com a própria mensagem), sempre em palavras.
export function Notice({ notice, onClose }) {
  if (!notice) return null;
  return html`<div class=${"notice notice-" + notice.kind} role=${notice.kind === "error" ? "alert" : "status"}
      data-test=${notice.test || "notice"}>
    <strong>${notice.kind === "error" ? tr("Não feito") : tr("Feito")}</strong> <span>${notice.text}</span>
    ${notice.href ? html`<a href=${notice.href}>${tr("Abrir")}</a>` : null}
    <button type="button" class="btn btn-small" onClick=${onClose} aria-label=${tr("Fechar aviso")}>×</button></div>`;
}

export function toNotice(error) {
  const conflict = error && error.status === 409;
  return { kind: "error", text: (error && error.message) || tr("A escrita falhou."), test: conflict ? "conflict" : "notice" };
}

// O aviso de uma spec criada. Um formulário reenviado pode responder sem o id, só com a frase do servidor (spec 3128).
export const madeNotice = (made) => (made.spec ? { kind: "ok", text: tr("Criada a #{spec}.", { spec: made.spec }), href: viewHref("spec:" + made.spec) }
  : { kind: "ok", text: made.message || tr("Criada.") });

// Uma contagem sobre um épico que não foi lido inteiro é um piso; um piso de zero não diz nada, então não se sabe.
export const floor = (n, partial) => (!partial ? n : n ? tr("ao menos {n}", { n }) : "?");
export const told = (one, many, unknown) => (n, partial) => (partial && !n ? tr(unknown) : trn(one, many, n, { n: floor(n, partial) }));

export function Confirm({ text, action, onConfirm, onClose }) {
  const [busy, setBusy] = useState(false);
  const go = async () => { setBusy(true); try { await onConfirm(); } finally { setBusy(false); onClose(); } };
  return html`<${Dialog} title=${tr("Confirmar")} onClose=${onClose} test="confirm">
    <p>${text}</p>
    <div class="dialog-actions">
      <button type="button" class="btn" onClick=${onClose} data-test="confirm-no">${tr("Cancelar")}</button>
      <button type="button" class="btn primary" onClick=${go} disabled=${busy} data-test="confirm-yes">${action}</button>
    </div><//>`;
}

// `wait` com uma nota é uma pergunta: o texto responde essa nota em vez de virar descoberta. A recusa fica no formulário,
// com o texto: `onDone` é só do sucesso, e `onStale` relê a tela quando o store mudou (409) sem fechar nada.
export function NoteForm({ spec, wait, label, prefix = "", action, onDone, onStale, onDraft }) {
  const note = wait && wait.note;
  const toSpec = prefix === "decision: ";
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState(null);
  const field = useRef(null);
  const once = useSendKey();
  useKeptFocus(field);
  const type = (value) => { setText(value); if (onDraft) onDraft(Boolean(value)); };
  const save = async (event) => {
    event.preventDefault();
    setBusy(true);
    setRefused(null);
    try {
      let said = tr("Descoberta registrada na #{spec}.", { spec });
      if (note) {
        const kind = ["spec", "milestone", "project"].find((k) => wait[k]);
        const sent = await once((body) => writeNote("message", body), { kind, id: wait[kind], subject: wait.subject, text, reply: note });
        said = sent.agent ? tr("Resposta gravada como nota de agente: nada foi encerrado.") : tr("Resposta gravada.");
      } else {
        // uma `decision: ` vai para a spec; o resto vira nota do PO, sobre uma decisão quando pede mudança
        await once((body) => write("note", body), { spec, text: prefix + text, ...(prefix && !toSpec ? { subject: "decision" } : {}) });
      }
      type("");
      onDone({ kind: "ok", text: said });
    } catch (error) {
      setRefused({ ...toNotice(error), ...(error && error.offline ? { text: UNSURE } : {}) });
      if (error && error.status === 409 && onStale) onStale();
    } finally {
      setBusy(false);
    }
  };
  return html`<form class="form" onSubmit=${save} data-test="note-form">
    <label>${label || (note ? tr("Resposta") : tr("Descoberta da #{spec}", { spec }))}<textarea rows="3" value=${text} ref=${field} onInput=${(e) => type(e.target.value)}
      data-test="note-text" maxlength=${note ? 600 : toSpec ? undefined : 600 - prefix.length} required></textarea></label>
    ${refused ? html`<p class="notice notice-error" role="alert" data-test=${refused.test}>${refused.text}</p>` : null}
    <div class="dialog-actions"><button type="submit" class="btn" disabled=${busy || !text.trim()} data-test="note-save">${action || (note ? tr("Responder") : tr("Registrar descoberta"))}</button></div></form>`;
}

// A descoberta na tela de uma spec aberta. Se ela é concluída com um texto pela metade, o texto fica até a pessoa resolver.
function NoteCard({ spec, onDone, onStale }) {
  const [draft, setDraft] = useState(false);
  const closed = spec.phase !== "plans";
  if (closed && !draft) return null;
  return html`<${Card}>${closed ? html`<p class="note" data-test="note-closed">${tr("Esta spec foi concluída enquanto você escrevia, e o texto pode não ser aceito aqui.")}</p>` : null}
    <${NoteForm} spec=${spec.id} onDone=${onDone} onStale=${onStale} onDraft=${setDraft} /><//>`;
}

const approveText = (spec, title) => tr("Aprovar a #{spec} \"{title}\"? O store registra a sua aprovação.", { spec, title });

// Uma linha de `## Tasks` que a gramática não lê (spec 2563) não conta como tarefa: a tela a mostra, nunca a esconde.
export function Malformed({ lines }) {
  if (!lines || !lines.length) return null;
  return html`<div class="notice notice-error" data-test="malformed"><p>${tr("Linhas que não são lidas como task:")}</p>
    <ul>${lines.map((m) => html`<li><code>${tr("linha {line}: {text}", { line: m.line, text: m.text })}</code></li>`)}</ul></div>`;
}

const HEADING = {
  Problem: tr("Problema"), Proposal: tr("Proposta"), "Out of Scope": tr("Fora do escopo"), Impact: tr("Impacto"), Validation: tr("Critérios de aceite"),
  Design: tr("Desenho"), "Alternatives Considered": tr("Alternativas consideradas"), "Open Decisions": tr("Decisões em aberto"), Risks: tr("Riscos"),
  Handoff: tr("Passagem"), Execution: tr("Execução@@section"), Outcome: tr("Resultado"),
};
// As seções de cada aba; uma seção que nenhuma aba nomeia cai em "Desenho".
const TAB_SECTIONS = { impact: ["Impact"], proof: ["Validation", "Outcome", "Handoff", "Execution"] };
const OVERVIEW = ["Problem", "Proposal", "Tasks"];
const FIRST_TASKS = 8;
const FIRST_FINDINGS = 6;

// O motivo de uma parte da spec não ter sido lida, ou nada.
const unreadOf = (spec, heading) => (spec.unread || {})[heading];
// As decisões vêm de duas seções: com uma delas sem ler, a lista não está inteira.
const unreadNotes = (spec) => unreadOf(spec, "Discoveries") || unreadOf(spec, "Design");

function Sections({ spec, sections, empty, retry }) {
  const filled = sections.filter((s) => s.body || unreadOf(spec, s.heading));
  if (!filled.length) return html`<${Card}><p class="muted">${empty}</p><//>`;
  return filled.map((s) => html`<${Card} title=${HEADING[s.heading] || s.heading} key=${s.heading} data-heading=${s.heading}>${unreadOf(spec, s.heading)
    ? html`<${NotRead} reason=${unreadOf(spec, s.heading)} retry=${retry} />` : html`<${Markdown} text=${s.body} level=${3} />`}<//>`);
}

// O que falta escrever: primeiro o que falta para a spec ficar pronta, depois o resto. Numa concluída nada mais se escreve.
function unwrittenLine(s) {
  const names = (list) => list.map((m) => HEADING[m] || m).join(", ");
  const rest = s.phase === "plans" ? s.sections.filter((x) => (x.state === "absent" || x.state === "empty") && !s.missing.includes(x.heading))
    .map((x) => x.heading) : [];
  if (!s.missing.length) return rest.length ? tr("Por escrever: {rest}", { rest: names(rest) }) : "";
  return rest.length ? tr("Faltam {missing}. Também por escrever: {rest}", { missing: names(s.missing), rest: names(rest) })
    : tr("Faltam {missing}", { missing: names(s.missing) });
}

const taskWord = (task, running) => (task.checked ? [tr("Feito"), "ok"] : task.blocked ? [tr("Bloqueada"), "critical"] : running ? [tr("Em curso"), "accent"] : [tr("A fazer"), "neutral"]);

function Tasks({ spec: s, limit, more, retry }) {
  if (unreadOf(s, "Tasks")) return html`<${Card} title=${tr("Tasks")} data-test="tasks-list"><${NotRead} reason=${unreadOf(s, "Tasks")} retry=${retry} /><//>`;
  const done = s.tasks.filter((t) => t.checked).length;
  const next = s.lane === "build" ? s.tasks.findIndex((t) => !t.checked && !t.blocked) : -1;
  // O resumo mostra uma janela em volta da próxima aberta, com duas antes dela quando há.
  const open = s.tasks.findIndex((t) => !t.checked && !t.blocked);
  const at = open >= 0 ? open : s.tasks.findIndex((t) => !t.checked);
  const from = limit ? Math.max(0, Math.min((at >= 0 ? at : s.tasks.length) - 2, s.tasks.length - limit)) : 0;
  const shown = limit ? s.tasks.slice(from, from + limit) : s.tasks;
  const after = s.tasks.length - from - shown.length;
  const left = [from ? trn("{n} task antes", "{n} tasks antes", from) : "", after ? trn("{n} task depois", "{n} tasks depois", after) : ""].filter(Boolean).join(" · ");
  return html`<${Card} title=${s.tasks.length ? tr("Tasks · {done} de {n}", { done, n: s.tasks.length }) : tr("Tasks")} data-test="tasks-list">
    ${s.tasks.length ? html`<ul class="rows">${shown.map((t, i) => {
      const [word, tone] = taskWord(t, from + i === next);
      return html`<li><${Tag} tone=${tone}>${word}<//><span class="grow">${inline(t.text)}</span>${
        t.checked && t.commit ? html`<code data-test="task-commit" title=${tr("Commit desta task")}>${t.commit.slice(0, 7)}</code>` : null}</li>`;
    })}</ul>` : html`<p class="muted">${tr("Nenhuma task ainda.")}</p>`}
    ${shown.length < s.tasks.length ? html`<p class="sub-head"><span class="note" data-test="tasks-left">${left} · </span><button type="button" class="link-btn" onClick=${more}>${tr("Ver as {n} tasks", { n: s.tasks.length })}</button></p>` : null}
    <${Malformed} lines=${s.malformedTasks} /><//>`;
}

function Links({ title, items, none }) {
  return html`<div><h3>${title}</h3>${items.length ? html`<ul class="rows">${items.map((d) => html`<li><code>${d.id}</code>
    <a href=${viewHref("spec:" + d.id)}>${d.title || tr("Sem título")}</a>${d.lane ? html`<${StepPill} step=${d.lane} />` : null}</li>`)}</ul>`
    : html`<p class="note">${none}</p>`}</div>`;
}

// Quantos achados do registro, abertos, foram vistos nesta spec, e o comando que os lista; um store sem registro não diz nada.
function OpenFindings({ findings }) {
  if (!findings) return null;
  return html`<p class="note" data-test="open-findings">${findings.open === undefined ? tr("Achados em aberto: não lidos")
    : tr("Achados em aberto: {n}", { n: floor(findings.open, Boolean(findings.unreadable)) })} · <code>${findings.list}</code></p>`;
}

function Findings({ spec, limit, retry }) {
  if (unreadNotes(spec)) return html`<${NotRead} reason=${unreadNotes(spec)} retry=${retry} />`;
  const all = [...spec.decisions.map((text) => ["decision", text]), ...spec.discoveries.map((text) => ["discovery", text])];
  if (!all.length) return html`<p class="muted">${tr("Nenhuma registrada.")}</p>`;
  return all.slice(0, limit || all.length).map(([kind, text]) => html`<div class="finding" data-test=${kind}><strong>${kind === "decision" ? tr("Decisão") : tr("Descoberta")}</strong> · ${inline(text)}</div>`);
}

// As etapas humanas da spec: o que ela espera de uma pessoa e, das concluídas, quem concluiu e o que saiu dali.
const STEP = { proposed: [tr("Proposta@@step"), "neutral"], open: [tr("Em aberto"), "accent"], done: [tr("Concluída"), "ok"], dropped: [tr("Dispensada"), "neutral"] };
function Steps({ items }) {
  if (!items.length) return null;
  return html`<div data-test="spec-steps"><h3>${tr("Etapas humanas")}</h3><ul class="rows">${items.map((s) => html`<li key=${s.id}><${Tag} tone=${STEP[s.state][1]}>${STEP[s.state][0]}<//>
    <span class="grow">${s.name}<span class="note"> · ${s.result ? `${s.by || tr("sem autor")}, ${shortDate(s.day)}: ${s.result}`
      : `${s.owner || tr("sem responsável")}, ${s.due ? shortDate(s.due) : tr("sem data")}`}</span></span></li>`)}</ul></div>`;
}

// Os marcos que a spec atende (por que, e a situação de cada um), de quem depende e quem espera por ela.
function Marcos({ spec, onLink }) {
  const free = spec.all_milestones.filter((m) => !spec.milestones.some((s) => s.id === m.id));
  return html`<${Card} class="card" data-test="spec-marcos">
    <header class="card-head"><h2>${tr("Marcos e dependências")}</h2>
      ${spec.writable && may(spec, "tarefas/milestone-link") && spec.phase === "plans" && free.length ? html`<button type="button" class="btn btn-small" onClick=${onLink}>${tr("Ligar a um marco")}</button>` : null}</header>
    ${spec.milestones.length ? html`<div class="spec-marcos">${spec.milestones.map((m) => html`<div class="spec-marco" key=${m.id}>
      <span class="marco-head"><strong>${m.name}</strong><strong class="num">${dayMonth(m.due)}</strong></span>
      <span class="muted">${m.why}</span>
      ${m.situation ? html`<span class=${"tone-text tone-" + m.situation.tone}>${m.situation.word.toLowerCase()}${m.forecast && m.forecast.chance !== null ? tr(" · {chance}% de chance na data", { chance: m.forecast.chance }) : ""}</span>` : null}</div>`)}</div>`
      : html`<p class="note">${tr("Não atende a nenhum marco.")}</p>`}
    <${Steps} items=${spec.steps} />
    <div class="split"><${Links} title=${tr("Depende de")} items=${spec.depends_on} none=${tr("Não depende de outra spec.")} />
      <${Links} title=${tr("Quem espera por esta")} items=${spec.dependents} none=${tr("Nenhuma spec espera por esta.")} /></div><//>`;
}

function LinkForm({ spec, onDone, onClose }) {
  const [milestone, setMilestone] = useState("");
  const free = spec.all_milestones.filter((m) => !spec.milestones.some((s) => s.id === m.id));
  const save = async (event) => {
    event.preventDefault();
    try {
      await write("milestone-link", { spec: spec.id, milestone });
      onDone({ kind: "ok", text: tr("#{id} ligada ao marco.", { id: spec.id }) });
    } catch (error) {
      onDone(toNotice(error));
    }
  };
  return html`<${Dialog} title=${tr("Ligar a um marco")} onClose=${onClose} test="link-marco"><form class="form" onSubmit=${save}>
    <label>${tr("Marco")}<select value=${milestone} onChange=${(e) => setMilestone(e.target.value)} required><option value="">${tr("Escolha…")}</option>
      ${free.map((m) => html`<option value=${m.id}>${m.name}</option>`)}</select></label>
    <div class="dialog-actions"><button type="button" class="btn" onClick=${onClose}>${tr("Cancelar")}</button><button type="submit" class="btn primary" disabled=${!milestone}>${tr("Ligar")}</button></div></form><//>`;
}

const OKR_WORD = { planned: tr("prevista"), linked: tr("participa"), pending: tr("medição pendente"), valued: tr("com valor") };
const OKR_BASIS = { measured: tr("medido"), estimated: tr("estimado") };
const OKR_LEFT = { abandoned: tr("spec abandonada"), noEvidence: tr("sem evidência"), outOfRange: tr("fora do limite ou sem número"), otherUnit: tr("outra unidade") };

function Okrs({ spec }) {
  if (!spec.okrs.length) return null;
  return html`<${Card} title=${tr("Contribui para os OKRs")} data-test="spec-okrs"><ul class="okr-list">${spec.okrs.map((r) => html`<li key=${r.objective + "/" + r.kr}>
    <a href=${"#/okrs/" + encodeURIComponent(r.objective)}>${r.objectiveName}: ${r.resultName}</a>
    <span class="sub">${"value" in r ? `${formatNumber(r.value)} ${r.unit || ""} ${OKR_BASIS[r.basis] || ""}` : OKR_WORD[r.status] || r.status}${r.left ? tr(" · não contado: {reason}", { reason: OKR_LEFT[r.left] }) : ""}</span></li>`)}</ul><//>`;
}

// ---- esforço ---------------------------------------------------------------------------------------------------

const PART = { decide: tr("decidir"), review: tr("revisar"), act: tr("agir fora") };

function fixedLine(side, names) {
  const who = side.by === "human-in-context" ? tr("uma pessoa, na conversa") : names[side.by] || side.by || tr("autor não registrado");
  const by = side.origin !== "agent" ? tr("fixado por {who}", { who: side.by === "human" ? tr("uma pessoa") : who })
    : side.by && side.by !== "agent" ? tr("fixado por um agente ({who})", { who }) : tr("fixado por um agente");
  return `${side.date ? tr("{by} em {date}", { by, date: shortDate(side.date) }) : by}${side.why ? `: ${side.why}` : ""}`;
}

const rangeLine = (label, r) => trn("{label}: p50 {p50} · p85 {p85} min, {n} spec medida ({method})", "{label}: p50 {p50} · p85 {p85} min, {n} specs medidas ({method})", r.samples,
  { label, p50: r.p50, p85: r.p85, method: [tr("método {name}", { name: r.method }), r.group && r.group.complexity ? tr("complexidade {level}", { level: r.group.complexity }) : "",
    r.group && r.group.tasks ? tr("{n} tasks", { n: r.group.tasks }) : ""].filter(Boolean).join(", ") });

// Os dois lados do cartão. Numa spec concluída o agente é o tempo medido contra a faixa de antes; a faixa de hoje, que
// já conhece o resultado, não aparece. Numa abandonada só vale o que alguém fixou.
export function effortSides(data, dropped) {
  const { agent, human } = data.effort;
  const names = data.names || {};
  const pinned = agent.origin === "human" || agent.origin === "agent";
  const unbased = agent.basis === "none" ? tr("fixado sem base de comparação no histórico") : "";
  let left;
  if (data.concluded) {
    const { measured, before, times } = data.concluded;
    left = {
      minutes: measured, kind: tr("medido"),
      lines: [
        measured === null ? tr("esta spec não guarda o tempo medido") : "",
        before && before.p50 !== null ? rangeLine(tr("estimado antes, com o que estava concluído até {date}", { date: shortDate(before.asOf) }), before)
          : before ? tr("sem comparação: em {date}, quando a spec foi escrita, o store não tinha base", { date: shortDate(before.asOf) })
            : tr("sem comparação: o store não diz quando a spec foi escrita"),
        times !== null ? tr("levou {times}x o p50 previsto", { times: formatNumber(times) }) : "",
        pinned ? tr("valor {time} {fixed}; fora da comparação", { time: minutesText(agent.minutes), fixed: fixedLine(agent, names) }) : "",
      ],
      warnings: before && before.warnings,
    };
  } else {
    const history = !dropped && agent.p50 !== null && agent.p50 !== undefined;
    const minutes = dropped && !pinned ? null : agent.minutes;
    left = {
      minutes, kind: pinned ? tr("fixado") : tr("estimado"),
      lines: [
        pinned ? fixedLine(agent, names) : "",
        history ? rangeLine(pinned ? tr("o histórico estima") : tr("estimado pelo histórico"), agent) : "",
        !pinned && !history && !dropped ? (agent.samples ? trn("nada fixado, e o histórico não tem base ({n} spec medida)", "nada fixado, e o histórico não tem base ({n} specs medidas)", agent.samples)
          : tr("nada fixado, e o histórico não tem base")) : "",
        unbased,
      ],
      warnings: history ? agent.warnings : [],
    };
  }
  const automatic = human.origin === "default";
  const shown = automatic && dropped && !data.concluded ? null : human.total;
  const parts = Object.entries(PART).map(([key, word]) => `${word} ${human[key] === null ? "?" : human[key]}`).join(" · ");
  return {
    agent: left,
    human: {
      minutes: shown, kind: automatic ? tr("teto automático") : tr("registrado"),
      lines: human.origin === null || shown === null ? [tr("nenhuma atenção registrada")]
        : [tr("{parts} (minutos, teto de cada faixa)", { parts }),
          automatic ? tr("padrão pelo número de tasks: ninguém informou, e não se soma numa fila") : fixedLine(human, names),
          data.concluded ? tr("a atenção não é medida: não há real para comparar") : ""],
    },
  };
}

function PinDialog({ spec, version, bands, onClose, onDone, onStale, agentRun }) {
  const options = bands.map((b) => [String(b), tr("{n} min", { n: b })]);
  const fields = [
    { name: "agent", label: tr("Agente, em minutos"), type: "number", optional: true },
    { name: "decide", label: tr("Você: decidir"), options, optional: true },
    { name: "review", label: tr("Você: revisar"), options, optional: true },
    { name: "act", label: tr("Você: agir fora do sistema"), options, optional: true },
    { name: "why", label: tr("Motivo") },
  ];
  return html`<${FormDialog} title=${tr("Fixar o esforço da #{spec}", { spec })} action=${tr("Fixar")} fields=${fields} onClose=${onClose}
    note=${tr("Preencha o que quer fixar. A primeira atenção sua pede as três partes (0 é um valor). O motivo fica gravado na spec, sem e-mail.") + (agentRun ? tr(" Este portal roda dentro de um agente: o valor é gravado como do agente e não substitui o que uma pessoa fixou.") : "")}
    onSubmit=${async (values) => {
      try { await write("effort", { spec, version, ...values }); } catch (e) { if (e.status === 409) onStale(); throw e; }
      onDone();
    }} />`;
}

function EffortCard({ spec, tick }) {
  const [pinning, setPinning] = useState(null);   // a versão que o cartão mostrava ao abrir o diálogo
  const res = useResource(read("effort", { id: spec.id }), tick);
  const done = () => res.reload();
  return html`<${Card} class="card" data-test="spec-effort">
    <header class="card-head"><h2>${tr("Esforço")}</h2>
      ${res.data && res.data.writable && may(res.data, "tarefas/effort") && spec.phase === "plans" ? html`<button type="button" class="btn btn-small" data-test="effort-pin" onClick=${() => setPinning(res.data.version)}>${tr("Fixar valor")}</button>` : null}</header>
    <${ResourceView} resource=${res}>${(d) => html`
      <${Effort} ...${effortSides(d, spec.lane === "dropped")} />
      <p class="note sub-head">${tr("Os dois não se somam.")}</p>
      ${pinning ? html`<${PinDialog} spec=${spec.id} version=${pinning} bands=${d.bands} agentRun=${d.agent_run} onClose=${() => setPinning(null)}
        onDone=${done} onStale=${done} />` : null}`}<//><//>`;
}

function Overview({ spec, onDone, onStale, open, onLink, tick }) {
  const body = (heading) => (spec.sections.find((s) => s.heading === heading) || {}).body;
  const text = (heading) => (unreadOf(spec, heading) ? html`<${NotRead} reason=${unreadOf(spec, heading)} retry=${onStale} />`
    : body(heading) ? html`<${Markdown} text=${body(heading)} level=${3} />` : null);
  const claim = spec.claimed;
  return html`<div class="columns-2">
    <div class="wide stack">
      <${Card} title=${tr("Problema e resultado esperado")}>
        ${text("Problem") || html`<p class="muted">${tr("O problema ainda não foi escrito.")}</p>`}
        ${text("Proposal") ? html`<h3 class="sub-head">${tr("Resultado esperado")}</h3>${text("Proposal")}` : null}
        ${text("Validation") ? html`<h3 class="sub-head">${tr("Critérios de aceite")}</h3>${text("Validation")}` : null}<//>
      <${Marcos} spec=${spec} onLink=${onLink} />
      <${Okrs} spec=${spec} />
      <${Tasks} spec=${spec} limit=${FIRST_TASKS} more=${() => open("tasks")} retry=${onStale} />
      <${NotesCard} kind="spec" id=${spec.id} tick=${tick} />
    </div>
    <aside class="narrow stack">
      <${EffortCard} spec=${spec} tick=${tick} />
      ${claim ? html`<${Card} title=${tr("Sessão do agente")} note=${html`<${Pill} tone="accent">${tr("Ativa")}<//>`}><p data-test="claimed">${tr("Reservada por {who}.", { who: html`<strong>${claim}</strong>` })}</p><//>` : null}
      <${Card} title=${tr("Decisões e descobertas")} data-test="findings"><${Findings} spec=${spec} limit=${FIRST_FINDINGS} retry=${onStale} />
        <${OpenFindings} findings=${spec.findings} />
        ${spec.decisions.length + spec.discoveries.length > FIRST_FINDINGS ? html`<p class="sub-head"><button type="button" class="link-btn" onClick=${() => open("decisions")}>${tr("Ver todas")}</button></p>` : null}<//>
      <${Card}><div class="numbers">
        <div><span>${tr("Idade")}</span><strong>${spec.age_days === null ? "—" : tr("{n} d", { n: spec.age_days })}</strong></div>
        <div><span>${tr("Tasks")}</span><strong>${unreadOf(spec, "Tasks") ? "—" : `${spec.tasks.filter((t) => t.checked).length}/${spec.tasks.length}`}</strong></div>
        <div><span>${tr("Decisões")}</span><strong>${unreadNotes(spec) ? "—" : spec.decisions.length}</strong></div>
        ${spec.commits ? html`<div><span>${tr("Commits")}</span><strong>${spec.commits}</strong></div>` : null}
        <div><span>${tr("Complexidade")}</span><strong>${spec.complexity || "—"}</strong></div></div><//>
      ${spec.writable && may(spec, "tarefas/note") ? html`<${NoteCard} spec=${spec} onDone=${onDone} onStale=${onStale} />` : null}
      <code class="command" data-test="view-cli">${spec.cli}</code>
    </aside></div>`;
}

const RECORD = {
  priority: tr("Prioridade"), refined: tr("Refinada"), approved: tr("Aprovada"), branch: tr("Branch"), pr: tr("Pull request"), reviewed: tr("Revisada"), merge: tr("Merge"),
  run: tr("Rodada"), swept: tr("Varredura"), released: tr("Publicada"), outcome: tr("Resultado"), buildCost: tr("Custo da construção"),
};

function History({ records }) {
  const rows = Object.entries(records).map(([name, value]) => {
    const fields = value && typeof value === "object" ? Object.entries(value).filter(([k, v]) => k !== "date" && v !== null && v !== "") : [["", value]];
    return { name, date: (value && value.date) || "", text: fields.map(([k, v]) => `${k ? k + ": " : ""}${typeof v === "object" ? JSON.stringify(v) : v}`).join(" · ") };
  }).sort((a, b) => (a.date || "9999").localeCompare(b.date || "9999"));
  return html`<${Card} title=${tr("Histórico")} note=${tr("os registros que o store guarda desta spec")} flush>
    ${rows.length ? html`<div class="scroll-x"><table class="table" data-test="records"><thead><tr><th>${tr("Data")}</th><th>${tr("Registro")}</th><th>${tr("Conteúdo")}</th></tr></thead>
      <tbody>${rows.map((r) => html`<tr><td class="num">${shortDate(r.date) || "—"}</td><td><strong>${RECORD[r.name] || r.name}</strong></td><td>${r.text || "—"}</td></tr>`)}</tbody></table></div>`
      : html`<p class="lane-empty">${tr("Nenhum registro ainda.")}</p>`}<//>`;
}

// A escrita que o `NoteForm` faz: a resposta quando o que espera é uma nota, senão a descoberta.
const noteWrite = (wait) => (wait && wait.note ? "revisao/message" : "tarefas/note");

// Os botões que a tela de uma spec teria, para dizer quais o papel não permite.
function specWrites(s) {
  const open = s.phase === "plans";
  return [
    ...(s.waiting && s.waiting.kind === "approval" ? [["tarefas/approve", tr("aprovar")]] : []),
    ...(s.waiting ? [[noteWrite(s.waiting), s.waiting.kind === "approval" ? tr("pedir mudança") : tr("registrar a decisão")]] : []),
    ...(open ? [["tarefas/note", tr("registrar descoberta")], ["tarefas/effort", tr("fixar o esforço")]] : []),
    ...(open && s.all_milestones.some((m) => !s.milestones.some((x) => x.id === m.id)) ? [["tarefas/milestone-link", tr("ligar a um marco")]] : []),
  ];
}

function Decision({ spec, onApprove, onNote }) {
  if (!spec.waiting) return null;
  const approval = spec.waiting.kind === "approval";
  return html`<section class="decision" data-test="decision"><div class="decision-text"><div class="kicker">${tr("Espera a sua decisão")}</div>
      <strong>${approval ? tr("Aprovar o desenho e liberar a execução?") : tr("O que destrava esta spec?")}</strong>
      <p>${approval ? (unreadOf(spec, "Tasks") ? tr("O desenho está completo. A aprovação fica registrada no store.")
        : trn("O desenho está completo, com {n} task. A aprovação fica registrada no store.", "O desenho está completo, com {n} tasks. A aprovação fica registrada no store.", spec.tasks.length)) : spec.waiting.note ? tr("Há uma {reason}", { reason: spec.waiting.reason }) : tr("A spec está {reason}.", { reason: spec.waiting.reason })}</p>
      ${approval && spec.approve_how && may(spec, "tarefas/approve") ? html`<p data-test="approve-how">${inline(spec.approve_how)}</p>` : null}</div>
    ${spec.writable ? html`<div class="page-actions">
      ${approval && spec.can_approve && may(spec, "tarefas/approve") ? html`<button type="button" class="btn primary" data-test="approve" onClick=${onApprove}>${tr("Aprovar")}</button>` : null}
      ${may(spec, noteWrite(spec.waiting)) ? html`<button type="button" class=${"btn" + (approval ? "" : " primary")} data-test="ask-change" onClick=${onNote}>${approval ? tr("Pedir mudança") : tr("Registrar a decisão")}</button>` : null}</div>` : null}
  </section>`;
}

function Trail({ steps }) {
  const word = { done: tr("feita"), current: tr("atual"), todo: tr("por vir") };
  return html`<ol class="trail" data-test="trail" aria-label=${tr("Etapas")}>${steps.map((s) => html`<li class=${"step-" + s.state} data-step=${s.step}
    aria-current=${s.state === "current" ? "step" : undefined}><strong>${s.title}<span class="sr-only"> (${word[s.state]})</span></strong>
    <span>${/^\d{4}-/.test(s.note) ? shortDate(s.note) : s.note || "—"}</span></li>`)}</ol>`;
}

// ---- uma spec --------------------------------------------------------------------------------------------------

// As abas pelo padrão do WAI-ARIA: setas, Home e End escolhem e levam o foco; só a escolhida fica na ordem do Tab.
function TabBar({ tabs, current, onPick }) {
  const keys = (event) => {
    const buttons = event.currentTarget.children;
    const at = Array.prototype.indexOf.call(buttons, event.target);
    const to = { ArrowRight: (at + 1) % tabs.length, ArrowLeft: (at - 1 + tabs.length) % tabs.length, Home: 0, End: tabs.length - 1 }[event.key];
    if (to === undefined || event.altKey || event.ctrlKey || event.metaKey) return;
    event.preventDefault();
    onPick(tabs[to][0]);
    buttons[to].focus();
  };
  return html`<div class="tabs" role="tablist" aria-label=${tr("Seções da spec")} onKeyDown=${keys}>${tabs.map(([key, label]) => html`<button type="button" role="tab" id=${"tab-" + key}
    aria-selected=${current === key} aria-controls="tab-panel" data-tab=${key} tabindex=${current === key ? 0 : -1} onClick=${() => onPick(key)}>${label}</button>`)}</div>`;
}

export function SpecView({ id, tick }) {
  const [notice, setNotice] = useState(null);
  const [asking, setAsking] = useState("");
  const [shown, setShown] = useState(null);   // a versão do que a pessoa tinha na tela ao clicar em "Aprovar"
  const [wait, setWait] = useState(null);     // o que a spec esperava ao abrir a nota: uma releitura não muda a que ela responde
  const [tab, setTab] = useState("overview");
  const spec = useResource(read("spec", { id }), tick);
  const done = (n) => { setNotice(n); setAsking(""); spec.reload(); };
  const s = spec.data;
  const crumbs = [{ text: tr("Specs") }, s && s.epic ? { text: tr("Portfólio"), href: "#/portfolio" } : { text: tr("Board"), href: viewHref("board") },
    ...(s && s.epic ? [{ text: s.epic.title, href: viewHref("epic:" + s.epic.id) }] : []),
    ...((s && s.feature_titles) || []).slice(0, 1).map((f) => ({ text: f.title, href: viewHref("spec:" + f.id) })),
    { text: `${(s && LEVEL_WORD[s.level]) || tr("Spec")} ${id}` }];
  const approve = async () => {
    try { await write("approve", { spec: id, version: shown }); done({ kind: "ok", text: tr("#{id} aprovada.", { id }) }); } catch (e) { done(toNotice(e)); }
  };
  return html`<div class="page" data-test="spec-view"><${Page} crumbs=${crumbs}>
    <${ResourceView} resource=${spec}>${() => {
      const named = [...OVERVIEW, ...Object.values(TAB_SECTIONS).flat()];
      const of = (key) => s.sections.filter((x) => (key === "design" ? !named.includes(x.heading) : TAB_SECTIONS[key].includes(x.heading)));
      const tabs = [["overview", tr("Visão geral")], ["tasks", tr("Tasks ({n})", { n: unreadOf(s, "Tasks") ? "?" : s.tasks.length })], ["impact", tr("Impacto")], ["design", tr("Desenho")],
        ["decisions", tr("Decisões ({n})", { n: unreadNotes(s) ? "?" : s.decisions.length + s.discoveries.length })], ["proof", tr("Evidências")], ["history", tr("Histórico")]];
      return html`
      <${Card} class="card spec-head">
        <div class="badges"><${Tag} tone="dark" data-test="spec-level">${(LEVEL_WORD[s.level] || tr("Spec")).toUpperCase()}<//><${TypeTag} id=${s.type_id} name=${s.type} />${s.tags.map((t) => html`<${Tag} tone="outline">${t}<//>`)}<code class="muted">${s.id}</code>
          <${StepPill} step=${s.waiting && s.waiting.kind === "decision" && !s.waiting.note ? "blocked" : s.lane} prefix=${tr("Etapa · ")} />
          ${s.epic ? html`<${Pill} class="pill tone-neutral wrap">${tr("Épico · {title}", { title: s.epic.title })}<//>` : null}
          ${(s.feature_titles || []).map((f) => html`<${Pill} class="pill tone-neutral wrap">${tr("Feature · {title}", { title: f.title })}<//>`)}
          ${s.loose ? html`<${Pill} data-test="loose">${s.loose}<//>` : null}
          ${s.rank ? html`<${Pill}>${tr("Prioridade {rank} de {open}", { rank: s.rank, open: s.open })}<//>` : null}</div>
        <h1 data-test="spec-title">${s.title}</h1>
        <div class="spec-facts">
          ${s.team ? html`<span>${tr("Time {name}", { name: html`<strong>${s.team}</strong>` })}</span>` : null}
          <span>${tr("Responsável {name}", { name: html`<strong>${s.assignee || tr("ninguém")}</strong>` })}</span>
          ${s.links.branch ? html`<span>${tr("Ramo {name}", { name: html`<code data-test="branch">${s.links.branch}</code>` })}</span>` : null}
          ${s.links.pr ? html`<span>${"PR "}<a href=${safeHref(s.links.pr)} target="_blank" rel="noopener noreferrer" data-test="pr-link">#${s.links.pr_number || tr("aberto")}</a></span>` : null}
          <span>${tr("Criada {age}", { age: ago(s.age_days) })}</span>
          ${s.planned ? html`<span data-test="planned">${tr("Previsão {date}", { date: html`<strong>${longDate(new Date(s.planned + "T12:00:00"))}</strong>` })}</span>` : null}
          ${s.due ? html`<span data-test="due">${tr("Prazo que vale {date}", { date: html`<strong>${longDate(new Date(s.due + "T12:00:00"))}</strong>` })}${s.due_via === "milestone" ? tr(", do marco mais próximo") : ""}</span>` : null}
          ${unwrittenLine(s) ? html`<span data-test="unwritten">${unwrittenLine(s)}</span>` : null}
        </div>
        <${Trail} steps=${s.trail} /><//>
      <${Decision} spec=${s} onApprove=${() => { setShown(s.version); setAsking("approve"); }} onNote=${() => { setWait(s.waiting); setAsking("note"); }} />
      ${s.writable ? html`<${RoleNote} data=${s} writes=${specWrites(s)} />` : null}
      <${Notice} notice=${notice} onClose=${() => setNotice(null)} />
      <${TabBar} tabs=${tabs} current=${tab} onPick=${setTab} />
      <div class="stack" role="tabpanel" id="tab-panel" aria-labelledby=${"tab-" + tab}>
        ${tab === "overview" ? html`<${Overview} spec=${s} onDone=${done} onStale=${spec.reload} open=${setTab} onLink=${() => setAsking("link")} tick=${tick} />` : null}
        ${tab === "tasks" ? html`<${Tasks} spec=${s} retry=${spec.reload} />` : null}
        ${tab === "impact" ? html`<${Sections} spec=${s} retry=${spec.reload} sections=${of("impact")} empty=${tr("O impacto ainda não foi escrito.")} />` : null}
        ${tab === "design" ? html`<${Sections} spec=${s} retry=${spec.reload} sections=${of("design")} empty=${tr("O desenho ainda não foi escrito.")} />` : null}
        ${tab === "decisions" ? html`<${Card} title=${tr("Decisões e descobertas")}><${Findings} spec=${s} retry=${spec.reload} /><${OpenFindings} findings=${s.findings} /><//>` : null}
        ${tab === "proof" ? html`<${Sections} spec=${s} retry=${spec.reload} sections=${of("proof")} empty=${tr("Nenhuma evidência registrada ainda.")} />` : null}
        ${tab === "history" ? html`<${History} records=${s.records} />` : null}
      </div>
      ${asking === "link" ? html`<${LinkForm} spec=${s} onDone=${done} onClose=${() => setAsking("")} />` : null}
      ${asking === "approve" ? html`<${Confirm} text=${approveText(s.id, s.title)} action=${tr("Aprovar")} onClose=${() => setAsking("")} onConfirm=${approve} />` : null}
      ${asking === "note" ? html`<${Dialog} title=${wait.kind === "approval" ? tr("Pedir mudança") : tr("Registrar a decisão")} onClose=${() => setAsking("")} test="ask-note">
        ${s.waiting && s.waiting.kind === wait.kind && s.waiting.note === wait.note ? null
          : html`<p class="note" data-test="note-moved">${tr("O que esta spec espera mudou enquanto você escrevia: confira antes de registrar.")}</p>`}
        <${NoteForm} spec=${s.id} wait=${wait} action=${tr("Registrar")} onDone=${done} onStale=${spec.reload} label=${wait.kind === "approval" ? tr("O que precisa mudar antes de aprovar") : tr("O que foi decidido")}
          prefix=${wait.kind === "approval" ? tr("mudança pedida: ") : "decision: "} /><//>` : null}`;
    }}<//><//></div>`;
}

// ---- Esperando -------------------------------------------------------------------------------------------------

// A atenção de um grupo: os minutos registrados das specs listadas, cada spec uma vez; sem nenhum, "sem base".
const askedText = (g) => [trn("{n} spec", "{n} specs", g.specs), tr("atenção registrada: {time}", { time: minutesText(g.minutes) }),
  g.noBasis ? tr("sem base em {n}", { n: g.noBasis }) : ""].filter(Boolean).join(" · ");

// Os grupos da fila com a linha que tem uma nota aberta: ela fica onde estava quando o item sai da fila (resolvido em outro
// lugar) ou passa a outra pessoa, para a releitura não levar o texto.
function withNoted(groups, noting) {
  if (!noting) return groups;
  const { person, name, id, at } = noting;
  const own = groups.find((g) => (g.person || "-") === person);
  if (!own) return [...groups, { person: person === "-" ? "" : person, name, ids: [id], kept: true }];
  return own.ids.includes(id) ? groups : groups.map((g) => (g === own ? { ...g, ids: [...g.ids.slice(0, at), id, ...g.ids.slice(at)] } : g));
}

export function DecideView({ tick }) {
  const [notice, setNotice] = useState(null);
  const [asking, setAsking] = useState(null);
  const [noting, setNoting] = useState(null);   // a nota aberta: o item, e a pessoa e o lugar da linha dele
  // Recusadas por terem mudado: a fila não mostra o texto, então a linha passa a levar à spec em vez de aprovar.
  const [changed, setChanged] = useState([]);
  const decide = useResource(read("decide"), tick);
  const done = (n) => { setNotice(n); setNoting(null); decide.reload(); };
  const approve = async () => {
    try { await write("approve", { spec: asking.spec, version: asking.version }); done({ kind: "ok", text: tr("#{id} aprovada.", { id: asking.spec }) }); } catch (e) {
      if (e.status === 409) setChanged((was) => [...was, asking.spec]);
      done({ ...toNotice(e), ...(e.status === 409 ? { href: asking.href } : {}) });
    }
  };
  // Um item que espera duas pessoas aparece nas duas: a nota aberta é a daquele grupo.
  const row = (d, item, group) => {
    const open = Boolean(noting && noting.id === item.id && noting.person === (group.person || "-"));
    return html`<li data-spec=${item.spec} data-kind=${item.kind} key=${item.id}>
      <${Tag} tone=${item.kind === "approval" ? "accent" : item.kind === "step" ? "neutral" : "critical"}>${item.kind === "approval" ? tr("Aprovar") : item.kind === "step" ? tr("Etapa humana") : tr("Decidir")}<//>
      <div class="queue-text"><a href=${item.href}>${item.title}</a><span class="note" data-test=${item.gone ? "decide-gone" : undefined}>${item.where} · ${item.gone ? tr("saiu da fila enquanto você escrevia") : item.reason}</span></div>
      ${item.spec ? html`<span class="note" data-test="minutes">${tr("atenção: {minutes}", { minutes: minutesText(item.minutes) })}</span>` : null}
      <span class="note">${ago(daysSince(item.since))}</span>
      ${d.writable && item.actions.includes("note") && (may(d, noteWrite(item)) || may(d, "tarefas/approve")) ? html`<span class="page-actions">
        ${may(d, noteWrite(item)) ? html`<button type="button" class="btn btn-small" data-test="decide-note" aria-expanded=${open} onClick=${() => setNoting(open ? null : { id: item.id, item, at: group.ids.indexOf(item.id), person: group.person || "-", name: group.name })}>${item.note ? tr("Nota") : tr("Descoberta")}</button>` : null}
        ${d.can_approve && may(d, "tarefas/approve") && item.actions.includes("approve") && !item.gone ? changed.includes(item.spec)
          ? html`<a class="btn btn-small btn-accent" data-test="decide-read" href=${item.href}>${tr("Ler a spec")}</a>`
          : html`<button type="button" class="btn btn-small btn-accent" data-test="decide-approve"
          onClick=${() => setAsking(item)}>${tr("Aprovar")}</button>` : null}</span>` : null}
      ${open ? html`<div class="queue-note"><${NoteForm} spec=${item.spec} wait=${item} onDone=${done} onStale=${decide.reload} /></div>` : null}
    </li>`;
  };
  return html`<${Page} crumbs=${[{ text: tr("Specs") }, { text: tr("Board"), href: viewHref("board") }, { text: tr("Esperando") }]} title=${tr("Esperando")}
      lead=${tr("O que espera por uma pessoa: specs prontas sem aprovação, bloqueadas, perguntas sem resposta e etapas humanas em aberto, com os minutos de atenção registrados.")}>
    <${Notice} notice=${notice} onClose=${() => setNotice(null)} />
    <${ResourceView} resource=${decide} isEmpty=${(d) => !d.items.length && !noting} empty=${tr("Nada espera uma decisão.")}>${(d) => {
      const byId = Object.fromEntries(d.items.map((item) => [item.id, item]));
      const item = (id) => byId[id] || { ...noting.item, gone: true };
      const all = { ...d.groups[0], person: "", name: tr("Tudo o que espera"), ids: d.items.map((i) => i.id), kept: !d.groups.length };
      const groups = withNoted(d.people ? d.groups : [all], noting);
      const asks = [...(d.items.some((i) => i.kind === "approval") ? [["tarefas/approve", tr("aprovar")]] : []),
        ...d.items.filter((i) => i.actions.includes("note")).map((i) => [noteWrite(i), i.note ? tr("responder notas") : tr("registrar descoberta")])];
      return html`${d.writable ? html`<${RoleNote} data=${d} writes=${asks} />` : null}${d.approve_how && may(d, "tarefas/approve") && d.items.some((i) => i.kind === "approval") ? html`<div class="notice" data-test="approve-how"><p>${inline(d.approve_how)}</p></div>` : null}${groups.map((g) => html`<${Card} flush title=${g.name} note=${g.kept ? "" : askedText(g)} key=${g.person || "-"} data-test="decide-view" data-person=${d.people ? g.person || "" : undefined}>
          <ul class="queue">${g.ids.map((id) => row(d, item(id), g))}</ul><//>`)}
      ${asking ? html`<${Confirm} text=${approveText(asking.spec, asking.title)} action=${tr("Aprovar")} onClose=${() => setAsking(null)} onConfirm=${approve} />` : null}`;
    }}<//><//>`;
}
