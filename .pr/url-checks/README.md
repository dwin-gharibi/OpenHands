# Agent Canvas URL checks

Recorded on Linux with Chromium 161, Node 24.22.1 and the published Agent Canvas 1.60.0 frontend. Both changes share the same [base revision](https://github.com/OpenHands/OpenHands/commit/85ee9221e6d0e8677289851da1a8b769eba82bc6). The screenshots show the original and patched behavior. Playwright added the bottom bar using the URL, navigation result or link target it observed.

| Check | Before | After |
| --- | --- | --- |
| Browser opens the printed IPv4 URL | [Port zero](ipv4-red.png) | [Assigned port](ipv4-green.png) |
| Browser opens the printed IPv6 URL | [Invalid URL](ipv6-red.png) | [Bracketed address](ipv6-green.png) |
| Git Sync repository link | [SSH host](repo-red.png) | [GitHub website](repo-green.png) |

## Run the checks

Copy [browser-check.mjs](browser-check.mjs) and [check-listener.mjs](check-listener.mjs) to the checkout root. Run on a Linux system with IPv6 loopback, port 34567 and port 34809 available. Install the checkout dependencies using `npm ci`, generate translations with `npm run make-i18n` and install Chromium for Playwright. Prepare a copy of the released frontend in a fresh temporary directory.

```sh
mkdir -p /tmp/release
(cd /tmp/release && tar -xzf "$(npm pack @openhands/agent-canvas@1.60.0 --ignore-scripts --silent)" package/build)
node check-listener.mjs /tmp/release/package/build
node browser-check.mjs red ipv4
node browser-check.mjs red ipv6
node browser-check.mjs red repo
```

Run each command separately. The original failures set a nonzero exit status. Repeat the relevant commands with the [static server change](https://github.com/dwin-gharibi/OpenHands/commit/bcb3bef7c58385942f1566ba5252bdaea933a9c7) or [Git remote change](https://github.com/dwin-gharibi/OpenHands/commit/3ae69ff7793a0d8669ae9b396a48928a00ea4a56). Use `green` as the output tag on repeat runs. The tag only changes the screenshot filename.

## What the checks exercise

The static server runs from the checkout. If the printed address fails, Chromium opens the actual listener so the screenshot shows the working app alongside the failed navigation result. The separate HTTP probe covers five address, port and path combinations.

For Git Sync, Playwright supplies fixture backend responses, including a Git Sync status with an SSH remote. The page uses the checked-out parser in place of the corresponding bundled module on both runs. The harness removes the type-only import, strips TypeScript and exposes the export name expected by the release. It checks the rendered link and visible remote. It does not perform a Git transfer.
