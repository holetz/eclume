// A save that fails leaves the text on the screen, so a chunk that fails afterwards must still not reload the page over
// it: submitting does not end the protection, only the form leaving the screen does. The real handler
// (`watchChunkReload`) and two real forms (the token dialog, the person's edit dialog) with a failing save.
import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { fixtures } from '../test/fixtures'
import { mockFetch, problem } from '../test/http'
import { preloadRoute, renderApp } from '../test/render'
import { watchChunkReload } from './chunkReload'

const STAMP = 'eclume-recarga-chunk'
const PERSON = '01928f3a-1c00-7a00-8000-000000000302'

beforeAll(() => preloadRoute('/tokens', `/pessoas/${PERSON}`))

let stopWatching = () => {}
let events: Event[] = []

beforeEach(() => {
  events = []
  window.sessionStorage.clear()
  stopWatching = watchChunkReload()
})

afterEach(() => {
  stopWatching()
  window.sessionStorage.clear()
  vi.unstubAllGlobals()
})

/** A chunk that does not load: Vite fires the event, then the `import()` rejects. */
function routeChunkFails() {
  const event = new Event('vite:preloadError', { cancelable: true })
  events.push(event)
  window.dispatchEvent(event)
}

const reloaded = () => events.every((event) => event.defaultPrevented) && window.sessionStorage.getItem(STAMP) !== null
const notReloaded = () => events.every((event) => !event.defaultPrevented) && window.sessionStorage.getItem(STAMP) === null

describe('a failed save keeps the protection', () => {
  it('the token form: the save fails, the text stays, a failed chunk does not reload; closing the form reloads again', async () => {
    mockFetch({
      'GET /api/v1/me': () => fixtures.me(),
      'GET /api/v1/tokens': () => fixtures.tokenPage(),
      'POST /api/v1/tokens': () => problem('internal_error', 500),
    })
    renderApp('/tokens')
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Novo token' }))
    const dialog = within(screen.getByRole('dialog', { name: 'Novo token' }))
    await user.type(dialog.getByLabelText('Nome'), 'Script de backup')
    await user.click(dialog.getByRole('checkbox', { name: 'Buscar e ler gravações' }))
    await user.click(dialog.getByRole('button', { name: 'Criar token' }))
    await screen.findByRole('alert')
    expect(dialog.getByLabelText('Nome')).toHaveValue('Script de backup')

    routeChunkFails()
    expect(notReloaded()).toBe(true)

    await user.click(dialog.getByRole('button', { name: 'Cancelar' }))
    expect(screen.queryByRole('dialog', { name: 'Novo token' })).not.toBeInTheDocument()
    events = []
    routeChunkFails()
    expect(reloaded()).toBe(true)
  })

  it("the person's form: the save fails, the text stays, a failed chunk does not reload; closing the form reloads again", async () => {
    mockFetch({
      'GET /api/v1/me': () => fixtures.me(),
      'GET /api/v1/people/:id': () => fixtures.person(),
      'GET /api/v1/people/:id/transcripts': () => fixtures.transcriptPage(),
      'GET /api/v1/people/:id/voiceprint': () => fixtures.voiceprint(),
      'GET /api/v1/search': () => fixtures.searchPage(),
      'PATCH /api/v1/people/:id': () => problem('internal_error', 500),
    })
    renderApp(`/pessoas/${PERSON}`)
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Editar' }))
    const dialog = within(screen.getByRole('dialog', { name: 'Editar pessoa' }))
    const name = dialog.getByLabelText('Nome')
    await user.clear(name)
    await user.type(name, 'Rafael Lima Souza')
    await user.click(dialog.getByRole('button', { name: 'Salvar' }))
    await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument())
    expect(name).toHaveValue('Rafael Lima Souza')

    routeChunkFails()
    expect(notReloaded()).toBe(true)

    await user.click(dialog.getByRole('button', { name: 'Cancelar' }))
    expect(screen.queryByRole('dialog', { name: 'Editar pessoa' })).not.toBeInTheDocument()
    events = []
    routeChunkFails()
    expect(reloaded()).toBe(true)
  })
})
