// On /agente the first question or the first attachment creates the conversation. While that creation goes on, Send
// and attach are both blocked, so one creation serves both orders; and the block always ends, with what was typed
// still there and the next try making one conversation (#736). Through the real page, route and query client.
import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { fixtures } from '../../test/fixtures'
import { mockFetch, problem } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'
import { CREATE_TIMEOUT_MS } from './agent'

beforeAll(() => preloadRoute('/agente'))

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

const CREATED = '01928f3a-1c00-7a00-8000-000000000598'
const TYPED = 'primeira pergunta'

const made = () => ({ ...fixtures.agentSession(), id: CREATED, title: 'Conversa C' })
const detail = () => ({ ...made(), messages: [], pending_files: [] })

type Creation = (request: Request) => Response | object | Promise<Response | object>

function setup(create: Creation, extra: Parameters<typeof mockFetch>[0] = {}) {
  const http = mockFetch({
    'GET /api/v1/me': () => fixtures.me(),
    'GET /api/v1/agent/sessions': () => ({ items: [], next_cursor: null }),
    'POST /api/v1/agent/sessions': (request) => create(request),
    'GET /api/v1/agent/sessions/:id': () => detail(),
    'POST /api/v1/agent/sessions/:id/messages': () => fixtures.agentTurn(),
    'GET /api/v1/agent/sessions/:id/messages/:mid': () => fixtures.agentMessageDone(),
    'POST /api/v1/agent/sessions/:id/files': () => ({ ...fixtures.agentFileInput(), session_id: CREATED }),
    'GET /api/v1/agent/skills': () => ({ items: [] }),
    ...extra,
  })
  return { http, view: renderApp('/agente') }
}

const gate = () => {
  let release: () => void = () => undefined
  const promise = new Promise<void>((resolve) => {
    release = resolve
  })
  return { promise, release: () => release() }
}

const box = () => screen.findByRole('textbox', { name: 'Pergunta' })
const send = () => screen.getByRole('button', { name: 'Enviar' })
const attachButton = () => screen.getByRole('button', { name: 'Anexar' })
const pick = async () =>
  userEvent.upload(await screen.findByLabelText('Arquivos para anexar'), new File(['%PDF-1.4'], 'ata.pdf', { type: 'application/pdf' }))
const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 50)))

/** A creation that waits to be released, or is cut when the page aborts it. */
const waits = (g: { promise: Promise<void> }, count: { made: number }): Creation => {
  return async () => {
    await g.promise
    count.made += 1
    return made()
  }
}

