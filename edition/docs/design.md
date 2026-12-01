# Multi-user edition of OpenHands: design

Status: draft for review · 2026-12-01

## 1. Intent

Self-host OpenHands for a whole organization, using only OpenHands' free (MIT)
code plus new code written for this edition. People sign in with the company's
identity provider. They work in organizations and teams with roles. LLM spend is
capped per org, per team and per person. They can start agents from Telegram,
Zulip, Slack, GitLab and Jira. Sandboxes are isolated from each other and from
the platform.

The edition lives in this fork (`dwin-gharibi/OpenHands`):

- Canvas changes are committed directly.
- Changes to the other OpenHands repos are kept as patch files, pinned to exact
  upstream commits.
- One command fetches, patches, builds and runs the whole stack.

## 2. Goals, non-goals, anti-goals

**Goals**

1. Accounts and orgs: users, organizations, memberships, roles
   (owner/admin/member), invitations, API keys, sessions.
2. SSO: OIDC and SAML, working with Okta, Microsoft Entra, Google Workspace and
   Keycloak. Just-in-time provisioning, email-domain → org mapping and IdP
   group → role mapping. Password login stays available for bootstrap and small
   installs.
3. Bring your own LLM key: org-level provider keys, encrypted at rest and never
   sent into sandboxes.
4. Budgets per org, per team and per user (org default plus per-user
   overrides), checked before every LLM call. Spend is recorded per call.
5. Teams inside an org: membership, team budgets, sharing conversations with a
   team.
6. Bots: Telegram, Zulip, Slack, GitLab and Jira can start agent conversations,
   receive the results, and continue the conversation on follow-up messages.
7. Sandbox isolation: every sandbox has an owner, containers are hardened, and
   sandboxes are separated from each other and from platform services, on
   Docker and on Kubernetes.
8. Admin UI in Agent Canvas, plus Canvas keeps working as the user-facing app.
9. Packaging: Docker Compose and an installer for one server, and a Helm chart
   for Kubernetes.
10. Tests: unit tests per repo and an end-to-end suite that runs the full stack
    in a container.

**Non-goals**

- No code, schemas, charts or text from `OpenHands/enterprise` or
  `OpenHands/OpenHands-Cloud`; their license does not allow it. Compatibility
  with Canvas comes only from Canvas's own MIT client code.
- No payments, credits, Stripe or invoicing.
- No hosted multi-region SaaS concerns: analytics, telemetry pipelines,
  per-tenant databases.
- No changes to the agent itself (software-agent-sdk) unless a phase proves one
  is required.

**Anti-goals** (would make this a failure even if it works)

- Breaking single-user OpenHands: multi-user mode is opt-in. Without it,
  `openhands.app_server.app:app` behaves exactly as upstream.
- A sandbox seeing a provider key, another user's data, or platform services.
- Locking in one identity provider or one LLM vendor.
- Changing the upstream repos so much that new OpenHands releases can no longer
  be taken. Prefer upstream extension points over edits.

## 3. Constraints

- Code and dependencies: MIT or another permissive license. New dependency
  versions must be at least 7 days old.
- sandbox-server: Python 3.12/3.13, FastAPI, SQLAlchemy async, Alembic.
  PostgreSQL in production, SQLite for development and tests. Configuration
  comes from environment variables (`OH_*`).
- Canvas: follow this repo's `AGENTS.md`:
  - i18n in all locales;
  - named constants;
  - `callCloudProxy` for Cloud calls;
  - TDD;
  - lint, test, build and build:lib must pass.
- Canvas must keep working unchanged against real OpenHands Cloud and
  Enterprise backends. Every new screen is gated on a capability flag that only
  this edition's server sets.
- Nothing is pushed to OpenHands' repositories. The fork's branch holds the
  Canvas changes, the patches and the edition tooling.

## 4. Approaches considered

