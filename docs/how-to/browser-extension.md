---
type: how-to
title: Use the browser extension on Teams and Google Meet calls
description: How to get the eclume extension from the desktop app or load it by hand in Chrome and Edge, connect it to your server by pairing code or token, turn it on for Teams and Google Meet, and prove it in a real call of each.
resource: extension/scripts/build.ts, extension/src/manifest.ts, extension/src/firefox/permissions.ts, extension/src/ui/settings.ts, extension/src/ui/popup.ts
tags: [extension, chrome, edge, firefox, teams, meet, instalacao]
timestamp: 2026-12-29
audience: both
source:
  - quenching:specs/820.md
  - quenching:specs/806.md
  - quenching:specs/818.md
  - quenching:specs/947.md
maintainer: holetz
---

# Use the browser extension on Teams and Google Meet calls

The extension reads who speaks, the title and the limits of a Teams or Google Meet call from its page and sends them to your
eclume server after the call, where they give names to the recording of the same period. It records no audio:
record the call as you already do. How it works is in
[browser-extension.md](../standards/code/browser-extension.md).

You need Chrome or Edge 120 or newer, and a server on contract 2.41.0 or newer. Firefox is only for trying it:
[Try it in Firefox](#try-it-in-firefox).

## With the desktop app on Linux

The eclume desktop app installs the extension by itself in **Microsoft Edge** and **Chromium**. Open the app, close
the browser completely and open it again: the settings page of the extension opens. Go on from
[step 3](#3-connect-it-to-your-server). The app also updates it, at the next start of the browser, and the connection
and the calls not sent stay.

- The browser may list it as an extension it cannot verify, because it does not come from a store.
- **Connect to the server**, in the app's Integrations tab, opens **Browser extension** with connecting first. For
  Edge or Chromium, do not download the package again, unless you removed the extension in that browser; if you only
  turned it off, turn it on again there. The steps to load it by hand come after.
- **Google Chrome** and every browser on **Windows and macOS** do not take it from an app: follow steps 1 and 2.
- If you had loaded the extension by hand, the app does not install a second one. To change to the app's, send the
  calls that wait, remove yours on the extensions page, close the browser, open the eclume app again, then the browser,
  and connect it.
- If you remove the extension in the browser, it stays removed. To have it again, load it by hand.

## 1. Get the package

Your eclume server offers it: open **Browser extension** in the settings menu and press **Download the
extension**. The same page gives the server address and the link code of step 3. To build it from the
source instead:

```bash
npm --prefix extension ci
npm --prefix extension run build
```

It lands in the `dist/` folder of `extension/`: the folder `eclume-extension/`, and `eclume-extension.zip` with the same files, to
take to another computer. There, unzip it into a folder you will keep: the browser reads it from there.

## 2. Load it

1. Open `chrome://extensions` in Chrome or `edge://extensions` in Edge.
2. Turn on **Developer mode** (top right in Chrome, left panel in Edge).
3. Press **Load unpacked** and choose the folder `eclume-extension` (the one with `manifest.json` inside).
4. The settings page of eclume opens. Pin the icon to the toolbar: it shows whether a call is being read.

To update, replace the files of the folder and press the reload arrow of the extension on that same page. The
connection and the calls not sent yet stay.

If you remove the extension, the browser deletes the calls it did not send.

## 3. Connect it to your server

1. In eclume, open **Browser extension** and press **Generate a link code**. It works once, for 10 minutes. The code
   serves any device, not only a phone.
2. On the settings page of the extension, write the server address with its port, such as
   `https://eclume.example.com:8443`, and the code. Press **Connect**.
3. The browser asks to allow the extension on that address. Allow it. The page then says **Connected to**.

An access token with the `recordings:write` scope serves instead of the code, under **Use an access token instead**.

**The page says the browser may not trust the certificate.** A self-hosted server usually has its own certificate
authority. Press **Open the server in a tab**. If the browser warns about the certificate, install the root of your
server on this computer ([auto-hospedar.md](auto-hospedar.md)), close the browser completely, open it and connect
again. Going past the warning in the tab is not a fix, because the browser forgets it. If the page does not load at all, the server is out of reach.

## 4. Turn it on for your sites

1. On the same page, check **Read calls on Microsoft Teams** or **Read calls on Google Meet**, and allow it in the
   browser. Each site is asked for on its own, only when you check it.
2. Names come from the captions, so they must be on. Check **Turn captions on when a call starts**, or turn them on
   yourself in each call. Other people do not see it.

3. If the eclume desktop app is on this computer, check **Stop the app's recording when the call ends** and allow it. The
   app then stops an automatic recording as soon as you leave the call, and does not join it to the next one. Do it
   outside a call; the first time takes up to a minute. If the page says the app did not answer, open the app, close the
   browser completely and open it again. Chromium from the snap cannot reach the app.

To stop using it, press **Disconnect**, and revoke **Browser extension** in eclume under **Desktop app › Linked
computers**.

## In a call

- The icon says what is happening: **ON** reading, **OFF** not reading, **!**
  something needs you, such as captions that are off.
- Nothing is drawn on the page. The popup says the same in words.
- **Turn off for this call** is in the popup. What was read before is kept and sent at the end;
  **Delete what was read** in the popup removes it.
- What an organization writes after a name, as in "Alex Example - Branch 12", is not sent.
- A person whose captions show no name is said by the popup, and what that person says is not kept.
- If you close the tab a moment after someone speaks, the last caption may be missing. Leave the call first.
- If you clear the browser's data during a call, what was read of it is gone, and its last words may be too.
- The call is sent when it ends. If the server is away it stays under **Calls not sent yet** and goes by itself later.
- A call you delete stays as **Being deleted** until the server confirms it. If that server is gone for good, press
  **Stop trying to delete**.

## Try it in Firefox

The extension is not signed by Mozilla yet, so Firefox takes it only for one session: **it is removed when Firefox
closes**, with its connection and the calls not sent. The eclume app and web page do not offer it.

1. Build it: `npm --prefix extension ci`, then `npm --prefix extension run build`. The package is `eclume-firefox.zip`
   in the `dist/` folder of `extension/`. It needs Firefox 140 or newer.
2. Open `about:debugging#/runtime/this-firefox`, press **Load Temporary Add-on** and choose the zip.
3. The settings page opens. Connect and turn the sites on as in steps 3 and 4 above. Firefox asks to allow the
   extension on the server's address, without the port.
4. The icon is under the extensions button of the toolbar; pin it to see it.

Do these once, since no automated test does:

- the permission prompt, the toolbar popup and the icon look right;
- the calls of the next section, in Firefox;
- closing a tab right after someone speaks may lose that last caption: leave the call first.

## Prove it in a real call

No automated test joins a real call. Do this once in each browser you use, and again when a site changes its page.
Use a call of your own, with someone who knows about the test.

1. Record the call with eclume as usual, and join it from the browser at `https://teams.microsoft.com`.
2. Within a few seconds the icon says **ON** and the popup says that eclume is reading the captions.
3. Speak, and have the other person speak. The popup shows the title of the call and the number of captions going up.
4. Turn captions off in Teams. The icon says **!** and they stay off. Turn them on again.
5. Press **Turn off for this call**, say something, and turn it on again. What was said meanwhile must not count.
6. Leave the call. Within a minute the popup lists it under **Last calls** as **Sent**.
7. With the desktop app allowed (step 4), record two calls back to back with an automatic recording: leave the first and
   join the second at once. The first recording stops when you leave, and the second is another one. Then, in a call,
   go to a chat so that Teams shows the call in its compact view: the recording must go on.
8. In eclume, open the recording after it is transcribed: the title and the names come from the call.

**Teams installed as an app (Edge).** Open Teams in Edge, then the menu **⋯ › More tools › Apps › Install this site as
an app**, with the names your version uses. Join a call from the app window and repeat steps 2 to 8. The app window has no toolbar: the
popup, where your version offers it, is under the **⋯** menu of the window.

If the icon never says **ON** in a call, or says it reads no names, Teams changed its page: the markers to correct are in
`extension/src/sites/teams.ts`.

### Google Meet

In a meeting of your own, with someone who knows about the test:

1. Record with eclume as usual and join from the browser at `https://meet.google.com`. On the join screen the icon says nothing.
2. In the call the icon says **ON**. The popup shows the meeting's title, or its code.
3. Turn captions on. Speak, and have the other person speak for more than two minutes without a pause. The popup
   counts captions, and a long talk by one person is one caption, so the number may not move while they speak.
   **Your own words must appear under your name, not "You"**: if the popup says names cannot be read when only you
   speak, note it.
4. Press **Turn off for this call**, say something, and turn it on again. What was said meanwhile must not count.
   What the same person goes on saying stays out until Meet starts a new caption for someone. The same happens after
   **Delete what was read**: the caption on the screen at that moment is not read further.
5. Leave the call. Within a minute the popup lists it under **Last calls** as **Sent**.
6. In eclume, open the recording after it is transcribed: the title and the names are right, and nothing that was
   said once is missing or repeated.

If the icon never says **ON**, or the popup says it reads no names, the markers to correct are in `extension/src/sites/meet.ts`.
With Meet in a language other than English, Portuguese, Spanish or French, your own words go under the word Meet
uses for "You".

## Prove the screens in eclume

After a real call that was sent (above), with the recording transcribed:

1. The recording says **The title came from the meeting.** Write another title: the line goes away.
2. In **Speakers**, a name of someone in **People** shows as **Name from the meeting**. Other names are
   suggestions: accept one and refuse another. Transcribe again: the meeting must not suggest or link the refused name (voice
   recognition may still link that person).
3. Record two calls back to back in one recording: it offers to split where the second begins. Cancel first
   and check nothing changed, then confirm.