describe('while the first question or attachment creates the conversation', () => {
  it('attach, then Send is blocked: one conversation, the file attached to it, and the question sent with it', async () => {
    const g = gate()
    const count = { made: 0 }
    const { http } = setup(waits(g, count))
    await userEvent.type(await box(), TYPED)
    await pick()
    await waitFor(() => expect(send()).toBeDisabled())
    expect(attachButton()).toBeDisabled()
    await act(async () => {
      g.release()
    })
    await screen.findByRole('heading', { level: 1, name: 'Conversa C' })
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/files')).toHaveLength(1))
    await waitFor(() => expect(send()).toBeEnabled())
    await userEvent.click(send())
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(1))
    const body = await http.requests('POST /api/v1/agent/sessions/:id/messages')[0].json()
    expect(body.attachments).toHaveLength(1)
    expect(http.requests('POST /api/v1/agent/sessions')).toHaveLength(1)
    expect(count.made).toBe(1)
  })

  it('Send, then attach is blocked: one conversation, and the question goes to it', async () => {
    const g = gate()
    const count = { made: 0 }
    const { http } = setup(waits(g, count))
    await userEvent.type(await box(), TYPED)
    await userEvent.click(send())
    await waitFor(() => expect(attachButton()).toBeDisabled())
    await pick()
    await act(async () => {
      g.release()
    })
    await screen.findByRole('heading', { level: 1, name: 'Conversa C' })
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(1))
    expect(http.requests('POST /api/v1/agent/sessions')).toHaveLength(1)
    expect(http.requests('POST /api/v1/agent/sessions/:id/files')).toHaveLength(0)
    expect(count.made).toBe(1)
  })

  const ends = async (http: ReturnType<typeof setup>['http'], router: ReturnType<typeof setup>['view']['router']) => {
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(await box()).toHaveValue(TYPED)
    expect(send()).toBeEnabled()
    expect(attachButton()).toBeEnabled()
    expect(router.state.location.pathname).toBe('/agente')
    // The next try works, with one conversation made in the end.
    await userEvent.click(send())
    await screen.findByRole('heading', { level: 1, name: 'Conversa C' })
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(1))
  }

  it('a refused creation ends the block, keeps the text, and the next try makes one conversation', async () => {
    let tries = 0
    const { http, view } = setup(() => (tries++ === 0 ? problem('internal', 500) : made()))
    await userEvent.type(await box(), TYPED)
    await userEvent.click(send())
    await ends(http, view.router)
    expect(tries).toBe(2)
  })

  it('a dropped network ends the block, keeps the text, and the next try makes one conversation', async () => {
    let tries = 0
    const { http, view } = setup(() => {
      if (tries++ === 0) throw new TypeError('Failed to fetch')
      return made()
    })
    await userEvent.type(await box(), TYPED)
    await userEvent.click(send())
    await ends(http, view.router)
    expect(tries).toBe(2)
  })

  it('a creation that never answers is aborted, shows the error, and one that finishes late moves nothing', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let tries = 0
    const late = gate()
    const { http, view } = setup(async (request) => {
      if (tries++ > 0) return made()
      // The server answers only after the page gave up: the request is cut by the abort, as a real fetch is.
      await new Promise<void>((resolve, reject) => {
        request.signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
        void late.promise.then(resolve)
      })
      return made()
    })
    await userEvent.type(await box(), TYPED)
    await userEvent.click(send())
    await waitFor(() => expect(send()).toBeDisabled())
    await act(() => vi.advanceTimersByTimeAsync(CREATE_TIMEOUT_MS + 100))
    await act(async () => {
      late.release()
    })
    await settle()
    await ends(http, view.router)
    expect(tries).toBe(2)
  })

  describe('the picked files survive a creation that fails', () => {
    const chip = () => screen.queryByText('ata.pdf')

    /** After the failure: the chip is there, the text too; the next Send makes one conversation, files first, then the question. */
    const thenSend = async (http: ReturnType<typeof setup>['http'], router: ReturnType<typeof setup>['view']['router']) => {
      expect(await screen.findByRole('alert')).toBeInTheDocument()
      expect(chip()).toBeInTheDocument()
      expect(await box()).toHaveValue(TYPED)
      expect(router.state.location.pathname).toBe('/agente')
      await userEvent.click(send())
      await screen.findByRole('heading', { level: 1, name: 'Conversa C' })
      await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(1))
      expect(http.requests('POST /api/v1/agent/sessions/:id/files')).toHaveLength(1)
      const body = await http.requests('POST /api/v1/agent/sessions/:id/messages')[0].json()
      expect(body.attachments).toHaveLength(1)
      const order = http.calls.map((request) => `${request.method} ${new URL(request.url).pathname.replace(CREATED, ':id')}`)
      expect(order.indexOf('POST /api/v1/agent/sessions/:id/files')).toBeLessThan(order.indexOf('POST /api/v1/agent/sessions/:id/messages'))
      expect(http.requests('POST /api/v1/agent/sessions').filter((r) => r.method === 'POST')).toHaveLength(2)
    }

    it('a refused creation keeps the file and the text, and the next Send sends both to one conversation', async () => {
      let tries = 0
      const { http, view } = setup(() => (tries++ === 0 ? problem('internal', 500) : made()))
      await userEvent.type(await box(), TYPED)
      await pick()
      await thenSend(http, view.router)
    })

    it('a dropped network keeps the file and the text, and the next Send sends both', async () => {
      let tries = 0
      const { http, view } = setup(() => {
        if (tries++ === 0) throw new TypeError('Failed to fetch')
        return made()
      })
      await userEvent.type(await box(), TYPED)
      await pick()
      await thenSend(http, view.router)
    })

    it('a creation that never answers keeps the file and the text, and the next Send sends both', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      let tries = 0
      const { http, view } = setup(async (request) => {
        if (tries++ > 0) return made()
        await new Promise<void>((_resolve, reject) => {
          request.signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
        })
        return made()
      })
      await userEvent.type(await box(), TYPED)
      await pick()
      await act(() => vi.advanceTimersByTimeAsync(CREATE_TIMEOUT_MS + 100))
      await thenSend(http, view.router)
    })

    it('a file removed from the list is not sent', async () => {
      let tries = 0
      const { http } = setup(() => (tries++ === 0 ? problem('internal', 500) : made()))
      await userEvent.type(await box(), TYPED)
      await pick()
      await screen.findByRole('alert')
      await userEvent.click(screen.getByRole('button', { name: 'Tirar ata.pdf' }))
      expect(chip()).not.toBeInTheDocument()
      await userEvent.click(send())
      await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(1))
      expect(http.requests('POST /api/v1/agent/sessions/:id/files')).toHaveLength(0)
      expect(await http.requests('POST /api/v1/agent/sessions/:id/messages')[0].json()).toMatchObject({ attachments: [] })
    })

    it('an upload that fails keeps the file, the question is not sent, and the upload error shows', async () => {
      const { http } = setup(() => made(), {
        'POST /api/v1/agent/sessions/:id/files': () => problem('unsupported_media_type', 415),
      })
      await userEvent.type(await box(), TYPED)
      await pick()
      await screen.findByRole('alert')
      expect(chip()).toBeInTheDocument()
      await userEvent.click(send())
      await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/files').length).toBeGreaterThan(1))
      expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(0)
      expect(chip()).toBeInTheDocument()
      expect(await box()).toHaveValue(TYPED)
    })
  })
})
