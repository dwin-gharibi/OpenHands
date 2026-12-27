# Agent Canvas automation regressions

Each row is an independent comparison against [upstream 85ee922](https://github.com/OpenHands/OpenHands/commit/85ee9221e6d0e8677289851da1a8b769eba82bc6). The tests used Chromium on Linux in OpenSandbox with Node 24.22.1 and the released Canvas 1.60.0 frontend.

| Check | Before | After |
| --- | --- | --- |
| Trigger summary for `*/45 * * * *` | [Every 45 minutes](cron-red.png) | [Cron expression](cron-green.png) |
| Pending run in the downloaded files | [January 1970](export-red.png) · [CSV](runs-red.csv) · [JSON](runs-red.json) | [No start time](export-green.png) · [CSV](runs-green.csv) · [JSON](runs-green.json) |
| Fresh tab with South saved and a link from North | [Request went to South](backend-red.png) | [Request went to North](backend-green.png) |

## How to reproduce

Run from the repository root in a disposable Linux environment. Copy [qa.mjs](qa.mjs) to that root. The browser test uses port 34809 and simulates API responses for the two loopback backends. It makes no external backend requests.

```sh
HUSKY=0 ELECTRON_SKIP_BINARY_DOWNLOAD=1 npm ci
npm run make-i18n
npx playwright install --only-shell chromium
npx playwright install-deps chromium
npm install --ignore-scripts --prefix /tmp/verify-tools esbuild@0.27.3
mkdir -p /tmp/release
(cd /tmp/release && tar -xzf "$(npm pack @openhands/agent-canvas@1.60.0 --ignore-scripts --silent)" package/build)
node qa.mjs red cron
node qa.mjs red export
node qa.mjs red backend
```

Run each command independently. A failed check exits with a nonzero status. Repeat on the branch for that check and use `green` in place of `red` for the output files. The color argument only names the files. The checkout supplies the implementation. The optional `SOURCE_ROOT` variable selects another checkout for the source under test.

## What was measured

Playwright loads the published app through the checkout's static server, supplies fixture API responses, and serves the tested source function or component inside the matching release chunk. The adapter names are specific to release 1.60.0. Both runs use the same adapter. This keeps the full app shell and uses the source under review without requiring a full production build in a 1 GiB sandbox. The footer was added by the test runner and displays the observed results.

- The cron check reads the Trigger card. An independent UTC check with Python croniter starting on July 1, 2026 at midnight produced 00:45, 01:00, 01:45 and 02:00. A 15-minute step remained evenly spaced.
- The export check clicks both download buttons and reads the actual files. The pending run has the epoch placeholder. The completed control run has a 60-second duration.
- The link check reads the Activity Log anchor, then visits that URL in a fresh context with South stored as the last-used backend. It records the origin of the request for the North conversation. North uses port 34809 and South uses port 34812. The requests use fixtures, so this proves routing, without exercising a live agent server.
