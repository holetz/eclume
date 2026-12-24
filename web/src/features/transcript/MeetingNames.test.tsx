import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import type { Schemas } from '../../api/client'
import { fixtures } from '../../test/fixtures'
import { problem } from '../../test/http'
import { mockTranscriptApi, openSpeakers, openTranscript, RECORDING_ID } from '../../test/transcriptApi'
import { preloadRoute, renderApp } from '../../test/render'

beforeAll(() => preloadRoute('/gravacoes/x'))

afterEach(() => vi.unstubAllGlobals())

const LISTING = 'GET /api/v1/recordings/:id/meeting-tracks'
const ACCEPT = 'POST /api/v1/recordings/:id/meeting-names/accept'
const REFUSE = 'POST /api/v1/recordings/:id/meeting-names/refuse'
const RAFAEL = { id: '01928f3a-1c00-7a00-8000-000000000302', name: 'Rafael Lima' }
const SAM: Schemas['MeetingName'] = { speaker_id: 'S3', name: 'Sam Sample', people: [] }
const WITH_PEOPLE: Schemas['MeetingName'] = { speaker_id: 'S3', name: 'Rafael Lima', people: [RAFAEL] }

function track(extra: Partial<Schemas['MeetingTrack']> = {}): Schemas['MeetingTrack'] {
  return {
    id: '0b6f1a52-6b0e-4f0e-9a1d-5a1c2f7d8e90',
    platform: 'teams',
    title: fixtures.recordingTranscribed().title,
    started_at: '2026-01-15T13:00:00Z',
    ended_at: '2026-01-15T13:42:00Z',
    state: 'closed',
    parts: [1],
    turn_count: 2,
    recording_id: RECORDING_ID,
    title_applied: true,
    speakers: [],
    split_at_ms: null,
    expires_at: null,
    ...extra,
  }
}

function listing(extra: Partial<Schemas['MeetingTrackList']> = {}): Schemas['MeetingTrackList'] {
  return { items: [track()], title_from_meeting: false, names: [], ...extra }
}

/** The recording page with what the meeting says kept in `state`, as the server keeps it. */
function meetingApi(state: Schemas['MeetingTrackList'], extra: Parameters<typeof mockTranscriptApi>[0] = {}) {
  const decide = async (request: Request) => {
    const body = (await request.json()) as { speaker_id: string }
    state.names = state.names.filter((name) => name.speaker_id !== body.speaker_id)
    return state
  }
  return mockTranscriptApi({ [LISTING]: () => state, [ACCEPT]: decide, [REFUSE]: decide, ...extra })
}

async function openPanel() {
  const view = renderApp(`/gravacoes/${RECORDING_ID}`)
  await openTranscript()
  return { ...view, panel: await openSpeakers() }
}

const title = () => screen.queryByText('O título veio da reunião.')

