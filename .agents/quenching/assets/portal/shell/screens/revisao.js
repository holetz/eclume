// A tela "Revisão": as notas, não lidas primeiro, e as specs sem lugar para ligar a um marco ou projeto de uma vez. O que
// é não lido e o que está aberto vêm dos verbos. Abrir não marca; "Marcar as mostradas" manda os ids que estão na tela.
import {
  html, useState, useEffect, useRef, useResource, ResourceView, Page, Card, Segmented, Select, SearchField, Empty,
  NoteItem, NoteReply, writeNote, useSelection, AGENT_WARNING, may, RoleNote, tr, trn,
} from "/static/js/kit.js";

const BASE = "/api/panels/revisao";
const PAGE = 50;
const SHOWS = [
  ["now", tr("Para ler"), (n) => n.unread || n.open],
  ["unread", tr("Não lidas"), (n) => n.unread],
  ["open", tr("Abertas"), (n) => n.open],
  ["all", tr("Todas"), () => true],
];
const PERIODS = [["7d", tr("7 dias")], ["30d", tr("30 dias")], ["90d", tr("90 dias")]];
const plain = (text) => String(text || "").toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");

// O dado anterior fica na tela enquanto um filtro novo carrega, e os campos não perdem o foco.
function useHeld(path, tick) {
  const res = useResource(path, tick);
  const [held, setHeld] = useState(null);
  if (res.data && res.data !== held) setHeld(res.data);
  return { ...res, data: res.data || (res.loading ? held : null) };
}

const reading = (reader) => (reader.single
  ? tr("Não há pessoas cadastradas: a leitura é compartilhada por todos.")
  : reader.known ? tr("Lendo como {name}.", { name: reader.name })
    : tr("Sua identidade do git não está em specs.people: nada pode ser marcado como lido."));

