// The GNOME Shell extension's pure modules (desktop/gnome-extension/lib), proved in Node: the code
// that needs the Shell itself (extension.js) runs in desktop/scripts/gnome-shell/prove.sh.
import { readFileSync } from 'node:fs'
import { expect, test } from '@playwright/test'
// @ts-expect-error the extension is plain ESM JavaScript with no declarations
import { parseCombo, toAccelerator } from '../gnome-extension/lib/accel.js'
// @ts-expect-error see above
import { ACTIONS, configPath, parseBindings, pressArguments } from '../gnome-extension/lib/config.js'
// @ts-expect-error see above
import { HoldTracker, WATCHDOG_MS } from '../gnome-extension/lib/hold.js'
// @ts-expect-error see above
import { FocusMemory, INDICATOR_GAP, INDICATOR_TITLE, indicatorPosition, isIndicatorTitle } from '../gnome-extension/lib/indicator.js'
// @ts-expect-error see above
import { pasteEvents } from '../gnome-extension/lib/paste.js'

test('the extension declares only the GNOME versions the proof can load it in', () => {
  const read = (path: string) => readFileSync(new URL(path, import.meta.url), 'utf8')
  const declared: string[] = JSON.parse(read('../gnome-extension/metadata.json'))['shell-version']
  const releases = read('../scripts/gnome-shell/prove.sh').match(/^declare -A FEDORA=\((.*)\)$/m)?.[1] ?? ''
  const proved = [...releases.matchAll(/\[(\d+)\]=/g)].map(([, version]) => version)
  expect(declared).toEqual(proved)
})

test('combinations become Shell accelerators', () => {
  expect(toAccelerator('Ctrl+Alt+1')).toBe('<Control><Alt>1')
  expect(toAccelerator('ctrl + shift + F9')).toBe('<Control><Shift>F9')
  expect(toAccelerator('Cmd+Alt+0')).toBe('<Super><Alt>0')
  expect(parseCombo('Ctrl+Alt+R')).toEqual({ modifiers: ['ctrl', 'alt'], key: 'r' })
  // No modifier would take a key from every app; two keys or an empty part is not a combination.
  expect(toAccelerator('1')).toBeNull()
  expect(toAccelerator('Ctrl+A+B')).toBeNull()
  expect(toAccelerator('Ctrl++1')).toBeNull()
  expect(toAccelerator('Ctrl')).toBeNull()
  expect(toAccelerator(undefined)).toBeNull()
})

test('an absent or broken config is every default, with dictation on', () => {
  for (const text of ['', '{ quebrado', '{}', '{"dictation": 3}', 'null']) {
    const { enabled, bindings } = parseBindings(text)
    expect(enabled).toBe(true)
    expect(bindings).toHaveLength(ACTIONS.length)
    expect(bindings.find((b: any) => b.id === 'dictate-raw').accelerator).toBe('<Control><Alt>1')
    expect(bindings.find((b: any) => b.id === 'dictate-9').accelerator).toBe('<Control><Alt>9')
    expect(bindings.find((b: any) => b.id === 'dictate-window').accelerator).toBe('<Control><Alt>0')
  }
})

test('the app config overrides one combination and turns dictation off', () => {
  const text = JSON.stringify({
    meeting: { ignored: true },
    dictation: { shortcuts: { 'dictate-2': 'Ctrl+Alt+F2', 'dictate-3': 'oops', unknown: 'Ctrl+Alt+Q' } },
  })
  const { bindings } = parseBindings(text)
  expect(bindings.find((b: any) => b.id === 'dictate-2').accelerator).toBe('<Control><Alt>F2')
  // An invalid combination is left out, never swapped for another key.
  expect(bindings.find((b: any) => b.id === 'dictate-3')).toBeUndefined()
  expect(bindings.find((b: any) => b.id === 'unknown')).toBeUndefined()

  const off = parseBindings('{"dictation": {"enabled": false}}')
  expect(off.enabled).toBe(false)
  expect(off.bindings).toEqual([])
})

