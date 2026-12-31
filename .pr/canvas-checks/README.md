# Canvas browser checks

Screenshots of Agent Canvas 1.60.0 before (`before-*`) and after (`after-*`) the fixes. The app was built from OpenHands `main` at 0451ea0 with `npm run build:mock` and opened in headless Chromium.

`server.mjs` serves the build. It answers the key-value store and file upload requests that the repository's mock handlers do not cover, and reports an LLM profile as configured. `scenarios.mjs` performs the user steps with Playwright. The paths in both scripts are those of the test machine.

What is simulated:

- The agent server and automation service are mocks.
- Leaving and returning to the tab is done by dispatching `visibilitychange` and `focus` events.
- The failed message request in the Home check is a 503 returned by `server.mjs`.

The `after-*` build contains all of the fixes together.

`organization-switch.mjs` answers the Cloud requests itself, with different repositories for the organizations Alpha and Beta. It searches for `app` in Alpha, switches to Beta in the sidebar and searches again.
