---
type: standard
title: The browser extension that reads meeting pages
description: How the Chrome, Edge and Firefox extension in extension/ works — a core that knows no site, one adapter per site with its own synthetic page and the shared behaviour suite, turns kept in IndexedDB and sent after the call as a meeting track, what a person did always winning, the permissions and why each one exists, the connect flow, the package at a stable path, how the desktop app signs, installs and updates it in Edge and Chromium on Linux and is told when a call ends, and what is different in Firefox.
resource: extension/src/**, extension/test/**, extension/e2e/**, extension/firefox/**, extension/scripts/**, extension/_locales/**, extension/package.json, desktop/src-tauri/src/browser_extension.rs, desktop/src-tauri/src/crx.rs, desktop/src-tauri/src/page_calls.rs
tags: [code, extension, chrome, edge, firefox, teams, meet, meeting-track, security]
timestamp: 2026-12-29
audience: both
authority: current
source:
  - quenching:specs/820.md
  - quenching:specs/806.md
  - quenching:specs/818.md
  - quenching:specs/878.md
  - quenching:specs/947.md
maintainer: holetz
---

# The browser extension that reads meeting pages

The extension in `extension/` reads, on the page of a web call, what the page already shows: the title,
the start and the end, and who said what in the captions. It sends that as a meeting track
([contrato-v1.md](../api/contrato-v1.md#meeting-track)) to the eclume server of the person. The desktop
app of the same computer is told only when a call starts and ends ([below](#the-desktop-app)). Nothing goes anywhere
else. It records no audio. How to install and use it is in
[browser-extension.md](../../how-to/browser-extension.md).

## Three layers

| Folder | What it does | What it must not know |
|---|---|---|
| `src/core/` | turns out of caption snapshots, packing within the contract's limits, storage, sending | any site, and the browser API (lint and a test fail on them) |
| `src/sites/` | one adapter per site: page to snapshot; `registry.ts` is the only list of sites | the server, the storage |
| `src/background/` | the worker: every decision, all storage, every request | how a page looks |
| `src/content/` | the page script: reports what the adapter sees and draws nothing | the server address and the token |
| `src/ui/` | popup, settings page and the texts of `_locales/` | storage: it asks the worker |

The page script decides nothing. Each message to the worker is answered with what is wanted now (on, off,
turn captions on), so a choice made anywhere takes effect at the next message, and the worker asks for one
at once. A choice made on the page while a message is on its way goes as soon as that one is answered. A call
left while its start was never answered is reported as left (`call/left`), which ends what the worker has for
the page and never makes a call.

Every text goes through `t()` of `src/ui/text.ts`. The browser can answer every text with an empty string right
after the install, for as long as the page lives, so `t()` then reads the catalogs of `_locales/` built into the
file. A new language goes into its `CATALOGS` too.

## A person's choice wins

`src/core/calls.ts` holds the rules. The suites `person.test.ts`, `matrix.test.ts`, `crossing.test.ts` and `choice.test.ts` of
`extension/test/background/` have a test for each choice before a call, in it, with the tab closed, with the worker
restarted, while sending, and crossed with a sleep, an answer on its way or the end of the call. They run over the
page of every site: the first in the project `all`, each other one in a project of its own (`vitest.config.ts`).

- Site off, call off, permission withdrawn or disconnected: reading stops at once. What was read before stays
  and is sent when the call ends, unless the person deletes it. A track ends at the moment it was turned off.
- What was said while it was off is never read, even if it is still on the page when it is turned on again.
- Off for a call lasts for that call, through a new worker, a new page script and the site turned off and on.
  A page silent for 5 minutes, as in a sleep, has what was read sent, but its row in `calls` stays, with the
  choices, until the page leaves the call or the tab closes. **Only the end of a call deletes its row**, and the
  end is the page leaving it, another page in its tab, or its tab gone. A live page never changes its tab id: moving
  a tab keeps it, and discarding a tab ends its page. So `chrome.tabs.onReplaced` is not listened to.
- A choice ends with its call. The page script tells one call from the next by the moment it saw it begin, and an
  adapter that sees the join screen (`outside`) ends the call at once.
- A call joined within 5 s of one that was turned off, with no screen between them, **stays off**: the two look like
  one call whose controls were drawn again. The title could tell them apart, but it is not looked at while a call is
  off, and a call renamed in that moment would be read against the person's choice. The popup says off and one press
  turns it on.
- A choice made on the page that could not be stored is sent again before anything else, and nothing is read
  meanwhile. While the worker has no call yet, or lost it, the choice goes **inside** the message that starts the
  call, so there is no moment at which the call is on. The page script keeps it through every failed try and every
  answer, and only leaving the call drops it. The call before never answers for the next one.
- When the worker lost the row of a live call, the page starts it again with the last choice known, **"on"
  included**, whoever made it. If reading was ever interrupted in the call, what is on the page at that moment is
  left out, because part of it may have been said while it was off, or deleted. What was read and not stored still goes.
- Each choice carries the moment it was pressed. The last press wins, also when it arrives first, and a track turned
  off ends at the press and not at the moment the worker learned about it.
- The interface shows what is stored. A choice for a site that was not saved is said beside it, with a button to try
  again (`chooseSite` in `src/ui/view.ts`). Any other press that was not saved has an error line until the next one,
  and so does an interface that cannot read what is stored. A deletion that was written is never said to have failed
  because what follows it did; a connection made takes away the error of an earlier disconnect.
- A caption with words and no name keeps the popup on "names cannot be read" for 10 s after it leaves the page: its
  words are not kept, however fast it went.
- Captions are turned on only if the person allowed it for the site, at most once per call, and never after
  they were seen on. The person who turned them off is not contradicted.
- A track belongs to one server and one account (the origin and the `id` of `GET /me`). It is sent only while
  the connection has both. A new token of the same account sends it; another account or server never does.
- Deleting removes the turns here at once and, if a request may have reached the server, the track there too. The
  deletion stays listed until the server itself confirms it: 204, or a 404 with the API's `code`. No answer to
  another request ends it. For a server or account no longer connected it waits for the connection, and the person
  can stop waiting.
- "Delete what was read" deletes everything the call became, also when the call ended a moment before the press.
  When nothing of it is here any more, the popup says so.

**Nothing is drawn on the page.** Whether a call is read, and what is wrong with its captions, is said by the icon and
the popup, and a call is turned off in the popup. `Recorder` still reports that state (`show`), which the suites check;
no surface listens to it in the package.

## Names

An organization may write the unit after the name, as in `Alex Example - Branch 12`. What follows the first ` - `, with
its spaces, is left out of what is sent (`src/core/names.ts`). It is cut when the call becomes a track and not when it is
read, because what is stored is compared with what the page shows. Two people of one track whose names would become the
same keep theirs whole.

## Loses nothing

An answer counts only when it is the API's: a success names the track, and a refusal has a `code`. The page of an
access portal or of a proxy is a reason to wait. The one exception is a 413, which a proxy gives for a real limit.

While the worker cannot store what the page reads, the page script keeps it all in memory and says so. The end of a
call waits the same way, and the next call starts only after it. This needs the worker to still have the call: see the
limits below.

Turns are stored as they are read and **sent only after the call ends**: until then a person can delete them
and nothing has left the browser. Everything is in the extension's IndexedDB, and the worker may be stopped
between any two steps, so each step is one transaction and starts from the disk:

1. a call becomes one or more tracks, with their parts, in the transaction that deletes the call;
2. a track is marked as started before its first request, so a deletion knows it may exist at the server;
3. a part counts only after the server's answer names the track, and the track is removed only after `complete`.

A call whose tab, browser or computer went away ends at the last moment it was read. A call over 24 hours,
20,000 turns or 200 parts goes as consecutive tracks. Text over 2,000 characters becomes consecutive turns.

| Answer | What happens |
|---|---|
| none, a redirect, 408, 429, 5xx, or anything that is not the API's | tried again after 30 s, doubling up to 30 min, or after `Retry-After` |
| 401, 403 | the connection is marked as refused; the tracks wait for a new one |
| 404, 409 `parts_missing` | sent again from the start |
| 409 `track_limit` | shown, tried again after 6 hours |
| 409 `track_closed` | stopped and shown; trying again sends it as a new track and deletes the old one |
| 413 | the same turns in parts of half the size; stopped and shown when one turn alone does not fit |
| 422 and the rest | stopped and shown |

An answer that says the server is away makes every track for it wait. **A deletion is the exception**: whatever it is
answered, except a refused token, only the deletion waits, so one the server never accepts does not hold back the calls
to be sent.

A track that is not sent is listed in the popup and in the settings with its reason, and can be retried or
deleted. It is never dropped. A call with a title and no captions is sent with `parts: 0`, and the popup says no
captions were read; with no title either, nothing is sent and the popup says so.

The limits of this promise:

- The last caption may be lost when the tab closes a moment after it appears and the browser had stopped the worker.
- What is only in the memory of the page goes with the tab or with an update of the extension.
- **When the worker lost the row of a live call, the last words not stored yet can be lost at its end.** An end whose
  call the worker does not know is dropped and never makes the call again: the same unknown id comes from an end
  already stored whose answer was lost, and from a call the person deleted, and there it would bring deleted words
  back. Losing them is the safe side. Nothing in the extension deletes the row of a live call; the browser clearing
  part of its data does, and it takes what was stored of the call too.

## The desktop app

The recording is the desktop app's, which alone knows only when the microphone is released. The extension tells it of
the calls, by native messaging: the browser starts the app's executable with one message, for the extensions the app
named, and no port is open. What the app does with it is in
[desktop-deteccao-e-sync.md](desktop-deteccao-e-sync.md#the-calls-of-a-page).

| Message | When |
|---|---|
| `started` | the worker has a call it had not told |
| `ended` | the call ended **for certain** |
| `gone` | its controls left the page for 5 s and nothing says why |
| `back` | the call that was gone is on the page again, by the title |
| `hello` | the person allowed it, or the settings page asks whether the app answers |

- Each carries the id of the call here, the site and the moment. **Never a title, a name or a caption.**
- **An end is certain** when the person pressed the page's own control that leaves (`leaves` of the adapter) in the 15 s
  before the controls went, when the page shows the outside of a call, when the page or its tab is gone, or when another
  call started. That press also spares the 5 s wait. Controls that just go are not an end: Teams takes them to another
  window in its compact view, and a recording stopped there would lose the rest of the meeting.
- `src/core/follow.ts` compares the calls stored with the ones already told (`followed`, in the settings table), so a
  crashed tab and a stopped worker are covered, and nothing is told twice.
- After `gone`, the next call of the tab waits up to 12 s for its title. The same title is the same call.
- A call turned off is still a call: its start and end are told. A site turned off, or no server connected, has none.
- The app closed, not installed or older loses the message and nothing else: reading and sending do not wait for it.
- **After the person allows it, the worker that is running cannot do it yet**: the browser adds the function only to the
  next one. The settings page then leaves the worker alone for 40 s, so the browser stops it, and asks again. A call
  that goes on meanwhile keeps the worker, so its end may not be told. The browser's own prompt has no automated test.

## A new site

1. Write `src/sites/<site>.ts`: an `Adapter` (`src/sites/adapter.ts`) and its `Site`, with **every selector in
   one constant** of the file and exact https hosts in `origins`. The `platform` must exist in the contract.
2. Add it to `SITES` in `src/sites/registry.ts`. That one line puts it in the popup, in the settings, in the
   permission request and in the page script.
3. Write its synthetic page in `extension/test/pages/<site>.ts`, a class that implements `SyntheticPage`
   (`extension/test/pages/page.ts`) with invented people, and add it to `extension/test/pages/index.ts`.

`extension/test/sites/sites.test.ts` then runs the behaviour suite (`extension/test/sites/behaviour.ts`) over the site, with
the real page script, worker and sender, and `playwright.config.ts` runs the whole browser suite once per site: growing and corrected captions, people alternating, a list drawn again,
a title that changes, two calls without a reload, captions or names absent. What only that page has goes in a
test of its own, like `extension/test/sites/teams.test.ts`. An adapter keeps no state and returns `null` for a title it is not
sure of. Real meeting content never enters the repository, not even as a fixture.

The markers of Teams came from public projects that read the same page, not from a recorded call.

**The title of a Teams call** is in the name of the tab, after the section it was opened from. Read in a real call
(Edge, work account, 2026-12-28): `(5) Calendar | <title> | Microsoft Teams` in the call, and
`(3) Chat | <person> - <organization> | Microsoft Teams` in a chat while the call goes on in the compact view. So the
second part is a title only after the calendar section, whose names are a list in `teams.ts` (`Calendar` was seen, the
others are translations). Any other section gives no title: the name of a person as the title of a meeting is worse
than none. The tab of a call opened from a chat or a channel was not seen.

## Google Meet

`src/sites/meet.ts`. **No marker was proven on a call of ours**: they come from public projects that read the same
page, and the live call of the how-to is what proves them.

| What | Markers, most trusted first | Where from |
|---|---|---|
| in the call | a button with the icon ligature `call_end` (any language); `jsname="CQylAd"`; the label "Leave call" or "Sair da chamada" | vivek-nexus/transcriptonic, abdielotzoy/escriba, a public Meet user script |
| outside for certain | no leave button, and `jsname="Qx7uuf"` or a button "Join now", "Ask to join", "Rejoin", "Return to home screen" or the Portuguese ones | public meeting-bot projects |
| title | `[data-meeting-title]`, `.u6vdEc`, the tab name `Meet - <title or code>` | transcriptonic, meeting bots |
| captions box | the region labelled "Captions" or "Legendas"; a focusable region that holds a caption name; or the captions button pressed | transcriptonic and several caption scrapers |
| name and text | `.NWpY1d` and `.ygicle`; without them, a block with a picture, its first span and its last text block | several caption scrapers |
| turning captions on | the button with the `closed_caption_off` icon or its label, behind the `translate_cc` menu if needed; never one that is pressed or says turn off | escriba, transcriptonic |

A meeting with no title shows its code where the title goes, so the code is its title.

**The person's own captions** carry "You" in Meet's language (en, pt-BR, es and fr are known). The adapter puts the
name of `[data-self-name]` there; without it the name is empty, so the words are not kept and the popup says names
cannot be read. "You" is never sent as a name.

**A block that rolls.** Meet has one block per speaker, drops its oldest words and empties it when it grows long.
The adapter marks its captions `rolls`, and the core (`src/core/turns.ts`) then keeps in the turn what the page no
longer shows: it finds where the new text goes on from in the turn, and where it cannot, a text 100 characters shorter
follows the turn and any other replaces what was last shown. The turn is what the worker stores, so this holds for a
new page script, which gets the stored turn back.

Text alone does not always tell what the page did. The limits:

- A block that starts over less than 100 characters shorter, with most of the same words, is read as a correction and
  replaces what was there. Meet empties a block when it is long, so this needs a short one.
- A block that starts over with words the turn had just ended with is read as that block going on: they appear once,
  and up to 24 characters that followed them are replaced.
- A block that drops its first words while words near the new start, or more than 24 characters at its end, are
  recognized anew cannot be placed: the dropped words are lost if fewer than 100 characters went, and repeated if more.
- After a new page script, a text that cannot be placed follows the stored turn, so words can appear twice.
- After a call is turned off and on again, or what was read is deleted, the block then on the screen stays out until
  Meet starts another: what the same person goes on saying in it is not read.

## Permissions

| Manifest | Why |
|---|---|
| `alarms` | wakes the worker to send what is waiting |
| `scripting` | runs the page script only on the sites turned on |
| `unlimitedStorage` | a call not sent yet is not evicted by the browser |
| `optional_permissions` `nativeMessaging` | tells the desktop app when a call starts and ends. Optional because the browser turns an extension off when an update brings a new required permission |
| `optional_host_permissions` `https://*/*`, `http://localhost/*`, `http://127.0.0.1/*` | the ceiling of what may be asked: the address of a self-hosted server is unknown to the package |