test('two actions on one key keep the first', () => {
  const { bindings } = parseBindings('{"dictation": {"shortcuts": {"dictate-2": "Ctrl+Alt+1"}}}')
  expect(bindings.map((b: any) => b.id)).not.toContain('dictate-2')
  expect(bindings.map((b: any) => b.id)).toContain('dictate-raw')
})

test('the control surface arguments and the config path', () => {
  const by = (id: string) => parseBindings('{}').bindings.find((b: any) => b.id === id)
  expect(pressArguments(by('dictate-raw'))).toEqual(['--dictate-start', '1'])
  expect(pressArguments(by('dictate-7'))).toEqual(['--dictate-start', '7'])
  expect(pressArguments(by('dictate-window'))).toEqual(['--dictate-window'])
  expect(configPath({ HOME: '/home/a' })).toBe('/home/a/.config/io.github.holetz.eclume/config.json')
  expect(configPath({ HOME: '/home/a', XDG_CONFIG_HOME: '/x' })).toBe('/x/io.github.holetz.eclume/config.json')
})

function binding(id: string) {
  return parseBindings('{}').bindings.find((b: any) => b.id === id)
}

test('holding starts on press and stops on release of the key', () => {
  const hold = new HoldTracker()
  expect(hold.press(binding('dictate-2'), 0)).toEqual([{ type: 'start', binding: binding('dictate-2') }])
  expect(hold.holding).toBe(true)
  // Key repeat and other bindings do not start a second dictation.
  expect(hold.press(binding('dictate-2'), 10)).toEqual([])
  expect(hold.press(binding('dictate-3'), 20)).toEqual([])
  expect(hold.keyRelease('x')).toEqual([])
  expect(hold.keyRelease('2')).toEqual([{ type: 'stop' }])
  expect(hold.holding).toBe(false)
  expect(hold.keyRelease('2')).toEqual([])
})

test('releasing a modifier of the binding stops, an unrelated one does not', () => {
  const hold = new HoldTracker()
  hold.press(binding('dictate-raw'), 0)
  expect(hold.keyRelease('Shift_L')).toEqual([])
  expect(hold.modifiers({ ctrl: true, alt: true })).toEqual([])
  expect(hold.keyRelease('Control_R')).toEqual([{ type: 'stop' }])

  hold.press(binding('dictate-raw'), 0)
  expect(hold.modifiers({ ctrl: true, alt: false })).toEqual([{ type: 'stop' }])
  expect(hold.holding).toBe(false)
})

test('Esc cancels, and nothing else on the keyboard does', () => {
  const hold = new HoldTracker()
  expect(hold.keyPress('Escape')).toEqual([])
  hold.press(binding('dictate-4'), 0)
  expect(hold.keyPress('a')).toEqual([])
  expect(hold.keyPress('Escape')).toEqual([{ type: 'cancel' }])
  expect(hold.holding).toBe(false)
})

test('the watchdog ends a hold that never saw a release', () => {
  const hold = new HoldTracker()
  hold.press(binding('dictate-5'), 1000)
  // The app ends a dictation at 300 s: the watchdog never cuts one short.
  expect(hold.tick(1000 + 300_000)).toEqual([])
  expect(hold.tick(1000 + WATCHDOG_MS - 1)).toEqual([])
  expect(hold.tick(1000 + WATCHDOG_MS)).toEqual([{ type: 'stop' }])
  expect(hold.tick(1000 + WATCHDOG_MS + 1)).toEqual([])
})

test('the window binding is a one-shot and never holds', () => {
  const hold = new HoldTracker()
  expect(hold.press(binding('dictate-window'), 0)).toEqual([{ type: 'window' }])
  expect(hold.holding).toBe(false)
  hold.press(binding('dictate-2'), 5)
  expect(hold.press(binding('dictate-window'), 6)).toEqual([{ type: 'window' }])
  expect(hold.holding).toBe(true)
})

