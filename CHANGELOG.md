# eclume changelog

What changes in the **product** — server, GPU worker, engines and web, which ship together in the
same deploy — for those who host it and those who use it. The apps have their own:
[desktop](desktop/CHANGELOG.md) and [phone](mobile/CHANGELOG.md). The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the versions follow
[SemVer](https://semver.org/); when each line is bumped and what goes in here is in
[versionamento.md](docs/standards/code/versionamento.md). The contract version (`info.version` of
v1) has its own line and each entry cites it.

## [Unreleased]

## [0.6.0] - 2026-12-29

### Added

- The browser extension lets the desktop app stop an automatic recording as soon as the call ends on the page, so a
  meeting no longer runs into the next one while the browser holds the microphone. Allow it once in the settings of the
  extension; it needs the desktop app 0.14.0 (extension 0.1.6, spec 947).

### Changed

- The browser extension leaves out what an organization writes after a speaker's name, as in "Alex Example - Branch 12".
  Two people of one call who would end up with the same name keep the whole one. It also no longer shows a sign on the
  page of the call: its icon and its popup say the state (extension 0.1.6, spec 947).

### For those who host

- No migration and no new, changed or removed environment variable. Contract 2.42.10, unchanged.
- The apps already installed keep working. The desktop app 0.14.0 installs the extension 0.1.6 and is the first that
  stops a recording at the end of the call; a copy loaded by hand is replaced with the package of the extension page.

## [0.5.1] - 2026-12-28

### Fixed

- The browser extension sends the title of a Teams call opened from the calendar. Teams names the tab with the section
  before the title, so every such call arrived without one. A call whose tab names a chat still goes with no title, so
  that a person's name is never taken for it (extension 0.1.5, spec 946).

### For those who host

- No migration and no new, changed or removed environment variable. Contract 2.42.10, unchanged.
- The apps already installed keep working. The desktop app 0.13.2 installs the extension 0.1.5; a copy loaded by hand
  is replaced with the package of the extension page.

## [0.5.0] - 2026-12-28

### Fixed

- Deleting a collection while a recording is being added to it, by an edit, an upload, the Agent or automatic filling, no
  longer leaves the deleted collection on the recording. A recording that already had one accepts edits again: before,
  every edit that sent back its collections was refused; now the deleted one is dropped (spec 910).
- Deleting a tag while a recording that has it is being edited, or while the agent fills its fields, no longer brings
  the tag back or leaves it only on the recording. Deleting the recording at that same moment no longer ends in a
  server error with the recording still there (spec 911).
- Deleting an account while the server clears its old pairing codes, or fails its abandoned summary adjustments, no
  longer makes one of the two fail: before, the deletion could end in a server error with the account still there. Each
  of the two sweeps now leaves what is being deleted at that moment for its next run (spec 922).
- An upload whose audio arrived whole, but whose app, phone or browser never came back to finish it, becomes a recording
  by itself about an hour later. Before, it waited for ever, out of sight. A device that comes back finds that recording
  (contract 2.42.9, spec 932).
- Four malformed requests are refused instead of ending in a server error: a signed audio or upload address, or a
  session's `X-CSRF-Token`, with a character outside ASCII; an upload whose media type has a control character or more
  than 1024 characters; and a sign-up with an e-mail of more than 254 characters, a limit `eclume-server admin create`
  has too. An account that already has a longer e-mail still signs in (contract 2.42.5, spec 913).
- An upload whose audio had already arrived whole when the server failed at the very end is finished on the next try,
  without sending the audio again, even after its deadline. Before, the app, the phone or the web found it expired and
  sent everything again, and the first copy stayed in the storage with no recording. Cancelling such an upload now
  removes its audio from the storage too (contract 2.42.8, spec 923).
- A list or a search asked for with a page cursor that eclume did not issue, holding a number too large or a character
  the database cannot store, is refused as an invalid cursor instead of ending in a server error; the same on MCP,
  where a search cursor that is not a number no longer answers the first page (contract 2.42.3, spec 895).
- `deploy.sh --plan` marks the versions with an older Valkey also after a deploy that started a newer one and
  stopped before it finished. Before, it printed `reachable` with no warning. It reads the image of the `redis`
  container on the host and, when it cannot, says `Valkey not checked against the redis container on the host`
  and why: treat that as the mark (spec 905).
- A tag is no longer replaced by another one. Two tags with no letter of the Latin alphabet, such as `会議` and `発表`, were
  taken for the same, and the recording got the one registered first: in an upload, an edit, MCP, an agenda type's default
  tags and the tags the agent fills, which dropped them. The agent also takes the registered tag it names, not its
  singular. Tags already replaced stay as they are, because nothing tells which ones they were (spec 925).
- A number too large for the database, or a text with a character it cannot store, sent when saving or searching on
  the API or on MCP, is refused naming the field instead of ending in a server error; and a new field or agenda type
  still goes to the end of a list whose last one has the highest position there is (contract 2.42.4, spec 906).
- An upload with a tag of more than 64 characters is refused before its audio is sent. Before, the whole audio went up
  and no recording was created. An upload that was already open with such a tag, or with a date, a duration or a marker
  outside the limits of today, now becomes a recording without that value (contract 2.42.6, spec 917).
- The log of the server no longer writes what was being stored when something fails: a database error used to print the
  values of the statement, which can be a summary, a segment, a name or an e-mail, and arq printed the arguments of each
  job. An error now says its class, SQLSTATE, constraint, statement without values, files and lines, in the API, the
  workers, the CLI and the migrations. The name of the agenda type the agent chose leaves the log too. A 500 answer
  carries its `X-Request-ID` and its log line the same `request_id`. The GPU worker's log does not change, and lines
  already written stay as they are (spec 927).
- One character the database cannot store in what an agent writes no longer costs the whole reply: before, it failed all
  the fields or the agenda type, and left a summary, an adjustment or a library question running. The character is taken
  out and the rest is kept. A summary or an adjustment that still cannot be stored now ends as failed (spec 918).
- An agent provider's API key and a platform secret follow one rule: one with a character no key has, or with a space or a
  line break at either end, is refused on its field when it is saved. One saved before is not used, and the summary, the
  fields or the conversation that needed it says to save the key again in the admin panel. When a provider cannot be
  reached, the message says why in plain words: address not found, connection refused, certificate not accepted. The old
  messages of that kind become a short one (contract 2.42.10, migration 050_failure_messages, spec 938).
- A change sent while its recording, its object or the account is being deleted, on the web and the MCP, no longer
  ends in a server error or in a refusal about something else, such as a name already taken: it says what no longer
  exists or, with nothing left to change, may answer as done (spec 869).
- Deleting an account while the nightly purge of old sessions, uploads and meeting tracks runs no longer makes one of
  the two fail: before, the deletion could end in a server error with the account still there, or the whole purge
  of that night was undone. The purge now goes account by account, and one that fails does not stop the others (spec 909).
- A PDF whose fonts are badly mapped can be attached to a conversation: before, one character the database cannot store
  ended in a server error. The same character in a transcript no longer costs the whole transcript, nor leaves a failed
  transcription running; and a reply made only of such characters is an empty reply, tried again, not a summary with
  nothing in it. An agent's API key with one is refused on its field (spec 919).
- A platform secret sent to the API with a space or a line break at either end is refused, naming the field, instead of
  being trimmed without saying so. The panel already sends it without them, and what is stored does not change
  (contract 2.42.7, spec 919).
- A dictation is no longer lost over a character that cannot be encoded in what the engine heard, nor a Word file of the
  Agent or of a recording's export over one that the format does not hold: each ended in a server error. The character
  is left out and the rest is kept; in the case of the file, what is stored does not change (spec 929).

### For those who host

- **Migration** `050_failure_messages`, not destructive: rewrites the stored failure messages that carried the words
  of an HTTP client or of the system. Data only, and the server of the version before runs on it (spec 938).
- No new, changed or removed environment variable.
- Contract 2.42.10. The apps already installed keep working; the desktop app 0.13.1 goes with this version.

## [0.4.0] - 2026-12-26

### Added

- Browser extension page: download the extension for Chrome and Edge from your own server, follow the steps
  and connect it with a link code. On a recording, eclume says when a name or the title came from the meeting,
  lets you accept or refuse a suggested name (the meeting does not bring back a refused one, or one you unlink; voice recognition can still link that
  person) and
  offers to split a recording that holds two calls (contract 2.42.0, migration 049_meeting_names, spec 808).
- Meeting tracks: a client can send what a Teams or Google Meet call page shows (title, start, end and
  who spoke when), and the server matches it to the recording of the same period. A title you did not
  write takes the meeting's, unnamed speakers are linked to the person of that name or get it as a
  suggestion, and two calls in one recording are reported with the point to split them. Once you
  edit who speaks in a recording, the track only suggests names there, even after a new
  transcription, and an edit made while a track is being applied is not overwritten. A title you wrote stays yours on the parts of a split recording. A track with no recording is deleted after 7 days (contract 2.41.0, spec 805).
- Browser extension for Chrome and Edge, loaded by hand: on Teams web calls it reads the title, the limits and
  who speaks from the captions, and sends them to your server as a meeting track when the call ends. It asks
  for permission for your server and for each site, shows on the page and on the icon when it is reading, and
  can be turned off per site and per call (spec 806).
- The browser extension also reads Google Meet calls: the title or meeting code, the limits and who speaks, turned
  on separately in the settings, as Teams is. Not yet proven on a live call (spec 807).
- The browser extension has its own version number that goes up with each change, and a copy installed by the
  desktop app updates itself when no call is being read (spec 818).
- **Migration** `048_meeting_tracks`, not destructive: adds the tables `meeting_tracks` and
  `meeting_track_parts`, with row-level security, and the column `recordings.speakers_edited`. No
  variable.
- Dictation warm-up: a client can ask for the model when a recording starts, so it loads while the
  person speaks (`POST /dictation/warm-up`), or stays if it was loaded. A model loaded this way and not
  used is given back after 7 minutes, so nobody holds the GPU without dictating (contract 2.40.0,
  spec 774).
- Dictations of up to 5 minutes, instead of 2 (contract 2.40.0, spec 774).

### Fixed

- A Redis that accepts connections and stops answering no longer leaves requests waiting with no end (spec 863).
  What you had already saved stays saved and runs later: splitting a recording, releasing one that waits for names,
  changing its agenda type and switching voices off. A preview, a library question, a dictation or a new sign-up is
  refused with an error to try again; a sign-in with the right password may still succeed. The admin Health page
  opens and shows Redis as down.
- Meeting tracks that meet other work on the same account (spec 809). A recording named by the track of another
  one goes on to its fields and summary, where it could stay waiting for names. Changing a recording's date,
  deleting one or splitting it matches the nearby tracks again, and an upload refused for its hash no longer takes
  the track of the call. Closing a track while its recording is being deleted no longer ends in a server error, nor
  does a date in year 1 or 9999, now refused as invalid. Suggested names follow an edit made while a track is
  being compared, and automatic filling no longer replaces a title the meeting gave meanwhile. Renaming, merging or
  deleting a collection, a tag, a person or an agenda type no longer fails when a track or another edit touches the
  same recordings, nor does turning off the naming of speakers. Deleting a recording or an account no longer fails
  while a tag, a marker or a summary of it is being saved, nor does changing the agenda type while a summary
  finishes. A storage that answers slowly while a transcript is saved no longer holds the other changes of the
  account.
- Changing a field's kind while the field or the account is being deleted, and forgetting a person's voice while a
  recording of theirs is being transcribed again or the account is being deleted, no longer end in a server error,
  nor does turning voice samples off while a new transcription that brings no voices is saved. Forgetting a voice
  while a new transcription is saved no longer leaves the vector or the sample it wrote (spec 872).
- Turning voice samples off while a speaker is being linked to a person, or a suggested meeting name is being
  accepted, no longer leaves that speaker's voice sample stored. The link stays (spec 882).
- Agent: leaving the page while a conversation is being created no longer pulls the person into it; returning before
  it ends shows the question on its way, instead of an empty box that let it be sent twice, in two conversations.
  A question or a file that fails shows its error in its own conversation whenever it is opened, naming the files,
  and a notice says it when the person is on a page outside the conversations or on an empty new one. What is typed is kept, with the skill
  picked, on a visit to another page, until the tab is reloaded or the session ends. A skill picked in one
  conversation is no longer picked in the next (spec 749).
- Browser extension 0.1.4: a failed attempt to connect no longer gives back the permission of the address that
  another attempt saved meanwhile, when the extension cannot read its storage (spec 878).
- Browser extension 0.1.3: the settings page and the popup keep their texts when the browser returns no
  translations right after the install; a connection made takes away an old "could not save" line, and a
  deletion that was saved is no longer said to have failed; a failed attempt to connect no longer keeps the
  permission of an address that was not saved nor gives back that of a saved one; turning a call off on the page
  reaches the icon and the popup at once; a call left after its start went unanswered ends; and a speaker with
  no name is reported even when the caption leaves quickly (spec 811).
- Restoring a backup copies the audio into MinIO 2 objects at a time, so that MinIO is not killed for
  running out of memory. `restore-backup.sh --test` now says what it could not delete from production and
  fails, and no longer replays the database roles, which could bring back old passwords. The final script
  was not run against a real storage: the limit of 2 rests on an earlier reproduction with `mc mirror` on a
  throwaway MinIO, and the rest on tests with a fake `docker` (spec 799).
- The first dictation after a pause no longer fails while the GPU worker loads the model or restarts:
  the server waits up to 5 minutes for the text. A worker that is down still fails at once, and one that
  dies with the dictation, within a minute (spec 774).
- On the recording page, a click is no longer lost when a notice or content that arrives late moves or
  covers the button before the mouse is released: "Copiar com título" always answers, with the copy done
  or with the notice that it failed (spec 782).
- The nightly restore rehearsal can reach its end, which it never had: it waits for the final Postgres
  server, no longer takes production's password for its own database, checks the root in use after the CA
  switch and serves its smoke behind production's headers and body ceilings. It now also proves that the
  data came back, comparing the rows of every table with the dump (spec 797).
- While Redis does not answer, these requests end within seconds instead of waiting for it, and say what was
  really saved (spec 846). Cancelling a transcription cancels it, and deleting a recording or an account confirms
  the deletion; the GPU may still finish that audio, and its result is discarded. A finished upload, a new
  transcription and the admin's retry stay queued and go to the GPU a few minutes later, once Redis is back. An
  Agent action that could not start says so at once and changes nothing: ask the Agent again. Finishing an upload,
  signing in or deleting your account during the outage may give an error with nothing changed: try again. A
  Redis that is only slow still completes them.
- While Redis does not answer, the library and the page of a recording open again within about 2 s when a
  recording is being transcribed, instead of never: the recordings appear without live progress until Redis
  is back (contract 2.42.1, spec 738).
- A date whose instant in UTC is less than a day from year 1 or year 9999, in a filter, a written date or a
  token's expiry, is refused with a message naming the field instead of ending in a server error; the same on
  MCP. Such a filter that was answered before is now refused too. A cursor the server issued keeps working
  (contract 2.42.2, spec 866).
- The limit of 3 summaries in progress per account now holds for requests sent at the same moment, from the
  web, the MCP or the Agent; the refused ones are not charged (spec 738).
- Asking for a summary, or for an adjustment to it, while the recording or the account is being deleted no
  longer ends in a server error: it answers as if the deletion had come first, and charges nothing
  (web, the MCP and the Agent; spec 848).
- The CPU engine (without a GPU) transcribes again: with the `av` that was locked, it failed to open every
  audio. The new `av` also carries the fix for a memory corruption when decoding custom channel layouts
  (spec 789).

### Removed

- GitHub issue forms: Issues are disabled and specs live only on the git backend; contributors
  propose changes and ask questions through pull requests (spec 769).

### Security

- Vite 8.3.8 in the web build toolchain, past CVE-2026-140097 (a development server exposed to the
  network could run code on the machine). The served files are not affected (spec 800).
- pypdf 7.4.2 closes CVE-2026-150312: a small crafted PDF attached to the Agent could take hundreds of
  MB of the server's memory. A PDF that crosses one of pypdf's limits is now refused as unreadable, and
  the text extracted from some PDFs, mostly those made with TeX, has more accurate spacing (spec 783).

### For those who host

- `ECLUME_DICTATION_ASR_TIMEOUT_S` defaults to 300 (it was 45). An environment that sets it keeps its
  own value and, if lower, the old failure. No migration, no new variable and no new Redis grant
  (spec 774).
- The Caddy of the compose takes 11 MiB on `/api/v1/dictation/transcriptions`, and 9 MiB on the rest as
  before. A reverse proxy of your own needs the same, and to wait longer than 5 minutes for
  `/api/v1/dictation/*` (spec 774).
- The Redis of the compose keeps up to 64 MB of dictations that the GPU worker has not read yet
  (`client-output-buffer-limit pubsub 64mb 0 0`), and the deploy recreates its container. A Redis of your
  own needs the same line; keep `ECLUME_REDIS_MAXMEMORY` (160 MB) well above it (spec 774).
- The server holds at most 256 MiB of dictations at once (27 of 5 minutes) and answers 503 to the next
  one: keep `ECLUME_MEM_SERVER` at 768 MiB or more (spec 774).
- Contract 2.40.0. Deploy the server before the apps: an updated app records 5 minutes, and an older
  server refuses more than 2. Apps from before it keep dictating as before, with their own shorter
  limits: the desktop app gives up at 110 s and its OpenCode plugin at 70 s, until they are updated
  (spec 774).
- `av` goes from 19.0.0, yanked from PyPI, to 18.1.1, in the GPU worker image as well: rebuild it to get
  the fix. An environment without a GPU runs `uv sync` again. No migration or new variable; the contract
  does not change (spec 789).
- `deploy.sh --plan` lists the versions a `--rollback` can reach and warns when there is none or when the images
  of the version in production are not kept (spec 798).
- `deploy.sh --plan` also marks the version in production when its Valkey cannot read the data of the version
  being deployed. There is no proved way to run `--rollback` to a marked version, and the script does not
  refuse it: the production runbook says not to, and to revert on `main` and deploy instead (spec 887).
- `deploy.sh --plan` says `Valkey not checked against <commit>` on a version it calls reachable when the commit
  in production, or the one being deployed, is not in the checkout. Before, it printed `reachable` with no
  warning. Treat it as the mark above until you fetch that commit (spec 900).

## [0.3.0] - 2026-12-16

### Added

- Community files for the public repository: `SECURITY.md`, project rules in `CONTRIBUTING.md` and issue forms (#255).
- Required speaker naming: with the account preference turned on, the agent chain waits for every
  speaker to have a name, with the `speakers` step and the "Aguardando locutores" notice (contract
  2.22.0, #144).
- Agent in place of Questions: stored conversations, input and output files, and the session
  history (contract 2.23.0, #142).
- User skills in the Agent, and actions on the workspace that the agent proposes and the person
  confirms (contract 2.24.0, #145).
- Voice note transcribed with a single speaker and, when re-transcribing, the expected number of
  speakers (`min_speakers`/`max_speakers`; contract 2.25.0, #175).
- Audio retention: each account can choose how many days the server keeps the audio of its
  recordings, the admin can set a ceiling, and a daily job deletes the audio past the window while
  the transcript, summary and chat stay (contract 2.29.0, #179).
- Account locale: each account has a product locale (`en`, the default, or `pt-BR`), read and
  changed at `/me/locale`; summaries, field values, the adjustment chat and the Agent answer in the
  owner's locale (contract 2.30.0, #248).
- Web interface in English and Portuguese: the app follows the account locale (else the browser
  language), switches in place at Settings › Account, loads only the active language, and shows
  every API error in it (#249).
- The library, the recording page, import, search, people, custom fields and agenda types,
  collections and tags in English and Portuguese, with the pipeline steps and reasons shared with
  the apps (#250).
- The administration panel, the Agent, the automatic processing overview and the help center
  (its frame, search and topic names) in English and Portuguese (#251).
- The help center articles and frequently asked questions in English and Portuguese: the center
  and the drawer show the active locale's articles, with English slugs (#252).
- Split a recording after the fact on the web: **Split…** cuts it at a marker or at the player's
  position into two recordings, each transcribed and summarized on its own, or keeps only the part
  before the cut; a failed split leaves the recording as it was (contract 2.31.0, #402).
- Dictation on the server: a short clip (up to 120 s) comes back as text in the same request,
  without waiting for the meeting queue, optionally rewritten by one of the account's templates (two seeded by
  default); neither the audio nor the text is stored (contract 2.32.0, #433).
- Silence compaction before transcription: the GPU worker cuts every silence of 3 s or more inside
  the audio (below −40 dB after loudness normalization, where every channel is silent) down to
  0.5 s on each side, so long recordings with pauses transcribe faster; segment and word times
  still match the original audio. The admin tunes or turns it off at Admin › Audio, and
  `engine_info.preprocess` records the cuts and the time removed (contract 2.33.0, #439).
- High-pass filter in audio preprocessing: a 2-pole filter at 80 Hz before noise reduction removes
  rumble and hum, with its own step in the admin Audio page and in the job's step record (contract
  2.34.0, #474).
- Sequential ASR decoding for meetings, chosen at Admin › Transcription: it re-decodes a passage
  whose output comes out repeated or skips speech, on the same resident model, at about a third more
  time per job on the host GPU; batched stays the default, and `engine_info.decoding` records the mode that ran
  (contract 2.35.0, #471).
- A glossary per agenda type: after the type is settled, the server corrects near spellings of the
  glossary's proper names and terms, and of the account's people names, in the timed segments of
  the transcript, keeping each replaced ASR spelling on the word (`original`, transcript schema
  1.3) and never touching a segment edited by hand. The admin chooses at Admin › Transcription
  whether people names also go to the ASR as hotwords (automatic: only with sequential decoding);
  `engine_info.vocabulary` and `engine_info.correction` record counts and hashes, never the terms
  (contract 2.36.0, #473).
- Split a segment in the transcript editor: **Split** beside **Fix** cuts an utterance at a word,
  previews both parts and gives each its own speaker, so a question fused into its answer or a
  passage given to the wrong voice can be corrected; the times come from the word timings, so the
  split comes before a text fix. A split over a transcript that changed meanwhile is refused with
  409 `transcript_changed` and writes nothing; migration `044_segment_split` lets the API insert the
  new segment (contract 2.37.0, #475).
- Enhanced audio for listening: the GPU worker makes a denoised, loud copy of each recording with
  the speakers levelled, on the original's timeline, and the recording page plays it by default;
  the "Áudio realçado" toggle beside the speed switches to the original, and each browser keeps the
  choice. The uploaded original stays the source for retranscription, the split and voice samples,
  and audio retention deletes both. `GET /recordings/{id}/audio` takes `variant` and `Recording`
  gains `listening_audio`; migration `045_listening_rendition` stores the rendition's key
  (contract 2.38.0, #481).

### Fixed

- A recording with a long silence inside a passage no longer fails at alignment for lack of GPU memory:
  a passage over 30 s is aligned on its speech only, and one that still cannot be aligned keeps its
  text without word times, with the warning `alignment_partial` in `engine_info` (#753).
- When another account signs in from a second tab and this tab reads the session again, the library,
  the text being typed and the files waiting to be imported of the previous account no longer stay on
  screen: the page starts over for the new account, which loads its own content, with a notice saying
  that what the previous account had typed and not yet sent was discarded (also shown after a sign-in,
  sign-up or password reset in the tab). The files still waiting in the import queue are never converted
  or uploaded after the change, and a save of the previous account that is still waiting for the network
  when the page sees the change is dropped (on a normal reconnect it can go out first, as the new account;
  the server now refuses it when the page sends its account, see #748 below). A late error of the previous account's save is not shown to the new account. Limits: a
  save the previous account's tab sends before it reads the session again carries the cookie of the
  account that signed in (the tabs share it; from a page that sends its account, #748 refuses it), and the address stays, so a search in the previous
  account's URL runs as the new account. The same account renewing its session keeps the page, the
  typing and the import queue (#742). A summary draft kept after sign-out is still given back only to
  the same account.
- A tab that another account has outdated can no longer write as the new account: the web page now sends
  the id of the account it was loaded for (`X-Account-Id`) with every request, and the server refuses a
  session request whose id is not the session's account with 403 `account_mismatch`, before any record,
  file, charge or job is made (contract 2.39.0). The page then reads the session again and shows the
  account change of #742 with the new account's content; the refused request is not sent again, so what
  was typed is lost with the old page, as in #742. The check is a comparison on the session row the
  server already reads: no extra database or Redis call, and the refusal names neither account. Proved
  with real services on uploads (create, part URLs, complete), edit, delete, reads, the Agent and people,
  and with mocked requests on the page. Absent header, bearer-token clients (desktop, phone, MCP, API
  tokens), sign-in, sign-up, reset and the admin panel behave as before. Limits: a tab opened before this
  version is deployed sends no header and stays unprotected until it is reloaded; `GET /me`, which is how
  the page learns its account, is sent without it; the audio player, the voice-sample player and the
  Agent file link cannot carry a header: they only read, isolated by account, and the signed part-upload
  URL writes only into the upload its own account created, which `complete` then checks (#748).
- Back on a tab another account has outdated, the first read of Pessoas, Agente or Tags (every session read
  carries the page's account) is refused, is never shown or retried as an error of the page, and the new
  account's content never appears under the previous account's name: the page shows the account change of
  #742. A tab that comes back to the page now reads the session again (one `/me` request per return), because
  a screen shown from a fresh cache makes no request that could be refused. Proved through the real page for
  the three routes (#748). Limit: a tab that is never refocused and makes no request keeps showing the previous
  account's own content, under its own name, until it does.
- After a refusal (403, 404 or 410) of the fields of a recording, the page keeps in memory only the
  fields whose form is open, and nothing once the form closes (#742).
- Web, Agent: the text typed in the question box now belongs to its conversation. Opening another conversation from
  the sidebar, a link or back and forward no longer shows it there or sends it there; going back shows it again. A
  question that fails keeps its text, and its error, in the conversation it was asked in, also after opening another
  one; the first question keeps its text with the conversation it creates and no longer pulls the person away from
  the one they opened meanwhile (it goes to the created conversation only if the person is on the new-conversation
  screen when it is created; leaving the Agent page meanwhile behaves as before, except that after opening another conversation and then leaving
  the page, the page does not go to the created one, though the question or file still reaches it; and after
  returning to the new screen and typing before the creation ends, the page goes to the created conversation with an
  empty box, the new text staying in the new screen); "Try again" leaves the draft as it is. Files not yet sent stay with their own conversation, as before: they are
  never shown or sent in another one and are still there on going back, and nothing is deleted when leaving. Attach
  is now blocked while a question is being sent or a conversation created, as Send is, so it no longer opens a second
  conversation then; attaching a file and then pressing Send still behaves as before. Proved with mocked requests in
  the page's route. Limits: the text is kept only in the tab's memory (leaving the Agent screen, reloading or signing
  out loses it), and an upload still running when the person leaves lands in its own conversation (#744).
- Going straight from one person to another (browser back and forward, a link) no longer keeps the edit
  dialog open on the second one with the first one's details (#736). The Agent page no longer carries
  what is typed from one conversation to another (#744).
- Web, person and recording pages: a person's delete that ends after the person went to another person, or out of
  that area, no longer takes them to the list (it still does when the deleted person's own page is on show, also after leaving
  it, even through the list or another area, and coming back); a recording's delete that ends after leaving it and
  coming back now goes back to the library (it already did not navigate from elsewhere). A save of a person's details, a recording's summary, a field value or
  a transcript correction that fails after its form is gone (another record, coming back, another area, or a field
  form closed with Cancel or Esc) now says, in
  an alert in the shell, that the changes to it were not saved, without touching what is being edited on the other
  record. A field saved again while its first save is in flight waits for it, so the last text saved stays. A success
  stays silent, and nothing is shown or navigated after a sign-out or an account change. Other
  typed saves of the recording page (speaker names, marker notes, collections, agenda type) and a reload are not covered. Proved
  with mocked requests in the real pages (#746).
- The summary draft kept in the tab is stored with the recording and the summary it was typed for.
  A draft with no such mark, left by a version before this fix, is no longer offered in the summary
  editor, which says so and opens on the current summary: an unsaved summary edit made before the
  update in a tab still open is not restored (#736).
- Web: cancelling an import (conversion or upload, whichever engine) is final: progress, a result or an error that
  arrives after the cancel no longer puts the row back on "Convertendo" or "Enviando", so the row can be removed, the
  leave warning stops, and the next file goes on; a new try of the same file no longer receives the old run's progress.
  Proved with a mocked engine; no real conversion was cancelled in a browser here (#739).
- Web: the Reload button of the failed help drawer now asks before discarding typed text. The prompt promised in #729
  did not appear in Chromium, because it was registered in the same click that reloads; it is now registered while the
  error is shown and removed when it leaves, and asks only while text is typed. Proved in real Chromium (153 and 159)
  by a browser test of the `web-browser` pillar; other browsers are not covered by that test (#741).
- Going straight from one recording to another (for example from a notification) no longer
  carries an open edit over: the field form, the summary editor and the segment correction close,
  and the text typed on the first recording is never saved onto the second, including after
  choosing "Discard" at the leave warning (#733).
- Transcription: when a recording or account is deleted while its transcription runs, a failure, a cancellation or a
  late ingestion now queues whatever the GPU worker wrote (transcript, voice embeddings, listening copy) for deletion
  at once, through the retried deletion queue, instead of leaving it in the bucket until the weekly reconciliation
  (up to 8 days). The worker sends a new `transcription_cancelled` message when it stops a cancelled job; an old
  worker or an old server in the middle of a deploy keeps working, and a recording that still exists never loses a
  file to it (#714).
- Transcription: two narrow windows no longer leave the files of a deleted recording until the weekly reconciliation:
  an upload that lands while its own cleanup runs is queued too, and a GPU worker cancelled by the job timeout while
  it uploads tells the server only after the upload thread ended. A worker killed mid-job (`deploy.sh --interrupt-gpu`
  kills a job longer than the stop timeout) is now noted in Redis, and the next live worker, about a minute after it
  starts, tells the server for it; the startup sweep of work directories does the same on a persistent volume. A
  recording that still exists loses nothing, and an old worker or server in the middle of a deploy keeps working. Still
  left to the weekly reconciliation: a worker that never comes back, a Redis that lost the note, and an upload that
  outlasts the 300 s wait (#722).
- Recording page through a server outage: after the recording, its transcript or its summary was refused (not found,
  no permission), a later 5xx no longer brings the deleted content back; an unsaved segment correction survives a failed
  re-read of the transcript; the transcript's first load recovers by itself; a first load that keeps failing slows down
  to the same pace as a loaded one and says it is trying again, with the way back to the library (#713).
- Recording page: a recording refused during an outage no longer brings its content back when the page is reopened, and
  one recording's refusal never shows on another; the cache drops the recording, its summary and its transcript on a
  refusal, and the slow polling pace restarts after the outage ends or the page is left (#720).
- Web: the late answer of a previous session mostly no longer reaches the next one. The API client refuses the response
  of a request made under a session that ended since (sign-out, expiry, account deletion or another account signing in on
  the same tab) when its headers arrive or when the call fails (a dropped connection), before a save writes it to the
  cache or a 401 sends the next account to the login; the person sees the generic error for a refused answer. The
  fields' "Automático" toggle, which undoes an optimistic change on an error, writes nothing once the session changed,
  whatever the error. Not covered: a successful answer whose session ends while its body is being read, the admin panel
  (own session), and a call that does not go through the API client. A field form already open keeps what was typed when the read of the fields is
  refused (not found, no permission, gone), through a later 5xx and the recovery; the refused values themselves still
  leave the screen and do not come back, as before. A refusal of the recording itself still replaces the page, and the
  open edit is not kept there. The slow polling pace no longer restarts after one or two failed reads: it restarts only
  after a failure streak of at least 90 s (and still when the page is left or the network returns), so an outage shorter
  than 90 s keeps the slow pace once it is over (#725).
- Agent: an action whose worker is still running it is no longer failed as stale when its arq job key
  (24 h TTL, never renewed) has expired, and the stale check gives up after 2 s when Redis accepts the
  connection but never answers (and stops asking for 10 s after a timeout), so a hung Redis no longer holds the API's
  database connections (#712).
- A Redis that stops answering no longer lets a few requests take the API's whole database pool: the agent quota is
  charged between two short transactions instead of inside one (summaries, summary chat, the MCP `request_summary`
  tool and the dictation rewrite), every wait on the quota counter is bounded (a counter that does not answer refuses
  the request with `internal_error`, never lets it through, and the quota is refunded), `GET /me/usage` and the admin
  user pages read the request count after the transaction, and the Agent's stale-action check has one time limit for the
  whole read however many actions are stale, and a request cancelled while the quota is being charged or saved gets its charge back unless it was already saved and queued (a saved request is always queued, or marked failed and refunded if the queue fails or does not answer within 2 s, and a cancel during the save no longer skips the enqueue); a refund that Redis answers late still lands, in the background; an Agent question whose job could not be queued fails and frees the conversation instead of staying open, and the reply of a long Agent job is written without holding a lock or a connection during its file upload, still delivered when a poll had marked it expired (#719).
- Splitting a recording: when the account is deleted while a split is running and the split then fails, the parts it
  already uploaded are deleted at once instead of staying in the bucket until the weekly reconciliation; a split
  whose state could not be read still keeps them (#710).
- Agent: a failed action's card now says why in the account's language for every failure code (too many open
  summaries, internal error, expired, never started and nothing changed) and gives a generic text for a code it does not know, instead of the server's
  raw message; the recording and summary screens keep the content already loaded through a server outage, and a first
  load that fails with a 5xx recovers by itself at the growing pace (#706).
- GPU worker startup sweep: one unreadable directory in a shared `ECLUME_WORK_DIR` no longer stops the sweep of the
  job directories after it, and `<uuid>-original` and `<uuid>-metadata` are no longer taken for job directories and
  removed (#700).
- Recording page and agenda types: the leave dialog now says that every unsaved text (the segment correction and the
  summary edit) will be lost when more than one is pending, instead of naming only the first; inserting a title
  placeholder over itself no longer scrambles where the next typed characters land (#699).
- Splitting a recording: when the connection drops after the swap commit and its reply is lost, the worker no longer deletes the audio of the two parts (the only remaining copy of the meeting). It reads the split's stored state first: `done` keeps the parts, an unreadable state leaves them for the storage reconciliation, and a failure before the commit still deletes them and keeps the original (#698).
- Agent: a confirmed action whose job was lost (a failed enqueue or a worker that died for good) no longer stays
  "queued" or "running" forever; after 100 minutes it reads as failed, and the card says the change may have been partly
  applied. A late job never applies the change or overwrites that result (#686).
- Agent: a confirmed action that is still waiting in the queue (a long queue or a worker outage) or running is no
  longer failed after 100 minutes: it fails only when its job is gone, and runs when its turn comes. An action that
  never started fails with its own code, `action_not_started`, saying nothing was changed instead of claiming part was applied; if Redis cannot be read, nothing is
  failed (#705).
- Web: the waiting screens (recording, summary, chats, preview, link code, Agent) no longer stay stuck after a server
  restart or a network failure: the poll goes on through a transient failure and shows the finished result, the Agent
  answer, action card and preview keep reading as in progress meanwhile; a client error (4xx) still stops with the
  error (#685).
- Audio retention: a listening copy the GPU worker uploads after the purge is now queued for deletion as soon as
  its obsolete or failed ingestion arrives, instead of waiting up to a week for the storage reconciliation; and a
  purge that waited for the recording's lock while a retranscription committed no longer deletes the audio that
  retranscription needs (#680).
- Splitting a recording: a split still running is no longer replaced because it waited in the queue (the 30-minute
  window now counts from when the worker started it), and a worker whose split was replaced no longer swaps the
  original for its parts, so the app is not told the recording was deleted after a split that worked (#679).
- Agenda types editor: inserting a title placeholder returns the cursor to the title as soon as the field updates, so
  text typed in the next field right after can no longer land in the title (#692).
- Recording page: a speaker sample resumed with Retry after an audio failure stops at the sample's end again, instead
  of playing on (#675).
- Recording page: an unsaved segment correction and an unsaved summary edit no longer cancel each other's leave
  warning (the page asks once, whichever is open or typed in, even when the transcript loads after the summary edit
  began), the leave dialog goes away when a save in flight lands, opening an editor or typing no longer re-renders every
  segment of a long transcript, and a slow save of one segment no longer closes the next editor (#674).
- GPU worker: the startup sweep removes only the job directories the worker created (a shared `ECLUME_WORK_DIR` no
  longer loses other data), an unwritable work directory no longer stops the worker from starting, and a transcription
  callback stuck on one value keeps refreshing the progress so the job is not reaped as stalled (#681).
- Agent: an answer or a confirmed action no longer stays stuck on an error after one failed read (a network failure or a
  server restart): the screen keeps polling and shows the finished result; a client error (4xx) still stops with the
  error (#668).
- Audio retention: the listening copy of a recording whose transcription failed (or whose job was reaped) after the
  copy was uploaded is now deleted with the audio, every revision's copy included, and the weekly storage
  reconciliation removes the ones earlier failures left behind for recordings whose audio was already purged (#664).
- A recording split whose cut died (Redis failed at the enqueue, or the worker was killed) can be asked again at the
  same cut point: a split stalled for over 30 minutes is now failed and replaced by a new one instead of being returned
  forever (#663).
- A long transcription whose progress stays at the same stage and percentage (the last channel of a split, or an ASR
  restarted on the fallback model) is no longer failed as `job_stalled` while the GPU keeps working: the worker refreshes
  the progress every 30 s (#662).
- A GPU worker killed mid-job (out of memory, power loss) no longer leaves the meeting's audio under its work
  directory: at startup it removes the job directories of the dead process, and never one a live worker holds (#665).
- Web: a segment correction you have typed but not saved is no longer lost silently. Opening another segment's Fix,
  collapsing the transcript or leaving the recording now asks "Discard the correction?" first (an unchanged text never
  asks, and Esc still cancels at once) (#660).
- Importing the same file twice now finds it already in the library: the converted Ogg carried a random stream
  serial from the muxer, so every conversion hashed differently and the upload deduplication, and resuming an
  upload by hash after a reload, never matched. The serial is now fixed and the page checksums recomputed, for both
  the WebCodecs and the ffmpeg conversion (#659).
- Web: normal playback that crosses a speaker's voice-sample window no longer pauses by itself at the sample's end
  (only a sample the person asked for stops there), and Retry after an audio failure, or switching the audio variant
  twice before it loads, now resumes at the original instant instead of restarting from zero (#657).
- Import: only the files you confirmed with Send, or the one you retry, are uploaded. A file added while another
  one runs, or left ready when another is retried, now waits for Send, so its recording date and language are
  reviewed before they lock (#658).
- Voice identification: a retranscription's ingestion now takes the voice opt-out locks before it touches the
  transcript's embeddings, so it can no longer deadlock against the user opt-out or the admin switch-off and make
  that LGPD write fail with a 500 (#622).
- Voice identification: ingestion no longer stores speaker vectors, suggestions or auto-links for an account (or the
  platform) whose voice opt-out committed meanwhile — the check now locks the opt-out rows, so the purge sees what
  ingestion wrote — and confirming a speaker creates no sample for an opted-out account (#619).
- Retranscription: the listening rendition of the previous revision now enters the bucket deletion queue in the same
  transaction that stores the new one, so it no longer outlives audio retention when the cleanup after the commit
  fails (#617).
- Uploads: parallel uploads of one account can no longer both pass the storage or open-upload quota (the check now
  runs under a per-account lock), and two completions of the same content no longer answer 500 — the second
  deduplicates, and a unique violation that still escapes answers 409 (#613).
- Web: changing a recording's agenda type now refreshes the Fields panel, which showed the old title and lacked the new
  type's default tags until a reload, and editing the tags from it no longer drops those default tags (#610).
- Automatic collections: re-running them (retranscription, a split) no longer removes a collection the person picked at
  upload; the agent now remembers which collections it added (internal column `recordings.auto_collection_ids`, copied to
  the parts of a split) and removes only those (#599).
- Merging collections now recomputes `recordings.auto_collection_ids` in the same UPDATE: the source leaves it, and the destination stays the agent's only if the source was and the destination was absent or already the agent's. A collection the user chose (or merged into) is therefore never dropped by a later automatic run (#605).
- Deleting a person that voice identification had linked automatically (and the owner never confirmed) no longer fails
  with a 500: the delete clears the speakers' automatic-match score first, so the speakers are left with their label and
  no person (#598).
- `publish-desktop.sh` no longer swaps the root manifests for a release that lacks a platform of the current
  `latest.json` (a `--no-windows` release used to stop installed Windows apps from updating and drop the Windows
  download); it exits with a message, and `FORCE=1` overrides (#585).
- `publish-desktop.sh` now makes that refusal before replacing the version folder, so a refused same-version republish
  no longer deletes the installers the root manifest points at, and a root `latest.json` with `platforms: null` gets
  is read as having no platforms instead of failing with a Python traceback (#590).
- Transcription: a Hugging Face hub 5xx, 429 or connection error while loading the diarization model no longer reads as
  "no access" (the recording used to finish with one speaker and a warning telling the admin to accept the model terms);
  access is decided by the response status (401/403/404) and the job now fails with the retryable `transient_failure`.
  A killed or timed-out ffmpeg, a full disk, and a killed audio read fail with `transient_failure` instead of the
  permanent `audio_decode_failed`; a `MemoryError` reading the audio and the cuBLAS/cuDNN `ALLOC_FAILED` errors now
  take the `out_of_memory` path (batch halving, fallback model) instead of `asr_failed` (#593).
- Agent providers: an Anthropic error that arrives mid-stream (overloaded, API or rate-limit error inside a 200 response)
  and HTTP 408/409 from the Anthropic and OpenAI-compatible providers are now retried instead of failing the summary,
  step or chat reply for good, and the `claude-cli` provider no longer reads the digits `401` inside a usage-limit
  reset time or a request id as an authentication failure (#587).
- Host watchdog: a stopped or unreachable Docker daemon now raises a `docker` alert instead of ending the script silently,
  and the "GPU job queued for more than 2 h" alert counts from the dispatch, not from the time a job was held in the
  database by the fair queue (#582).
- Operator docs: the MCP smoke and `bootstrap-admin.sh` commands now pass the `--base`/`--email` flags they require, the
  local-development how-to names `ECLUME_S3_ENDPOINT_URL` for the GPU worker, and the desktop install guide names
  `--unsigned` (#574).
- Web and desktop inputs now stop at the server's limits instead of sending values the API rejects: the
  dictation template name takes up to 80 characters and the instruction 4000; "Transcribe again" takes
  whole speaker counts from 1 to 30 with the minimum not above the maximum; the person form caps its
  fields, notes and tags (20 of up to 64 characters); collection name and description cap at 200 and 2000
  (#575).
- MCP `search_recordings` with a `query` now refuses `agenda_type`, `status`, `awaiting` and more than one
  tag with an error naming the filters full-text search supports, instead of silently ignoring them and
  returning unfiltered hits (#571).
- Switching a recording back to an agenda type that already has a finished automatic summary now makes
  that summary current again, with no new generation; a failed one no longer blocks a new generation,
  and a queued or running one still prevents a duplicate (#564).
- Switching a recording back to an agenda type while another type's summary is still generating no
  longer lets that stale summary become the current one: the switched-back type's finished summary is
  made current ahead of it, and the step keeps saying so (#567).
- A stale automatic summary can no longer become the current one under concurrent agenda-type changes:
  staleness is now decided by meaning (its agenda type or transcript revision no longer matches the
  recording's), not by `created_at`, which is only the transaction start (#561).
- When the recording's agenda type changes, the newest automatic summary now becomes the current one
  whichever generation finishes first: "newer" follows creation order, not the version a finishing
  summary may have raised by its own jump (#558).
- An LLM completion cut off at the output-token limit (Anthropic `max_tokens`, OpenAI-compatible and Ollama
  `length`) no longer saves as a finished summary: it fails with `provider_output_truncated`, which is
  not retried, and says to raise the provider's `options.max_tokens` (#553).
- Sequential decoding with the people-name hints on now decodes again, without the hints, a segment
  that repeats a hint name 3 or more times or stops mid-sentence before 10 s or more of silence (the
  invented name and the speech lost after it), and the job records `hint_hallucination_redecoded` in
  `engine_info.warnings`. Covered by unit tests only; the effect on real audio is not yet measured on
  the GPU, and the default stays hints off (#492).
- Sequential decoding no longer breaks one sentence into short capitalized segments: a segment that
  does not end a sentence is joined to the next one (silence under 1.5 s, at most 30 s), before
  alignment, so words, times and per-word speakers are unchanged. Covered by unit tests only; the
  segment count on real audio is not yet measured on the GPU (#494).
- A count of exactly one million (or another multiple of a million) in Portuguese showed the bare
  message key instead of the text; every plural now answers for every category of the language
  (#250).
- Re-transcribing with only the minimum or only the maximum number of speakers filled in keeps the
  platform limit on the empty side, as the help text promises; before, the whole pair was replaced
  and the ceiling disappeared (#216).
- A split cancelled by the worker's timeout or shutdown is now `failed` and its uploaded parts
  deleted; before, it stayed `running` for 30 minutes and the web kept polling it (#417).
- The 24 h GPU minutes quota charges the speech of a transcribed recording (the union of its
  segments) instead of the audio's full length, and nothing for a failed transcription; a job still
  open is charged its full duration until it closes. A long, mostly silent recording no longer
  holds the account's next recordings for a day, and the held recording's "resumes at" follows the
  same charge (#438).
- Silence compaction no longer fails with out-of-memory on long recordings with hundreds of
  pauses: the GPU worker copies the kept audio directly instead of building one ffmpeg filter
  expression per cut, so the recordings compaction exists for are now compacted (#448).
- A long recording whose speech detection runs out of GPU memory (pyannote's "batch_size is
  probably too large") is retried with a smaller batch and then the smaller model, like any other
  out-of-memory, instead of failing outright (#455).
- The GPU worker recycles itself when the host's `systemctl daemon-reload` takes the GPU away from
  its container, so the next recording no longer fails with "no CUDA-capable device"; the host's
  permanent fix (NVIDIA's `/dev/char` udev rule) is in host-setup.md (#455).
- A transcript segment is now cut where the speaker changes inside it, so a turn no longer carries
  the next speaker's first words; a run shorter than 2 words and 0.6 s at a turn boundary joins its
  neighbour. Each raw word may carry its own `speaker_id`, which the server drops on ingestion;
  recordings already transcribed keep their segments until re-transcribed (#472).

### Changed

- `deploy.sh`, `release-desktop.sh`, `release-mobile.sh` and `bootstrap-admin.sh` now resolve the
  host's Docker context like `gate.sh` does (`--context`, then `ECLUME_DOCKER_CONTEXT`, then
  `git config eclume.gateContext`), through the shared `deploy/context-lib.sh` (#380).
- Self-hosting without the maintainer's host: `deploy/gate.sh` and `deploy/release-mobile.sh` no
  longer default the Docker context to `gpu-host` (pass `--context NAME` or set
  `ECLUME_DOCKER_CONTEXT`; without either they exit 2), `deploy/smoke_prod.py` guards production only
  through `ECLUME_PUBLIC_URL`, `deploy/operator.env.example` lists the operator variables, and
  examples, fixtures and apps use the documentation address 192.0.2.10 instead of the maintainer's
  host. The subscription-token terms decision is recorded in the self-hosting guide (#258).
- License: eclume is now GPL-3.0-or-later (was MIT), for the server, GPU worker, engines and web
  and for the desktop and phone apps; the desktop crates adapted from Anarlog stay MIT.
  `NOTICE.md` records the third-party licence decisions (#324).
- The queue store is Valkey (`valkey/valkey`, BSD-3-Clause) instead of the `redis:7-alpine` image,
  whose Redis 7.4 is under RSALv2/SSPLv1. Same protocol, ACL and `redis` service. Valkey cannot
  read Redis 7.4's data: before the first deploy with this change, drain the queue and set
  `/srv/eclume/redis` aside, as the
  [cutover](docs/project/deploy-producao.md#one-time-cutover-from-redis-to-valkey) describes (#324).
- API errors are localized by their `code`: `title` and `detail` are now English, and the contract
  lists every code in `ProblemCode`. The agent prompts are English, with the output language taken
  from the account locale (contract 2.30.0, #248).
- Hosting scripts, flags and pillars in English: `deploy/pillars.sh` (pillar `audit`),
  `restore-backup.sh`, `watchdog.sh`, `publish-desktop.sh`, `publish-mobile.sh`,
  `release-mobile.sh`, and flags such as `deploy.sh --rollback`/`--no-gpu`/`--generate-env` and
  `gate.sh --status`; the old flags fail with "unknown flag". The full map is in
  [deploy/README.md](deploy/README.md) (#244).
- Python dependencies raised to clear the `audit` pillar: aiohttp 3.14.5, certifi 2026.10.23,
  filelock 4.2.4, opentelemetry 1.45.1, pillow 13.0.0 (GPU worker image only, through matplotlib),
  pypdf 6.21.2 (floor raised in `server/pyproject.toml`) and setuptools 84.2.1 (#296).
- Leaner server in CPU and memory, with no behaviour change: minimal queue probe, on-demand imports,
  `eclume-server worker` with the `eclume:default` and `eclume:agents` queues in a single process,
  configurable connection pool, the PAT's `last_used_at` every 60 s, upload without copying and a
  partial index of the open jobs (migration 033_indice_jobs_em_aberto, #150).
- Leaner production for those who host it: the SPA embedded in the Caddy edge (image `eclume-edge`,
  without the `web` service), a single CPU `worker` for the `eclume:default` and `eclume:agents`
  queues (without `worker-agents`; `ECLUME_AGENT_MAX_JOBS` becomes 2 in the compose), spaced-out
  healthchecks with `start_interval`, CPU weight per role, `memswap_limit` of 1.5 × the ceiling
  (`ECLUME_MEMSWAP_<SERVIÇO>`) and revised ceilings. The deploy removes the old containers, keeps
  the new edge alongside the old trios with `web` and prunes the build cache older than 7 days.
  `ECLUME_MEM_WORKER` replaces `ECLUME_MEM_WORKER_AGENTS` (still accepted);
  `ECLUME_MEM_WORKER_CPU` and `ECLUME_MEM_WEB` no longer apply. Requires Docker Engine 25 or newer
  (#151).
- Recording screen with the transcript in its own scroll area and the speakers in a collapsible
  block (#143).
- Expected speakers (`min_speakers`/`max_speakers`), when re-transcribing and in the admin limits,
  now accept 1 to 30 and reject a boolean with 422, instead of failing diarization after spending
  the GPU (contract 2.26.0, #191).
- The GPU worker's audio test fixture is now about 30 s of speech by two real speakers from
  Common Voice (CC0), in place of Piper synthetic voices whose licence did not allow a public
  repository; `make-test-audio.sh fixture` rebuilds it from pinned clips (#351).
- Sequential decoding with people names off as hotwords is the platform default: it removes the
  loops and dropped quiet speech of batched decoding, at about 23% more time per whole job. An
  installation still on the shipped batched + automatic pair moves to it; batched stays available
  at Admin › Transcription (contract 2.38.1, #493).
- Web: the import's conversion and upload code now load on demand instead of with the first screen, taking the initial
  JavaScript from 181,996 to 174,442 bytes gzip. A chunk that fails to load (an old tab after a deploy, a dropped
  connection) no longer reloads the page on its own while files are waiting to be sent, or while a form that uses the
  leave guard (the summary editor, the segment correction, the custom fields, the agenda types) has unsaved text: the
  failed load reaches the screen's own error, and the queued files stay in the queue. Leaving the page asks
  while any file is not yet sent. Remove and Cancel during the load stop the send. The two limits this left, both already
  in the previous version, are closed (#729): the page is no longer reloaded on its own while the person has typed in,
  or changed a select or checkbox of, a form still on the screen (the agent composer, chats, a person with its tags,
  tokens and the rest, not only the forms with the leave guard), whether or not it was saved: only the form leaving the
  screen ends it, and a text field outside any form holds it while not empty. A failure of the two shell chunks no
  longer reaches the full-page error: the help drawer shows the update message with a Reload button that asks with the
  browser's own prompt while text is typed, a logout over an upload in progress still asks, and the page and the queued
  files stay. The cost: after a successful save on a screen that stays open, a failed chunk shows its error with the
  reload button instead of reloading, and the drawer's Reload may ask when nothing would be lost. Not seen: a change made
  only by a button (the token presets), a lone select or checkbox outside a form, and text the app put in a field itself
  (#724).
- Web: a chunk of the import that fails to load with files queued now says so ("if you are offline, reconnect first;
  then reload the page and add the files again; the queued files are lost on reload") instead of blaming the connection,
  and this also covers a failed ffmpeg core or wasm download (any failure while the ffmpeg engine loads), which used to
  say "A conversão falhou." in Portuguese in the English interface. Known limit: if the ffmpeg worker script itself
  returns 404, the library may never answer and the file stays on "converting". Retry is no longer promised to load the chunk: whether a browser remembers a failed load, as
  the review of #724 reproduced in Chromium, was not verified here. The import code is no longer requested when the app
  is idle, so a failure of it cannot reload an untouched page or leave the import unusable before anyone used it; it
  loads on first use (#732).
- Web: the message for a failed load of the import code (the import chunks and the ffmpeg load) now says to reconnect
  and try again first, and to reload the page and add the files again only if that fails; it still says a reload loses
  the queued files. Whether the retry loads the code depends on the browser (a retry sent the file in one Chromium
  version and failed in another during review), so it is a suggestion, not a promise; nothing reloads by itself
  (#739).

### Deprecated

- The chat over the knowledge base (`/base-chat`), which the Agent replaces (contract 2.23.0, #142).
- The pt-BR names of the hosting env vars, still read as a fallback: `ECLUME_CA_NOMES`,
  `ECLUME_PULOS`, `ECLUME_BACKUP_DIA`, `ECLUME_ENSAIO_DIA`, `ECLUME_DEPLOYS_RETIDOS`,
  `ECLUME_STAGING_LOTE`, `VIGIA_*` and the publish `DESTINO`/`MANTER` give way to `ECLUME_CA_NAMES`,
  `ECLUME_SKIPS`, `ECLUME_BACKUP_DAY`, `ECLUME_REHEARSAL_DAY`, `ECLUME_DEPLOYS_KEPT`,
  `ECLUME_STAGING_BATCH`, `WATCHDOG_*`, `DEST` and `KEEP` (#244).

### Security

- Dependencies bumped past open Dependabot advisories: DOMPurify 3.4.17 (through Redoc, in the API
  reference page), nltk 3.10.4 and, in the web and phone app toolchains, Vite 8.3.6, Vitest 5.1.0,
  undici 8.12.4 and zod 4.6.7. torch stays at 2.8 because WhisperX 3.8.6 pins `torch~=2.8.0`.
- OpenTelemetry bumped past CVE-2026-126360: `opentelemetry-api` and `opentelemetry-sdk` 1.45.3,
  pulled in through FastAPI, the MCP SDK and pyannote-audio (#406).
- react-router bumped to 8.5.1 in the web, past GHSA-2rq8-3rm6-2w8f (denial of service through
  route-manifest path expansion) and GHSA-qhgm-jj2j-75wj (prototype pollution in the turbo-stream
  deserializer) (#419).
- The MCP connection screen no longer puts the token on the Claude Code command line, where it
  stayed in the shell history and in plain text in `~/.claude.json`. It now saves the token, typed
  with `read -s`, to a file only the user can read. It registers eclume for every folder (user
  scope) with a `headersHelper` that reads that file, and warns that Claude Code trusts the
  server's own CA only through `NODE_EXTRA_CA_CERTS` (#469).
- Claude Code can trust a server that issues from its own root again. Claude Code refuses a root
  that limits IP addresses, so the deploy now derives a twin of the root without that limit (DNS
  and e-mail names stay limited), served at `/downloads/eclume-root-mcp.crt`; the MCP connection
  screen and the help point Claude Code at it (#501).

### For those who host

- **Migrations**, none destructive: `030_marcacao_dos_locutores` (swaps the step `CHECK`s),
  `031_agente_conversas`, `032_agente_habilidades_e_acoes` and `034_audio_retention` (adds the
  account and platform retention settings and makes `recordings.audio_key` nullable).
- **Migration** `035_account_locale`, not destructive: adds `users.locale` and sets every existing
  account to `pt-BR`; accounts created afterwards take the browser's language (#248).
- **Migration** `036_recording_splits`, not destructive: adds the `recording_splits` table. The
  server image now installs Debian's `ffmpeg`, which the CPU worker runs to cut a split
  recording's audio; no new variable. Contract 2.31.0 (#402).
- **Migration** `037_dictation`, not destructive: adds the `dictation_templates` table and
  `users.dictation_seeded_at`, and gives the new `dictation` provider purpose to the provider that
  holds `summaries`. The compose's Redis ACL lets the `eclume-gpu` user publish and subscribe on
  `eclume:gpu:dictation*`, so Redis, the server and the GPU worker deploy together. No variable to
  set: the server reads `ECLUME_DICTATION_REQUESTS_PER_MINUTE` (30),
  `ECLUME_DICTATION_ASR_TIMEOUT_S` (45) and `ECLUME_DICTATION_REWRITE_TIMEOUT_S` (60), which the
  production compose leaves at their defaults. Contract 2.32.0; existing apps keep working (#433).
- **Migration** `038_transcription_job_charge`, not destructive: adds the nullable
  `transcription_jobs.charged_ms`, written when a job closes; no backfill, and no variable to set
  (#438).
- **Migration** `039_compact_silence`, not destructive: adds the enabled `compact_silence` step
  (−40 dB, 3 s, 0.5 s kept) to `platform_settings.preprocessing` and to its column default, leaving
  every existing step as the admin set it. No variable; the server and the GPU worker deploy
  together. Contract 2.33.0 (#439).
- **Migration** `040_highpass`, not destructive: adds the enabled `highpass` step (80 Hz, 2 poles) to
  `platform_settings.preprocessing` and to its column default, leaving every existing step as the
  admin set it. No variable; the server and the GPU worker deploy together. Contract 2.34.0 (#474).
- **Migration** `041_asr_decoding`, not destructive: adds `decoding: "batched"` to
  `platform_settings.asr` where the key is absent, so meetings keep decoding as before. No variable;
  the server and the GPU worker deploy together, and an old worker ignores the option. Contract
  2.35.0 (#471).
- **Migration** `042_people_hotwords`, not destructive: adds `people_hotwords: "auto"` to
  `platform_settings.asr` where the key is absent. With batched decoding, `auto` stops sending the
  account's people names to the ASR as hotwords; the admin can set `on` to keep them. Contract
  2.36.0 (#473).
- **Migration** `043_agenda_type_glossary`, not destructive: adds `glossary text[] NOT NULL DEFAULT
  '{}'` to `agenda_types` and `default_agenda_types`, and redefines `eclume_seed_user_defaults` to
  copy it. No variable; the server and the GPU worker deploy together. Contract 2.36.0 (#473).
- **Migration** `047_auto_collection_ids`, not destructive: adds the nullable `recordings.auto_collection_ids`
  (`uuid[]`), which holds the collections the agent added; existing rows stay NULL and no grant changes (#599).
- **Migration** `046_sequential_decoding_default`, not destructive: sets `decoding: "sequential"`
  and `people_hotwords: "off"` in `platform_settings.asr` where the row still holds the shipped pair
  (`batched` with `auto`, or either key absent), keeping every other key and any other combination
  the admin chose. An admin who chose `batched` with `auto` on purpose is moved too: set them back
  at Admin › Transcription. No variable; the server and the GPU worker deploy together, since an old
  worker ignores `decoding` and decodes batched. Contract 2.38.1 (#493).
- **New download** `/downloads/eclume-root-mcp.crt`, for Claude Code: with `ECLUME_TLS_CA=eclume` the
  deploy writes `secrets/ca/mcp-twin.crt` (`eclume-server ca twin`) and `publish-ca` serves it; with
  `local` it is the `local` root, and the twin goes out as `eclume-root-proxima-mcp.crt`. No
  migration and no variable. The twin limits only DNS and e-mail and shares the root's key: trust it
  only where Claude Code runs (runbook, "Root CA on the clients"; #501).
- **Migration** `045_listening_rendition`, not destructive: adds the nullable
  `recordings.listening_audio_key` with a CHECK that a recording whose audio retention deleted
  keeps no rendition. Existing recordings have none until they are transcribed again, and play the
  original. No variable; the server and the GPU worker deploy together, and an old worker sends no
  rendition. Contract 2.38.0 (#481).

## [0.2.0] - 2026-10-03

What landed in `main` after 0.1.0, before the versioning standard existed (#89 to #130, merged
between 2026-10-01 and 2026-10-02).

### Added

- Processing steps that resume on their own after a crash and can be cancelled (#96).
- Resumable upload for 7 days and complete deletion: deleting a recording or an account leaves no
  object in the bucket (#97).
- Traceable and reversible deploy: `/health` reports the image's commit and `deploy.sh --voltar`
  brings back a retained deploy (#92).
- Production observability and alerts: `eclume-server saude --json`, `vigia.sh` and the agent token
  expiry warning (#93).
- Encrypted off-host backup, with the secrets and the restore drill (#91).
- Per-account quotas (storage, file, open uploads, audio minutes and agent requests) and a fair GPU
  queue (#98).
- Position in the transcription queue and processor state (#117).
- Notice of a summary that is ready or has failed, in any client (#118).
- Password recovery through a single-use link generated by the admin (#119).
- Account that keeps no voice samples, and the screen that says what leaves the server (#116).
- Transcription language per account and per file (#121).
- First steps and empty states that teach, from the summary to the rule (#115).
- The server's own name-constrained CA, with rotation announced in the descriptor
  (`ca_next_sha256`) (#101).
- Browsable, offline API reference at `/referencia-api.html`, linked from the access tokens screen
  (#127).

### Changed

- Processing states with a name and a reason, the same on the web, the desktop and the phone
  (#114).
- Automatic processing settings and rules reorganized (#120).
- Transcription tied to the revision end to end (#95).
- Hardened server: body limits, security headers, login attempts and scopes (#99).
- Production services isolated and memory-limited; MinIO and Redis with per-service credentials
  (#94).
- The summary provider no longer requires a proprietary binary: the `claude` CLI in the image
  becomes the host's choice (#129).
- Web on a data router, with per-route errors and a protected summary draft (#110), resilient to
  network loss, expired session and account switching (#111), with smooth long transcripts (#112)
  and on the Design System, with the control contrast fixed (#122, #130).
- `owner` and `created_by` marked deprecated in v1: they stay filled in and leave in `/api/v2`
  (contract 2.11.0, #100).
- Toolchains, images and dependencies pinned and updated (#90).

### For those who host

- **Migrations**, none destructive: `024_exclusao_no_armazenamento`, `025_validade_da_chave`,
  `026_cotas_e_fila_justa`, `027_redefinicao_de_senha`, `028_conta_sem_amostras_de_voz` and
  `029_idioma_da_conta`.
- **New variables** in the production env (the template is `deploy/.env.prod.example`):
  - `ECLUME_CLAUDE_CLI` (`0` or `1`), **required**: the deploy refuses an env that does not declare
    it; `1` keeps the `claude-cli` provider's CLI in the image.
  - `ECLUME_MINIO_SERVER_PASSWORD`, `ECLUME_MINIO_GPU_PASSWORD`, `ECLUME_REDIS_SERVER_PASSWORD` and
    `ECLUME_REDIS_GPU_PASSWORD`: the deploy generates the missing ones.
  - `ECLUME_TLS_CA` (`eclume` or `local`) and `ECLUME_CA_NOMES`: the HTTPS CA; replacing Caddy's
    root with the server's own follows the three-step rotation in
    [deploy-producao.md](docs/project/deploy-producao.md).
  - `ECLUME_SIGNUPS_PER_IP_PER_DAY` (default 5) and the `ECLUME_MEM_*` memory limits (with defaults
    in the compose).
- **Contract**: 2.9.0 → 2.21.0, only growing.
- **Compatible apps**: desktop 0.4.1 and phone 0.1.1, which bring strict CA pinning (#102).

## [0.1.0] - 2026-09-30

The baseline: what has been in production on the host from the first deploy up to 2026-09-30.

### Added

- API with isolated user accounts and open sign-up, a separate admin account, PATs and paired
  devices; recordings, people, search, auto collections and tags.
- GPU transcription with WhisperX: alignment, diarization, speaker identification by voice and
  automatic assignment.
- Summary by the agent the admin configures, with agenda types, fields and chat over the knowledge
  base.
- Web with the library, the recording, the settings, the help and the admin panel, with local
  audio and video conversion before upload.
- MCP server for devices and integrations.

### For those who host

- **Migrations**: `001_nucleo`, `002_agentes`, `003_pessoas_e_busca`, `004_painel_admin`,
  `005_identificacao_por_voz`, `006_papel_de_conexao`, `007_purga_de_embeddings`,
  `008_conta_por_usuario` (**destructive**: removes the organization, the groups, the sharing, the
  invitations and the voice audit; take the backup first, as in
  [deploy-producao.md](docs/project/deploy-producao.md)), `009_tipos_de_agenda`,
  `010_campos_e_valores`, `011_plataforma_de_processamento`, `012_etapas_do_pipeline`,
  `013_revisao_do_processamento`, `014_gravacao_resumo`, `015_dispositivos_e_mcp`,
  `016_origem_mobile`, `017_dispositivo_le_resumo`, `018_dispositivo_le_transcricao`,
  `019_atribuicao_automatica_de_locutores`, `020_pessoas_enriquecidas`,
  `021_tipo_de_agenda_padrao`, `022_colecoes_automaticas` and `023_cadastro_de_tags`.
- **Contract**: 2.9.0.
- **Compatible apps**: desktop 0.4.0, published together with it, and phone 0.1.0.