**No host is granted on install.** The settings page asks for one exact set of origins at a person's click: the
server on connecting, the site on turning it on. The permission of a server no longer used is given back, and so is
the one of an attempt to connect that failed, on saving too, unless that address was already in use. An address
that was saved, or that may be the one in use because the store cannot be read, keeps its permission.
With the store unreadable after a failed attempt, what was read before it stands only if this worker wrote no
connection since, such as by a second settings page. Otherwise the address in use is unknown and the permission
stays, even if nobody uses it. Attempts do not wait for one another, so one that hangs holds no other back.
There is no `storage` permission, because `chrome.storage` is open to page scripts of the extension by default and
IndexedDB is not reachable by them. `extension/test/package.test.ts` compares the manifest with this list: a new permission
goes in with its reason here.

## Security

- The token is only in IndexedDB and in the `Authorization` header to the configured origin. No message to a
  page or to the popup carries it. Requests go with `redirect: 'manual'`, no cookies and no referrer.
- The sender of a message comes from the browser (`src/background/messages.ts`): a page script counts only from
  the top frame of a registered site, and only for the call of its own tab and document. The shape and size of
  every message are checked. Pages cannot message the extension at all.
- A press of the control that leaves counts only when the browser says a person made it.
- The desktop app takes messages only from the ids in its manifest (`allowed_origins`), checks their size and shape, and
  the most one can do is end or split a recording.