describe('names the meeting suggests', () => {
  it('accepting a suggestion sends it and shows the stored speaker', async () => {
    let linked = false
    const transcript = () => {
      const data = fixtures.transcript()
      if (linked) data.speakers[2] = { ...data.speakers[2], label: RAFAEL.name, person: RAFAEL }
      return data
    }
    const state = listing({ names: [WITH_PEOPLE] })
    const http = meetingApi(state, {
      'GET /api/v1/transcripts/:id': transcript,
      [ACCEPT]: () => {
        linked = true
        state.names = []
        return state
      },
    })
    const { panel } = await openPanel()
    expect(screen.getByRole('link', { name: 'A reunião sugere um nome para 1 locutor' })).toBeInTheDocument()
    await userEvent.click(await within(panel).findByRole('button', { name: 'Aceitar Rafael Lima para Locutor 3' }))

    expect(await within(panel).findByRole('link', { name: 'Rafael Lima' })).toBeInTheDocument()
    expect(within(panel).queryByRole('list', { name: /Nomes da reunião/ })).not.toBeInTheDocument()
    expect(await http.requests(ACCEPT)[0].json()).toEqual({ speaker_id: 'S3', name: 'Rafael Lima', person_id: RAFAEL.id })
  })

  it('refusing removes the suggestion', async () => {
    const http = meetingApi(listing({ names: [SAM] }))
    const { panel } = await openPanel()
    expect(await within(panel).findByRole('button', { name: 'Usar o nome Sam Sample para Locutor 3' })).toBeInTheDocument()
    await userEvent.click(within(panel).getByRole('button', { name: 'Recusar o nome Sam Sample para Locutor 3' }))

    await waitFor(() => expect(within(panel).queryByText('Sam Sample')).not.toBeInTheDocument())
    expect(await http.requests(REFUSE)[0].json()).toEqual({ speaker_id: 'S3', name: 'Sam Sample' })
    expect(screen.queryByRole('link', { name: /A reunião sugere/ })).not.toBeInTheDocument()
  })

  it.each([
    ['accept', ACCEPT, 'Usar o nome Sam Sample para Locutor 3'],
    ['refusal', REFUSE, 'Recusar o nome Sam Sample para Locutor 3'],
  ])('a failed accept or refusal shows the error and keeps the suggestion (%s)', async (_, route, button) => {
    meetingApi(listing({ names: [SAM] }), { [route]: () => problem('internal_error', 500) })
    const { panel } = await openPanel()
    await userEvent.click(await within(panel).findByRole('button', { name: button }))

    expect(await within(panel).findByRole('alert')).toBeInTheDocument()
    expect(within(panel).getByRole('button', { name: button })).toBeEnabled()
  })

  it('a suggestion gone meanwhile says so and reads again', async () => {
    const state = listing({ names: [SAM] })
    meetingApi(state, {
      [ACCEPT]: () => {
        state.names = []
        return problem('suggestion_gone', 409)
      },
    })
    const { panel } = await openPanel()
    await userEvent.click(await within(panel).findByRole('button', { name: 'Usar o nome Sam Sample para Locutor 3' }))

    expect(await within(panel).findByRole('alert')).toHaveTextContent('Essa sugestão não está mais aberta.')
    await waitFor(() => expect(within(panel).queryByText('Sam Sample')).not.toBeInTheDocument())
  })

  it('a late answer does not show on another recording', async () => {
    let release = () => {}
    const held = new Promise<void>((resolve) => (release = resolve))
    const state = listing({ names: [SAM] })
    const http = meetingApi(state, {
      [LISTING]: (_, params) => (params.id === RECORDING_ID ? state : listing({ items: [] })),
      'GET /api/v1/recordings/:id': (_, params) => ({
        ...fixtures.recordingTranscribed(),
        id: params.id,
        transcript_id: params.id === RECORDING_ID ? fixtures.transcript().id : 'another-transcript',
      }),
      'GET /api/v1/transcripts/:id': (_, params) => ({
        ...fixtures.transcript(),
        id: params.id,
        recording_id: params.id === 'another-transcript' ? 'another-one' : RECORDING_ID,
      }),
      [ACCEPT]: async () => {
        await held
        return problem('suggestion_gone', 409)
      },
    })
    const { panel, router } = await openPanel()
    await userEvent.click(await within(panel).findByRole('button', { name: 'Usar o nome Sam Sample para Locutor 3' }))
    await router.navigate('/gravacoes/another-one')
    release()
    await http.settled(ACCEPT)

    await openTranscript()
    const other = await openSpeakers()
    expect(within(other).queryByRole('alert')).not.toBeInTheDocument()
    expect(within(other).queryByText('Sam Sample')).not.toBeInTheDocument()
  })

  it('a rename closes the suggestion and the notice', async () => {
    const state = listing({ names: [SAM] })
    meetingApi(state, {
      'PATCH /api/v1/transcripts/:id/speakers/:speaker': () => {
        state.names = []
        return { ...fixtures.transcript().speakers[2], label: 'The guest' }
      },
    })
    const { panel } = await openPanel()
    expect(await within(panel).findByText('Sam Sample')).toBeInTheDocument()
    await userEvent.click(within(panel).getByRole('button', { name: 'Renomear Locutor 3' }))
    const input = within(panel).getByLabelText('Novo nome de Locutor 3')
    await userEvent.clear(input)
    await userEvent.type(input, 'The guest{Enter}')

    await waitFor(() => expect(within(panel).queryByText('Sam Sample')).not.toBeInTheDocument())
    await waitFor(() => expect(screen.queryByRole('link', { name: /A reunião sugere/ })).not.toBeInTheDocument())
  })

  it('unlinking a person reads the meeting again', async () => {
    const http = meetingApi(listing(), {
      'PATCH /api/v1/transcripts/:id/speakers/:speaker': () => ({ ...fixtures.transcript().speakers[0], person: null }),
    })
    const { panel } = await openPanel()
    await waitFor(() => expect(http.requests(LISTING).length).toBeGreaterThan(0))
    const unlink = within(panel).getAllByRole('button', { name: /^Desligar / })[0]
    const before = http.requests(LISTING).length
    await userEvent.click(unlink)

    await waitFor(() => expect(http.requests(LISTING).length).toBeGreaterThan(before))
  })

  it('the speakers panel says when only its own read failed', async () => {
    let down = false
    meetingApi(listing({ names: [SAM] }), {
      [LISTING]: () => (down ? problem('internal_error', 500) : listing({ names: [SAM] })),
    })
    renderApp(`/gravacoes/${RECORDING_ID}`)
    await openTranscript()
    expect(await screen.findByRole('link', { name: 'A reunião sugere um nome para 1 locutor' })).toBeInTheDocument()
    down = true
    const panel = await openSpeakers()

    expect(await within(panel).findByText('Não foi possível ler o que a reunião diz sobre esta gravação.')).toBeInTheDocument()
  })

  it('server down while reading shows that the meeting could not be read', async () => {
    meetingApi(listing(), { [LISTING]: () => problem('internal_error', 500) })
    renderApp(`/gravacoes/${RECORDING_ID}`)
    expect(await screen.findByText('Não foi possível ler o que a reunião diz sobre esta gravação.')).toBeInTheDocument()
    expect(title()).not.toBeInTheDocument()
  })
})

