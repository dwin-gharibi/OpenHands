# Phase 1: Gateway core implementation plan (v2, after fact-check)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:**

- A new gateway lets people sign in, places them in organizations with roles, and gives each person (per org) their own workspace.
- A workspace is the official Agent Server and automation stack in its own container on its own network.
- The gateway serves Agent Canvas and routes each person's traffic to their own workspace.
- LLM calls go through the gateway with org keys that never enter workspaces.
- Done when: the end-to-end test shows two people, each in their own workspace, each seeing only their own chats.

**Architecture:**

- `edition/gateway` is a FastAPI service. It exposes two listeners from one process:
  - a **public** app: sign-in, the edition API, Canvas, the workspace proxy;
  - an **internal** app, reachable only from workspace networks: the LLM gateway and the workspace webhooks.
- Workspaces run the official `ghcr.io/openhands/agent-canvas:1.47.0` image, unmodified.
- The proxy goes through the image's own ingress on `:8000`. It handles `/api/*` (including `/api/automation/*`), `/sockets/*`, `/server_info`, `/alive`, `/health` and `/ready`. The ingress appends `runtime_services` to `/server_info`.
- `/vscode/*` goes straight to the editor on `:8001`.
- The gateway strips client credentials and injects the workspace key.

**Tech Stack:**

- Python 3.13
- FastAPI 0.165.0, uvicorn 0.54.0
- SQLAlchemy 2.1.9 async (aiosqlite 0.22.1, asyncpg 0.32.0), Alembic 1.20.1
- httpx 0.28.1, websockets 17.4, docker 7.2.0, litellm 1.108.3
- argon2-cffi 25.1.0, cryptography 50.0.2, jinja2 3.1.6, python-multipart 0.0.34, pydantic-settings 2.16.3
- Tests: pytest 9.2.0, pytest-asyncio 1.5.0; lint: ruff 0.17.6
- Canvas: React/TS, Vitest, MSW, Playwright

**Spec:** `edition/docs/design.md`. Fact-check corrections are recorded in `.superpowers/sdd/phase-1-gateway-core/progress.md`.

## Global Constraints

- **Licensing:**
  - No code, schemas or text from `OpenHands/enterprise` or `OpenHands/OpenHands-Cloud`.
  - Upstream contracts come only from MIT code: Canvas `src/`, `docker/entrypoint.sh`, `scripts/static-server.mjs`, `tests/e2e/mock-llm/**` in this repo, and `/home/user/refs/software-agent-sdk`.