- Page text enters the interface as text. Lint refuses `innerHTML` and its kin and `eval`; the policy is
  `default-src 'none'; script-src 'self'`.
- `http://` is accepted only for this computer.
- Private windows are not read (`incognito: not_allowed`), because the unsent calls are on the disk.

## Connecting

`src/background/service.ts` (`connect`), from the form of the settings page, which opens on install:

1. the person gives the server address, or the whole pairing link `https://<server>/parear?codigo=<code>&ca=<sha>`,
   which fills the code too; an access token with `recordings:write` serves instead of a code;
2. the browser asks for permission for that one origin;
3. `GET /server` must answer with contract 2.41 or newer;
4. `POST /devices/pair` turns the code into a device credential, named "Browser extension";
5. `GET /me` gives the account and the scopes.

A failed attempt leaves the previous connection as it was. Disconnecting deletes the token here; the person
revokes the device in eclume. When no connection opens, the browser does not tell an extension why, so the message
names both causes, server out of reach and **certificate authority not trusted**, and offers to open the server in a
tab, where the browser says which it is.

## The package

`npm --prefix extension run build` writes, inside `extension/` and at paths that do not change:

- `dist/eclume-extension/` — the folder to load by hand;
- `dist/eclume-extension.zip` — the same files, the same bytes for the same source.

