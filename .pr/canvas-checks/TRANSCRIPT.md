# OpenHands transcript downloads in two time zones

## Reproduction

The same three Agent Server message events are served to Chromium in America/Los_Angeles and UTC. The first has no offset, the second ends in Z, and the third has an explicit +02:00 offset. The existing event parser treats missing offsets as UTC. Open a conversation's overflow menu and choose **Export transcript**, keep **Include timestamps** enabled and export once each as Markdown and HTML.

The published Canvas 1.60.0 export used the browser's local time zone for the first event. In Los Angeles the first message therefore appears almost seven hours later than its reply.

| Event input | Los Angeles before | UTC before | Both zones after |
| --- | --- | --- | --- |
| 2026-06-01T12:00:00 | 19:00:00.000Z | 12:00:00.000Z | 12:00:00.000Z |
| 2026-06-01T12:01:00Z | 12:01:00.000Z | 12:01:00.000Z | 12:01:00.000Z |
| 2026-06-01T14:02:00+02:00 | 12:02:00.000Z | 12:02:00.000Z | 12:02:00.000Z |

Both formats returned these values. The patched downloads for both zones match the corresponding original UTC downloads byte for byte. The only change to either Los Angeles download was the timestamp of the first message. See `tx-comparison.log` for file hashes.

## Setup

Use a disposable Linux environment with Node 24.24.0, Chromium headless shell 156.0.8078.159 at `/usr/bin/chromium-headless-shell`, and a checkout of the patch based on OpenHands/OpenHands commit `9e2b45125477360cf1b3a7bf163cb0453cbb7e21` with repository dependencies installed. Place both QA scripts in the checkout root. The test uses port 36743 on loopback. Commands below assume an empty temporary directory for the published build and Playwright Core.

```sh
set -e
mkdir -p /tmp/oh/release /tmp/rea
(cd /tmp/oh/release && tar -xzf "$(npm pack @openhands/agent-canvas@1.60.0 --ignore-scripts --silent)" package/build)
npm install --prefix /tmp/rea --ignore-scripts playwright-core@1.65.2
for tag in before after; do
  for zone in America/Los_Angeles UTC; do
    node qa-transcript.mjs "$tag" "$zone" >"/tmp/tx-$tag-${zone##*/}.log" 2>&1
  done
  node qa-transcript-proof.mjs "$tag"
done
set -e
{
for ext in md html; do
  cmp /tmp/tx-before-UTC.$ext /tmp/tx-after-UTC.$ext
  cmp /tmp/tx-after-Los_Angeles.$ext /tmp/tx-after-UTC.$ext
  echo "$ext after matches UTC before and UTC after byte for byte"
  if cmp -s /tmp/tx-before-Los_Angeles.$ext /tmp/tx-before-UTC.$ext; then exit 1; fi
  sed 's/2026-06-01T19:00:00.000Z/2026-06-01T12:00:00.000Z/g' /tmp/tx-before-Los_Angeles.$ext | cmp - /tmp/tx-after-Los_Angeles.$ext
  echo "$ext differs from LA before only for first event timestamp"
  sha256sum /tmp/tx-*-*.$ext
done
} >/tmp/tx-comparison.log
cat /tmp/tx-comparison.log
```

## Scope

Playwright runs the real Canvas conversation UI with test-only fixture endpoints. It verifies the checkbox, exports the files through the modal, saves the downloads, and asserts the three message texts and timestamps in each. The baseline assertion checks for the observed defect in Los Angeles. The after run requires the same correct outputs in both zones. No provider account, live agent or LLM was used. Off-origin requests are deliberately blocked and can produce ERR_FAILED console entries.

The baseline uses the original published conversation bundle. The after run substitutes just the checkout's two timestamp functions `parseEventTimestamp` and `formatTimestamp` in the response for that bundle, using Node to strip the TypeScript annotations. This browser check does not validate a full application build.

The evidence panels combine the fixture and timestamps read from both downloads with a Chromium screenshot of the downloaded HTML. Separate modal captures show the UI used for the export.

## Source tests

In a checkout at `460b3d1`, copy `qa-tx.ts` and `qa-setup.ts` into the root for the limited OpenSandbox setup. The sandbox CPU does not provide Wasm SIMD for the global MSW server. These tests use their own fixtures. The jsdom configuration keeps React cleanup and DOM matchers.

```sh
node scripts/make-i18n-translations.cjs
TZ=UTC node --max-old-space-size=237 node_modules/vitest/vitest.mjs run --config qa-tx.ts --maxWorkers=1 --no-file-parallelism src/utils/transcript-export/index.test.ts __tests__/utils/format-event-timestamp.test.ts src/utils/transcript-export/load-complete-events.test.ts __tests__/components/features/conversation/transcript-export-modal.test.tsx
```

All 48 tests passed. With the implementation reverted, the two new tests both failed on the seven-hour shift. The existing explicit-offset and timestamp-disabled checks are preserved.
