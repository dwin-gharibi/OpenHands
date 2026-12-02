# Multi-user, team-based edition of OpenHands: design

Status: approved direction (per-person workspaces behind a gateway) · 2026-12-01

## 1. Intent

Self-host OpenHands for a whole company, using only OpenHands' free (MIT) code plus
new MIT code written for this edition:

- People sign in with the company identity provider (SSO).
- They work in **organizations** and **teams**, with role-based access (RBAC) at both
  levels.
- Every person has a separate, isolated workspace and separate chats, and can share
  chats with people, teams or the whole org.
- LLM access runs through org-provided keys (including OpenRouter), with spend capped
  per org, team and person.
- Bots on Telegram, Zulip, Slack, GitLab and Jira start work for the person who asked.
- Everything works end to end, and an end-to-end suite running on the real stack
  proves it.

The edition lives in this fork (`dwin-gharibi/OpenHands`):

| Part | What it contains |
|---|---|
| `edition/gateway/` | A new Python service: identity, SSO, RBAC, teams, workspaces, proxy, LLM gateway, budgets, sharing, bots, admin API |
| `src/` (Canvas) | Admin screens and edition-only UI, shown only when the gateway is present |
| `edition/compose`, `edition/helm`, `edition/install.sh` | Packaging |
| `edition/e2e/` | The end-to-end suite |

OpenHands' Agent Server, automation service and extensions run **unmodified**, from
their official releases.

## 2. Goals, non-goals, anti-goals

**Goals**

1. Users and organizations. Org roles: `owner`, `admin`, `member`.
2. Teams inside each organization:
   - team roles: `team_admin`, `member`;
   - team-based access to models, budgets, shared chats, shared secrets and bots.
3. SSO with OIDC and SAML (Okta, Microsoft Entra, Google Workspace, Keycloak):
   - just-in-time accounts;
   - email domain → org;
   - IdP groups → org role and team memberships, re-applied at every sign-in.
4. Password sign-in for the first admin and for small installs. Invitations. Personal
   API keys.
5. Per-person separation: one workspace (the official Agent Server plus the automations
   stack) per person per org, isolated from every other workspace and from platform
   services.
6. Sharing: chats are private by default. They can be shared read-only with a person, a
   team, the org, or (if allowed) a public link.
7. LLM gateway:
   - org provider keys (OpenRouter, OpenAI, Anthropic, Azure, any litellm provider),
     never placed inside workspaces;
   - which models each team may use;
   - budgets per org, team and person, checked before every LLM call;
   - a spend ledger.
8. Bots: Telegram, Zulip, Slack, GitLab and Jira mentions start or continue a chat in the
   asking person's workspace, and the answer is posted back to the thread.
9. Automations: each person's automations run in their workspace as them, with their
   budget. Webhook-triggered automations get per-workspace public URLs.
10. Admin screens in Agent Canvas for all of the above, plus an audit log.
11. Docker Compose and an installer for one server, and a Helm chart for Kubernetes.
12. End-to-end tests for every feature, on the real stack.

**Non-goals**

- No code, schemas, charts or text from `OpenHands/enterprise` or
  `OpenHands/OpenHands-Cloud`, because their license forbids it.
- No changes to the Agent Server, automation service or extensions. Upgrades are version
  bumps.
- No payments, credits or invoicing. No SCIM API in the first release: SSO group sync
  covers provisioning.

**Anti-goals** (failure even if it "works")

- One person's agent able to read another person's files, chats, secrets or keys.
- An org-paid LLM call that skips the budget check.
- Normal single-user OpenHands (Canvas without the gateway) behaving any differently.
- Lock-in to one identity provider or one LLM vendor.

## 3. Constraints

- Gateway: Python 3.12+, FastAPI, SQLAlchemy 2 (async), Alembic, PostgreSQL in production
  and SQLite for development and tests. Libraries: authlib (OIDC), python3-saml + xmlsec
  (SAML), litellm (LLM gateway), argon2-cffi, cryptography, docker (Docker SDK) and
  kubernetes. All are permissive licenses, and every version is at least 7 days old.
