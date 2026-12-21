// `node --test desktop/opencode-plugin/tests/` names this folder, which Node 22 loads as a module
// (this file) rather than searching it: load every test file beside it, so a new one runs unlisted.
const fs = require("node:fs")
const path = require("node:path")

for (const name of fs.readdirSync(__dirname).sort()) {
  if (name.endsWith(".test.js")) require(path.join(__dirname, name))
}