The manifest has a fixed public `key`, so the id is always `heljcedokljpmmcfhjelipidkehldlci` and a newer package
loaded from another folder keeps the connection and the calls not sent. A copy the desktop app installs has another
id (below). The version is the one of `extension/package.json`, a line of its own. It has no runtime dependency.

**The web page offers it** at `/extensao`, from `web/public/packages/eclume-extension.zip`, a committed
copy: the web image holds only `web/` and the contract, and nothing is published to a store.

**The page asks before it tells anyone to install**, because it cannot see an installed extension (no message
channel from a page, and adding one changes the package) and a copy loaded beside the app's reads the same call
twice. The desktop app opens it as `/extensao?origem=app`, and then connecting comes first and loading by hand after.
The hint says who opened the page, not what this browser has, so the question stays. Without it, as on the web or
from an older app, the order is load then connect, with the question and a link to connecting before the steps. The desktop app
embeds a second copy, `desktop/browser-extension/eclume-extension.zip`. After a change to `extension/` that changes
the package, run `npm --prefix web run pack:extension` and commit what it writes: both copies and, when the content
changed under the same version, the next patch version, because **a browser ignores a package whose version is not
higher**. `extension/test/web-package.test.ts` builds the source apart and fails while a copy differs.

## Installed by the desktop app

