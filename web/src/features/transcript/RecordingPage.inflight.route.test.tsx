// A delete of recording A that ends after the person left through a route that unmounts the page and came back to A:
// A's own page is on show, so it goes back. Left for good, it does not navigate (#746).
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { clearLateNotices } from '../../app/lateNotice'
import { fixtures } from '../../test/fixtures'
import { empty } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'
import { mockTranscriptApi, RECORDING_ID as FIRST } from '../../test/transcriptApi'

beforeAll(() => preloadRoute('/gravacoes/x', '/tags', '/'))

afterEach(() => {
  vi.unstubAllGlobals()
  clearLateNotices()
})

const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 50)))

async function pendingDelete() {
  let open!: () => void
  const opened = new Promise<void>((resolve) => (open = resolve))
  const http = mockTranscriptApi({
    'GET /api/v1/tags': () => fixtures.tagList(),
    'GET /api/v1/recordings': () => fixtures.recordingPage(),
    'GET /api/v1/me/tag-assignment': () => ({ auto_fill: false, instructions: '', mode: 'fixed', new_limit: 0, catalog_count: 0, catalog_limit: 100 }),
    'DELETE /api/v1/recordings/:id': async () => {
      await opened
      return empty()
    },
  })
  const view = renderApp(`/gravacoes/${FIRST}`)
  await userEvent.click(await screen.findByRole('button', { name: 'Excluir' }))
  await userEvent.click(within(screen.getByRole('dialog', { name: 'Excluir a gravação?' })).getByRole('button', { name: 'Excluir' }))
  await waitFor(() => expect(http.requests('DELETE /api/v1/recordings/:id')).toHaveLength(1))
  const go = async (path: string) => {
    await act(async () => {
      void view.router.navigate(path)
    })
    await settle()
  }
  return { ...view, open, go }
}

describe('a recording delete that ends after the page was unmounted and A came back', () => {
  it.each(['/tags', '/'])('through %s: A is on show again, so it goes back', async (away) => {
    const { go, open, router } = await pendingDelete()
    await go(away)
    await go(`/gravacoes/${FIRST}`)
    await screen.findByRole('heading', { level: 1, name: 'Alinhamento do programa de lideranças' })
    open()
    await waitFor(() => expect(router.state.location.pathname).toBe('/'))
  })

  it('left for good does not navigate', async () => {
    const { go, open, router } = await pendingDelete()
    await go('/tags')
    open()
    await settle()
    expect(router.state.location.pathname).toBe('/tags')
  })
})