function Notes({ tick }) {
  const [filters, setFilters] = useState({ since: "", subject: "", author: "", milestone: "", project: "" });
  const [show, setShow] = useState("now");
  const [query, setQuery] = useState("");
  const [limit, setLimit] = useState(PAGE);
  const [notice, setNotice] = useState("");
  const [sent, setSent] = useState("");
  const [replying, setReplying] = useState(null);
  const [busy, setBusy] = useState(false);
  const [marked, setMarked] = useState("");
  // o botão fica desabilitado depois de marcar: o foco vai para o resultado, não para o `body`
  const result = useRef(null);
  useEffect(() => { if (marked && result.current) result.current.focus(); }, [marked]);
  const params = new URLSearchParams(Object.entries(filters).filter(([, v]) => v)).toString();
  const res = useHeld(`${BASE}/notes${params ? "?" + params : ""}`, tick);
  const set = (name) => (value) => { setFilters((old) => ({ ...old, [name]: value })); setLimit(PAGE); };
  return html`<${ResourceView} resource=${res}>${(d) => {
    const wanted = plain(query.trim());
    const found = d.notes.filter((n) => !wanted || plain([n.text, n.author, n.target.label, n.subject_word,
      ...n.refs.map((r) => r.label)].join(" ")).includes(wanted));
    const chosen = found.filter(SHOWS.find(([id]) => id === show)[2]);
    const shown = chosen.slice(0, limit);
    const marks = shown.filter((n) => n.unread).length;
    const markShown = async () => {
      setBusy(true);
      setNotice("");
      setMarked("");
      try {
        const done = await writeNote("read", { ids: shown.map((n) => n.id) });
        await res.reload();
        setMarked(trn("{n} nota marcada como lida.", "{n} notas marcadas como lidas.", done.marked.length));
      } catch (e) {
        setNotice(e.message);
      } finally {
        setBusy(false);
      }
    };
    const told = (message) => { setSent(message || ""); res.reload(); };
    const filtered = Object.values(filters).some(Boolean) || wanted;
    return html`
      <p class="note" data-test="reader">${reading(d.reader)}</p>
      ${d.writable ? html`<${RoleNote} data=${d} writes=${[["revisao/message", tr("responder notas")]]} />` : null}
      ${d.agent ? html`<p class="notice notice-error" role="status" data-test="agent">${AGENT_WARNING}</p>` : null}
      ${d.skipped ? html`<p class="notice" role="status">${trn("{n} linha do store não pôde ser lida e ficou de fora.", "{n} linhas do store não puderam ser lidas e ficaram de fora.", d.skipped)}</p>` : null}
      <div class="note-filters">
        <${Segmented} label=${tr("Mostrar")} test="show" value=${show} onPick=${(v) => { setShow(v); setLimit(PAGE); }}
          options=${SHOWS.map(([id, text, keep]) => [id, text, found.filter(keep).length])} />
        <${SearchField} label=${tr("Buscar nas notas")} value=${query} onInput=${(v) => { setQuery(v); setLimit(PAGE); }} test="search" />
      </div>
      <div class="note-filters">
        <${Select} label=${tr("Período")} value=${filters.since} all=${tr("Sempre")} options=${PERIODS} onPick=${set("since")} test="f-since" />
        <${Select} label=${tr("Assunto")} value=${filters.subject} all=${tr("Todos")} options=${d.subjects} onPick=${set("subject")} test="f-subject" />
        ${d.milestones.length ? html`<${Select} label=${tr("Marco")} value=${filters.milestone} all=${tr("Todos")} options=${d.milestones} onPick=${set("milestone")} test="f-milestone" />` : null}
        ${d.projects.length ? html`<${Select} label=${tr("Projeto")} value=${filters.project} all=${tr("Todos")} options=${d.projects} onPick=${set("project")} test="f-project" />` : null}
        ${d.authors.length ? html`<${Select} label=${tr("Autor")} value=${filters.author} all=${tr("Todos")} options=${d.authors} onPick=${set("author")} test="f-author" />` : null}
      </div>
      ${notice ? html`<p class="notice notice-error" role="alert">${notice}</p>` : null}
      ${marked ? html`<p class="notice notice-ok" role="status" tabindex="-1" ref=${result} data-test="marked">${marked}</p>` : null}
      ${sent ? html`<p class="notice notice-ok" role="status" data-test="sent">${tr("{sent} Suas respostas ficam em “Todas”.", { sent })}</p>` : null}
      <${Card} flush title=${trn("{n} nota", "{n} notas", chosen.length)} data-test="notes"
        note=${d.writable && d.reader.known ? html`<button type="button" class="btn btn-small" data-test="mark-shown" disabled=${busy || !marks}
          onClick=${markShown}>${tr("Marcar as mostradas como lidas")}</button>` : null}>
        ${chosen.length ? html`<ul class="note-list">${shown.map((n) => html`<${NoteItem} key=${n.id} note=${n} tick=${tick}
            replies=${may(d, "revisao/message")} writable=${d.writable} readable=${d.reader.known}
            onReply=${setReplying} onDone=${told} />`)}</ul>`
          : html`<${Empty} text=${!d.notes.length && !filtered ? tr("Ainda não há notas.") : tr("Nenhuma nota com esse filtro.")} />`}
        ${shown.length < chosen.length ? html`<button type="button" class="more" onClick=${() => setLimit(limit + PAGE)}>${tr("Mostrar mais ({n})", { n: chosen.length - shown.length })}</button>` : null}
      <//>
      <${NoteReply} note=${replying} agent=${d.agent} listed=${Boolean(replying && chosen.some((n) => n.id === replying.id))}
        onClose=${() => setReplying(null)} onDone=${told} />`;
  }}<//>`;
}