On Linux, at each start, the desktop app (`desktop/src-tauri/src/browser_extension.rs`) puts two files in
`<browser config>/External Extensions/`, and the browser installs or updates the extension at its next start, with
no question and no password. A browser with no config folder gets nothing, and a development build writes nothing.

| Browser | Config folder | How |
|---|---|---|
| Microsoft Edge | `~/.config/microsoft-edge` | by itself |
| Chromium | `~/.config/chromium` | by itself |
| Chromium from the snap | `~/snap/chromium/common/chromium` | by itself; not proven on a real snap |
| Google Chrome | `~/.config/google-chrome` | by hand: it reads only `/opt/google/chrome/extensions` and `/usr/share/google-chrome/extensions`, which are root's |
| any, on Windows and macOS | | by hand: the system lets it install only from the store |

- **The way to the app** (`page_calls.rs`): `NativeMessagingHosts/io.github.holetz.eclume.json` in the config folder of
  Edge, Chromium and Chrome, for the hand copy and the app's; on Windows the file is in the app's data and the registry of
  the person points to it; on macOS it is in the browser's folder of `Application Support`. It is written at each start
  while the installation is on, and removed when it is off. Chromium from the snap does not have it: its confinement runs
  nothing outside itself. Windows and macOS were not tried on a real machine.
- **The files.** `eclume-extension.crx`, the committed zip byte for byte behind a signed header (CRX3, `crx.rs`), and
  `<id>.json` with `external_crx` and `external_version`. The package goes first, each through a temporary file
  renamed into place, and only what differs is written. The package is beside the `.json` because the snap reads
  nothing outside its own folders.
