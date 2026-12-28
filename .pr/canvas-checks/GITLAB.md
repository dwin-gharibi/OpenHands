# Agent Canvas GitLab browser verification

OpenSandbox with Node 24.24.0, Chromium 156, Git and Playwright. Started the published `@openhands/agent-canvas` 1.60.0 static build at port 36742 using its static server. The application's conversations route, composer and Overview ran in the browser against local fixtures. The app had no live model, GitLab account or Agent Server. The browser blocked external requests and captured the intended GitLab merge request URL before returning an empty list. Missing external assets may therefore appear in the console.

The browser route for the conversation bundle used `stripTypeScriptTypes` to substitute the checkout's provider discovery and local probe functions. The fixed build also substituted the checkout's `getGitProviderBaseUrl`. The test used a temporary Git origin and branch with a fixture for command transport. Settings came from a mock Agent Server response. The screenshots have a companion evidence panel displaying the DOM links and captured API request.

## Inputs

- Checkout in `/tmp/gitlinks`, with `HEAD` set to `9e2b45125477360cf1b3a7bf163cb0453cbb7e21` and the source patch applied as uncommitted changes. The before probe reads code from `git show HEAD:<path>`, while the after probe reads the patched files.
- The extracted release at `/tmp/oh/release/package/build`, Playwright Core at `/tmp/rea/node_modules/playwright-core`, Chromium at `/usr/bin/chromium-headless-shell`. The scripts reference these sandbox-only paths.

Use a fresh working tree. With the base checked out and `428ab06` fetched, `git diff 9e2b451 428ab06 -- src | git apply` prepares both versions. Copy the two qa-canvas scripts to the root. Follow the [Linux setup](README.md) for the release and Playwright 1.65.2, then link the Playwright package into the path above in that disposable environment.

## Commands

```sh
cd /tmp/gitlinks
export PATH=/tmp/node/bin:$PATH
ulimit -c 0
for tag in before after; do
  node qa-canvas-gitlinks.mjs "$tag" https &&
    node qa-canvas-evidence.mjs "$tag" https
done
for tag in before after; do
  node qa-canvas-gitlinks.mjs "$tag" ssh &&
    node qa-canvas-evidence.mjs "$tag" ssh
done
node qa-canvas-gitlinks.mjs after prefix &&
  node qa-canvas-evidence.mjs after prefix
```

The first two runs use `gitlab.example.com:8443`. The SSH runs pair port 2222 on the remote with HTTP on port 8080. The final run uses `http-gitlab.example.com:8443`. Every run checks the composer and Overview destinations plus the merge request API origin. The evidence JSON contains the full query string and all four anchor targets.

## Focused checks

With dependencies installed, copy the two pairs of Vitest configuration and setup files and `httpgit-matrix.mjs` from this directory to the checkout root. The jsdom runs substitute isolated setup for the global MSW parser, which requires Wasm SIMD. The component configuration also provides the translation and layout mocks needed by these tests.

```sh
node scripts/make-i18n-translations.cjs
npx vitest run --maxWorkers=1 --no-file-parallelism __tests__/utils/git-and-task-utilities.test.ts
npx vitest run --maxWorkers=1 --no-file-parallelism --config qa-hook-config.ts __tests__/hooks/query/use-local-git-info.test.tsx __tests__/api/git-provider-items-service.test.ts
npx vitest run --maxWorkers=1 --no-file-parallelism --config qa-extra.ts __tests__/hooks/query/use-repository-git-items.test.tsx __tests__/components/features/chat/git-control-bar-host-links.test.tsx __tests__/components/features/conversation/conversation-overview-panel.test.tsx src/api/no-direct-agent-server-calls.test.ts
node httpgit-matrix.mjs
```

Vitest passed 92 utility tests, 23 hook and service tests, and 14 component, hook and API checks. The separate script checks seven host forms with repository, branch and merge request URLs. Nine cases failed before the scheme correction. All 21 passed afterward.
