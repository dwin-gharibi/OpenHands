# Edition gateway

The gateway puts sign-in, organizations and per-person workspaces in front of OpenHands Agent
Canvas. Every person signs in to the gateway. It serves Canvas, and forwards each person's Canvas
traffic to their own workspace container for their active organization.

Task 11 of the phase 1 plan adds the quick start and the development and test guide.

## The browser editor (VS Code)

`EDITION_EDITOR_ENABLED` turns the in-browser editor on or off. It is `false` by default.

- **Off:**
  - `/vscode` answers 404.
  - Workspaces start with `OH_ENABLE_VSCODE=false`.
  - Canvas is not told an editor path, so it hides its editor control and never asks for one.
- **On:** the gateway forwards `/vscode` to the editor in the person's own workspace.

### The risk of turning it on

The editor's pages run script in the gateway's own origin, the same origin as Canvas and the
edition API. The editor runs inside the workspace, and the agent there can change what it
serves: it has a shell, and `sudo`, in its container.

So an agent steered by something it read can serve script there that acts as the signed-in
person, for example by calling the edition API to create an API key.

- **When to turn it on:** only where every person can trust what their agents do, such as a
  single-person or trial installation.
- **What else to know:** the editor's address also carries the workspace's own session key
  (`tkn=`). Sending that key through the gateway gains nothing: the gateway replaces it on every
  request.

Phase 6 will serve the editor, and workspace files, from a separate origin. That removes this
risk.