- **Workspace image:**
  - The official image runs **unmodified**. It is pinned in `edition/versions.json` (built from OpenHands commit `02f5e03`).
  - Workspaces get `OH_SESSION_API_KEYS_0=<key>` **and** `LOCAL_BACKEND_API_KEY=<key>`. The 1.47.0 image ignores `LOCAL_BACKEND_API_KEY` alone (OpenHands/OpenHands#17763).
  - Workspaces also get `DO_NOT_TRACK=1` and `VITE_DO_NOT_TRACK=1`.
  - Phase 1 does **not** set `AUTOMATION_BASE_URL`.
- **Python dependency pins** (exact, in `edition/gateway/pyproject.toml`): the versions in Tech Stack, plus pytest-timeout if needed. All are ≥ 7 days old and permissively licensed (checked 2026-12-01). `litellm` stays `==1.108.3`, inside the SDK's `>=1.108.3,<1.109`.
- **Settings:**
  - Env prefix `EDITION_`.
  - Required: `EDITION_PUBLIC_URL`, `EDITION_SECRET_KEY` (≥ 32 bytes, base64), `EDITION_DATABASE_URL`.
- **Secrets at rest:**
  - Tokens are stored as SHA-256 hashes, compared in constant time.
  - Values that must be recovered (the workspace session key, the workspace LLM key, provider API keys) are Fernet-encrypted with a key derived by HKDF from `EDITION_SECRET_KEY`.
  - Passwords use argon2id.
- **Cookie:** `openhands_auth`, `HttpOnly`, `SameSite=Lax`, `Secure` when the public URL is https.
- **Exact strings:**
  - org roles `owner`, `admin`, `member`;
  - permission names exactly as in design §6;
  - placeholder key `edition-session`;
  - capabilities `GET /api/edition/v1/capabilities`;
  - internal listener paths `/llm/*` and `/internal/*`, never mounted on the public app.
- **Python checks:** `cd edition/gateway && uv run pytest -q && uv run ruff check . && uv run ruff format --check .`
- **Canvas checks:** `npm run lint`, `npm test`, `npm run build`, `npm run build:lib`, `node scripts/check-translation-completeness.cjs`. The 2 pre-existing `static-server.test.ts` MARS timeouts are known.
- **Commits:** use `git commit -F <file>` with the attribution lines:
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` and
  `Claude-Session: https://claude.ai/code/session_01Ty1BmTX3Yw8wwCg5YeTVUa`.
  Push to `claude/stoic-edison-6w7cqy` after Task 11.

## Review Focus

1. **Org key exfiltration through the request body.** An LLM request carrying `base_url`, `api_base`, `api_key`, `extra_headers` or `litellm_*` must not change where the org key is sent. Test: `test_body_cannot_redirect_upstream` (Task 8b).
2. **Person B opening a WebSocket for A's conversation id.** It reaches only B's workspace. Test: `test_ws_routes_only_to_callers_workspace` (Task 9).
3. **Two concurrent starts of one workspace,** including a Docker name conflict. One container results. Test: `test_concurrent_ensure_running_single_container` (Task 7).
4. **The container removed out of band.** It is recreated, and chats and project files survive. Test: `test_missing_container_recreated_from_volumes` (Task 7, real Docker).
5. **A file written by the agent opened in the browser.** It cannot call `/api/edition/*` as the user. Test: `test_workspace_files_sandboxed` (Task 9).

---

## File Structure

```text
edition/
  versions.json
  .gitignore
  gateway/
    pyproject.toml  uv.lock  README.md  Dockerfile
    src/edition_gateway/
      __init__.py  __main__.py        python -m edition_gateway runs both listeners
      settings.py                     EditionSettings
      app.py                          create_public_app(), create_internal_app()
      bootstrap.py
      db/  base.py models.py session.py migrate.py migrations/{env.py,versions/0001_core.py}
      security/  passwords.py tokens.py crypto.py
      identity/  users.py orgs.py invitations.py api_keys.py sessions.py audit.py
      rbac/  permissions.py identity.py deps.py csrf.py
      workspaces/  driver.py docker_driver.py manager.py keys.py llm_setup.py idle.py
      llm/  gateway.py allowlist.py
      proxy/  http_proxy.py ws_proxy.py routes.py rules.py
      web/  canvas.py pages.py templates/{base,login,invite,starting}.html
      api/  auth.py me.py orgs.py api_keys.py workspace.py audit.py internal.py
    tests/  conftest.py  servers.py (real-port fake upstreams)  test_*.py  integration/test_docker_real.py
  e2e/  docker-compose.e2e.yml  run.sh  pytest/test_phase1_api.py  playwright.config.ts  playwright/phase1.e2e.ts
.github/workflows/edition-gateway.yml
src/ (Canvas edition UI, Task 10)
tests/e2e/mock-llm/scripts/mock-llm-server.py (adds --host)
```

---

### Task 1: Project skeleton, settings, database, migrations, two listeners

**Files:**
- Create:
  - `edition/gateway/pyproject.toml`
  - `src/edition_gateway/{__init__,__main__,settings,app}.py`
  - `db/{base,session,migrate}.py`
  - `db/migrations/env.py`
  - `db/migrations/versions/0001_core.py` (empty; filled in Task 3)
  - `tests/conftest.py`
  - `tests/test_app_boot.py`
  - `edition/versions.json`
  - `edition/.gitignore`

**Interfaces:**
- `EditionSettings` (pydantic-settings, `env_prefix='EDITION_'`). Fields:
  - `public_url: AnyHttpUrl`
  - `secret_key: SecretStr`
  - `database_url: str`
  - `allowed_origins: list[str] = []`, defaulting to the origin of `public_url`
  - `listen_host: str = '0.0.0.0'`, `public_port: int = 8080`, `internal_port: int = 8081`
  - `internal_hostname: str = 'gateway'`
  - `gateway_container: str | None = None`. Defaults to `$HOSTNAME` when `/.dockerenv` exists, else None (host mode).
  - `canvas_dir: Path | None = None`
  - `workspace_image: str = 'ghcr.io/openhands/agent-canvas:1.47.0'`
  - `workspace_idle_minutes: int = 60`
  - `workspace_start_timeout_s: int = 240`
  - `docker_subnet_pool: str = '10.231.0.0/16'`, `docker_subnet_prefix_len: int = 28`
  - `allow_password_login: bool = True`
  - `bootstrap_admin_email: str | None = None`, `bootstrap_admin_password: SecretStr | None = None`, `bootstrap_org_name: str = 'Default'`
  - `default_llm_provider: str | None = None`, `default_llm_model: str | None = None`, `default_llm_base_url: str | None = None`, `default_llm_api_key: SecretStr | None = None`
  - `session_ttl_s: int = 604800`, `session_idle_s: int = 86400`
  - `do_not_track: bool = True`
- `get_settings()`, cached.
- `create_public_app(settings=None) -> FastAPI` and `create_internal_app(settings=None) -> FastAPI`.
  - Both expose `GET /healthz` → `{"ok": true, "listener": "public"|"internal"}`.
  - Their lifespan runs `run_migrations` once; it is shared state, created by a `GatewayState` object.
  - `GatewayState` holds settings, the DB sessionmaker, `Crypto` and later the workspace manager. It exposes an async no-op hook `on_llm_default_changed(org_id: str) -> None`, which Task 7 replaces.
  - Later tasks may register startup steps (bootstrap, idle loop) in this lifespan.
- `__main__.main()` runs both `uvicorn.Server`s concurrently with `asyncio.gather`, on `listen_host:public_port` and `listen_host:internal_port`.
- `run_migrations(database_url) -> None`: programmatic Alembic, no `alembic.ini`.
- `get_db()`: commits on success, rolls back on error.
- `edition/versions.json`:
  `{"workspace_image":"ghcr.io/openhands/agent-canvas:1.47.0","workspace_image_source_commit":"02f5e03","agent_server_version":"1.65.0","upstream_refs":{"software-agent-sdk":"c7669f498e680c8f5c430bab19ce0b2b8f2dc895","automation":"61051caa62c58b6706bcb94dfdad38a679d1311f","extensions":"8a97e9b908611c9f79ff150ff5ff7a3951602908"}}`
- `edition/.gitignore`: `.venv/`, `__pycache__/`, `*.db`, `e2e/.state/`, `gateway/.pytest_cache/`.

- [ ] **Step 1: Write failing tests:**
  - `test_public_and_internal_healthz`
  - `test_missing_required_settings_raises`
  - `test_migrations_run_idempotently` (tmp SQLite)
  - `test_internal_paths_not_on_public_app`: `/llm/v1/model/info` and `/internal/x` return 404 on the public app.
- [ ] **Step 2: Run** `cd edition/gateway && uv run pytest tests/test_app_boot.py -q`. Expect FAIL.
- [ ] **Step 3: Implement.** Configure ruff (line length 100) and pytest (`asyncio_mode=auto`, `markers: docker`) in `pyproject.toml`, then run `uv lock`. `conftest.py` provides:
  - `settings` (tmp SQLite, fixed test secret, `public_url=http://testserver`);
  - `public_app`, `internal_app`;
  - `client`, `internal_client` (`httpx.AsyncClient`, `ASGITransport`);
  - `db`.
- [ ] **Step 4: Run** the tests above. Expect PASS.
- [ ] **Step 5: Commit** with `feat(edition): gateway skeleton, settings, migrations, two listeners`.

### Task 2: Security primitives

**Files:**
- Create: `security/{passwords,tokens,crypto}.py`
- Test: `tests/test_security.py`

**Interfaces:**
- `hash_password(pw) -> str` (argon2id), `verify_password(pw, hashed) -> bool`.
- `new_token(nbytes=32) -> str`, `hash_token(token) -> str` (hex SHA-256), `tokens_equal(a, b) -> bool`.
- `format_api_key(key_id, secret) -> str` gives `ohk_<key_id>_<secret>`; `parse_api_key(raw) -> tuple[str,str] | None`.
- `Crypto(secret_key: bytes)`: `encrypt(str) -> str` and `decrypt(str) -> str`. Uses Fernet with an HKDF-SHA256 key (info `b"edition/v1"`). `ValueError` on a bad token.

- [ ] **Step 1: Write failing tests:**
  - `test_password_roundtrip_and_argon2id_prefix`
  - `test_api_key_roundtrip`
  - `test_parse_api_key_rejects` (`"", "ohk_", "ohk_a", "Bearer x"`)
  - `test_crypto_roundtrip_and_tamper`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expect PASS.
- [ ] **Step 5: Commit** with `feat(edition): password hashing, tokens, encryption`.

### Task 3: Data model and identity services

**Files:**
- Modify: `db/models.py`, `db/migrations/versions/0001_core.py`
- Create: `identity/{users,orgs,invitations,api_keys,sessions,audit}.py`
- Test: `tests/test_identity.py`

**Interfaces:**
- Tables. Ids are UUID strings; every table has `created_at`.

| Table | Columns | Notes |
|---|---|---|
| `users` | `id`, `email` (unique, normalized), `display_name`, `password_hash`, `status` (`active`/`suspended`), `is_instance_admin`, `last_login_at` | |
| `orgs` | `id`, `name`, `slug` (unique), `status`, `settings` (JSON) | `settings` holds `allow_sharing=true`, `allow_public_links=false`, `allow_personal_llm_keys=true`, `allow_sudo=true` |
| `org_members` | `org_id`, `user_id`, `role`, `status`, `managed_by_sso=false` | PK(`org_id`, `user_id`) |
| `invitations` | `id`, `org_id`, `email`, `role`, `token_hash`, `invited_by`, `expires_at`, `accepted_at`, `revoked_at` | |
| `api_keys` | `id`, `user_id`, `org_id` (nullable), `name`, `secret_hash`, `expires_at`, `last_used_at`, `revoked_at` | |
| `sessions` | `id`, `user_id`, `token_hash` (unique), `active_org_id`, `expires_at`, `last_seen_at`, `revoked_at`, `user_agent` | |
| `workspaces` | `id`, `user_id`, `org_id`, `status`, `status_changed_at`, `container_ref`, `network_ref`, `session_key_enc`, `llm_key_enc`, `llm_key_hash` (indexed), `webhook_token_enc`, `webhook_token_hash`, `last_active_at`, `error` | unique(`user_id`, `org_id`); `status` is `stopped`/`starting`/`running`/`error` |
| `conversations` | `workspace_id`, `id`, `user_id`, `org_id`, `title`, `updated_at` | **PK(`workspace_id`, `id`)**; filled from webhooks |
| `audit_events` | `id`, `at`, `actor_user_id`, `org_id`, `action`, `target_type`, `target_id`, `details` (JSON), `ip` | |
| `org_llm_settings` | `org_id` (PK), `provider`, `model`, `base_url`, `api_key_enc`, `updated_at` | |

- Services take an `AsyncSession` and do not commit.
  - `normalize_email(str) -> str`
  - `UserService`:
    - `create(email, *, display_name=None, password=None, is_instance_admin=False)`, which raises `DuplicateEmailError`
    - `get`, `get_by_email`, `authenticate_password(email, pw) -> User | None`
    - `set_password`, `set_status`, `count_instance_admins`
  - `OrgService`:
    - `create(name, owner) -> Org`
    - `get`, `list_for_user(user)`, `membership(org_id, user_id)`
    - `add_member(org, user, role, managed_by_sso=False)`
    - `set_role` and `remove_member`, both of which raise `LastOwnerError`
    - `set_member_status`, `update_settings(org, **policy)`, `count_active_owners`
  - `InvitationService`: `create(org, email, role, invited_by) -> (Invitation, raw)`, `get_valid(raw)`, `accept(raw, user)` (idempotent; the email must match), `revoke`, `list_open`.
  - `ApiKeyService`: `create(user, name, org_id=None, expires_at=None) -> (ApiKey, raw)`, `authenticate(raw)`, `list_for_user`, `revoke`.
  - `SessionService`: `create(user, active_org_id, user_agent) -> (Session, raw)`, `authenticate(raw)` (absolute and idle expiry, sliding), `set_active_org`, `revoke`.
  - `AuditLog.record(db, *, actor, org_id, action, target_type, target_id, details=None, ip=None)`.

- [ ] **Step 1: Write failing tests:**
  - `test_email_normalization_single_user`
  - `test_org_create_owner_and_unique_slug`
  - `test_last_owner_guard_remove_and_demote`
  - `test_invitation_accept_email_bound_and_idempotent`
  - `test_api_key_user_wide_and_org_bound_expiry_revocation`
  - `test_session_idle_and_absolute_expiry`
  - `test_audit_record_persists`
  - `test_workspace_unique_per_user_org`
  - `test_conversation_pk_is_workspace_scoped`: the same conversation id can exist in two workspaces as separate rows.
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expect PASS. Also run once on Postgres:
  `docker run -d --name edition-pg -p 55432:5432 -e POSTGRES_PASSWORD=postgres postgres:16`, then
  `EDITION_TEST_DATABASE_URL=postgresql+asyncpg://postgres:postgres@127.0.0.1:55432/postgres uv run pytest tests/test_identity.py -q`.
- [ ] **Step 5: Commit** with `feat(edition): users, orgs, members, invitations, keys, sessions, audit`.

### Task 4: Org RBAC, request identity, CSRF

**Files:**
- Create: `rbac/{permissions,identity,deps,csrf}.py`
- Test: `tests/test_rbac.py`

**Interfaces:**
- `OrgRole = Literal['owner','admin','member']`.
- `class OrgPermission(StrEnum)` uses exactly the design §6 org names:
  - `org.view`, `org.edit`, `org.delete`
  - `members.view`, `members.manage`, `members.manage_owners`
  - `teams.view`, `teams.manage`
  - `llm.view_models`, `llm.manage`
  - `budgets.view_org`, `budgets.manage`
  - `sso.manage`, `bots.manage`, `audit.view`, `workspaces.manage`
- `ORG_ROLE_PERMISSIONS` maps each role to its set from that table.
- `RequestIdentity` (frozen): `user`, `org`, `membership`, `auth: Literal['session','api_key']`, `session`, `api_key`, `permissions`.
- `async resolve_identity(request, db, settings) -> RequestIdentity | None`. Credential order:
  1. the `openhands_auth` cookie;
  2. `Authorization: Bearer ohk_…`.

  `X-Session-API-Key` is never a credential. The org is:
  - the key's bound org (a mismatching `X-Org-Id` gets 403);
  - else `X-Org-Id`;
  - else the session's `active_org_id`;
  - else the first active membership.

  Suspended users, orgs or memberships get 403 (`"Organization is suspended"` / `"User membership is suspended"` / `"User is suspended"`). Instance admins hold every permission.
- Dependencies:
  - `current_identity()`: 401 `{"detail":"Not authenticated"}`
  - `require(permission)`: 403 `{"detail":"Missing permission: <name>"}`
- CSRF:
  - `enforce_csrf_json(request, identity)`: for cookie-authenticated unsafe JSON API calls, require `Origin` ∈ `allowed_origins` **and** a header `X-Requested-With` or `X-Session-API-Key`.
  - `enforce_csrf_form(request)`: for the HTML form posts (login, logout, invite accept), require `Origin` (or `Referer` origin) ∈ `allowed_origins`.
  - `check_ws_origin(websocket)`: for cookie-authenticated WebSocket upgrades, require an allowed `Origin`.
  - Bearer-authenticated requests are exempt.

- [ ] **Step 1: Write failing tests:**
  - `test_role_matrix_exact`
  - `test_cookie_identity_and_active_org`
  - `test_bearer_key_identity`
  - `test_bound_key_wrong_org_header_403`
  - `test_session_api_key_header_is_not_a_credential`
  - `test_suspended_org_403`
  - `test_member_lacks_members_manage`
  - `test_instance_admin_all_permissions`
  - `test_csrf_json_blocks_cross_origin_cookie_write`
  - `test_csrf_form_allows_same_origin_form_post`
  - `test_ws_origin_required_for_cookie_auth`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expect PASS.
- [ ] **Step 5: Commit** with `feat(edition): org roles, permissions, request identity, CSRF`.

### Task 5: Sign-in pages and routes, bootstrap, invitations

**Files:**
- Create: `web/pages.py`, `web/templates/{base,login,invite}.html`, `api/auth.py`, `bootstrap.py`
- Test: `tests/test_auth_flow.py`

**Interfaces:**

| Method + path | Behaviour |
|---|---|
| `GET /login?returnTo=` | HTML: password form (if allowed), empty SSO list (phase 3) |
| `POST /api/edition/v1/auth/login` | Form or JSON. Form posts use `enforce_csrf_form`. Success sets the cookie, then 303 to `safe_return_to()` (form) or 200 `{user_id}` (JSON). Failure: 401 `{"detail":"Invalid email or password"}`. |
| `POST /api/edition/v1/auth/logout` and `GET /logout` | Revoke the session, clear the cookie, send `Clear-Site-Data: "storage"`, redirect to `/login` |
| `GET /invite/{token}` | HTML accept page; a new account also gets a set-password form |
| `POST /api/edition/v1/invitations/accept` | Form or JSON `{token, password?, display_name?}` |

- `safe_return_to(v) -> str` allows only a relative path starting with exactly one `/`; anything else becomes `/`.
- `async bootstrap(db, settings, log)`: when there are no instance admins and `bootstrap_admin_email` is set, it creates:
  - the admin;
  - the `bootstrap_org_name` org, with the admin as owner;
  - an `org_llm_settings` row from the `default_llm_*` settings, if a model is set.

  With no password, it logs `Edition setup link: <public_url>/invite/<token>`. It is idempotent.

- [ ] **Step 1: Write failing tests:**
  - `test_login_sets_httponly_lax_cookie`
  - `test_login_rejects_offsite_return_to`, parametrized over `https://evil.example`, `//evil.example`, `/\evil`
  - `test_bad_login_same_message`
  - `test_logout_revokes_and_clears_site_data`
  - `test_bootstrap_once_and_setup_link`
  - `test_bootstrap_creates_default_llm_row`
  - `test_invite_accept_new_user_sets_password_and_membership`
  - `test_signed_in_user_accepts_second_org_invite_via_form`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.** Jinja2 with autoescape; minimal inline CSS; no external assets.
- [ ] **Step 4: Run them.** Expect PASS.
- [ ] **Step 5: Commit** with `feat(edition): sign-in, logout, invitations, first-admin bootstrap`.

### Task 6: Edition API (me, capabilities, orgs, members, invitations, API keys, audit, org LLM default)

**Files:**
- Create: `api/{me,orgs,api_keys,audit}.py`
- Test: `tests/test_edition_api.py`

**Interfaces.** All JSON, under `/api/edition/v1` on the public app.

| Method + path | Permission | Response / rules |
|---|---|---|
| `GET /capabilities` | none | `{"edition":"multi-user","version":"<pkg>","features":{"teams":false,"sso":false,"budgets":false,"sharing":false,"bots":false},"auth":{"password":bool,"sso_providers":[]}}` |
| `GET /me` | identity | `{user:{id,email,display_name,is_instance_admin}, active_org:{id,name,role,permissions:[...]}, orgs:[{id,name,role}]}` |
| `POST /session/active-org` `{org_id}` | session, and a member of that org | 204 |
| `GET/POST /orgs` | identity / instance admin | |
| `GET/PATCH/DELETE /orgs/{org_id}` | `org.view` / `org.edit` / `org.delete` | |
| `GET /orgs/{org_id}/members?query&limit&cursor` | `members.view` | `{items:[{user_id,email,display_name,role,status,managed_by_sso}], next_cursor}` |
| `PATCH /orgs/{org_id}/members/{uid}` `{role?,status?}` | `members.manage` | Touching an owner (role to or from owner, or suspending an owner) also needs `members.manage_owners`. 409 if it would leave no active owner. |
| `DELETE /orgs/{org_id}/members/{uid}` | `members.manage`, or self | Removing an owner needs `members.manage_owners`. 409 for the last owner. |
| `GET/POST /orgs/{org_id}/invitations`, `DELETE …/{inv}` | `members.manage` | Inviting as owner needs `members.manage_owners`. POST returns `invite_url` once. |
| `GET/POST /api-keys`, `DELETE /api-keys/{id}` | identity | POST returns `key` once. |
| `GET /orgs/{org_id}/audit?cursor&limit&action` | `audit.view` | |
| `GET/PUT /orgs/{org_id}/llm-default` | `llm.manage` | `{provider, model, base_url, api_key_set}`; the key is write-only. PUT calls `on_llm_default_changed(org_id)`. Task 1 defines this as a no-op hook on `GatewayState`; Task 7 makes it re-apply LLM setup to the org's running workspaces. |

Every state change writes an audit event.

- Org-scoped routes must use the path parameter name `{org_id}`, exactly. The Task 4 dependencies (`current_identity`, `require`) bind permission checks to the org named by that parameter. Any other name would check the session's org instead, which is a cross-org escalation.
- `POST /session/active-org` resolves identity with `org_id=<target>`, so a person can switch away from a suspended org.
- Cookie-authenticated test writes send `Origin` plus `X-Requested-With`.

- [ ] **Step 1: Write failing tests.** One per row, plus:
  - `test_cross_org_permission_is_scoped_to_route_org`: Alice is an admin in org A and a plain member in org B. Every org-scoped write route on B returns 403 for her, even when her session's active org is A and she sends `X-Org-Id: A`. Parametrize over all org-scoped write routes.
  - `test_member_cannot_invite_403`
  - `test_admin_cannot_grant_or_remove_or_suspend_owner_403`
  - `test_cannot_remove_last_owner_409`
  - `test_active_org_switch_changes_me`
  - `test_api_key_shown_once`
  - `test_llm_default_never_returns_key`
  - `test_llm_default_put_calls_hook`
  - `test_audit_written_for_role_change`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expect PASS.
- [ ] **Step 5: Commit** with `feat(edition): edition admin API`.

### Task 7: Workspaces: keys, Docker driver, manager, LLM setup, idle stop

**Files:**
- Create: `workspaces/{driver,docker_driver,manager,keys,llm_setup,idle}.py`, `tests/fakes.py`
- Modify: `app.py` (wire `on_llm_default_changed` and the idle loop into the lifespan)
- Test: `tests/test_workspaces.py`, `tests/integration/test_docker_real.py` (`@pytest.mark.docker`)

**Interfaces:**
- **Keys** (`keys.py`). One stable LLM key per workspace, rotated only by an explicit reset.
  - `issue_workspace_secrets(ws) -> None` fills:
    - `session_key_enc`;
    - `llm_key_enc` and `llm_key_hash`;
    - `webhook_token_enc` and `webhook_token_hash`.
  - Accessors:
    - `session_key(ws) -> str`
    - `llm_key(ws) -> str`
    - `webhook_token(ws) -> str`
  - `async workspace_for_llm_key(db, raw) -> Workspace | None`.
- **`WorkspaceDriver` (Protocol):**
  - `async start(ws, env) -> str`
  - `async stop(ws)`
  - `async status(ws) -> Literal['running','stopped','missing']`
  - `async ingress_url(ws) -> str` (`http://oh-ws-<id>:8000`)
  - `async editor_url(ws) -> str` (`http://oh-ws-<id>:8001`)
  - `async remove(ws, keep_volumes=True)`
  - `async cleanup_all()`: removes by label `edition.managed=true`; used by the tests and e2e.
- **`DockerWorkspaceDriver(settings)`.** It runs the Docker SDK through `asyncio.to_thread`.
  - Container `oh-ws-<id>`, with labels `edition.managed=true`, `edition.workspace_id`, `edition.user_id`, `edition.org_id`.
  - Named volumes:
    - `oh-ws-<id>-home` → `/home/openhands/.openhands`
    - `oh-ws-<id>-projects` → `/projects`
  - Network: its own bridge network `oh-ws-<id>` with an explicit `/28` subnet taken from `docker_subnet_pool`, skipping subnets in use.
    - **Docker mode** (`gateway_container` set): the gateway container is connected to the workspace network with the alias `internal_hostname`.
    - **Host mode** (tests and dev): the container is also given `extra_hosts={internal_hostname: 'host-gateway'}` and publishes `8000` and `8001` on `127.0.0.1` only. In this mode `ingress_url` and `editor_url` return those loopback ports.
  - A Docker name-conflict 409 on create means the container already exists, so the driver starts the existing one.
- **Env sent to every workspace:**
  - `OH_SESSION_API_KEYS_0` and `LOCAL_BACKEND_API_KEY` = session key
  - `OH_WEBHOOKS_0_BASE_URL=http://<internal_hostname>:<internal_port>/internal/workspaces/<id>/webhooks`
  - `OH_WEBHOOKS_0_HEADERS={"X-Edition-Webhook-Token":"<token>"}`
  - `DO_NOT_TRACK=1`, `VITE_DO_NOT_TRACK=1`, `OH_ENABLE_VSCODE=true`
  - No `AUTOMATION_BASE_URL`.
- **`WorkspaceManager(db_factory, driver, settings, crypto)`:**
  - `async get_or_create(user, org) -> Workspace`
  - `async ensure_running(ws_id) -> None`:
    1. A DB compare-and-set `stopped|error → starting` (a row stuck in `starting` for longer than `workspace_start_timeout_s` is treated as `error`). The loser waits and polls.
    2. `driver.start`.
    3. Wait for `GET {ingress}/alive` and `GET {ingress}/api/automation/health`.
    4. `llm_setup.apply`.
    5. Set the status to `running`.
  - `async status(ws_id)`
  - `async touch(ws_id)`: at most one DB write per minute.
  - `async reapply_llm_for_org(org_id)`
  - `async reset(ws_id)`: rotate the keys, recreate the container, keep the volumes.
- **`llm_setup.apply(ws)`** is always applied, even if the org has no LLM default yet; `/llm` then answers 503. Steps:
  1. `POST {ingress}/api/profiles/org-default` with `{"llm":{"model":"litellm_proxy/default","base_url":"http://<internal_hostname>:<internal_port>/llm","api_key":"<llm key>"},"include_secrets":true}`.
  2. `POST {ingress}/api/profiles/org-default/activate`.
  3. Upsert and activate the agent profile `default` with `llm_profile_ref:"org-default"`, using exactly the request shape of `ensureMockLLMAgentProfile` in `tests/e2e/mock-llm/utils/mock-llm-helpers.ts:539-594`.

  All calls carry `X-Session-API-Key: <session key>`.
- **`idle.py` `async stop_idle(manager)`.** Runs every 60 s from the lifespan. It stops a `running` workspace only when all of these hold:
  - `last_active_at` is older than `workspace_idle_minutes`;
  - `GET {ingress}/api/conversations/count?status=running` is 0 and `…?status=waiting_for_confirmation` is 0;
  - `GET {ingress}/api/automation/v1?limit=100` lists no enabled automation with a cron trigger.

- [ ] **Step 1: Write failing tests** (with the fake driver unless noted):
  - `test_get_or_create_unique`
  - `test_concurrent_ensure_running_single_container`, including a simulated name-conflict
  - `test_stuck_starting_recovered`
  - `test_env_has_session_keys_webhook_dnt_no_automation_base_url`
  - `test_llm_key_stable_across_restarts_rotated_on_reset`
  - `test_llm_setup_profile_body_shape_and_agent_profile_ref` (against a recording fake ingress)
  - `test_reapply_on_llm_default_change`
  - `test_idle_stop_respects_running_conversations_and_schedules`
  - `test_subnet_allocation_skips_used`
  - Real Docker:
    - `test_real_workspace_starts_alive_and_requires_key`: `/api/settings` gives 401 without the key and 200 with it.
    - `test_missing_container_recreated_from_volumes`: a conversation and a file under `/projects` both survive container removal.
    - `test_cleanup_all_removes_labelled_resources`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q` and `uv run pytest -q -m docker tests/integration`. Expect PASS.
- [ ] **Step 5: Commit** with `feat(edition): per-person workspaces with stable keys and idle stop`.

### Task 8a: LiteLLM Proxy image (MIT only) and its smoke test

> Plan amendment, 2026-12-02. The user directed: "the internal gateway should be litellm". The internal LLM gateway is therefore the **LiteLLM Proxy**, using open-source features only. The facts behind this task, with evidence, are in `edition/docs/research/litellm-proxy-1.108.md`.

**Files:**
- Create:
  - `edition/litellm/Dockerfile`
  - `edition/litellm/constraints.txt` (fully pinned, every version ≥ 7 days old)
  - `edition/litellm/config.yaml`
  - `edition/litellm/README.md`
- Test: `edition/gateway/tests/integration/test_litellm_image.py` (`@pytest.mark.docker`)

**Interfaces:**
- **Image** `edition-litellm:1.108.3`, built from `public.ecr.aws/docker/library/python:3.13-slim`.
  - It installs `litellm[proxy]==1.108.3` under `constraints.txt`, then **removes `litellm-enterprise`**.
  - The image contains no `litellm_enterprise` package and no `enterprise/` directory. Every installed distribution has an OSI license, which the README lists.
  - Prisma engines are fetched at build time only.
  - It runs as a non-root user and starts `litellm --config /app/config.yaml --port 4000`.
- **Environment:**
  - Required: `DATABASE_URL`, `LITELLM_MASTER_KEY`, `LITELLM_SALT_KEY` (never changes after first start).
  - Set: `STORE_MODEL_IN_DB=True`, `LITELLM_LOCAL_MODEL_COST_MAP=True`, `LITELLM_TELEMETRY_DISABLED=true`.
  - The admin UI is disabled.
- **`config.yaml` `general_settings`:**
  - `key_generation_settings.personal_key_generation.allowed_user_roles: ["proxy_admin"]`
  - team key generation is likewise limited to `proxy_admin`
  - no models in the file; models live in the DB.

- [ ] **Step 1: Write failing docker tests.** Postgres runs on an internal Docker network with no internet.
  - `test_image_has_no_enterprise_code`
  - `test_starts_and_migrates_offline_within_60s`
  - `test_llm_api_key_cannot_call_management_routes`: a `key_type="llm_api"` key gets 401 or 403 on `/key/generate`, `/key/update`, `/user/new`, `/team/new`, `/model/new` and `/spend/logs`.
  - `test_chat_and_stream_reach_fake_upstream_with_org_key`: a fake OpenAI upstream on the host, reached via `host-gateway`.
  - `test_client_api_base_rejected`
  - `test_budget_exceeded_shape`: record the actual status and body for Phase 4.
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q -m docker tests/integration/test_litellm_image.py`. Expect PASS.
- [ ] **Step 5: Commit** with `feat(edition): MIT-only LiteLLM Proxy image`.

### Task 8b: Gateway ↔ LiteLLM sync and the internal `/llm` proxy

**Files:**
- Create: `llm/{litellm_admin,sync,proxy,allowlist}.py`
- Modify:
  - `app.py`: mount `/llm` on the internal app only, wire the sync hooks, run a startup reconcile;
  - `settings.py`: `litellm_url`, `litellm_master_key`;
  - `api/audit.py` (the llm-default route) and `api/orgs.py` (org create and delete);
  - `workspaces/{keys,manager,llm_setup}.py`.
- Test:
  - `tests/test_llm_sync.py`
  - `tests/test_llm_proxy.py`
  - `tests/servers.py`: a real-port fake LiteLLM serving the admin and LLM routes, recording requests.
  - `tests/integration/test_litellm_e2e.py` (`@pytest.mark.docker`, using the Task 8a image).

**Interfaces:**
- **Entity mapping** (open-source features only; LiteLLM Organizations are enterprise and never used):

| Edition | LiteLLM | Notes |
|---|---|---|
| org | team (`team_id = <org id>`) | Created on org create and at bootstrap; deleted on org delete. |
| org LLM default | model `model_name = "<org id>/default"` | One fixed name per org. Changing the default replaces the deployment behind that name, so the workspace profile never has to change. The org's provider key goes into the deployment's `litellm_params.api_key`, encrypted by LiteLLM. |
| person | user (`user_id = <user id>`), role `internal_user_viewer` | — |
| workspace | key | Details below. |

- **Model deployment:**
  - `litellm_params.model` is `f"{provider}/{model}"` unless the model already starts with `f"{provider}/"`. OpenRouter ids contain a slash, so `openrouter` + `anthropic/claude-sonnet-4.5` becomes `openrouter/anthropic/claude-sonnet-4.5`.
  - Set `api_base` whenever the org gives a base URL.
  - Set `model_info` (`max_input_tokens`, `max_output_tokens`, `supports_function_calling`, `supported_endpoints`) from the litellm price map when it knows the model, else conservative defaults. The 1.108.3 map has no `openrouter/*` entries.
- **Workspace key:**
  - `key_type="llm_api"`, `team_id=<org id>`, `user_id=<user id>`, `models=["<org id>/default"]`.
  - `metadata={workspace_id, org_id, user_id, edition_instance}`.
  - `key_alias="ws-<workspace id>"`.
  - Key value: the workspace's stable LLM key if `/key/generate` accepts a caller-supplied key. Otherwise store LiteLLM's key as the workspace LLM key, encrypted.
  - Rotation: **a workspace reset no longer rotates the LLM key**, because rotating it would reset per-key spend. Only the session key and webhook token rotate.
- **Access changes** (`on_access_changed`, after commit): block the keys of revoked memberships via `/key/block`, and unblock them on restore. Org delete removes the team, the model and all keys.
- **Startup reconcile:** idempotently ensure every org team, org model and workspace key exists. A fresh LiteLLM database is rebuilt from gateway state.
- **`/llm` proxy** (internal app only): a thin streaming reverse proxy to `litellm_url`.
  - **Paths:** `/llm/v1/chat/completions`, `/llm/chat/completions`, `/llm/v1/responses`, `/llm/responses`, `/llm/v1/model/info`, `/llm/model/info`. Anything else is 404.
  - **Auth:**
    - Bearer workspace LLM key → `workspace_for_llm_key`, else 401 in OpenAI error shape.
    - `can_use` false → 403 `access_revoked`.
    - Then `touch`, and forward the same bearer.
  - **Body:** the Task 8 allow-lists below, plus `model`. Everything else is dropped before LiteLLM sees it, including `api_key`, `api_base`, `base_url`, `custom_llm_provider`, `extra_headers`, `extra_body`, `litellm_*` and `mock_*`.
    - Chat: `model, messages, tools, tool_choice, temperature, top_p, max_tokens, max_completion_tokens, stop, seed, stream, stream_options, response_format, reasoning_effort, thinking, parallel_tool_calls, user, n, presence_penalty, frequency_penalty, logprobs, top_logprobs, prompt_cache_key, prompt_cache_retention, metadata`
    - Responses: `model, input, instructions, tools, tool_choice, temperature, top_p, max_output_tokens, stream, reasoning, include, store, parallel_tool_calls, metadata, text, truncation, prompt_cache_key`
  - **Model info:** `/v1/model/info` responses keep only `model_name`, `litellm_params.model` and `model_info`. `api_base` and every other `litellm_params` field are removed.
  - **Unknown model:** a model that is not configured for the org yields 503 `{"error":{"message":"No LLM configured for this organization","type":"configuration_error","code":"no_llm"}}`.
  - **Pass-through:** LiteLLM's budget errors pass through unchanged; Phase 4 decides their presentation. SSE streams pass through chunk by chunk.
  - **Locking:** handlers never take the per-workspace lock.
- **`llm_setup`:** the profile model becomes `litellm_proxy/<org id>/default`; base_url and key are unchanged.

- [ ] **Step 1: Write failing tests:**
  - `test_org_create_and_delete_sync_team_model_keys`
  - `test_llm_default_push_provider_prefix_openrouter`
  - `test_workspace_key_is_llm_api_and_model_restricted`
  - `test_access_revocation_blocks_key_and_restore_unblocks`
  - `test_startup_reconcile_rebuilds_litellm_state`
  - `test_reset_keeps_llm_key`
  - `test_rejects_missing_or_bad_key_401`
  - `test_revoked_access_403`
  - `test_path_allowlist_404`
  - `test_body_cannot_redirect_upstream`: `api_base`, `base_url`, `api_key`, `extra_headers`, `custom_llm_provider` and `litellm_params` never reach LiteLLM.
  - `test_model_info_scrubbed`
  - `test_streaming_passthrough_incremental`
  - `test_no_llm_configured_503`
  - `test_llm_not_on_public_app`
  - docker: `test_workspace_key_chat_through_gateway_and_litellm_to_fake_upstream`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q` and the docker tests. Expect PASS.
- [ ] **Step 5: Commit** with `feat(edition): LiteLLM Proxy as the internal LLM gateway`.

### Task 9: Proxy, Canvas serving, workspace status, internal webhooks

**Files:**
- Create: `proxy/{http_proxy,ws_proxy,routes,rules}.py`, `web/canvas.py`, `web/templates/starting.html`, `api/workspace.py`, `api/internal.py`
- Test: `tests/test_proxy.py` (real-port fake ingress and fake editor in `tests/servers.py`)

**Interfaces:**
- **Public app route precedence:**
  1. `/healthz`, `/login`, `/logout`, `/invite/*`, `/api/edition/*`
  2. the proxied paths:
     - `/api/*`, `/sockets/*`, `/server_info`, `/alive`, `/health`, `/ready` → workspace ingress `:8000`
     - `/vscode/*` (HTTP and WebSocket) → workspace editor `:8001`
  3. everything else → Canvas static.
- **HTTP proxy (`rules.py` + `http_proxy.py`):**
  - Authenticate with `resolve_identity`. JSON API paths get 401 JSON; workspace not ready gets 503 JSON (see below).
  - Strip hop-by-hop headers, `Cookie`, `Authorization` and `X-Session-API-Key`, then add the workspace key.
  - Set `X-Forwarded-Host`, `X-Forwarded-Proto` and `X-Forwarded-For` from the public request.
  - httpx with `follow_redirects=False`, read timeout `None`, `aiter_raw()` streaming; `touch` on each request.
  - Special rules:
    - `POST /api/auth/workspace-session` is answered by the gateway itself with 204 and never forwarded, so the workspace key cannot leak through `Set-Cookie`.
    - Responses under `/api/conversations/{id}/workspace/` get `Content-Security-Policy: sandbox`, `X-Content-Type-Options: nosniff` and `Cross-Origin-Resource-Policy: same-origin`.
    - `/vscode/*`: forward only `openhands_editor_*` cookies and pass their `Set-Cookie` back.
- **WebSocket proxy (`ws_proxy.py`):**
  - Cookie-authenticated handshakes need `check_ws_origin`.
  - Upstream:
    - `/sockets/*` → `ws://<ingress>/sockets/...` with the header `X-Session-API-Key`, and the first client text frame rewritten if it is `{"type":"auth",...}`;
    - `/vscode/*` → `ws://<editor>/vscode/...` with `openhands_editor_*` cookies, `X-Forwarded-Host` and the public `Origin`, and no frame rewriting.
  - `touch` at most once a minute while frames flow; both ends close together.
- **Workspace readiness and Canvas (`web/canvas.py`, `api/workspace.py`):**
  - `GET /api/edition/v1/workspace/status` returns `{status, error}`; it does not start the workspace.
  - `POST /api/edition/v1/workspace/start` returns 202 and starts it in the background.
  - Page loads (non-asset GETs):
    - not signed in → 302 to `/login?returnTo=<path>`;
    - workspace not `running` → trigger start and return `starting.html` (polls status every 2 s, reloads when running, shows errors);
    - else `index.html` with an injected inline script, before the first `<script>`, that sets:
      - `window.__AGENT_CANVAS_SESSION_API_KEY__="edition-session"`
      - `window.__AGENT_CANVAS_VSCODE_BASE_PATH__="/vscode"`
      - `window.__AGENT_CANVAS_DO_NOT_TRACK__=true` (if configured)
      - the onboarding and consent `localStorage` keys exactly as `tests/e2e/mock-llm/utils/mock-llm-helpers.ts:93-120` sets them, only if absent
    - Never inject `__AGENT_CANVAS_LOCK_TO_CLOUD__` or `__AGENT_CANVAS_AUTH_REQUIRED__`.
  - Proxied API calls while the workspace is not running → 503 `{"detail":"Workspace is starting"}` with `Retry-After: 3`, and a start is triggered.
  - `/assets/*` is served with immutable caching; nothing else is cached.
- **Internal webhooks** (internal app):
  - Routes: `POST /internal/workspaces/{wid}/webhooks/conversations` and `POST …/webhooks/events/{conversation_hex}`.
  - Auth: `X-Edition-Webhook-Token` checked against the workspace's token (401 otherwise).
  - Upsert `conversations(workspace_id=wid, id, user_id, org_id, title)`. The PK is `(workspace_id, id)`, so another workspace can never take a row over.
  - Then `touch`.

- [ ] **Step 1: Write failing tests** against real-port fakes:
  - `test_http_proxy_swaps_credentials_and_sets_forwarded_headers`
  - `test_server_info_alive_health_ready_proxied`
  - `test_sse_streams_incrementally` (measures chunk arrival over a real socket)
  - `test_ws_auth_frame_rewritten`
  - `test_ws_routes_only_to_callers_workspace`
  - `test_ws_cookie_without_allowed_origin_rejected`
  - `test_vscode_http_and_ws_cookie_passthrough_only_editor_cookies`
  - `test_workspace_session_route_answered_locally`
  - `test_workspace_files_sandboxed` (CSP sandbox and nosniff present)
  - `test_expired_session_api_401_json`
  - `test_page_load_redirects_to_login`
  - `test_page_load_serves_starting_until_running`
  - `test_canvas_index_injection_and_no_lock_to_cloud`
  - `test_api_503_while_starting`
  - `test_internal_webhook_records_owner_and_cannot_reassign`
  - `test_internal_webhook_bad_token_401`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expect PASS.
- [ ] **Step 5: Commit** with `feat(edition): workspace proxy, Canvas serving, readiness, webhooks`.

### Task 10: Canvas edition UI, phase-1 scope

Read `.agents/skills/frontend-development/SKILL.md` and `.agents/skills/frontend-api-contracts/SKILL.md`, and the guides they reference, first.

**Files:**
- Create:
  - `src/api/edition/edition-service.api.ts`
  - `src/api/edition/edition.types.ts`
  - `src/hooks/query/use-edition-capabilities.ts`
  - `src/hooks/query/use-edition-me.ts`
  - `src/hooks/mutation/use-edition-*.ts`
  - `src/components/features/edition/edition-org-switcher.tsx`
  - `src/components/features/edition/edition-unauthorized-redirect.tsx`
  - `src/routes/edition-members.tsx`
  - `src/routes/edition-api-keys.tsx`
  - `src/mocks/edition-handlers.ts`, registered in `src/mocks/handlers.ts`
  - `src/fixtures/edition.ts`
- Modify:
  - `src/routes.ts` (settings children `settings/members` and `settings/api-keys`)
  - `src/hooks/use-settings-nav-items.ts`
  - `src/constants/settings-nav.tsx` (`EDITION_NAV_ITEMS`)
  - `src/i18n/translation.json` (every locale)
  - `src/hooks/query/query-keys.ts`
  - the direct-call guard allow-list in `src/api/no-direct-agent-server-calls.test.ts`, if required
- Test:
  - `__tests__/api/edition/edition-service.test.ts`
  - `__tests__/hooks/query/use-edition-capabilities.test.tsx`
  - `__tests__/routes/edition-members.test.tsx`
  - `__tests__/routes/edition-api-keys.test.tsx`
  - `__tests__/components/features/edition/edition-org-switcher.test.tsx`
  - extend `__tests__/hooks/use-settings-nav-items.test.tsx`

**Interfaces:**
- `EDITION_API_PREFIX = "/api/edition/v1"`. Same-origin `fetch` with `credentials: "same-origin"` and `X-Requested-With: openhands-edition`.
- `useEditionCapabilities()`:
  - any non-2xx, non-JSON or error means "not an edition";
  - `meta.disableToast`, no retry, cached for the session.
- `EditionUnauthorizedRedirect`: mounted only when capabilities exist. It listens for 401 responses from the edition and workspace APIs and sends the browser to `/login?returnTo=<current path>`.
- Nav items appear only with capabilities. Members needs `members.view`; editing it needs `members.manage`. API keys are available to everyone.
- The org switcher sits in the settings sidebar header. It calls `POST /session/active-org`, then `window.location.assign("/")`.

- [ ] **Step 1: Write failing tests:**
  - no capabilities → no edition nav items, and the non-edition Canvas is unchanged;
  - capabilities with `members.view` → Members listed;
  - the Members page lists members, invites (invite URL shown once), changes a role, shows the 409 last-owner error, and has no owner controls for admins;
  - the API keys page shows the key once;
  - the switcher posts, then navigates to `/`;
  - a 401 from the edition API redirects to login.
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.** Add i18n keys for all locales, then run `npm run make-i18n`.
- [ ] **Step 4: Run** `npm run lint && npm test && npm run build && npm run build:lib && node scripts/check-translation-completeness.cjs`. Expect PASS, apart from the known MARS timeouts.
- [ ] **Step 5: Commit** with `feat(edition): Canvas org switcher, members and API keys screens`.

### Task 11: End-to-end harness, phase-1 scenarios, CI, docs

**Files:**
- Create:
  - `edition/gateway/Dockerfile`. A Node 24 stage builds Canvas with `VITE_WORKING_DIR=/home/openhands/.openhands/agent-canvas/workspaces`, as `docker/Dockerfile` does, and `npm run build`. A `python:3.13-slim` stage runs `python -m edition_gateway` with `canvas_dir=/opt/canvas`.
  - `edition/e2e/docker-compose.e2e.yml`. Services: `postgres`, `mock-llm`, `gateway`. The gateway mounts `docker.sock` and sets `EDITION_GATEWAY_CONTAINER` to its own container name.
  - `edition/e2e/run.sh`. It cleans up by label `edition.managed=true` before and after the run.
  - `edition/e2e/pytest/test_phase1_api.py`
  - `edition/e2e/playwright.config.ts` (`testMatch: "**/*.e2e.ts"`)
  - `edition/e2e/playwright/phase1.e2e.ts`
  - `.github/workflows/edition-gateway.yml` (uv pytest and ruff; actions pinned to the same refs this repo's other workflows use)
  - `edition/README.md`
  - `edition/gateway/README.md`
- Modify: `tests/e2e/mock-llm/scripts/mock-llm-server.py`. Add `--host` (default `127.0.0.1`, so existing users are unchanged). The compose service runs it with `--host 0.0.0.0` in `python:3.13-slim` with `openhands-sdk==1.65.0`.

**Scenarios.** Chats run **sequentially**, and the test calls `POST /admin/reset` on the mock LLM before each person's chat.

1. **API** (pytest + httpx):
   - the bootstrap admin logs in;
   - sets the org LLM default (`openai/mock` at `http://mock-llm:9999/v1`, key `mock`);
   - invites Bob, who accepts and logs in;
   - each person starts a conversation through the proxy, using the agent-server body Canvas sends, and waits for the mock reply token;
   - each person's `GET /api/conversations/search` lists only their own;
   - Bob's `GET /api/conversations/<alice_id>` → 404;
   - the gateway's `conversations` rows have the right owners;
   - two workspace containers exist, each on its own network, and neither can reach the other (`docker exec` curl to the other's IP fails).
2. **Browser** (Playwright, Chromium):
   - Alice and Bob in separate contexts log in, see the starting page, then Canvas;
   - each starts a chat from the home input and sees the mock reply;
   - each conversation list shows only their own chat;
   - Alice changes Bob's role in Settings → Members;
   - Bob's Members page has no edit controls.

- [ ] **Step 1: Write the scenarios.**
- [ ] **Step 2: Run** `edition/e2e/run.sh phase1`. Fix defects in the owning task's files, and add a regression test there for each.
- [ ] **Step 3: Rerun.** Expect all PASS. Keep traces and logs in `edition/e2e/.state/` (ignored by git) and small screenshots in `edition/e2e/evidence/phase1/` (committed).
- [ ] **Step 4: Write the READMEs:** a quickstart (install, first admin, invite, set LLM) and the gateway dev and test guide.
- [ ] **Step 5: Commit** with `test(edition): phase 1 end-to-end harness, scenarios, CI, docs`, then `git push origin claude/stoic-edison-6w7cqy`.