- Canvas changes follow `AGENTS.md`:
  - i18n in all locales;
  - named constants;
  - TDD;
  - `npm run lint`, `npm test`, `npm run build` and `npm run build:lib` pass;
  - edition UI appears only when `GET /api/edition/v1/capabilities` answers.
- Workspace image: the official `ghcr.io/openhands/agent-canvas:<version>` all-in-one
  image (Agent Server + automation), pinned in `edition/versions.json`.

## 4. Approaches considered

| | Approach | Verdict |
|---|---|---|
| A | **Put users, orgs and SSO inside the Agent Server.** It is built for one person: one set of settings and secrets, and the agent runs on the server's own machine. Every feature area would need per-user separation, people's agents would still share one machine, and the patch would sit on the fastest-moving repo. | Rejected |
| B | **Run one official Agent Server stack per person and put a new gateway in front.** The gateway does sign-in, SSO, RBAC, teams, routing, budgets, sharing and bots. Every Canvas feature works as in the official app, the upstream code is untouched, and isolation is strong. Cost: one container per active person. | **Chosen** |
| C | **Add multi-user to sandbox-server.** It is community-supported, pinned to an old Agent Server (1.37 vs 1.65), and many Canvas features would need re-implementing for it. | Rejected |

## 5. Architecture

```text
 browser (Canvas) ─┐   Telegram · Zulip · Slack · GitLab · Jira     IdP (OIDC / SAML)
                   │                │ webhooks                          │
            ┌──────▼────────────────▼───────────────────────────────────▼──────┐
            │ edition gateway (FastAPI)                                         │
            │  /login /sso /logout          sign-in, sessions, SSO              │
            │  /api/edition/v1/*            orgs, teams, RBAC, admin, sharing,  │
            │                               budgets, bots, audit, capabilities  │
            │  /hooks/*                     bot webhooks                        │
            │  /w/{workspace}/api/automation/v1/events/*   automation webhooks  │
            │  /api/* /sockets/* /server_info /alive /health /ready             │
            │        → workspace ingress :8000;  /vscode/* → editor :8001       │
            │  /  (Canvas static, edition build)                                │
            │ internal listener (workspace networks only):                      │
            │  /llm/v1/*  LLM gateway       /internal/*  workspace webhooks     │
            └──────┬─────────────────────────────┬─────────────────────────────┘
          Postgres │                             │ Docker / Kubernetes API
                   │        ┌────────────────────▼─────────────────────┐
                   │        │ workspace: person × org (official image) │  × N, one network each
                   │        │  Agent Server :18000 · automation :18001 │
                   │        │  ingress :8000 · volume ~/.openhands      │
                   │        └────────────────────┬─────────────────────┘
                   │                             │ LLM calls with a workspace key
                   └──────────── LLM gateway ◄───┘ ──► OpenRouter / OpenAI / Anthropic …
```

**Request flow for a signed-in person:**

1. The gateway reads the `openhands_auth` session cookie (or a personal API key).
2. It resolves the person and their active org.
3. It ensures that person's workspace for that org is running.
4. It forwards the request to the workspace's ingress, replacing any client credential
   with the workspace's own session key.

**How Canvas connects.** Canvas is served by the gateway with a placeholder key
injected (`window.__AGENT_CANVAS_SESSION_API_KEY__`). Canvas therefore treats the
same origin as its normal "local" backend, and core features need no Canvas changes.
WebSocket auth frames are rewritten the same way as HTTP headers.

**Multiple orgs.** A person who belongs to more than one org has one workspace per org.
Switching org changes the session's active org and reloads Canvas.

## 6. Identity, RBAC and teams

**Data:**

- `user`
- `org`
- `org_member` (role, status)
- `team`
- `team_member` (role)
- `invitation`
- `api_key`
- `session`
- `sso_provider`
- `identity_link` (SSO subject; chat or git account)
- `audit_event`

**Org permissions** (stable string names, also exposed to Canvas):

