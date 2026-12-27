# Resolving a connected repository on import

The [unmodified release](provider-original.png) sent the same [incomplete request](provider-original.json) as the upstream checkout. All checks below use a loopback Cloud backend with fixture organization and settings responses. Both versions use the Canvas 1.60.0 frontend with the import hook and service methods loaded from the corresponding checkout. Only the application code differs in the first two rows.

| Run | Browser | Captures | Preset request |
| --- | --- | --- | --- |
| Connected host on upstream | [Screenshot](provider-red.png) | [JSON](provider-red.json) | Provider missing |
| Same connected host with fix | [Screenshot](provider-green.png) | [JSON](provider-green.json) | `gitlab` |
| No connection on target | [Screenshot](provider-unconnected.png) | [JSON](provider-unconnected.json) | No provider |
| Target lacks GitLab clone support | [Screenshot](provider-unsupported.png) | [JSON](provider-unsupported.json) | No provider |

## Reproduce

Put [qa-provider.mjs](qa-provider.mjs) in the root of a disposable checkout. The test ran on Linux with Node 24.22.1, Chromium and OpenSandbox. The harness serves the published application on loopback port 34819, loads the checkout's relevant TypeScript in the matching release modules, and provides deterministic API responses. The bindings are specific to this frontend version.

```sh
HUSKY=0 ELECTRON_SKIP_BINARY_DOWNLOAD=1 npm ci
npx playwright install --only-shell chromium
npx playwright install-deps chromium
mkdir -p /tmp/release
(cd /tmp/release && tar -xzf "$(npm pack @openhands/agent-canvas@1.60.0 --ignore-scripts --silent)" package/build)
PUBLISHED_ONLY=1 node qa-provider.mjs original
node qa-provider.mjs red
```

The two browser checks on [upstream 85ee922](https://github.com/OpenHands/OpenHands/commit/85ee9221e6d0e8677289851da1a8b769eba82bc6) return status 1 when the expected provider is absent. Run the following commands on the fixed checkout. Each should return status 0.

```sh
node qa-provider.mjs green
SCENARIO=unconnected node qa-provider.mjs unconnected
SCENARIO=unsupported node qa-provider.mjs unsupported
```

`PUBLISHED_ONLY=1` leaves the distributed frontend untouched. The first argument only names output files in `/tmp`. The optional `SOURCE_ROOT` variable selects another checkout. The browser downloads the JSON via Export, imports the exact bytes, and inspects the outgoing preset POST and follow-up PATCH. Each screenshot includes the values the test runner recorded. The harness uses Cloud mode because the local settings adapter does not pass through `provider_tokens_set`. It blocks external requests and uses a dummy session with no access to any real service. All cases check that the URL and branch survive the round trip and that the imported copy is disabled. The harness exercises the UI through to the API request, without a live GitLab instance or a real repository clone.
