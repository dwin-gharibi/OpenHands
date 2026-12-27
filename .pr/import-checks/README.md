# Reproduce the event destination lost on import

The downloaded JSON includes `trigger.destination` in both runs. The outgoing update drops the destination on [upstream 85ee922](https://github.com/OpenHands/OpenHands/commit/85ee9221e6d0e8677289851da1a8b769eba82bc6). The fix retains it and still imports the copy as disabled.

| Run | Browser | Download and request | Imported destination |
| --- | --- | --- | --- |
| Before | [Screenshot](import-red.png) | [JSON](import-red.json) | Missing |
| After | [Screenshot](import-green.png) | [JSON](import-green.json) | `continue_conversation` |

## Run the check

Copy [qa-import.mjs](qa-import.mjs) into the root of a disposable checkout. The test ran on Linux with Node 24.22.1 and Chromium in OpenSandbox.

```sh
HUSKY=0 ELECTRON_SKIP_BINARY_DOWNLOAD=1 npm ci
npx playwright install --only-shell chromium
npx playwright install-deps chromium
mkdir -p /tmp/release
(cd /tmp/release && tar -xzf "$(npm pack @openhands/agent-canvas@1.60.0 --ignore-scripts --silent)" package/build)
node qa-import.mjs red
```

Run the same check on the fixed branch with `node qa-import.mjs green`. The argument names the output files in `/tmp`. A missing destination exits with status 1.

## Coverage

The harness serves the released Canvas 1.60.0 frontend on loopback port 34819 and loads the checkout's `validateTrigger` and `buildImportedTrigger` into the matching release module. The adapter depends on that exact release. Playwright uses fixture backend responses for a GitHub event automation. It downloads the JSON from the UI, imports the downloaded bytes and records the PATCH request from the browser. The footer displays the fields captured by the harness. The check exercises Canvas serialization through to the outgoing HTTP request. No live event was dispatched.
