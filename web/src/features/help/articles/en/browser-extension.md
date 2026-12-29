---
title: Name speakers with the browser extension
topic: conectar
pages: [extensao]
related: [link-a-device, link-speaker-to-person, split-a-recording]
terms: [extension, captions, Teams, Meet, names, meeting, suggestion, split]
order: 5
updated: 2026-12-29
---
The extension reads, on the page of a Microsoft Teams or Google Meet call, the title and who says what in the captions, and sends it
to your server after the call. eclume then names the recording of the same period. The extension records no
audio: record the call as you already do.

## Install and connect

First see whether the browser already has it. On Linux the eclume desktop app installs it by itself in Microsoft
Edge and Chromium: then do not download it, because two copies would read the same call. If it has not shown up
yet, close the browser completely and open it again. If you only turned it off in the browser, turn it on again
there.

Load it by hand in Chrome, on Windows and macOS, and in a browser where you removed it, since the app's copy does
not come back there: open [Browser extension](/extensao), download the file and follow the steps.

To connect it, open the extension settings (the eclume icon in the browser, then Settings), write the server
address and a link code from [Browser extension](/extensao), then turn on Microsoft Teams or Google Meet.

If the eclume app is on this computer, also turn on **Stop the app's recording when the call ends** and allow it in the
browser. The app stops an automatic recording as soon as you leave the call and does not join it to the next one. Do
this outside a call.

The extension shows nothing on the page of the call: its icon and the window it opens say whether the call is being
read. What an organization writes after a name, as in "Alex Example - Branch 12", is not sent.

## What you see on the recording

- **The title came from the meeting.** A title you wrote or accepted is never replaced.
- Name from the meeting. The speaker was linked to the one person with that name. Unlink it and the meeting
  no longer links or suggests that name in this recording. Voice recognition is separate: it can still link
  the same person.
- A suggested name. Accept it, choose which person it is, or refuse it. After a refusal the meeting no longer
  suggests or links that name in this recording; voice recognition can still link that person. Once you edit
  who speaks, the meeting only suggests.
- A name with nobody in People. Accepting it only writes it on the speaker: it is lost if the recording is
  transcribed again or split, and the meeting may then suggest it again. To keep it through a new
  transcription, add the person in People and link the speaker.
- After a split. Both parts are transcribed again and start without the names and links you gave. If you
  had edited who speaks, the meeting only suggests there.
- Two calls. The page offers to split the recording where the second call begins. Nothing is cut until you
  confirm.

## Stop it

Turn a call off in the extension, or turn the site off in its settings. **Unpair** on the extension page
disconnects it from your account.
