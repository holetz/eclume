import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import ptBR from '../../i18n/pt-BR/help'
import { fixtures } from '../../test/fixtures'
import { mockFetch } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'
import { loadLocale, setLocale } from '../../i18n'
import { articlesByTopic, helpCatalog, TOPIC_KEYS } from './catalog'

// The help pages and the `en` catalog too: their first load would count in the first `findBy`.
beforeAll(() => Promise.all([preloadRoute('/pessoas', '/ajuda', '/ajuda/x'), loadLocale('en')]))

const ptTopics = ptBR.topic

afterEach(async () => {
  vi.unstubAllGlobals()
  await setLocale('pt-BR')
})

function openHelp(path: string) {
  mockFetch({ 'GET /api/v1/me': () => fixtures.me() })
  return renderApp(path)
}

function openHelpIn(locale: 'en' | 'pt-BR', path: string) {
  const me = fixtures.me()
  mockFetch({ 'GET /api/v1/me': () => ({ ...me, user: { ...me.user, locale } }) })
  return renderApp(path)
}

describe('help center', () => {
  it('reads its chrome in English when the account chose English', async () => {
    const me = fixtures.me()
    mockFetch({ 'GET /api/v1/me': () => ({ ...me, user: { ...me.user, locale: 'en' } }) })
    renderApp('/ajuda')
    expect(await screen.findByRole('heading', { level: 1, name: 'Help center' })).toBeInTheDocument()
    const card = screen.getByRole('region', { name: 'First steps' })
    expect(within(card).getByText('Start')).toBeInTheDocument()
    expect(within(card).getAllByRole('link')[3]).toHaveTextContent(`All ${articlesByTopic(helpCatalog('en'), 'comecar').length} articles →`)
    expect(screen.getByRole('region', { name: 'Frequently asked questions' })).toBeInTheDocument()
    expect(screen.getByRole('searchbox', { name: 'Search the help' })).toHaveAttribute('placeholder', 'Search articles and terms')
  })

  it('shows the six topics with three articles, the total and the frequently asked questions', async () => {
    openHelp('/ajuda')
    expect(await screen.findByRole('heading', { level: 1, name: 'Central de ajuda' })).toBeInTheDocument()
    for (const key of TOPIC_KEYS) {
      const topic = { key, ...ptTopics[key] }
      const card = screen.getByRole('region', { name: topic.title })
      expect(within(card).getByText(topic.kicker)).toBeInTheDocument()
      const links = within(card).getAllByRole('link')
      const total = articlesByTopic(helpCatalog('pt-BR'), topic.key).length
      expect(links).toHaveLength(4)
      expect(links[3]).toHaveTextContent(`Todos os ${total} artigos →`)
      expect(links[3]).toHaveAttribute('href', `/ajuda?topico=${topic.key}`)
    }
    const faq = screen.getByRole('region', { name: 'Perguntas frequentes' })
    const details = faq.querySelectorAll('details')
    expect(details).toHaveLength(6)
    expect(details[0]).toHaveAttribute('open')
    expect(details[1]).not.toHaveAttribute('open')
    expect(within(faq).getByText('Quem vê minhas gravações?')).toBeInTheDocument()
    expect(screen.getByText('Ainda com dúvida? Fale com quem administra este servidor.')).toBeInTheDocument()
    // The center is wired into navigation.
    // The center lives in the header help menu; the sidebar highlights nothing.
    const nav = screen.getByRole('navigation', { name: 'Principal' })
    expect(within(nav).queryByRole('link', { current: 'page' })).not.toBeInTheDocument()
  })

  it('lists a whole topic via ?topico=', async () => {
    openHelp('/ajuda?topico=organizar')
    const list = await screen.findByRole('list', { name: 'Campos, regras e tipos de agenda' })
    expect(within(list).getAllByRole('listitem')).toHaveLength(articlesByTopic(helpCatalog('pt-BR'), 'organizar').length)
    expect(screen.getByRole('link', { name: '← Todos os tópicos' })).toHaveAttribute('href', '/ajuda')
  })

  it('searches without accents, keeps the query in ?q= and marks the term in the snippet', async () => {
    openHelp('/ajuda')
    const search = await screen.findByRole('searchbox', { name: 'Buscar na ajuda' })
    await userEvent.type(search, 'impressao de voz')
    const results = await screen.findByRole('list', { name: 'Resultados da busca' })
    expect(within(results).getAllByRole('link')[0]).toHaveTextContent(/voz/i)
    expect(within(results).getByRole('link', { name: 'Como funcionam as sugestões por voz' })).toHaveAttribute(
      'href',
      '/ajuda/voice-suggestions',
    )
    expect(results.querySelector('mark')).toHaveTextContent(/impressão|voz/i)
    expect(screen.queryByRole('region', { name: 'Perguntas frequentes' })).not.toBeInTheDocument()
  })

  it('says when nothing was found', async () => {
    openHelp('/ajuda?q=girafa')
    expect(await screen.findByText(/Nada encontrado para “girafa”/)).toBeInTheDocument()
  })

  it('/ outside a field focuses the search', async () => {
    openHelp('/ajuda')
    const search = await screen.findByRole('searchbox', { name: 'Buscar na ajuda' })
    await userEvent.keyboard('/')
    expect(search).toHaveFocus()
    expect(search).toHaveValue('')
  })
})

