import { fireEvent, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { i18n } from '../../i18n'
import { preloadRoute, renderApp } from '../../test/render'
import { mockTranscriptApi, openSpeakers, RECORDING_ID } from '../../test/transcriptApi'

beforeAll(() => preloadRoute('/gravacoes/x'))

beforeEach(() => {
  vi.mocked(HTMLMediaElement.prototype.play).mockClear()
  vi.mocked(HTMLMediaElement.prototype.pause).mockClear()
})

afterEach(() => vi.unstubAllGlobals())

async function open() {
  mockTranscriptApi()
  renderApp(`/gravacoes/${RECORDING_ID}`)
  const region = await openSpeakers()
  const audio = (await screen.findByLabelText('Áudio da gravação')) as HTMLAudioElement
  // jsdom never plays: the element reports it is playing once the test says so.
  let paused = true
  Object.defineProperty(audio, 'paused', { configurable: true, get: () => paused })
  const play = () => {
    paused = false
    fireEvent.play(audio)
  }
  const pause = () => {
    paused = true
    fireEvent.pause(audio)
  }
  const at = (seconds: number) => {
    audio.currentTime = seconds
    fireEvent.timeUpdate(audio)
  }
  return { region, audio, play, pause, at }
}

// The fixture's samples: the first speaker's runs 52.9 s to 60.9 s, the third speaker's 39.5 s to 47.5 s.
const FIRST_SAMPLE = /^Ouvir uma amostra da voz de Mariana Couto/

describe('speaker sample', () => {
  it('normal playback crossing a sample window keeps playing', async () => {
    const { audio, play, at } = await open()
    play()
    at(50)
    at(55)
    at(62)
    expect(audio.pause).not.toHaveBeenCalled()
  })

  it('a requested sample stops at its end', async () => {
    const { region, audio, play, at } = await open()
    await userEvent.click(within(region).getByRole('button', { name: FIRST_SAMPLE }))
    expect(audio.currentTime).toBe(52.9)
    play()
    at(55)
    expect(audio.pause).not.toHaveBeenCalled()
    at(61)
    expect(audio.pause).toHaveBeenCalledTimes(1)
  })

  it('pausing ends the request: resuming past the window does not pause again', async () => {
    const { region, audio, play, pause, at } = await open()
    await userEvent.click(within(region).getByRole('button', { name: FIRST_SAMPLE }))
    play()
    at(55)
    pause()
    play()
    at(61)
    expect(audio.pause).not.toHaveBeenCalled()
  })

  it('a sample resumed with Retry after two audio errors still stops at its end', async () => {
    const { region, audio, play, at } = await open()
    fireEvent.loadedMetadata(audio)
    await userEvent.click(within(region).getByRole('button', { name: FIRST_SAMPLE }))
    play()
    at(55)
    fireEvent.error(audio)
    audio.currentTime = 55
    fireEvent.error(audio)
    await userEvent.click(await screen.findByRole('button', { name: 'Tentar de novo' }))
    audio.currentTime = 55
    fireEvent.loadedMetadata(audio)
    play()
    vi.mocked(audio.pause).mockClear()
    at(61)
    expect(audio.pause).toHaveBeenCalledTimes(1)
  })

  it('seeking elsewhere ends the request, and the new sample stops only at its own end', async () => {
    const { region, audio, play, at } = await open()
    await userEvent.click(within(region).getByRole('button', { name: FIRST_SAMPLE }))
    play()
    at(55)
    // The second speaker's sample (98.2 s to 106.2 s) is another seek: the first request is over.
    await userEvent.click(within(region).getByRole('button', { name: /^Ouvir uma amostra da voz de Locutor 2/ }))
    at(99)
    expect(audio.pause).not.toHaveBeenCalled()
    at(107)
    expect(audio.pause).toHaveBeenCalledTimes(1)
  })
})

describe('resuming after a reload of the audio', () => {
  it('a failed renewal before metadata, then Retry, resumes at the original instant', async () => {
    const { audio, at } = await open()
    fireEvent.loadedMetadata(audio)
    at(100)
    fireEvent.error(audio)
    // The changed `src` resets the position before its metadata arrives.
    audio.currentTime = 0
    fireEvent.error(audio)
    await userEvent.click(await screen.findByRole('button', { name: 'Tentar de novo' }))
    audio.currentTime = 0
    fireEvent.loadedMetadata(audio)
    expect(audio.currentTime).toBe(100)
  })

  it('two variant switches before metadata keep the instant', async () => {
    const { audio, at } = await open()
    fireEvent.loadedMetadata(audio)
    at(100)
    const toggle = screen.getByRole('button', { name: i18n.t('transcript:player.listening') })
    await userEvent.click(toggle)
    audio.currentTime = 0
    await userEvent.click(toggle)
    audio.currentTime = 0
    fireEvent.loadedMetadata(audio)
    expect(audio.currentTime).toBe(100)
  })

  it('a seek made while the resume is pending wins over it', async () => {
    const { region, audio, at } = await open()
    fireEvent.loadedMetadata(audio)
    at(100)
    fireEvent.error(audio)
    audio.currentTime = 0
    await userEvent.click(within(region).getByRole('button', { name: FIRST_SAMPLE }))
    audio.currentTime = 0
    fireEvent.loadedMetadata(audio)
    expect(audio.currentTime).toBe(52.9)
  })
})
