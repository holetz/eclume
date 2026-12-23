// Vocabulário de estados do eclume: os nomes em pt-BR que web, desktop e celular mostram para a
// gravação no aparelho, a gravação no servidor, as etapas do processamento e os motivos de uma etapa
// pulada. Fonte única em web/src/lib/vocabulario.js, copiada byte a byte para
// desktop/ui/js/vocabulario.js e mobile/ui/src/app/vocabulario.js (um teste em cada cliente confere).
// Módulo ES puro, sem import nem sintaxe TS: o desktop o carrega sem bundler.

/** @typedef {'neutral' | 'progress' | 'success' | 'danger' | 'warning'} Tom */

/**
 * A gravação no aparelho (desktop e celular), antes e durante o envio. "Na fila" não mora aqui: é
 * só a espera pela transcrição no servidor.
 * @type {Record<'recording' | 'pending' | 'uploading' | 'uploaded' | 'interrupted' | 'failed', { rotulo: string, tom: Tom }>}
 */
export const ESTADOS_APARELHO = {
  recording: { rotulo: 'Gravando', tom: 'progress' },
  pending: { rotulo: 'Aguardando envio', tom: 'neutral' },
  uploading: { rotulo: 'Enviando', tom: 'progress' },
  uploaded: { rotulo: 'Enviada', tom: 'success' },
  interrupted: { rotulo: 'Interrompida', tom: 'warning' },
  failed: { rotulo: 'Falhou o envio', tom: 'danger' },
}

/**
 * A gravação no servidor. "Em andamento" cede o rótulo à etapa corrente (`ETAPAS[...].andamento`);
 * "Cancelada" é a gravação `failed` cujo job terminou `cancelled`; "Aguardando locutores" é a etapa
 * `speakers` em `waiting`, à espera de o dono nomear os locutores (`Recording.awaiting`).
 * @type {Record<'na_fila' | 'em_andamento' | 'aguardando_locutores' | 'pronta' | 'falhou' | 'cancelada', { rotulo: string, tom: Tom }>}
 */
export const ESTADOS_SERVIDOR = {
  na_fila: { rotulo: 'Na fila', tom: 'progress' },
  em_andamento: { rotulo: 'Em andamento', tom: 'progress' },
  aguardando_locutores: { rotulo: 'Aguardando locutores', tom: 'warning' },
  pronta: { rotulo: 'Pronta', tom: 'success' },
  falhou: { rotulo: 'Falhou', tom: 'danger' },
  cancelada: { rotulo: 'Cancelada', tom: 'neutral' },
}

/**
 * As sete etapas, na ordem do servidor (`STEPS` em pipeline.py): o nome e o rótulo enquanto anda.
 * @type {Array<{ etapa: 'received' | 'preprocessing' | 'transcription' | 'speakers' | 'agenda_type' | 'fields' | 'summary', nome: string, andamento: string }>}
 */
export const ETAPAS = [
  { etapa: 'received', nome: 'Áudio recebido', andamento: 'Enviando' },
  { etapa: 'preprocessing', nome: 'Pré-processamento', andamento: 'Pré-processando' },
  { etapa: 'transcription', nome: 'Transcrição', andamento: 'Transcrevendo' },
  { etapa: 'speakers', nome: 'Locutores', andamento: 'Conferindo locutores' },
  { etapa: 'agenda_type', nome: 'Tipo de agenda', andamento: 'Detectando o tipo' },
  { etapa: 'fields', nome: 'Campos', andamento: 'Preenchendo campos' },
  { etapa: 'summary', nome: 'Resumo', andamento: 'Resumindo' },
]

/**
 * O estado de uma etapa em palavra, para ser lido sem a cor da barra. `waiting` é só da etapa
 * `speakers`: parada à espera de o dono nomear os locutores.
 * @type {Record<'pending' | 'active' | 'done' | 'skipped' | 'failed' | 'waiting', string>}
 */
export const ESTADOS_ETAPA = {
  pending: 'esperando',
  active: 'em andamento',
  done: 'concluída',
  skipped: 'pulada',
  failed: 'falhou',
  waiting: 'aguardando você',
}

/**
 * O texto de cada código de motivo (`reason`) que o servidor grava numa etapa pulada ou em espera. Código novo no
 * servidor exige texto aqui (um teste confere); código desconhecido aparece cru na tela.
 * @type {Record<string, string>}
 */
