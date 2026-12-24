# eclume — browser extension

A Chrome, Edge and Firefox extension that reads, on the page of a Teams or Google Meet call, who speaks, the title and the limits of the
call, and sends them to your own eclume server when the call ends. It records no audio.

- **Install and use it:** [docs/how-to/browser-extension.md](../docs/how-to/browser-extension.md).
- **How it works, and how to add a site:** [docs/standards/code/browser-extension.md](../docs/standards/code/browser-extension.md).

```bash
npm --prefix extension ci
npm --prefix extension run lint
npm --prefix extension test
npm --prefix extension run build      # dist/eclume-extension(.zip) and dist/eclume-firefox(.zip)
npm --prefix extension exec -- playwright install --no-shell chromium
npm --prefix web run pack:extension   # after a change: raises the version, writes the web and the desktop copies
npm --prefix extension run test:e2e   # the built package in a clean Chromium, over synthetic pages
npm --prefix extension run test:firefox   # the built package in a real Firefox, downloaded at the first run
```
