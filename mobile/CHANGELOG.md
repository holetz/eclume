# Changelog do app do celular

O que muda no app do celular do eclume (Android). A seção de cada versão é a nota do release: o
`deploy/release-movel.sh` a põe no `movel.json`. O formato segue o
[Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/) e as versões, o
[SemVer](https://semver.org/lang/pt-BR/); a norma está em
[versionamento.md](../docs/standards/code/versionamento.md).

## [Unreleased]

### Corrigido

- Com o envio automático desligado, o envio em segundo plano não mostra mais "enviando N" nem abre
  o serviço em primeiro plano sem enviar nada; "Sincronizar agora" segue igual.
- A recording no longer loses audio when the phone stalls for up to a minute; before, 3 seconds were
  enough. If a longer stall still loses some, silence takes its place, so the recording keeps its length
  and the markers stay where you put them (spec 821).
- Changing the microphone while the phone is stalled no longer loses the audio recorded up to the
  change (spec 843).
- A microphone that comes back while the phone is stalled keeps the recording's length: the time it was
  away becomes silence, where before it could be skipped (spec 847).
- The marker of audio lost while the phone is stalled stays where the silence is, also when the microphone
  changed during the stall; before, it could land where the audio was already back (spec 857).
- A recording no longer stays on the phone because of one of its details. If the server refuses one, such as an
  agenda type deleted in the meantime, eclume uploads the recording without it and says in the list what was left
  out. A recording with more than 1000 markers uploads with all of them. "Sync now" always tries again, also what had
  stopped after 10 attempts, and what was stuck goes up after the update (spec 924).

### Security

- The audio buffer library (ringbuf) moves to its fixed release, past RUSTSEC-2026-0293; eclume was not
  exposed to the flaw. PATCH (spec 786).

## [0.1.1] - 2026-10-01

Ainda não publicada.

### Adicionado

- "Gravar agora" pelo atalho do ícone.
- O microfone se reconecta sozinho quando cai no meio da gravação.
- Posição na fila de transcrição e estado do processador.
- Aviso quando o resumo fica pronto ou falha.
- Idioma da transcrição escolhido por arquivo, além do padrão da conta.
- App em inglês e português: as telas, as notificações da gravação e do envio e o atalho "Gravar
  agora" seguem o idioma da conta, senão o do aparelho, senão o inglês.

### Mudado

- O serviço de gravação não cai sem avisar.
- O sync em segundo plano é confiável e só usa o Wi-Fi de verdade.
- Estados do processamento com nome e motivo, iguais aos do web e do desktop.
- Estilos e contraste dos controles no Design System.
- A CA do servidor fica fixada de forma estrita, e o app acompanha a rotação para a raiz própria
  com restrição de nome.
- O identificador do app passa a ser `io.github.holetz.eclume.movel`, sem o domínio pessoal do
  autor. Como a versão ainda não foi publicada, nenhuma instalação existente é afetada.
- O APK passa a ser assinado por uma chave nova, com o titular `CN=eclume, O=Israel Holetz, C=BR`
  (SHA-256 do certificado em `mobile/certificado-release.sha256`).

### Security

- The recording queue's bundled SQLite moves to 3.54 (rusqlite 0.41), past CVE-2026-119375
  (RUSTSEC-2026-0459), and the `cookie` and `url` libraries to their fixed releases
  (RUSTSEC-2026-0594, RUSTSEC-2026-0592) (holetz/eclume#425).

## [0.1.0] - 2026-09-27

Ainda não publicada.

### Adicionado

- Primeira versão: gravador portátil com o serviço em primeiro plano, marcadores e sincronização
  com o servidor pelo Wi-Fi.