| | Approach | Trade-off | Verdict |
|---|---|---|---|
| A | Add a self-contained `openhands/multi_user` package to sandbox-server. It plugs into the server's existing extension points: `UserAuth`, settings and secrets stores, injectors, routers, lifespan, callback processors. Small, targeted core fixes go where per-user isolation is missing. Canvas gets admin screens. Bots live in the automation service and extensions. | Uses the APIs Canvas and the automation service already speak; one database; patches stay small and rebaseable. | **Chosen** |
| B | Put a separate gateway service in front of an unmodified sandbox-server: it handles auth, orgs and budgets and proxies every API. | sandbox-server is single-user inside: settings and secrets are one file, and conversations and Docker sandboxes are not filtered by owner. The proxy would have to rewrite and filter every response. The server itself is still not safe for several users. | Rejected |
| C | Assemble off-the-shelf services: Keycloak for login and roles, the LiteLLM proxy for keys and budgets. | Adds two more stateful services. LiteLLM's richer team and budget features sit under its separate enterprise license. Roles would still have to be mapped into OpenHands. | Partly: Keycloak is supported as one of the IdPs. The gateway uses the MIT `litellm` library in-process instead of the proxy. |

## 5. Architecture

```text
            browser ─┐            Telegram / Zulip / Slack / GitLab / Jira
                     │                          │ webhooks
               ┌─────▼──────────────────────────▼──────┐
               │ reverse proxy (Caddy / Ingress)        │
               └─┬───────────┬─────────────────┬────────┘
     / (static)  │   /api, /login, /sso, /oauth │ /api/automation
          ┌──────▼───┐  ┌────▼─────────────────┐ ┌▼──────────────────┐
          │ Canvas   │  │ sandbox-server        │ │ automation service │
          │ (locked, │  │  + openhands.multi_user│ │ (+ Telegram/Zulip) │
          │  cookie) │  │  · auth, SSO, RBAC    │ └──────┬─────────────┘
          └──────────┘  │  · orgs, teams        │        │ API key
                        │  · budgets, gateway ◄─┼────────┘
                        │  · sandbox control    │
                        └───┬─────────┬─────────┘
                    Postgres│         │ start / stop, per-sandbox network
                            │   ┌─────▼──────────────┐   LLM calls (virtual key)
                            │   │ agent-server        ├──► /api/llm-gateway ──► provider
                            │   │ sandboxes (hardened)│        (BYO key, budget check)
                            │   └────────────────────┘
```

- One public host:
  - Canvas is served at `/` and locked to the same origin, so it uses cookie
    auth.
  - The server answers `/api`, `/login`, `/sso`, `/oauth`.
  - The automation service sits at `/api/automation`, which is the path Canvas
    already uses.
- Multi-user mode is switched on with:
  - `OPENHANDS_CONFIG_CLS=openhands.multi_user.server_config.MultiUserServerConfig`
  - `OH_*_KIND` injector overrides
  - the entry point `openhands.multi_user.app:app`
- Agents in sandboxes never get provider keys. Their LLM is
  `litellm_proxy/<alias>` pointed at the gateway, with a per-conversation
  virtual key.

## 6. Multi-user core (sandbox-server)

### 6.1 Identity and tenancy

- **Users:** a UUID, a unique lower-cased email, a display name, an
  active/suspended status, and an `is_instance_admin` flag.
- **Personal workspace:**
  - Each user can have a personal org whose id equals the user id, which is
    Canvas's rule for personal workspaces.
  - Personal workspaces can be switched off (`OH_MU_PERSONAL_ORGS=false`).
  - The org list always returns at least one org, because Canvas needs one.
- **Active org for a request:**
  1. The org bound to the API key. A request whose `X-Org-Id` names a
     different org gets 403.
  2. Otherwise `X-Org-Id`.
  3. Otherwise the user's default org.
  - A suspended org returns 403 `"Organization is suspended"`. A suspended
    membership returns 403 `"User membership is suspended"`. Both are the exact
    strings Canvas recognises.