function Unplaced({ tick }) {
  const res = useHeld(`${BASE}/unplaced`, tick);
  const selection = useSelection(res.data ? res.data.limit : PAGE);
  const [milestone, setMilestone] = useState("");
  const [project, setProject] = useState("");
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState(null);
  return html`<${ResourceView} resource=${res}>${(d) => {
    const listed = new Set(d.specs.map((s) => s.id));
    // O que está selecionado e saiu da lista continua à vista, com o motivo.
    const rows = [...selection.ids.filter((id) => !listed.has(id)).map((id) => ({ id, title: selection.picked[id], gone: true })), ...d.specs];
    const conflicts = new Set(outcome && outcome.conflicts);
    const place = async (event) => {
      event.preventDefault();
      setBusy(true);
      setOutcome(null);
      try {
        const done = await writeNote("place", { specs: selection.ids, milestone, project });
        setOutcome({ ok: true, text: trn("{n} spec ligada.", "{n} specs ligadas.", done.placed.length) });
        selection.clear();
      } catch (e) {
        setOutcome({ ok: false, text: e.message, conflicts: (e.body && e.body.conflicts) || [] });
      }
      await res.reload();
      setBusy(false);
    };
    const placing = d.writable && may(d, "revisao/place");
    const use = (places) => {
      for (const p of places) (p.kind === "milestone" ? setMilestone : setProject)(p.id);
    };
    return html`
      ${outcome ? html`<p class=${"notice " + (outcome.ok ? "notice-ok" : "notice-error")} role=${outcome.ok ? "status" : "alert"}
        data-test="place-outcome">${outcome.text}</p>` : null}
      ${d.writable ? html`<${RoleNote} data=${d} writes=${[["revisao/place", tr("ligar specs a marco ou projeto")]]} />` : null}
      ${placing && rows.length ? html`<form class="card place-bar" onSubmit=${place} data-test="place-form">
        <span class="note" aria-live="polite">${trn("{n} selecionada (máximo {limit})", "{n} selecionadas (máximo {limit})", selection.count, { limit: d.limit })}</span>
        <${Select} label=${tr("Marco")} value=${milestone} all="—" options=${d.milestones} onPick=${setMilestone} test="place-milestone" />
        <${Select} label=${tr("Projeto")} value=${project} all="—" options=${d.projects} onPick=${setProject} test="place-project" />
        <button type="submit" class="btn primary" data-test="place" disabled=${busy || !selection.count || !(milestone || project)}>${tr("Ligar")}</button>
        <button type="button" class="btn btn-small" onClick=${() => selection.all(d.specs.map((s) => [s.id, s.title]))}>${tr("Selecionar todas")}</button>
        <button type="button" class="btn btn-small" onClick=${selection.clear} disabled=${!selection.count}>${tr("Limpar")}</button></form>` : null}
      <${Card} flush title=${trn("{n} spec sem lugar", "{n} specs sem lugar", d.specs.length)} data-test="unplaced">
        ${rows.length ? html`<ul class="note-list">${rows.map((s) => html`<li class=${"place-row" + (conflicts.has(s.id) ? " place-conflict" : "")} key=${s.id} data-spec=${s.id}>
          ${placing ? html`<input type="checkbox" id=${"pick-" + s.id} checked=${selection.has(s.id)}
            disabled=${!selection.has(s.id) && selection.full} onChange=${() => selection.toggle(s.id, s.title)} />` : null}
          <div class="place-text"><label for=${"pick-" + s.id}>#${s.id} · ${s.title}</label>
            <a class="note" href=${"#/tarefas/" + encodeURIComponent("spec:" + s.id)}>${tr("Abrir a spec")}</a>
            ${s.gone ? html`<span class="action-error">${tr("Não está mais sem lugar.")}</span>` : null}
            ${s.suggestion ? html`<span class="note">${tr("Sugestão da nota: {text}", { text: s.suggestion.text })}</span>` : null}</div>
          ${placing && s.suggestion && s.suggestion.places.length ? html`<button type="button" class="btn btn-small" onClick=${() => use(s.suggestion.places)}>
            ${tr("Usar {places}", { places: s.suggestion.places.map((p) => p.label).join(tr(" e ")) })}</button>` : null}</li>`)}</ul>`
          : html`<${Empty} text=${tr("Toda spec aberta tem marco, projeto ou prazo.")} />`}
      <//>`;
  }}<//>`;
}

export default function Revisao({ view, tick }) {
  const tab = view === "lugar" ? "lugar" : "notas";
  return html`<div data-test="revisao"><${Page} crumbs=${[{ text: tr("Specs") }, { text: tr("Revisão") }]} title=${tr("Revisão")}
      lead=${tr("As notas dos agentes e da equipe, e as specs que ainda não têm marco, projeto nem prazo.")}
      actions=${html`<${Segmented} label=${tr("Aba")} test="tabs" value=${tab} options=${[["notas", tr("Notas")], ["lugar", tr("Sem lugar")]]}
        onPick=${(v) => { location.hash = v === "lugar" ? "#/revisao/lugar" : "#/revisao"; }} />`}>
    ${tab === "lugar" ? html`<${Unplaced} tick=${tick} />` : html`<${Notes} tick=${tick} />`}
  <//></div>`;
}
