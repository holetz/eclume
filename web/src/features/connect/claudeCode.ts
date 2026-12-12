/** Where the Claude Code setup keeps the token and its header helper: a directory only the user reads. */
const DIR = '~/.config/eclume-mcp'

// Every line but the last ends in `&&`, so the shell reads the whole list before `read` waits and a
// pasted block never feeds one of its own lines to `read`. `printf` is a builtin and keeps the token
// out of `ps`; the prompt is a `printf` because `read -p` is a coprocess in zsh.
const SAVE_TOKEN = String.raw`mkdir -p ${DIR} && chmod 700 ${DIR} &&
printf 'Token: ' && read -rs ECLUME_TOKEN && echo &&
(umask 077 && printf '%s\n' "$ECLUME_TOKEN" > ${DIR}/token) &&
chmod 600 ${DIR}/token; unset ECLUME_TOKEN`

// The quoted 'EOF' leaves $HOME and $(…) for the helper to expand when Claude Code runs it; the
// add-json argument is double-quoted, so $HOME expands now and the entry holds an absolute path.
function register(mcpUrl: string): string {
  return String.raw`cat > ${DIR}/headers.sh <<'EOF'
#!/bin/sh
tok=$(tr -d '[:space:]' < "$HOME/.config/eclume-mcp/token") || exit 1
[ -n "$tok" ] || exit 1
printf '{"Authorization": "Bearer %s"}\n' "$tok"
EOF
chmod 700 ${DIR}/headers.sh &&
claude mcp add-json --scope user eclume "{\"type\":\"http\",\"url\":\"${mcpUrl}\",\"headersHelper\":\"$HOME/.config/eclume-mcp/headers.sh\"}"`
}

/**
 * The Claude Code setup for a bash or zsh terminal: `saveToken` writes the token typed with
 * `read -s` to a mode 600 file, and `register` writes the `headersHelper` that prints the
 * Authorization header from that file and adds the server at user scope. The secret is not a
 * parameter, so no command can carry it.
 */
export function claudeCodeSetup(mcpUrl: string): { saveToken: string; register: string } {
  return { saveToken: SAVE_TOKEN, register: register(mcpUrl) }
}