- **The key** is one per computer: ECDSA P-256 in `<app data>/browser-extension/signing-key.pk8`, readable only by
  the person, made at the first installation. The id of the extension is the hash of its public half, so the key is
  what keeps the connection, the permission for the server and the calls not sent across an update. **A key that
  cannot be read is an error and is never replaced**: another key is another extension, and the browser deletes the
  data of the old one. For the same reason, **a key that is gone is not made again while a browser has the copy** an
  entry of the app names, or a profile that cannot be read: the files stay, and every browser line says so
  (`browser_key_damaged`, `browser_key_missing`) with what the person can do. With no such copy, a new key is made.
- **What is the app's** is `eclume-extension.crx` and each `.json` that points to a file of that name. The app
  removes nothing else.
- **The update.** The browser finds the new version when it starts, but holds it back while the worker runs. On
  `onUpdateAvailable` the worker reloads the extension if no call is being read and no page of the extension is open;
  otherwise the browser applies it at its next start.
- **A person who removes it in the browser** is not contradicted: the browser remembers it and ignores newer versions.
- **A copy loaded by hand** (the fixed id, in a profile's `Preferences`) stops the installation, or two copies would
  read the same call. If the browser already has both, the app removes neither and the state says so.
- **Turning it off** removes the app's files. The browser then uninstalls the extension at its next start, **with its
  connection and the calls not sent**. It needs no key; without a readable one, the app's files in the browser's
  folder are enough for the window to ask first, because it cannot tell which copy is its own.
- **By hand**: the app unpacks the extension in `<app data>/browser-extension/eclume-extension/`, with the fixed id,
  and brings that folder up to date at each start once it exists. A program cannot open a browser's extensions page,
  so the state gives its address.

The commands and the state are in [desktop-interface.md](desktop-interface.md#the-browser-extension).

## Firefox

The build writes a second package from the same source, `dist/eclume-firefox/` and `dist/eclume-firefox.zip`. It is
not committed, the web page does not offer it and the desktop app does not install it: **release and beta Firefox
install only packages signed by Mozilla**, by policy too, and signing is not built yet. Unsigned, it loads as a
temporary add-on, which Firefox drops when it closes.

What differs, and only there, so the Chromium package does not change:

| | Firefox |
|---|---|
| Background | an event page (`background.scripts`), stopped when idle as the worker is |
| Manifest | the fixed id `extension@eclume`; no `key` and no `minimum_chrome_version`; Firefox 140 or newer |
| Data declared | `browser_specific_settings.gecko.data_collection_permissions`, required: `personalCommunications` (what was said), `personallyIdentifyingInfo` (speaker names), `websiteContent` (the title). Firefox shows it at installation |
| Ports | a match pattern takes no port, so `src/firefox/permissions.ts`, injected by the build, asks for the host alone: the permission for a server covers every port of its host |
| Tab closed | Firefox ends the page script at once, so what appeared in the last moment before the tab closed is not read, whether or not the background was running. Leaving the page in the same tab keeps it |
| Page script | runs a moment after the page loads: captions already on a call's page then are left out, as when reading starts in the middle of a call |

## Tests

`npm --prefix extension test` covers the core, the worker, the page script and the package, with a fake server that
applies the rules of the contract. `npm --prefix extension run test:e2e` loads the built package in a clean Chromium
with a temporary profile, serves the synthetic page at the address of the site and stops the worker, closes the
browser and breaks the server. It adds the test hosts to a copy of the manifest, because a test cannot press the
browser's permission prompt. `external.spec.ts` signs the built package as the desktop app does and has Chromium
install it from `External Extensions`, update it with its data and uninstall it, on a virtual screen (`Xvfb`): Chromium
ignores that folder when headless. The update runs with no debugger attached, which brings Chromium down when the
worker reloads.

`npm --prefix extension run test:firefox` loads the built Firefox package, as it was built, as a temporary add-on in a
real headless Firefox with a temporary profile, and runs the behaviour of the sites over each synthetic page. The
Firefox is Mozilla's own build, pinned by version and SHA-256 in `extension/firefox/install.ts` and downloaded at the
first run; `ECLUME_FIREFOX` points at another. Playwright is only the runner: the browser is driven by Marionette
(`extension/firefox/marionette.ts`), the one way that opens the extension's pages, and a proxy of the suite lets only
the site's addresses out. The permission prompt is answered yes by a preference. Not covered there: a disk that
refuses the background, Firefox closed and opened again (it drops a temporary add-on), another language, the toolbar
popup and the prompt as a person sees them. The extension pillar of `deploy/pillars.sh`, so CI, runs both suites.

**No test joins a real call**: the live call, the prompt and the installed web app are
proved by a person, with the steps of the how-to.