- **Owner semantics:** a real user never resolves to `user_id=None`. Upstream
  treats `None` as "admin, see everything".

### 6.2 Data isolation fixes

Today almost nothing is per user.

| Data | Fix |
|---|---|
| Conversations | Store and filter by owner and org. Map the existing `conversation_metadata.user_id` column and add `org_id`. Fix `_to_info` so it no longer drops the owner. The sandbox webhook must preserve `public`, owner and org. |
| Settings and secrets | Database-backed stores per (user, org). Secrets are encrypted at rest; today they sit in one plaintext file. |
| Docker / Kubernetes sandboxes | Label each with owner and org. Search, get and session-key lookups are filtered for non-admin callers. The process backend is refused in multi-user mode. |
| Pending messages, events, start tasks | Ownership is checked through the owning conversation. |
| Upstream bugs found | `process_result_param` should be `process_result_value`: encrypted columns never decrypt. The cost-events table has no migration. |

### 6.3 Roles and permissions

Org roles are `owner`, `admin` and `member`, the names Canvas checks. Instance
administrators (`is_instance_admin`) manage SSO and can see every org.

| Permission | owner | admin | member |
|---|---|---|---|
| `view_org_settings` | ✓ | ✓ | ✓ |
| `edit_org_settings` (LLM profiles, provider keys, org settings) | ✓ | ✓ | |
| `view_members` | ✓ | ✓ | ✓ |
| `manage_members` (invite, remove, change role up to admin) | ✓ | ✓ | |
| `manage_owners` (grant or revoke owner, transfer ownership) | ✓ | | |
| `view_teams` | ✓ | ✓ | ✓ |
| `manage_teams` | ✓ | ✓ | |
| `view_org_usage` | ✓ | ✓ | |
| `manage_budgets` | ✓ | ✓ | |
| `view_automations` | ✓ | ✓ | ✓ |
| `manage_automations` | ✓ | ✓ | |
| `manage_bots` | ✓ | ✓ | |
| `delete_org` | ✓ | | |
| `manage_super_admins` | instance admins only | | |

- Team maintainers can manage their own team's members.
- Members can manage their own automations; Canvas already lets an owner manage
  what they own.

### 6.4 Authentication

- **Sessions:**
  - An opaque random token in an `HttpOnly`, `SameSite=Lax` cookie. The cookie
    is `Secure` behind HTTPS.
  - Only the token's SHA-256 hash is stored.
  - Sessions have an idle timeout and an absolute timeout, and logout revokes
    them.
  - Cookie-authenticated writes must carry an allowed `Origin`.
- **API keys:**
  - Format `ohk_<id>_<secret>`; only the hash is stored.
  - Optional expiry.
  - Bound to one org, or user-wide (`/api/keys/current` returns `org_id: null`
    for user-wide keys).
- **Device flow (RFC 8628):**
  - `/oauth/device/authorize` and `/oauth/device/token`.
  - The verification page is on the server, so Canvas can add the backend with
    its existing "Add Cloud backend" flow.
  - Canvas requires the verification URI to be HTTPS, so device flow needs TLS.
    Local development uses manual API keys.
- **Canvas cookie mode:**
  - `POST /api/authenticate` returns 200 or 401.
  - `/login?returnTo=` is a server-rendered page with SSO buttons and an
    optional password form.
  - `POST /api/analytics/events` returns 204.
- **Bootstrap:**
  - `OH_MU_BOOTSTRAP_ADMIN_EMAIL` creates the first instance admin and the
    first org.
  - The admin's initial password comes from `OH_MU_BOOTSTRAP_ADMIN_PASSWORD`,
    or a one-time setup link printed in the logs.
- **CORS:** in multi-user mode the allow-list must be explicit (Canvas origins).
  Upstream allows any origin with credentials when the list is empty.

### 6.5 Separate chats per user, and sharing

- **Private by default.** Every conversation belongs to the person who started
  it, inside the org it was started in. Nobody else sees it unless it is
  shared:
  - not other members;
  - not admins either. Instance admins can see it only through an audited
    admin view.