| Permission | owner | admin | member |
|---|---|---|---|
| `org.view` | ✓ | ✓ | ✓ |
| `org.edit` (name, policies: sharing, public links, personal LLM keys, bots) | ✓ | ✓ | |
| `org.delete` | ✓ | | |
| `members.view` | ✓ | ✓ | ✓ |
| `members.manage` (invite, remove, set role ≤ admin, suspend) | ✓ | ✓ | |
| `members.manage_owners` | ✓ | | |
| `teams.view` | ✓ | ✓ | ✓ |
| `teams.manage` (create, delete, any team's members) | ✓ | ✓ | |
| `llm.view_models` | ✓ | ✓ | ✓ |
| `llm.manage` (provider keys, model catalog, team access) | ✓ | ✓ | |
| `budgets.view_org` | ✓ | ✓ | |
| `budgets.manage` | ✓ | ✓ | |
| `sso.manage` | ✓ | | |
| `bots.manage` | ✓ | ✓ | |
| `audit.view` | ✓ | ✓ | |
| `workspaces.manage` (stop or restart anyone's workspace) | ✓ | ✓ | |

**Team permissions:**

| Permission | team_admin | member |
|---|---|---|
| `team.view` (members, team chats, team usage) | ✓ | ✓ |
| `team.members.manage` | ✓ | |
| `team.budget.view` | ✓ | ✓ |
| `team.budget.set` (only below the org's team cap) | ✓ | |
| `team.secrets.manage` | ✓ | |
| `team.share` (share own chats with the team) | ✓ | ✓ |

**Team-based access:**

- **Models:** a model is available to everyone in the org, or only to listed teams.
- **Budgets:** every person has a billing team (their first team, or one they choose).
  Calls count against person, team and org.
- **Chats:** shared with a team, a chat is visible read-only to its members.
- **Shared secrets:** team secrets are pushed into members' workspaces as named secrets.
  They are visible to those members' agents, which is the point.
- **Bots:** an installation can be limited to listed teams.

**Instance admins** (`is_instance_admin`): manage SSO providers and orgs, and can see
everything through audited admin views.

**SSO mapping:** each provider has rules of the form

```text
group "eng-platform" → org "Acme", role member, teams ["Platform"] (team role member)
group "eng-leads"    → teams ["Platform"] as team_admin
```

- Rules are applied at every sign-in.
- Memberships created by SSO are marked as managed. Admins edit them in the IdP.
  Manual memberships are left alone.

## 7. Workspaces (per-person separation)

- **What a workspace is:** one per (person, org). It runs the official image with:
  - `OH_SESSION_API_KEYS_0` and `LOCAL_BACKEND_API_KEY` set to a random
    per-workspace session key, stored encrypted in the gateway.
    - The pinned 1.47.0 image ignores `LOCAL_BACKEND_API_KEY` on its own
      (OpenHands/OpenHands#17763; fixed in this fork's `docker/entrypoint.sh`).
    - The key reaches the person's own browser only through the editor's
      `tkn` URL. That is accepted, because the workspace is reachable only
      through the gateway, which replaces client credentials anyway.
  - `DO_NOT_TRACK=1`;
  - Agent Server webhooks pointed at the gateway's internal listener, with a
    per-workspace token, for chat ownership, bot replies and activity;
  - named volumes for `/home/openhands/.openhands` (settings, secrets, chats,
    automations, project checkouts under `agent-canvas/workspaces`) and
    `/projects`.
  - `AUTOMATION_BASE_URL` stays at the image default in phase 1. Phase 8 serves
    public automation webhooks at `/w/<id>/api/automation/v1/events/*` and
    rewrites them to the workspace.
- **Lifecycle:**
  - created on first use;
  - started on demand, with a "starting your workspace" page;
  - stopped after `idle_minutes` with no requests and no running chats;
  - kept running while scheduled automations exist (configurable);
  - admins can stop, restart or reset a workspace.
- **LLM setup:** at start and whenever the org's model catalog changes, the gateway
  upserts LLM profiles in the workspace through the Agent Server's profiles API.
  - The model is `litellm_proxy/<alias>`.
  - The base URL is the gateway's internal `/llm`.
  - The key is the workspace's stable LLM key, rotated only on a workspace reset.
  - The org's default model becomes the active profile.
  - The agent profile `default` is pointed at it, so a chat never starts with a
    dangling profile reference.
- **Docker hardening:**
  - `cap_drop=ALL` with a minimal `cap_add`, verified against the image;
  - `no-new-privileges`, unless the org allows `sudo`;
  - pids, memory and CPU limits; `ulimit core=0`;
  - no `docker.sock`, no host mounts;
  - optional gVisor runtime.
- **Docker networks:** each workspace gets its own bridge network, carved from a
  configurable private range.
  - Only the gateway joins it, as alias `gateway`.
  - Workspaces cannot reach each other, Postgres or anything but the internet and the
    gateway.
  - No ports are published.
- **Kubernetes:** one StatefulSet per workspace (0 or 1 replicas) with a PVC, a
  restricted `securityContext`, and a NetworkPolicy:
  - ingress only from the gateway;
  - egress to DNS, the gateway and the internet, except private and metadata ranges.

## 8. Gateway proxy

- **Routes:**
  - `/api/*` (except `/api/edition/*`), `/sockets/*`, `/server_info`, `/alive`,
    `/health` and `/ready` go to the workspace's own ingress on `:8000`, which
    appends `runtime_services` to `/server_info`.
  - `/vscode/*` goes to the editor on `:8001`.
  - HTTP, SSE and WebSocket are all supported.
  - `/llm/*` and `/internal/*` exist only on the internal listener, which only
    workspace networks can reach.
- **Credentials:**
  - Client `X-Session-API-Key`, `Authorization` and cookies are removed. Only
    `openhands_editor_*` cookies pass, and only on `/vscode`.
  - The workspace session key is added.
  - The first WebSocket auth frame is rewritten.
  - `POST /api/auth/workspace-session` is answered by the gateway itself, so the
    workspace key never comes back in a `Set-Cookie`.
- **Untrusted workspace files** (`/api/conversations/{id}/workspace/*`) are served
  with `Content-Security-Policy: sandbox` and `nosniff`. Agent-written HTML then
  cannot act as the signed-in person.
- **Cold start:** page loads show a "starting your workspace" page until the
  workspace is running. Canvas therefore never sees an unreachable backend.
- **Writes:** cookie-authenticated writes need a same-origin `Origin` and the
  `X-Session-API-Key` header, so cross-site requests are blocked.
- **Org policy without personal LLM keys:** writes that would set an LLM
  `base_url`/`api_key` outside the gateway are refused with 403 and an explanation.
  The affected routes are profiles, settings, provider connections, and
  conversation-start or `switch_llm` bodies.
- **Shared chats:** when a request names a conversation the person does not own, the
  gateway checks the share grants. If one allows it, read-only requests (GET and
  WebSocket receive) are forwarded to the owner's workspace; writes get 403.

## 9. LLM gateway, OpenRouter, budgets

> **Amendment, 2026-12-02 (user direction: "the internal gateway should be litellm").**
> The LLM gateway is the **LiteLLM Proxy**, built by us from the MIT `litellm[proxy]==1.108.3` package with the proprietary `litellm-enterprise` package removed, and run as an internal service.
> - **What LiteLLM does:** it holds provider keys (encrypted with its salt key), routes, tracks spend, and enforces budgets before each call.
> - **What the edition gateway does:** it keeps a thin internal `/llm` reverse proxy for path and body allow-lists, model-info scrubbing and immediate access cut-off. It also syncs orgs → LiteLLM teams, org models → `<org id>/<alias>` deployments, people → LiteLLM users, and workspaces → `llm_api` keys.
> - **Licensing:** LiteLLM Organizations are an enterprise feature and are never used.
> - **Phase 4 budget mapping** (open-source features only):
>   - org = team `max_budget`;
>   - person-in-org = team-member `max_budget_in_team`, or a key budget;
>   - billing-team budgets = to be decided in Phase 4 (custom pre-call hook or a user-level budget with `apply_user_budget_to_team_keys`).
> - Evidence: `edition/docs/research/litellm-proxy-1.108.md`.
> - Where this section describes a gateway-native `litellm` call path, ledger or price overrides, the LiteLLM Proxy now provides that function.

**Provider connections** are per org:

- provider (`openrouter`, `openai`, `anthropic`, `azure`, `bedrock`, any litellm
  provider);
- API key (encrypted) and base URL.

**Model catalog** entries are per org:

- alias, provider connection, upstream model (e.g. `openrouter/anthropic/claude-sonnet-4.5`);
- optional price override;
- capabilities (context window, vision);
- which teams may use it.

For OpenRouter, the catalog can import models and prices from OpenRouter's model list.

**Routes:**

- `POST /llm/v1/chat/completions` (streaming SSE with a usage chunk);
- `POST /llm/v1/responses`;
- `GET /llm/v1/model/info`;
- the unprefixed forms of the same paths.

The key is per workspace, so it maps to (person, org).

**Every call:**

1. Resolve the alias and check team access.
2. Check budgets for the current period: the person (their override, or the org
   default), their billing team, and the org.
3. Call the provider through `litellm`.
4. Record the cost. Order of preference:
   - the provider-reported cost (OpenRouter `usage.cost`);
   - otherwise the catalog price;
   - otherwise the litellm price map.
5. Write a ledger row and return `x-litellm-response-cost`.

**Denial:**

- HTTP 429 with body
  `{"error":{"type":"budget_exceeded","code":"budget_exceeded","message":"budget_exceeded: Budget has been exceeded! <scope>"}}`.
- The agent stops without retrying. The message names the scope.
- `<scope>` follows Canvas's existing banner pattern (`User=… in Team=<org>`,
  `Team=<org>`), plus `OrgTeam=<team> in Team=<org>` for team budgets.
- Canvas's current banner matches only the first two patterns, and only for
  Cloud backends (it reads the Cloud `budgets/me`). The edition adds its own
  budget query and teaches the banner the team pattern (phase 4).

**Budgets:**

- monthly reset day (UTC);
- org limit, default per-person limit, per-person overrides, team limits, with
  `team_admin`s allowed to lower their own team's limit;
- "limit reached" instructions;
- alerts at 80/90/100 % shown in Canvas.

## 10. Sharing

**Grants:**

- `(conversation, owner workspace, scope ∈ {user, team, org, public}, target)`;
- created by the owner, or by an org admin;
- they lapse if the owner leaves the org;
- org policies can disable sharing or public links.

**Read-only view:**

- The viewer sees the chat live (messages, events, file changes) through the gateway's
  read-only proxy into the owner's workspace.
- "Continue in my own chat" starts a chat in the viewer's own workspace, seeded with
  the shared chat's summary.

**Canvas:** a "Share…" dialog (people, teams, org, link), a "Shared with me" list, and a
read-only banner.

## 11. Bots

**Installations** are per org, limited to teams if wanted. Credentials are encrypted in
the gateway, never in workspaces.

| Platform | Credentials | Inbound |
|---|---|---|
| Telegram | bot token, webhook secret | webhook `X-Telegram-Bot-Api-Secret-Token`, or `getUpdates` polling |
| Zulip | site, bot email, API key, outgoing-webhook token | outgoing webhook (token in body), or events API polling |
| Slack | bot token, signing secret, optional app token | Events API with the `v0` signature, or Socket Mode |
| GitLab | URL, bot token, webhook secret | note webhooks with `X-Gitlab-Token` or GitLab 19 signing; replies as notes |
| Jira Cloud | site, email, API token, webhook secret | `comment_created` webhooks with an HMAC signature; replies as comments |

**Identity linking:** an unknown sender gets a one-time link. They open it while signed
in and confirm. GitLab and Jira can also link by verified email if the admin allows it.

**Flow:**

1. Verify the request and deduplicate it.
2. Check the admission rules: allowed chats, streams, channels and projects, and team
   limits.
3. Map the sender to a person.
4. Map the thread to a chat in that person's workspace: start a new chat
   (Agent Server API) or send into the existing one.
5. Acknowledge at once.
6. When the agent finishes, the gateway receives the workspace webhook and posts the
   final answer, split to fit the platform's limits.

**Clear in-thread messages** when:

- the sender is not linked;
- a budget is exceeded;
- the bot is not allowed for the sender's team.

## 12. Automations

- Each workspace runs the official automation service in local mode, so a person's
  automations run in their workspace, as them, on their budget.
- The gateway routes `/api/automation/*` like the rest of the API.
- Public webhook deliveries reach `/w/<workspace_id>/api/automation/v1/events/...`
  without a session.
  - The gateway forwards them to that workspace's `/api/automation/v1/events/...`,
    where the automation service checks the signature.
  - The gateway rewrites the `webhook_url` the service returns into this public
    form.
- Workspaces with enabled schedules stay running, so cron automations fire.

## 13. Canvas (this fork)

The edition UI is lazy-loaded and appears only when the gateway answers
`GET /api/edition/v1/capabilities`. Its parts:

- org switcher and "my teams";
- Organization settings: name, policies;
- Members & invitations: roles, suspend;
- Teams: members, team admins, budget, models, secrets;
- SSO providers: OIDC and SAML forms, group → team mapping, test sign-in;
- Models & keys: provider connections incl. OpenRouter import, catalog, team access;
- Budgets: org, default, overrides, teams;
- Usage dashboard;
- Your budget;
- Bots: installations, linked people, activity;
- Workspaces: status, stop or restart;
- Audit log;
- the Share dialog, "Shared with me", the read-only banner;
- the team-budget banner text.

## 14. Packaging

- `edition/versions.json` pins:
  - the official images (agent-canvas, agent-server);
  - the gateway's Python dependencies, through `uv.lock`.
- `edition/compose/docker-compose.yml` runs Postgres and the gateway, which has the
  Docker socket and creates workspace containers and networks. An optional Keycloak
  profile is included for trying SSO.
- `edition/install.sh`:
  - checks Docker;
  - generates secrets into `.env`;
  - builds the gateway image (including the edition Canvas build);
  - starts the stack;
  - prints the URL and the first-admin setup link.
- `edition/helm/openhands-edition`: the gateway Deployment, a ServiceAccount with RBAC
  for the workspace namespace, Postgres (bundled or external), Ingress, a workspace
  StatefulSet template, NetworkPolicies and Pod Security labels.
  - Checked with `helm lint` and `helm template`. With time allowing, also installed
    into `kind`.

## 15. End-to-end testing

`edition/e2e/` starts the real stack in Docker:

- Postgres;
- the gateway;
- real workspaces from the official image;
- a scripted OpenAI-compatible test LLM that also fakes OpenRouter;
- Keycloak;
- stand-in Telegram, Zulip, Slack, GitLab and Jira APIs.

It then drives the system:

- over HTTP with pytest;
- in a real browser with Playwright.

It covers every goal in §2. Each phase adds its scenarios and must pass before the next
phase starts.

## 16. Phases

1. **Gateway core:**
   - users, orgs, org roles, sessions, password sign-in, first-admin bootstrap,
     invitations, API keys, audit log;
   - Docker workspaces on per-workspace networks, idle stop, the proxy, separate
     chats per person, an internal pass-through LLM gateway;
   - Canvas served by the gateway, plus the capabilities endpoint, org switcher,
     Members screen;
   - E2E: two people sign in, each gets their own workspace, and each sees only their
     own chats.
2. **Teams and RBAC:** teams, team roles, permission checks everywhere, the Teams screen.
   E2E for team-scoped access.
3. **SSO:** OIDC and SAML, group → org role and team mapping, the SSO screen.
   E2E with Keycloak (OIDC and SAML).
4. **LLM gateway:**
   - provider keys incl. OpenRouter, model catalog with team access;
   - budgets (org, team, person), usage, banners, screens;
   - personal-key policy;
   - E2E in which a budget stops an agent.
5. **Sharing:** people, team, org, public link; read-only view; "continue in my own chat".
   E2E.
6. **Isolation hardening:**
   - container flags (capabilities, no-new-privileges unless `sudo` is allowed,
     limits);
   - an optional separate origin for workspace files and the editor;
   - E2E proving workspaces cannot reach each other or Postgres.
7. **Bots:** Telegram, Zulip, Slack, GitLab, Jira, identity linking, the Bots screen.
   E2E against stand-in APIs.
8. **Automations end to end:** schedules and webhook routes per workspace. E2E.
9. **Kubernetes and packaging:** Helm chart (Kubernetes workspace driver), installer,
   docs, final full run, push.

## 17. Left to the builder

- Column types, index names, pagination sizes.
- Wording of the sign-in, link and "starting workspace" pages.
- Default resource limits and the idle timeout (both configurable).