test('an abort stops a hold in progress once', () => {
  const hold = new HoldTracker()
  expect(hold.abort()).toEqual([])
  hold.press(binding('dictate-2'), 0)
  expect(hold.abort()).toEqual([{ type: 'stop' }])
  expect(hold.abort()).toEqual([])
})

test('paste keys become ordered key events', () => {
  const shiftInsert = pasteEvents('shift-insert')
  expect(shiftInsert).toEqual([
    { keyval: 0xffe1, pressed: true },
    { keyval: 0xff63, pressed: true },
    { keyval: 0xff63, pressed: false },
    { keyval: 0xffe1, pressed: false },
  ])
  const ctrlShiftV = pasteEvents('ctrl-shift-v')
  expect(ctrlShiftV.map((e: any) => `${e.pressed ? '+' : '-'}${e.keyval.toString(16)}`)).toEqual([
    '+ffe3', '+ffe1', '+76', '-76', '-ffe1', '-ffe3',
  ])
  expect(pasteEvents('ctrl-v')).toHaveLength(4)
  expect(pasteEvents('none')).toBeNull()
  expect(pasteEvents('anything')).toBeNull()
})

test('only the exact indicator title is the indicator', () => {
  expect(INDICATOR_TITLE).toBe('eclume · ditado · indicador')
  expect(isIndicatorTitle('eclume · ditado · indicador')).toBe(true)
  expect(isIndicatorTitle('eclume · ditado')).toBe(false)
  expect(isIndicatorTitle('eclume · ditado · indicador 2')).toBe(false)
  expect(isIndicatorTitle(null)).toBe(false)
})

test('the indicator is centred under the top bar with an 8 px gap', () => {
  expect(INDICATOR_GAP).toBe(8)
  const frame = { x: 0, y: 0, width: 200, height: 48 }
  expect(indicatorPosition({ x: 0, y: 32, width: 1920, height: 1048 }, frame)).toEqual({ x: 860, y: 40 })
  // A secondary offset, an odd width and a work area that does not start at the origin.
  expect(indicatorPosition({ x: 1920, y: 27, width: 1367, height: 700 }, { ...frame, width: 201 })).toEqual({
    x: 2503,
    y: 35,
  })
  // A frame wider than the area is still centred, never clamped.
  expect(indicatorPosition({ x: 0, y: 30, width: 100, height: 400 }, frame)).toEqual({ x: -50, y: 38 })
})

const win = (name: string, extra: object = {}) => ({ name, indicator: name === 'indicator', alive: true, ...extra })
const memory = () => new FocusMemory((w: any) => w.indicator, (w: any) => w.alive)

test('the focus goes back to the last window that was not the indicator', () => {
  const memo = memory()
  const editor = win('editor')
  const indicator = win('indicator')
  expect(memo.focusChanged(win('terminal'))).toBeNull()
  expect(memo.focusChanged(editor)).toBeNull()
  expect(memo.focusChanged(indicator)).toBe(editor)
  // The indicator is never remembered: asking again still returns the editor.
  expect(memo.last).toBe(editor)
  expect(memo.restore()).toBe(editor)
})

test('the focus is not returned to a window that is gone, or when none was focused', () => {
  const memo = memory()
  expect(memo.focusChanged(win('indicator'))).toBeNull()
  expect(memo.restore()).toBeNull()
  const gone = win('gone')
  memo.focusChanged(gone)
  gone.alive = false
  expect(memo.focusChanged(win('indicator'))).toBeNull()
  expect(memo.last).toBeNull()
  // No focused window at all changes nothing.
  const editor = win('editor')
  memo.focusChanged(editor)
  expect(memo.focusChanged(null)).toBeNull()
  expect(memo.last).toBe(editor)
})