describe('help center in English', () => {
  afterEach(() => setLocale('pt-BR'))

  it('shows the English topics, articles and questions, and falls back by slug', async () => {
    openHelpIn('en', '/ajuda')
    expect(await screen.findByRole('heading', { level: 1, name: 'Help center' })).toBeInTheDocument()
    const card = screen.getByRole('region', { name: 'First steps' })
    expect(within(card).getByRole('link', { name: 'Record your first meeting' })).toHaveAttribute('href', '/ajuda/first-recording')
    expect(screen.getByRole('region', { name: 'Frequently asked questions' })).toBeInTheDocument()
    expect(screen.getByText('Who sees my recordings?')).toBeInTheDocument()
  })

  it('opens an article in English', async () => {
    openHelpIn('en', '/ajuda/voice-suggestions')
    expect(await screen.findByRole('heading', { level: 1, name: 'How voice suggestions work' })).toBeInTheDocument()
    expect(screen.getByText('Updated on 09/30/2026')).toBeInTheDocument()
  })
})

describe('help article', () => {
  it('shows breadcrumb, meta, body with alert, table of contents and related articles', async () => {
    openHelp('/ajuda/voice-suggestions')
    expect(await screen.findByRole('heading', { level: 1, name: 'Como funcionam as sugestões por voz' })).toBeInTheDocument()
    const crumbs = screen.getByRole('link', { name: 'Transcrição e locutores' })
    expect(crumbs).toHaveAttribute('href', '/ajuda?topico=transcricao')
    expect(screen.getByText('Atualizado em 30/09/2026')).toBeInTheDocument()
    expect(screen.getByText(/min de leitura$/)).toBeInTheDocument()

    const heading = screen.getByRole('heading', { level: 2, name: 'O que é uma impressão de voz' })
    expect(heading).toHaveAttribute('id', 'o-que-e-uma-impressao-de-voz')
    const alert = screen.getByRole('note')
    expect(alert).toHaveClass('alert', 'alert-info')
    expect(within(alert).getByText('Desligada por padrão')).toHaveClass('alert-title')
    expect(alert).toHaveTextContent(/Quem administra o servidor precisa ligar/)

    const toc = screen.getByRole('navigation', { name: 'Nesta página' })
    const entries = within(toc).getAllByRole('link')
    expect(entries.map((a) => a.getAttribute('href'))).toEqual([
      '#o-que-e-uma-impressao-de-voz',
      '#quando-o-eclume-sugere-uma-pessoa',
      '#atribuicao-automatica',
      '#consentimento-e-remocao',
    ])
    expect(entries[0]).toHaveAttribute('aria-current', 'true')

    const related = screen.getByRole('navigation', { name: 'Relacionados' })
    await userEvent.click(within(related).getByRole('link', { name: 'Apague a impressão de voz de uma pessoa' }))
    expect(await screen.findByRole('heading', { level: 1, name: 'Apague a impressão de voz de uma pessoa' })).toBeInTheDocument()
  })

  it('a link to /downloads/ is an ordinary link', async () => {
    openHelp('/ajuda/server-certificate')
    const download = await screen.findByRole('link', { name: '/downloads/eclume-root.crt' })
    expect(download).toHaveAttribute('href', '/downloads/eclume-root.crt')
    const next = screen.getByRole('link', { name: 'a próxima raiz' })
    expect(next).toHaveAttribute('href', '/downloads/eclume-root-proxima.crt')
  })

  it('a link to another article navigates without reloading', async () => {
    openHelp('/ajuda/connect-mcp-assistant')
    const body = await screen.findByRole('article')
    await userEvent.click(within(body).getByRole('link', { name: 'Crie um token de acesso' }))
    expect(await screen.findByRole('heading', { level: 1, name: 'Crie um token de acesso' })).toBeInTheDocument()
  })

  it('an unknown slug shows "Artigo não encontrado"', async () => {
    openHelp('/ajuda/nao-existe')
    expect(await screen.findByRole('heading', { level: 1, name: 'Artigo não encontrado' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'central de ajuda' })).toHaveAttribute('href', '/ajuda')
  })
})

describe('help on pages', () => {
  it('? on the Pessoas page opens the drawer with its articles, and the hint leads to the article', async () => {
    mockFetch({
      'GET /api/v1/me': () => fixtures.me(),
      'GET /api/v1/people': () => fixtures.personPage(),
    })
    renderApp('/pessoas')
    await screen.findByRole('heading', { level: 1, name: 'Pessoas' })
    await userEvent.click(screen.getByRole('button', { name: 'Sobre as sugestões por voz' }))
    const popover = screen.getByRole('dialog', { name: 'Sugestões por voz' })
    expect(within(popover).getByRole('link', { name: 'Ler o artigo →' })).toHaveAttribute('href', '/ajuda/voice-suggestions')
    await userEvent.keyboard('{Escape}')

    await userEvent.keyboard('?')
    const drawer = screen.getByRole('dialog', { name: 'Ajuda' })
    expect(await within(drawer).findByText('Nesta página · Pessoas')).toBeInTheDocument()
    await userEvent.click(within(drawer).getByRole('link', { name: 'Ligue um locutor a uma pessoa' }))
    expect(await screen.findByRole('heading', { level: 1, name: 'Ligue um locutor a uma pessoa' })).toBeInTheDocument()
    // The article's first lazy render in the file goes through Suspense: its heading is on screen before
    // the effect that tells the drawer which page this is.
    expect(await within(drawer).findByText('Nesta página · Central de ajuda')).toBeInTheDocument()
  })
})