export const MOTIVOS = {
  no_provider: 'nenhum agente configurado; fale com quem administra',
  no_auto_fields: 'nenhum campo com preenchimento automático',
  no_types: 'só o tipo padrão está cadastrado: ficou ele',
  set_by_user: 'o tipo foi escolhido por você',
  no_agenda_type: 'a gravação não tem tipo de agenda',
  before_pipeline: 'gravação anterior ao processamento automático',
  worker_without_preprocess: 'o processador desta gravação não faz pré-processamento',
  summary_deleted: 'o resumo foi excluído',
  cancelled: 'a transcrição foi cancelada',
  unnamed_speakers: 'há locutores sem pessoa; nomeie todos para seguir com o tipo, os campos e o resumo',
  continued_by_user: 'você seguiu sem nomear todos os locutores',
  naming_not_required: 'a conta deixou de exigir os nomes dos locutores',
}

/**
 * O texto do motivo, ou o próprio código quando ainda não há texto.
 * @param {string} codigo
 * @returns {string}
 */
export function motivo(codigo) {
  return MOTIVOS[codigo] ?? codigo
}

/**
 * O nome da etapa, ou o próprio código quando a etapa é nova.
 * @param {string} etapa
 * @returns {string}
 */
export function nomeDaEtapa(etapa) {
  return ETAPAS.find((item) => item.etapa === etapa)?.nome ?? etapa
}

/** @param {number} n */
function doisDigitos(n) {
  return String(n).padStart(2, '0')
}

/**
 * O horário de um instante RFC 3339: "14:02" no mesmo dia, "02/10 às 14:02" em outro.
 * @param {string} instante
 * @param {Date} agora
 * @returns {string}
 */
function horario(instante, agora) {
  const data = new Date(instante)
  const hora = `${doisDigitos(data.getHours())}:${doisDigitos(data.getMinutes())}`
  if (data.toDateString() === agora.toDateString()) return hora
  return `${doisDigitos(data.getDate())}/${doisDigitos(data.getMonth() + 1)} às ${hora}`
}

/**
 * Quanto falta até um instante, em palavras: "menos de 1 min", "cerca de 12 min", "cerca de 1 h 20 min".
 * @param {string} instante
 * @param {Date} agora
 * @returns {string}
 */
function prazo(instante, agora) {
  const minutos = Math.round((new Date(instante).getTime() - agora.getTime()) / 60000)
  if (minutos < 1) return 'menos de 1 min'
  if (minutos < 60) return `cerca de ${minutos} min`
  const resto = minutos % 60
  return `cerca de ${Math.floor(minutos / 60)} h${resto ? ` ${resto} min` : ''}`
}

/**
 * A frase da espera de uma gravação na fila de transcrição (`Job.queue`), a mesma nos três
 * clientes; `null` sem espera. A previsão de início vem sempre rotulada como estimativa. O jogo na
 * máquina que transcreve vem antes do processador fora do ar: ele reinicia quando o jogo começa.
 * @param {{ reason: string, ahead?: number | null, account_ahead?: number | null, estimated_start_at?: string | null, resumes_at?: string | null, processor?: { online: boolean, offline_since?: string | null, hold?: { resumes_at: string | null } | null } } | null | undefined} fila
 * @param {Date} [agora]
 * @returns {string | null}
 */
export function fraseDaEspera(fila, agora = new Date()) {
  if (!fila) return null
  const processador = fila.processor
  if (processador?.hold) {
    const volta = processador.hold.resumes_at
    return volta
      ? `O jogo na máquina que transcreve terminou; sua gravação está guardada e a fila volta às ${horario(volta, agora)}.`
      : 'A máquina que transcreve está sendo usada por um jogo; sua gravação está guardada e a fila volta poucos minutos depois que ele terminar.'
  }
  if (processador && !processador.online) {
    const desde = processador.offline_since ? ` desde ${horario(processador.offline_since, agora)}` : ''
    return `O processador está fora do ar${desde}; sua gravação está guardada e entra quando ele voltar.`
  }
  if (fila.reason === 'account_turn') {
    const antes = fila.account_ahead ?? 0
    if (antes === 0) return 'Na vez da sua conta: é a próxima gravação sua a entrar na fila.'
    return antes === 1 ? 'Atrás de 1 gravação sua que chegou antes.' : `Atrás de ${antes} gravações suas que chegaram antes.`
  }
  if (fila.reason === 'quota_window') {
    const quando = fila.resumes_at ? `às ${horario(fila.resumes_at, agora)}` : 'quando a janela liberar'
    return `Seus minutos de transcrição das últimas 24 h acabaram; a gravação entra ${quando}.`
  }
  const partes = []
  if (fila.ahead != null) partes.push(`${fila.ahead + 1}ª na fila`)
  if (fila.estimated_start_at) partes.push(`começa em ${prazo(fila.estimated_start_at, agora)} (estimativa)`)
  return partes.length > 0 ? partes.join(' · ') : 'Aguardando a vez na fila de transcrição.'
}
