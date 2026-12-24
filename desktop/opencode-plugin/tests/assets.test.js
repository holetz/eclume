// What the plugin's folder must hold: every icon it names can be drawn, and every file reaches the
// installed copy.
const test = require("node:test")
const assert = require("node:assert/strict")
const fs = require("node:fs")
const path = require("node:path")

const dictation = require("../lib/dictation.js")
const hostIcons = require("./host-icons.js")

const root = path.join(__dirname, "..")
const installer = path.join(root, "..", "src-tauri", "src", "opencode_plugin.rs")

// The plugin's files relative to its folder, `/` separated. `tests/` is not installed, and
// `config.js` is written by the app with its own path.
const shipped = fs
  .readdirSync(root, { recursive: true })
  .map((name) => name.split(path.sep).join("/"))
  .filter((name) => fs.statSync(path.join(root, name)).isFile())
  .filter((name) => !name.startsWith("tests/") && name !== "config.js")
  .sort()

const ownIcons = shipped
  .filter((name) => /^icons\/[^/]+\.svg$/.test(name))
  .map((name) => path.basename(name, ".svg"))

/** The icons the plugin names: each pill state's, and every literal given to an `icon` field. */
function namedIcons() {
  const names = new Set()
  for (const state of ["idle", "recording", "transcribing"]) {
    for (const heard of [true, false]) {
      for (const loadingModel of [true, false]) {
        names.add(dictation.pillView({ name: state }, { heard, loadingModel }).icon)
      }
    }
  }
  for (const file of shipped.filter((name) => name.endsWith(".js"))) {
    // The value of each `icon` field, up to the next field: a literal, or a choice between literals.
    for (const [, value] of fs.readFileSync(path.join(root, file), "utf8").matchAll(/\bicon\s*[:=]\s*([^,}\n]+)/gi)) {
      for (const match of value.matchAll(/"([^"]+)"/g)) names.add(match[1])
    }
  }
  return [...names].sort()
}

test("every icon the plugin names is one of its own files or one of the host's", () => {
  const unknown = namedIcons().filter((name) => !ownIcons.includes(name) && !hostIcons.includes(name))
  assert.deepEqual(unknown, [])
})

test("the plugin's own icons are plain shapes drawn with currentColor", () => {
  assert.ok(ownIcons.length > 0)
  for (const name of ownIcons) {
    const svg = fs.readFileSync(path.join(root, "icons", `${name}.svg`), "utf8")
    assert.match(svg, /^<svg [^>]*viewBox="0 0 24 24"/)
    assert.match(svg, /stroke="currentColor"/)
    // The host sanitizes the file and falls back to a default icon without saying why.
    const elements = [...svg.matchAll(/<([^/\s>]+)/g)].map((match) => match[1])
    assert.deepEqual([...new Set(elements)], ["svg", "path"])
    assert.doesNotMatch(svg, /#[0-9a-f]{3}|style=|href=/i)
  }
})

test("every file of the plugin's folder is one the desktop app installs", () => {
  const source = fs.readFileSync(installer, "utf8")
  const start = source.indexOf("const FILES")
  const files = source.slice(start, source.indexOf("\n];", start))
  const installed = [...files.matchAll(/"([^"]+)",\s*include_str!\("\.\.\/\.\.\/opencode-plugin\/([^"]+)"\)/g)]
  for (const [, name, included] of installed) assert.equal(name, included)
  assert.deepEqual(installed.map((match) => match[1]).sort(), shipped)
})
