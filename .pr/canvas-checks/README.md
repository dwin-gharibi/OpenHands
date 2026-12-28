# Canvas automation checks

Each pair uses the same browser script with the relevant source from two checkouts. The screenshots show running Canvas with an annotation from the captured request or download. The scripts serve the published 1.60.0 UI with the affected functions loaded from the checkout. API responses are fixtures. No live Cloud service, repository clone or production data is involved. The JSON and CSV files are text copies of the fixture results with line endings normalized.

## Reproduction

Use a disposable Linux environment with Node 24.24 and Chromium headless shell at `/usr/bin/chromium-headless-shell`. These checks used Chromium 156. Copy the appropriate script to the root of each checkout so it can read the source and import the static server. The argument before `export` labels the output files. The original checkout should fail the relevant assertion.

```sh
mkdir -p /tmp/oh/release /tmp/playwright-core
(cd /tmp/oh/release && tar -xzf "$(npm pack @openhands/agent-canvas@1.60.0 --ignore-scripts --silent)" package/build)
(cd /tmp/playwright-core && tar -xzf "$(npm pack playwright-core@1.65.2 --ignore-scripts --silent)" --strip-components=1)
export PW_MODULE=/tmp/playwright-core/index.mjs
export CHROME=/usr/bin/chromium-headless-shell
```

| Case | Original | Updated | Observation |
| --- | --- | --- | --- |
| Exported links | `node qa-export-links.mjs links-old export` | `node qa-export-links.mjs links-new export` | Both files give the same link. The first conversation request in a fresh context with South saved moves from South to North. |
| Reversed times | `node qa-times.mjs times-before export` | `node qa-times.mjs times-final export` | A completion one second before the start gives a blank CSV duration and JSON null. Equal endpoints still give zero. |
| Import from an SCP-style URL | `node qa-scp.mjs qa-red` | `node qa-scp.mjs qa-green` | The preset POST keeps the connected GitLab provider, unchanged URL and branch. The copy is disabled. |

The link check exercises the export code at `9e2b451` and `bcedcb5`. Its original browser run used `57f690d`, which has the same export utility and Activity Log section as `9e2b451`. The follow-up checks exercise #21108 before and after `c43deb0` and #21112 before and after `5aa1950`. Run the scripts separately to free their local ports. The browser fixtures block unrelated outbound requests.

The optional `qa-hook-config.ts` and `qa-setup.ts` are the jsdom setup for the export UI tests on a sandbox CPU without Wasm SIMD. Copy both to the checkout root and pass `--config qa-hook-config.ts` to Vitest. They skip the global MSW setup and keep React cleanup and DOM matchers. Browser checks are independent of this configuration.