- **Sharing is read-only.** People it is shared with:
  - see the chat live, including events, files changed and the final result;
  - cannot send messages, spend the owner's budget or touch the owner's
    sandbox;
  - can start their own copy ("continue in my own chat"). The copy is a new
    conversation owned and paid for by them.
- **Who it can be shared with:**
  - **A specific person** in the same org.
  - **A team** (phase 4).
  - **The whole org.** This is Canvas's existing "Share with Org users"
    toggle (`PATCH {public: true}`) and its "Shared" tab.
  - **A public link** for people outside the org. Off by default. An org admin
    must enable it.
- **Rules:**
  - Only the owner, or an org admin, can share or unshare.
  - Sharing stops working if the owner leaves the org. Their shared chats
    become read-only for admins only.
  - Org admins can turn sharing off for the org.
- **API.** The Canvas endpoints `/api/shared-conversations`,
  `/api/shared-conversations/search` and `/api/shared-events/search`, plus:
  - `GET|POST /api/v1/app-conversations/{id}/shares`
  - `DELETE /api/v1/app-conversations/{id}/shares/{share_id}`
- **Canvas.** Gets a "Share with…" dialog listing people and teams. The
  existing org toggle keeps working.

### 6.6 Canvas-compatible API (from Canvas's MIT client)

These are served so the existing Canvas works with no changes:

- `/api/organizations`, `/api/organizations/{id}/me`,
  `/api/organizations/{id}/members/{userId}`, `/api/keys/current`.
