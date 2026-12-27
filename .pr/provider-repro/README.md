# Self-hosted repository on import

Canvas 1.60.0 on Linux exported a GitLab repository URL and its branch. After importing the downloaded file on a deployment with the same connected GitLab host, the preset request omitted the provider. See the [browser capture](provider-original.png) and [recorded fields](provider-original.json). Playwright added the footer showing the captured fields.

## Reproduction

Copy [qa-original.mjs](qa-original.mjs) to the root of a checkout at [85ee922](https://github.com/OpenHands/OpenHands/commit/85ee9221e6d0e8677289851da1a8b769eba82bc6). The check ran with Node 24.22.1 in an isolated Linux environment. It serves the unmodified published frontend and uses simulated API responses for a deployment with a connected GitLab instance. The request is recorded at the browser boundary. No real clone, login or third-party service is involved.

```sh
HUSKY=0 ELECTRON_SKIP_BINARY_DOWNLOAD=1 npm ci
npx playwright install --only-shell chromium
npx playwright install-deps chromium
mkdir -p /tmp/release
(cd /tmp/release && tar -xzf "$(npm pack @openhands/agent-canvas@1.60.0 --ignore-scripts --silent)" package/build)
node qa-original.mjs original
```

The script uses loopback port 34819, saves the screenshot and data under `/tmp` and exits with status 1 when the provider is missing.