describe('where a name or title came from', () => {
  it('the origin of a meeting name is said, not voice', async () => {
    const data = fixtures.transcript()
    data.speakers[2] = { ...data.speakers[2], label: RAFAEL.name, person: RAFAEL, auto_score: 0.92, from_meeting: true }
    meetingApi(listing(), { 'GET /api/v1/transcripts/:id': () => data })
    const { panel } = await openPanel()

    expect(within(panel).getByText('Nome vindo da reunião — 92%')).toBeInTheDocument()
    expect(within(panel).queryByText(/Atribuído pela voz/)).not.toBeInTheDocument()
  })

  it('the title says it came from the meeting only while it is that title', async () => {
    meetingApi(listing({ title_from_meeting: true }))
    renderApp(`/gravacoes/${RECORDING_ID}`)
    expect(await screen.findByText('O título veio da reunião.')).toBeInTheDocument()
  })

  it.each([
    ['a person wrote it', listing({ title_from_meeting: false })],
    ['the answer is about another title', listing({ title_from_meeting: true, items: [track({ title: 'Older' })] })],
  ])('the title says nothing when %s', async (_, state) => {
    const http = meetingApi(state)
    renderApp(`/gravacoes/${RECORDING_ID}`)
    await http.settled(LISTING)
    await screen.findByRole('heading', { level: 1, name: fixtures.recordingTranscribed().title })
    expect(title()).not.toBeInTheDocument()
  })
})

describe('two calls in one recording', () => {
  const SECOND = 'Parece haver duas chamadas nesta gravação: a segunda começa em 00:01:00.'

  it('offers the split at the second call and opens the dialog there', async () => {
    const http = meetingApi(listing({ items: [track(), track({ id: 'second', split_at_ms: 60_000 })] }), {
      'POST /api/v1/recordings/:id/split': () => fixtures.recordingSplitQueued(),
      'GET /api/v1/recording-splits/:id': () => fixtures.recordingSplitQueued(),
    })
    renderApp(`/gravacoes/${RECORDING_ID}`)
    await userEvent.click(await screen.findByRole('button', { name: 'Dividir ali…' }))
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByRole('combobox', { name: 'Cortar em' })).toHaveDisplayValue('Segunda chamada, em 00:01:00')
    // Nothing is cut without the confirmation.
    expect(http.requests('POST /api/v1/recordings/:id/split')).toHaveLength(0)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Dividir' }))
    await waitFor(() => expect(http.requests('POST /api/v1/recordings/:id/split')).toHaveLength(1))
    expect(await http.requests('POST /api/v1/recordings/:id/split')[0].json()).toEqual({
      at_ms: 60_000,
      discard_after: false,
    })
  })

  it('offers no split without a second call', async () => {
    const http = meetingApi(listing())
    renderApp(`/gravacoes/${RECORDING_ID}`)
    await http.settled(LISTING)
    await screen.findByRole('button', { name: 'Dividir…' })
    expect(screen.queryByRole('button', { name: 'Dividir ali…' })).not.toBeInTheDocument()
    expect(screen.queryByText(SECOND)).not.toBeInTheDocument()
  })

  it('offers no split when the recording cannot be split', async () => {
    const http = meetingApi(listing({ items: [track(), track({ id: 'second', split_at_ms: 60_000 })] }), {
      'GET /api/v1/recordings/:id': () => ({
        ...fixtures.recordingTranscribed(),
        audio_deleted_at: '2026-01-20T00:00:00Z',
      }),
    })
    renderApp(`/gravacoes/${RECORDING_ID}`)
    await http.settled(LISTING)
    await screen.findByRole('heading', { level: 1, name: fixtures.recordingTranscribed().title })
    expect(screen.queryByRole('button', { name: 'Dividir ali…' })).not.toBeInTheDocument()
  })
})
