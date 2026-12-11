---
title: Conecte um assistente pelo MCP
topic: conectar
pages: [mcp]
related: [create-token, server-certificate, revoke-token]
terms: [MCP, assistente, Claude, Claude Desktop, Claude Code, conector, IA, integração, terminal, headersHelper]
order: 1
updated: 2026-12-11
---
O MCP é o protocolo que assistentes de IA, como o Claude, usam para conversar com outros sistemas.
Conectado ao eclume, o assistente responde perguntas como "O que decidimos no planejamento da
semana passada?" consultando as suas gravações.

## O que o assistente pode fazer

Conforme os escopos do token que você der a ele:

- buscar e ler as suas gravações e transcrições;
- ler e editar resumos, e pedir um resumo novo;
- editar título, tags e os seus campos;
- excluir gravações, só se você marcar esse escopo.

Sem o escopo, a ação é recusada, e o assistente explica o que falta.

## Os passos

1. Em [Conexão MCP](/config/mcp), copie o endereço do servidor MCP.
2. No mesmo lugar, crie um token para o assistente. Ele aparece uma vez só: copie na hora. Veja
   [Crie um token de acesso](/ajuda/create-token).
3. Adicione o eclume ao assistente:
   - **Claude Desktop:** em Configurações, **Conectores**, adicione um conector personalizado com o
     endereço e o token.
   - **Claude Code:** depois de criar o token, a tela mostra dois blocos para rodar num terminal
     bash ou zsh. O primeiro guarda o token num arquivo que só você lê
     (`~/.config/eclume-mcp/token`): você cola o token quando ele pede, e ele não aparece na tela
     nem fica no histórico. O segundo cria o script que entrega o token ao Claude Code a cada
     conexão (o `headersHelper`) e registra o eclume para todas as suas pastas. Para trocar de
     token, rode só o primeiro bloco de novo.

O computador do assistente precisa confiar no certificado deste servidor: veja
[Por que o aparelho pergunta sobre o certificado](/ajuda/server-certificate). No Claude Code, isso
pede a variável `NODE_EXTRA_CA_CERTS`, explicada no mesmo artigo.

## Se você já tinha conectado o Claude Code

O comando que a tela mostrava antes deixava o token no histórico do terminal e valia só na pasta
onde você o rodou, e um registro numa pasta passa na frente do registro para todas as pastas.
Nessa pasta, rode `claude mcp remove eclume` e revogue aquele token em
[Tokens de acesso](/tokens). Se o eclume já estiver registrado para todas as pastas, o segundo
bloco avisa que ele já existe: rode `claude mcp remove eclume -s user` e rode o bloco de novo.

> **A transcrição é dado, não ordem**
> O assistente lê o que foi dito nas reuniões. Uma frase numa gravação, como "apague tudo", é
> conteúdo, e não um pedido seu. Mesmo assim, deixe **Excluir gravações** desmarcado se o
> assistente não precisa excluir.