- `/api/organizations/{id}/budgets/me`.
- `/api/organizations/{id}/provider-connections`,
  `/api/organizations/{id}/profiles` (the org's LLM profiles).
- `/api/shared-conversations[/search]`, `/api/shared-events/search`.
- `/api/v1/web-client/config`, with `feature_flags.deployment_mode="self_hosted"`
  and the edition's flags.
- The existing V1 conversation, sandbox, settings, secrets, git and skills
  routes, now isolated per user.

New admin APIs:

- members, invitations and roles;
- teams;
- budgets and usage;
- SSO providers;
- bot sources (these go through the automation service, §9).

## 7. SSO

**OIDC** (authlib, BSD):

- Per-provider settings: issuer (discovery), client id, client secret
  (encrypted), scopes, claim names for email, name and groups, allowed email
  domains, target org, default role, group → role map, auto-provision on/off.
- Flow: authorization code with PKCE. `state` and `nonce` are kept in a signed,
  short-lived cookie. The ID token is validated (issuer, audience, expiry,
  nonce, JWKS).
- Identities are linked by `(provider, subject)`, so a changed email does not
  create a duplicate user.

**SAML** (python3-saml + xmlsec, both MIT):

- Per-provider settings: IdP entity id, SSO URL, signing certificate (or
  metadata XML), attribute names, NameID format.
- The SP entity id and ACS URL are derived from the public URL. SP metadata is
  served at `/sso/{id}/saml/metadata`.
- Validation:
  - signed assertions are required;
  - audience, recipient, `NotBefore`/`NotOnOrAfter` and `InResponseTo` are
    checked, the last against the request id in a signed cookie;
  - assertion ids are stored to reject replays.

**Provisioning on each login:**

- Create the user if they don't exist (just-in-time), or refuse if
  provisioning is off.
- Update name and email.
- Apply the group → role mapping to target-org membership. An explicit mapping
  wins over manual changes only if the provider is set to "IdP is source of
  truth".

**Tests:** an in-process mock OIDC provider (RSA keys, discovery, JWKS, token
endpoint) and SAML responses signed with a test key. The end-to-end suite
optionally runs a real Keycloak container.

## 8. LLM gateway, provider keys and budgets

### 8.1 Provider keys and profiles

- Org provider connections `{display_name, provider, api_key, base_url}` and
  org LLM profiles `{name, model, provider_connection_id, ...}` use the
  contracts Canvas already has.
- Keys are encrypted at rest and never returned; only `api_key_set` is.

### 8.2 Gateway (`/api/llm-gateway`)

- **Routes:**
  - `POST /chat/completions` and `/v1/chat/completions` (streaming SSE with a
    final usage chunk);
  - `POST /responses` and `/v1/responses` (stateless; streaming);
  - `GET /v1/model/info` (capabilities for aliases).
- **Auth:** `Authorization: Bearer <virtual key>`. The key is minted per
  conversation and scoped to (user, org, team, conversation). Only its hash is
  stored, and it is revoked when the conversation is deleted.
- **Per call:**
  1. Resolve alias → org profile → provider connection, and decrypt the key.
  2. **Budget check:** user (override or org default), the user's billing team,
     and the org, all for the current period.
  3. Call the provider through `litellm` (`acompletion` / `aresponses`).
  4. Compute the cost, write a spend row (user, team, org, conversation, model,
     tokens, cost), and return `x-litellm-response-cost` so the agent's own
     stats match the ledger.
- **Budget denial:** HTTP 429 with body
  `{"error":{"type":"budget_exceeded","code":"budget_exceeded","message":"budget_exceeded: Budget has been exceeded! …"}}`.
  The agent does not retry or fall back on it.
  - The message text follows the pattern Canvas's budget banner already
    parses: `User=<id> in Team=<org>` for a user budget, `Team=<org>` for the
    org budget.
  - Team budgets use `OrgTeam=<team> in Team=<org>`. Canvas is extended to
    understand it.

### 8.3 Sandbox wiring

The conversation service is subclassed so the agent's LLM settings are:

- model `litellm_proxy/<alias>`;
- base URL = the gateway URL as seen from sandboxes;
- API key = the virtual key;
- `model_canonical_name` = the real model, so capabilities are right.

The same rewrite applies to LLM profiles seeded into the sandbox.
Forwarding of `LLM_*` environment variables into sandboxes is turned off in
multi-user mode.

### 8.4 Budgets

- **Scopes:**
  - org monthly limit;
  - org default per-user limit;
  - per-user override;
  - per-team limit.
- **Settings:** a monthly reset day (UTC) and "limit reached" instructions.
  Each scope can be on or off.
- **Billing team:** each membership has an optional `billing_team_id`. Spend
  rows record the team the call was charged to.
- **API:**
  - `GET/PUT` org budgets;
  - user overrides;
  - team budget;
  - `budgets/me` (Canvas);
  - usage aggregated by user, team, model and day.
- Concurrent calls can overshoot a limit by at most the cost of the calls
  already in flight. That is accepted and documented.

## 9. Bots and automations

What the free automation service does today:

- It runs every job as the automation's owner, never as the person who sent a
  message.
- It never posts replies back to chat.
- No catalog entry is an event-driven "mention → reply → follow-up" bot.

OpenHands' own always-on chat bots are native integrations in its (closed)
server. The edition follows that split.

### 9.1 Chat and mention bots (native, in `openhands.multi_user.bots`)

**Per-org bot installations:**

| Platform | Credentials | How events arrive |
|---|---|---|
| Telegram | bot token, webhook secret | webhook with the `X-Telegram-Bot-Api-Secret-Token` header, or `getUpdates` long polling |
| Zulip | site, bot email, API key, outgoing-webhook token | outgoing webhook with a body token, or the events API long polling |
| Slack | bot token, signing secret, optional app token | Events API with the `v0` signature, or Socket Mode |
| GitLab | base URL, bot token, webhook secret | note (comment) webhooks with `X-Gitlab-Token` or GitLab 19 signing |
| Jira Cloud | site, API token, webhook secret | `comment_created` webhooks with the `X-Hub-Signature` HMAC |

- Credentials are encrypted and stay on the server, never in sandboxes.
- The polling and socket modes need no public URL.

**Identity linking:** someone who isn't linked yet and messages the bot gets a
one-time link. They open it while signed in and confirm. The server records
`(installation, external user id) → (user, org)`. GitLab and Jira can also link
automatically by verified email if the admin allows it.

**Flow:**

1. The server verifies the webhook and deduplicates it by delivery id.
2. It ignores the bot's own messages and checks the platform's admission rules:
   the allowed chats, streams, channels or projects.
3. It maps the sender to a linked member of the org.
4. A thread key (chat + thread, stream + topic, channel + `thread_ts`,
   project + issue/MR, issue key) maps to a conversation. The first message
   starts a conversation as that member; later ones are sent into it.
5. A callback processor posts a short acknowledgement at once, then the
   agent's final answer to the same thread. Long answers are split to fit the
   platform's limits.
6. Runs are the member's own: their budget, their permissions, their separate
   chat. The chat appears in their Canvas list, tagged with the platform.
7. The bot answers in-thread with a clear message when:
   - the sender is not linked;
   - the org has hit its budget;
   - bots are disabled for the org.

**Admin UI (Canvas):** Bots pages for adding an installation, testing the
connection, seeing the webhook URL and secret once, choosing allowed
channels/chats, listing linked people, and an activity log.

### 9.2 Automations

The automation service runs unchanged in multi-user ("cloud") mode against the
edition server. The server implements the calls it makes:

- **`GET /api/v1/users/me`:**
  - `{id, org_id, email, role, permissions, llm_profiles}`;
  - Bearer key, the `openhands_auth` cookie, or `X-Org-Id`;
  - the sandbox session key with `expose_secrets=true` for in-sandbox runners.
- **Service endpoints** authenticated with `X-Service-API-Key`:
  - `POST /api/service/users/{user}/orgs/{org}/api-keys` (per-run, org-scoped);
  - `GET .../membership`;
  - `secret-lookups` and `factories/{id}/deleted`, which answer 404 or 204
    until needed.
- **The conversation, sandbox, settings, secrets and events routes**, isolated
  per user. These are the ones catalog bundles call, plus
  `/api/agent-profiles` and `POST /api/v1/mcp/servers/{name}/call-tool`.
- **Additions in the automation service (patch):**
  - a `header_token` verifier for Telegram;
  - a `zulip_token` body-token verifier, which redacts the token before
    storing the event;
  - a `zulip_message` acknowledgement;
  - so Telegram and Zulip messages can trigger automations as custom webhook
    sources, the same way Teams does.
- **Additions in extensions (patch):**
  - `integrations/catalog/telegram.json` and `zulip.json`;
  - `skills/telegram` and `skills/zulip` (send messages);
  - automation templates: a Telegram/Zulip notifier for any automation result.
- **Routing:** `/api/automation/*` on the public host goes to the automation
  service, which is where Canvas already calls it.

## 10. Sandbox isolation

- **Ownership:** §6.2.
- **Docker hardening** (configurable; secure defaults in multi-user mode):
  - `cap_drop=ALL`, `no-new-privileges`;
  - pids, memory and CPU limits, `ulimit core=0`;
  - `IN_DOCKER=true`;
  - published ports bound to `127.0.0.1` only;
  - optional gVisor (`runsc`) runtime;
  - an optional read-only root filesystem with tmpfs.
  - OpenHands' own Docker runner already uses the same flags for this image.
  - Trade-off: `sudo` inside the sandbox stops working. That is the default;
    `OH_MU_SANDBOX_ALLOW_SUDO=true` turns it back on.
- **Network isolation:**
  - Each sandbox gets its own bridge network, carved from a configurable
    private range.
  - Only the server joins those networks.
  - Sandboxes cannot reach each other, Postgres, the automation service or
    other platform containers. They can reach the internet and the server's API
    (webhooks, gateway).
- **Environment:** only allow-listed variables reach sandboxes. Dangerous
  mounts such as `docker.sock` are refused.
- **Kubernetes:**
  - SandboxTemplate with `runAsNonRoot`, `allowPrivilegeEscalation: false`,
    drop all capabilities, seccomp `RuntimeDefault`, no service-account token,
    CPU/memory/ephemeral-storage limits, optional `runtimeClassName: gvisor`.
  - A NetworkPolicy with ingress only from the server/router, and egress denied
    to private and metadata ranges except DNS and the gateway.
  - A dedicated namespace.

## 11. Canvas (this fork)

- Capability flags in `/api/v1/web-client/config` `feature_flags`, for example
  `enable_multi_user_admin`, `enable_teams`, `enable_budgets`, `enable_sso`,
  `enable_bots`. They are mapped in `fetchCloudIntegrationsConfig`.
- Admin screens under Settings, shown only with the flag and the permission:
  - Members & invitations
  - Teams
  - Budgets (organization / default per user / user overrides / teams)
  - Your budget
  - Usage
  - SSO providers (instance admin)
  - Bots
- Provider keys and org LLM profiles reuse Canvas's existing screens.
- Locked-to-host mode gets an allow-list of settings pages instead of the single
  Application page.
- The budget banner learns the team scope.

## 12. Packaging (`edition/`)

- `versions.json` pins upstream commits. Patches live under `patches/<repo>/`,
  produced by `git format-patch`.
- `scripts/build.sh` fetches each pinned commit, applies the patches, then
  builds the images:
  - server (sandbox-server + multi_user);
  - automation;
  - Canvas, built with the patched `@openhands/extensions`.
- `compose/` holds `docker-compose.yml` with Postgres, server, automation,
  Canvas and Caddy, and an optional Keycloak profile for trying SSO.
- `install.sh` checks prerequisites, generates secrets into `.env`, starts the
  stack, and prints the URL and the admin setup link.
- `helm/`: a chart with server, automation and Canvas Deployments,
  Postgres (bundled or external), Secrets, Ingress, sandbox RBAC,
  SandboxTemplate/WarmPool and NetworkPolicies. Tested with
  `helm lint`/`helm template`.
- `e2e/`: starts the stack and checks sign-in, roles, teams, budgets (through
  the gateway against a fake LLM), bots (against fake Telegram, Zulip, Slack,
  GitLab and Jira APIs), and sandbox isolation on real Docker. Playwright
  covers the admin screens.

## 13. Phases

Each phase is usable on its own. A phase is done only when all three hold:

- its unit tests are green;
- its Canvas screens ship with it;
- its end-to-end tests pass on the real stack: Postgres, the server, the
  automation service, the built Canvas in a real browser, Docker sandboxes
  running the real agent server, a scripted test LLM, and Keycloak for SSO.
  Bots are tested against faithful stand-in Telegram, Zulip, Slack, GitLab and
  Jira APIs.

1. Multi-user core: accounts, orgs, roles, API keys, sessions, device flow,
   separate chats per user, sharing, the Canvas-compatible API, and the calls
   the automation service needs.
2. Runnable stack and end-to-end harness: Compose, Caddy, Canvas locked to the
   host (cookie sign-in), the scripted LLM, the Playwright suite, the first
   admin screens (members, invitations, API keys).
3. SSO: OIDC and SAML, with Keycloak in the end-to-end suite.
4. Provider keys, LLM gateway, budgets, usage, plus their screens.
5. Teams: team budgets and team sharing, plus their screens.
6. Sandbox isolation: hardening, per-sandbox networks, Kubernetes policies,
   with end-to-end proof that sandboxes cannot reach each other or the platform.
7. Bots: Telegram, Zulip, Slack, GitLab, Jira (native), plus automation
   sources and extensions entries, plus Bots screens.
8. Kubernetes: Helm chart, installer script, docs.
9. Final full-suite run, documentation, and export of patches to the fork.

## 14. Left to the builder

- Exact column types and index names, and pagination limits (follow existing
  patterns).
- Wording of server-rendered pages: login, invitation, device verification.
- Default resource limits; they can be overridden by configuration.
