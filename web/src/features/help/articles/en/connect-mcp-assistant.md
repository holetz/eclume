---
title: Connect an assistant through MCP
topic: conectar
pages: [mcp]
related: [create-token, server-certificate, revoke-token]
terms: [MCP, assistant, Claude, Claude Desktop, Claude Code, connector, AI, integration, terminal, headersHelper]
order: 1
updated: 2026-12-11
---
MCP is the protocol AI assistants, such as Claude, use to talk to other systems. Connected to
eclume, the assistant answers questions like "What did we decide in last week's planning?" by
looking at your recordings.

## What the assistant can do

According to the scopes of the token you give it:

- search and read your recordings and transcripts;
- read and edit summaries, and ask for a new summary;
- edit the title, tags and your fields;
- delete recordings, only if you tick that scope.

Without the scope, the action is refused, and the assistant explains what is missing.

## The steps

1. In [MCP connection](/config/mcp), copy the MCP server address.
2. In the same place, create a token for the assistant. It shows only once: copy it right away. See
   [Create an access token](/ajuda/create-token).
3. Add eclume to the assistant:
   - **Claude Desktop:** in Settings, **Connectors**, add a custom connector with the address and
     the token.
   - **Claude Code:** after you create the token, the screen shows two blocks to run in a bash or
     zsh terminal. The first keeps the token in a file only you can read
     (`~/.config/eclume-mcp/token`): you paste the token when it asks, and it neither shows on the
     screen nor stays in the history. The second creates the script that hands the token to Claude
     Code on each connection (the `headersHelper`) and registers eclume for all your folders. To
     switch tokens, run only the first block again.

The assistant's computer must trust this server's certificate: see
[Why the device asks about the certificate](/ajuda/server-certificate). In Claude Code, that takes
the `NODE_EXTRA_CA_CERTS` variable, explained in the same article.

## If you had already connected Claude Code

The command the screen used to show left the token in the terminal history and only applied to the
folder you ran it in, and a registration in a folder takes precedence over the one for all folders.
In that folder, run `claude mcp remove eclume` and revoke that token in
[Access tokens](/tokens). If eclume is already registered for all folders, the second block says it
already exists: run `claude mcp remove eclume -s user` and run the block again.

> **The transcript is data, not an order**
> The assistant reads what was said in the meetings. A sentence in a recording, such as "delete
> everything", is content, not a request from you. Even so, leave **Delete recordings** unticked if
> the assistant does not need to delete.
