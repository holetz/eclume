// Marionette, the automation protocol built into Firefox: `<length>:[0, id, command, parameters]` over TCP.
// It is what opens the extension's own pages: WebDriver BiDi and content navigation refuse them.
import { type ChildProcess, spawn } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { type Socket, connect } from 'node:net'
import { join } from 'node:path'

const ELEMENT = 'element-6066-11e4-a52e-4f735466cecf'

export class Marionette {
  private socket!: Socket
  private process!: ChildProcess
  private buffer = Buffer.alloc(0)
  private next = 0
  private readonly waiting = new Map<number, (error: { error: string; message: string } | null, result: unknown) => void>()
  private gone!: Promise<unknown>

  /** A headless Firefox over `profile`, which is also its HOME: nothing of the person's is read or written. */
  static async start(profile: string, prefs: Record<string, string | number | boolean>): Promise<Marionette> {
    const user = Object.entries({ 'marionette.port': 0, ...prefs }).map(([name, value]) => `user_pref(${JSON.stringify(name)}, ${JSON.stringify(value)});`)
    writeFileSync(join(profile, 'user.js'), user.join('\n'))
    const marionette = new Marionette()
    marionette.process = spawn(process.env['ECLUME_FIREFOX'] as string, ['--headless', '--marionette', '--no-remote', '--profile', profile], {
      stdio: 'ignore',
      // MOZ_REMOTE_ALLOW_SYSTEM_ACCESS lets a test use Firefox's own context, to open the extension's pages.
      env: { PATH: process.env['PATH'] ?? '', HOME: profile, MOZ_REMOTE_ALLOW_SYSTEM_ACCESS: '1', MOZ_CRASHREPORTER_DISABLE: '1' },
    })
    marionette.gone = new Promise((resolve) => marionette.process.once('exit', resolve))
    await marionette.open(join(profile, 'MarionetteActivePort'))
    await marionette.send('WebDriver:NewSession', { acceptInsecureCerts: true })
    return marionette
  }

  private async open(portFile: string): Promise<void> {
    for (const until = Date.now() + 60_000; ; await new Promise((resolve) => setTimeout(resolve, 100))) {
      let port = 0
      try {
        port = Number(readFileSync(portFile, 'utf8'))
      } catch {
        // Not written yet.
      }
      if (port) {
        this.socket = connect(port, '127.0.0.1')
        break
      }
      if (this.process.exitCode !== null || Date.now() > until) throw new Error('Firefox did not start')
    }
    this.socket.on('data', (data: Buffer) => this.read(data))
    await new Promise<void>((resolve, reject) => {
      this.socket.once('error', reject)
      // The first message is the server's greeting.
      this.socket.once('data', () => resolve())
    })
  }

  private read(data: Buffer): void {
    this.buffer = Buffer.concat([this.buffer, data])
    for (;;) {
      const colon = this.buffer.indexOf(':')
      if (colon < 0) return
      const end = colon + 1 + Number(this.buffer.subarray(0, colon))
      if (this.buffer.length < end) return
      const message = JSON.parse(this.buffer.subarray(colon + 1, end).toString('utf8')) as unknown
      this.buffer = this.buffer.subarray(end)
      if (Array.isArray(message)) {
        const [, id, error, result] = message as [1, number, { error: string; message: string } | null, unknown]
        this.waiting.get(id)?.(error, result)
        this.waiting.delete(id)
      }
    }
  }

  send<T = { value: unknown }>(command: string, parameters: object = {}): Promise<T> {
    const id = ++this.next
    return new Promise((resolve, reject) => {
      this.waiting.set(id, (error, result) => (error ? reject(new Error(`${command}: ${error.error}: ${error.message}`)) : resolve(result as T)))
      const message = JSON.stringify([0, id, command, parameters])
      // A socket, not a document.
      // eslint-disable-next-line no-restricted-syntax
      this.socket.write(`${Buffer.byteLength(message)}:${message}`)
    })
  }

  /** The body of an async function, run in the current window with `args`. */
  async run<T>(script: string, args: unknown[] = []): Promise<T> {
    const reply = await this.send('WebDriver:ExecuteAsyncScript', {
      script: `const done = arguments[arguments.length - 1];
(async (args) => { ${script} })([...arguments].slice(0, -1)).then((value) => done({ value }), (error) => done({ error: String(error) }))`,
      args,
      sandbox: null,
    })
    // Null when the document went away under the script: the caller that polls asks again.
    const { value, error } = (reply.value ?? {}) as { value?: T; error?: string }
    if (error !== undefined) throw new Error(error)
    return value as T
  }

  /** The same in Firefox's own context, over the browser window. */
  async chrome<T>(script: string, args: unknown[] = []): Promise<T> {
    await this.send('Marionette:SetContext', { value: 'chrome' })
    try {
      return await this.run<T>(script, args)
    } finally {
      await this.send('Marionette:SetContext', { value: 'content' })
    }
  }

  async element(script: string, args: unknown[] = []): Promise<string | null> {
    const found = await this.run<Record<string, string> | null>(script, args)
    return found?.[ELEMENT] ?? null
  }

  async stop(): Promise<void> {
    await this.send('Marionette:Quit', { flags: ['eForceQuit'] }).catch(() => undefined)
    this.socket.destroy()
    const late = setTimeout(() => this.process.kill('SIGKILL'), 10_000)
    await this.gone
    clearTimeout(late)
  }
}
