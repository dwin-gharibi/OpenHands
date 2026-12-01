# Phase 1: Gateway core implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A new gateway service lets people sign in, places them in organizations with roles, and gives each person (per org) their own workspace. The workspace is the official Agent Server and automation stack in its own container. The gateway serves Agent Canvas and routes each person's requests to their own workspace, and LLM calls go through the gateway with org keys. The phase ends when an end-to-end test shows two people, each in their own workspace, each seeing only their own chats.

**Architecture:** `edition/gateway` is a FastAPI app with SQLAlchemy async, Alembic, and SQLite (dev/tests) or Postgres (prod). Each workspace runs the official `ghcr.io/openhands/agent-canvas` image, unmodified, created through the Docker SDK. The gateway strips client credentials and injects the workspace's session key on HTTP, SSE and WebSocket traffic. Canvas is served by the gateway with a placeholder session key injected, so it uses the same origin as a normal "local" backend.

**Tech Stack:**
- Python 3.13, FastAPI, Starlette WebSockets
- SQLAlchemy 2 async (aiosqlite, asyncpg), Alembic
- httpx, websockets, docker (Docker SDK), litellm
- argon2-cffi, cryptography, jinja2
- pytest + pytest-asyncio + respx
- Canvas: React/TS, Vitest, MSW, Playwright

**Spec:** `edition/docs/design.md` (§5–§8, §13 phase-1 parts, §15, §16 phase 1).

## Global Constraints

- **No code, schemas or text from `OpenHands/enterprise` or `OpenHands/OpenHands-Cloud`.** Upstream contracts come only from MIT code:
  - Canvas (`src/`);
  - the official image's `docker/entrypoint.sh` and `scripts/static-server.mjs`;
  - the Agent Server in `/home/user/refs/software-agent-sdk`.
- **The Agent Server, automation service and image are not modified.** The workspace image is pinned in `edition/versions.json` as `ghcr.io/openhands/agent-canvas:1.47.0`.
- **Python dependencies:** permissive licenses only, exact pins in `edition/gateway/pyproject.toml`, every version published at least 7 days ago (check PyPI `upload_time`), locked with `uv lock`.
- **Settings:** env prefix `EDITION_`.
  - Required: `EDITION_PUBLIC_URL`, `EDITION_SECRET_KEY` (≥ 32 bytes, base64), `EDITION_DATABASE_URL`.
  - The gateway refuses to start without them, except in tests.
- **Tokens and keys:**
  - Tokens (sessions, API keys, invitations, workspace session keys, workspace LLM keys) are stored only as SHA-256 hashes, compared in constant time. Where a value must be recovered (workspace session keys), it is stored Fernet-encrypted instead.
  - Passwords use argon2id.
- **Cookie:** `openhands_auth`; `HttpOnly`; `SameSite=Lax`; `Secure` when `EDITION_PUBLIC_URL` is https.
- **Exact strings:**
  - org roles `owner`, `admin`, `member`;
  - the permission names from design §6;
  - the injected placeholder key `edition-session`;
  - the capabilities path `GET /api/edition/v1/capabilities`.
- **Python checks:** `uv run pytest -q` and `uv run ruff check . && uv run ruff format --check .`, both in `edition/gateway`.
- **Canvas checks:** `npm run lint`, `npm test`, `npm run build`, `npm run build:lib`, `node scripts/check-translation-completeness.cjs`.
- **Commits:** one per task, with the session attribution lines. Push to `claude/stoic-edison-6w7cqy` at the end of the phase.

## Review Focus

1. **A WebSocket opened by person B naming person A's conversation id:** the gateway connects B only to B's own workspace, so the agent server there answers "not found". It never reaches A's workspace. Test: `test_ws_routes_only_to_callers_workspace` (Task 9).
2. **The cookie session expires while Canvas is open:** API calls get 401 JSON, not an HTML login page, and a page load redirects to `/login?returnTo=…`. Tests: `test_expired_session_api_401_json` and `test_page_load_redirects_to_login` (Task 9).
3. **Two requests start the same stopped workspace at the same time:** exactly one container is created, and both requests succeed. Test: `test_concurrent_ensure_running_single_container` (Task 7).
4. **A workspace container is removed out of band:** the next request recreates it from its volume, and the chats are kept. Test: `test_missing_container_recreated_from_volume` (Task 7, real Docker).
5. **Same email in different case or with whitespace:** one account. Test: `test_email_normalization_single_user` (Task 3).

---

## File Structure

```text
edition/
  versions.json                       pinned images and upstream versions
  gateway/
    pyproject.toml  uv.lock  README.md  Dockerfile
    src/edition_gateway/
      __init__.py
      settings.py          EditionSettings
      app.py               create_app(), module-level app
      bootstrap.py         first admin + default org
      db/  base.py models.py session.py migrate.py migrations/{env.py,versions/0001_core.py}
      security/  passwords.py tokens.py crypto.py
      identity/  users.py orgs.py invitations.py api_keys.py sessions.py audit.py
      rbac/  permissions.py identity.py deps.py csrf.py
      workspaces/  driver.py docker_driver.py manager.py llm_setup.py
      llm/  keys.py gateway.py
      proxy/  http_proxy.py ws_proxy.py routes.py
      web/  canvas.py pages.py templates/{base,login,invite,starting}.html
      api/  auth.py me.py orgs.py api_keys.py workspaces.py internal.py audit.py
    tests/
      conftest.py  fakes/{fake_driver.py,fake_workspace_app.py,fake_llm.py}
      test_*.py (named per task)  integration/test_docker_real.py (marker: docker)
  e2e/
    docker-compose.e2e.yml  run.sh  pytest/  playwright/
src/                                   Canvas edition UI (Task 10)
  api/edition/edition-service.api.ts  hooks/query/use-edition-*.ts
  components/features/edition/...      routes/edition-*.tsx
```

---

### Task 1: Project skeleton, settings, database, migrations, app factory

**Files:**
- Create:
  - `edition/gateway/pyproject.toml`
  - `src/edition_gateway/{__init__,settings,app}.py`
  - `db/{base,session,migrate}.py`
  - `db/migrations/env.py`
  - `db/migrations/versions/0001_core.py` (empty; filled in Task 3)
  - `tests/conftest.py`
  - `tests/test_app_boot.py`
  - `edition/versions.json`
  - `edition/.gitignore` (`.venv/`, `__pycache__/`, `*.db`, `e2e/.state/`)

**Interfaces:**
- Produces:
  - `EditionSettings` (pydantic-settings, `env_prefix='EDITION_'`). Fields:
    - `public_url: AnyHttpUrl`
    - `secret_key: SecretStr`
    - `database_url: str`
    - `allowed_origins: list[str] = []`, which defaults to `[public_url origin]`
    - `canvas_dir: Path | None`
    - `workspace_image: str = 'ghcr.io/openhands/agent-canvas:1.47.0'`
    - `workspace_idle_minutes: int = 60`
    - `workspace_start_timeout_s: int = 180`
    - `docker_network_prefix: str = 'oh-ws-'`
    - `docker_subnet_pool: str = '10.231.0.0/16'`
    - `docker_subnet_prefix_len: int = 28`
    - `gateway_internal_host: str = 'gateway'`
    - `gateway_internal_port: int = 8080`
    - `allow_password_login: bool = True`
    - `bootstrap_admin_email: str | None`
    - `bootstrap_admin_password: SecretStr | None`
    - `bootstrap_org_name: str = 'Default'`
    - `session_ttl_s: int = 7*86400`
    - `session_idle_s: int = 86400`
    - `do_not_track: bool = True`
  - `get_settings()`, cached.
  - `create_app(settings: EditionSettings | None = None) -> FastAPI`; module-level `app = create_app()` is created lazily (so a test can override it).
  - `GET /healthz` returns `{"ok": true}`.
  - `run_migrations(database_url: str) -> None` runs Alembic programmatically (no `alembic.ini`) and is called at startup from the lifespan.
  - `get_db() -> AsyncIterator[AsyncSession]`: commits on success, rolls back on error.
- `edition/versions.json`:

```json
{"workspace_image": "ghcr.io/openhands/agent-canvas:1.47.0",
 "agent_server_image": "ghcr.io/openhands/agent-server:1.65.0-python",
 "upstream": {"OpenHands": "9aa6c2c", "software-agent-sdk": "c7669f498e680c8f5c430bab19ce0b2b8f2dc895",
              "automation": "61051caa62c58b6706bcb94dfdad38a679d1311f",
              "extensions": "8a97e9b908611c9f79ff150ff5ff7a3951602908"}}
```

- [ ] **Step 1: Write the failing tests** in `test_app_boot.py`:
  - `test_healthz`
  - `test_missing_required_settings_raises`: no `EDITION_SECRET_KEY` gives a `ValidationError`.
  - `test_migrations_run_idempotently`: on a tmp SQLite file, running twice is a no-op.
- [ ] **Step 2: Run** `cd edition/gateway && uv run pytest tests/test_app_boot.py -q`. Expect FAIL: the package doesn't exist yet.
- [ ] **Step 3: Implement.**
  - Declare the deps with exact pins chosen at ≥ 7 days old.
  - `uv lock`.
  - Configure ruff (line length 100) and pytest (`asyncio_mode=auto`) in `pyproject.toml`.
  - `conftest.py` provides:
    - `settings` (tmp SQLite, a fixed test secret, `public_url=http://testserver`);
    - `app` (`create_app(settings)` with migrations applied);
    - `client` (`httpx.AsyncClient` with `ASGITransport`);
    - `db` (a session).
- [ ] **Step 4: Run** the task's tests. Expect PASS.
- [ ] **Step 5: Commit** with `feat(edition): gateway project skeleton, settings, migrations`.

### Task 2: Security primitives

**Files:**
- Create: `security/passwords.py`, `security/tokens.py`, `security/crypto.py`
- Test: `tests/test_security.py`

**Interfaces:**
- `hash_password(pw) -> str`, `verify_password(pw, hashed) -> bool`.
- `new_token(nbytes=32) -> str`, `hash_token(token) -> str` (hex SHA-256), `tokens_equal(a, b) -> bool`.
- `format_api_key(key_id, secret) -> str` returns `ohk_<key_id>_<secret>`; `parse_api_key(raw) -> tuple[str, str] | None`.
- `Crypto(secret_key: bytes)`: `encrypt(str) -> str`, `decrypt(str) -> str`. Fernet with a key derived via HKDF-SHA256 from `EDITION_SECRET_KEY`, info `b"edition/v1"`. `decrypt` raises `ValueError` on a bad token.

- [ ] **Step 1: Write the failing tests:**
  - `test_password_roundtrip_and_argon2id_prefix`
  - `test_api_key_roundtrip`
  - `test_parse_api_key_rejects` (`"", "ohk_", "ohk_a", "Bearer x"`)
  - `test_crypto_roundtrip_and_tamper`
  - `test_tokens_equal_constant_time_semantics`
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
- **Tables** (UUID string ids; `created_at` everywhere):

| Table | Columns | Notes |
|---|---|---|
| `users` | `id`, `email` (unique, normalized), `display_name`, `password_hash`, `status` (`active`/`suspended`), `is_instance_admin`, `last_login_at` | |
| `orgs` | `id`, `name`, `slug` (unique), `status`, `settings` (JSON: `allow_sharing`, `allow_public_links`, `allow_personal_llm_keys`, `allow_sudo`) | |
| `org_members` | `org_id`, `user_id`, `role`, `status`, `managed_by_sso` (bool) | PK(`org_id`, `user_id`) |
| `invitations` | `id`, `org_id`, `email`, `role`, `token_hash`, `invited_by`, `expires_at`, `accepted_at`, `revoked_at` | |
| `api_keys` | `id`, `user_id`, `org_id` (nullable), `name`, `secret_hash`, `expires_at`, `last_used_at`, `revoked_at` | |
| `sessions` | `id`, `user_id`, `token_hash` (unique), `active_org_id`, `expires_at`, `last_seen_at`, `revoked_at`, `user_agent` | |
| `workspaces` | `id`, `user_id`, `org_id`, unique(`user_id`, `org_id`), `status` (`stopped`/`starting`/`running`/`error`), `container_ref`, `network_ref`, `session_key_enc`, `llm_key_hash`, `webhook_token_hash`, `last_active_at`, `error` | |
| `conversations` | `id` (the agent-server conversation UUID), `workspace_id`, `user_id`, `org_id`, `title`, `created_at`, `updated_at` | Filled from workspace webhooks |
| `audit_events` | `id`, `at`, `actor_user_id`, `org_id`, `action`, `target_type`, `target_id`, `details` (JSON), `ip` | |
| `org_llm_settings` | `org_id` (PK), `provider`, `model`, `base_url`, `api_key_enc` | The phase-1 single default model; phase 4 replaces it with the catalog |

- **Services** take an `AsyncSession` and do not commit:
  - `normalize_email(str) -> str`
  - `UserService`: `create(email, *, display_name=None, password=None, is_instance_admin=False)` (raises `DuplicateEmailError`), `get`, `get_by_email`, `authenticate_password(email, pw) -> User | None`, `set_password`, `set_status`, `count_instance_admins`
  - `OrgService`: `create(name, owner) -> Org` (unique slug), `get`, `list_for_user(user) -> list[tuple[Org, OrgMember]]`, `membership(org_id, user_id)`, `add_member(org, user, role, managed_by_sso=False)`, `set_role`, `remove_member` (both raise `LastOwnerError`), `update_settings(org, **policy)`
  - `InvitationService`: `create(org, email, role, invited_by) -> (Invitation, raw_token)`, `get_valid(raw)`, `accept(raw, user)` (idempotent, email must match), `revoke`, `list_open(org)`
  - `ApiKeyService`: `create(user, name, org_id=None, expires_at=None) -> (ApiKey, raw)`, `authenticate(raw) -> ApiKey | None`, `list_for_user`, `revoke(user, key_id)`
  - `SessionService`: `create(user, active_org_id, user_agent) -> (Session, raw)`, `authenticate(raw) -> Session | None` (absolute and idle expiry, sliding `last_seen_at`), `set_active_org`, `revoke(raw)`
  - `AuditLog`: `record(db, *, actor, org_id, action, target_type, target_id, details=None, ip=None)`

- [ ] **Step 1: Write the failing tests:**
  - `test_email_normalization_single_user`
  - `test_org_create_owner_and_unique_slug`
  - `test_last_owner_guard_remove_and_demote`
  - `test_invitation_accept_email_bound_and_idempotent`
  - `test_api_key_user_wide_and_org_bound_expiry_revocation`
  - `test_session_idle_and_absolute_expiry`
  - `test_audit_record_persists`
  - `test_workspace_unique_per_user_org`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expect PASS. Also run once against Postgres: `EDITION_TEST_DATABASE_URL=postgresql+asyncpg://postgres:postgres@127.0.0.1:55432/edition_test uv run pytest tests/test_identity.py -q`, with the database started by `docker run -d --name edition-pg -p 55432:5432 -e POSTGRES_PASSWORD=postgres postgres:16`.
- [ ] **Step 5: Commit** with `feat(edition): users, orgs, members, invitations, keys, sessions, audit`.

### Task 4: Org RBAC, request identity, CSRF

**Files:**
- Create: `rbac/{permissions,identity,deps,csrf}.py`
- Test: `tests/test_rbac.py`

**Interfaces:**
- `OrgRole = Literal['owner','admin','member']`.
- `class OrgPermission(StrEnum)`. Values are exactly those in design §6's org table:
  - `org.view`, `org.edit`, `org.delete`
  - `members.view`, `members.manage`, `members.manage_owners`
  - `teams.view`, `teams.manage`
  - `llm.view_models`, `llm.manage`
  - `budgets.view_org`, `budgets.manage`
  - `sso.manage`, `bots.manage`, `audit.view`, `workspaces.manage`
- `ORG_ROLE_PERMISSIONS: dict[OrgRole, frozenset[OrgPermission]]`.
- `RequestIdentity` (frozen):
  - `user`, `org`, `membership`
  - `auth: Literal['session','api_key']`
  - `session | None`, `api_key | None`
  - `permissions: frozenset[OrgPermission]`
- `async resolve_identity(request, db, settings) -> RequestIdentity | None`. Credential order:
  1. the `openhands_auth` cookie;
  2. `Authorization: Bearer ohk_…`;
  3. `X-Session-API-Key: ohk_…`, for desktop Canvas pointing at the edition with a personal key.

  The placeholder `edition-session` is ignored as a credential. The org is:
  - the key's bound org;
  - else `X-Org-Id` (a key bound to an org with a different header gets 403);
  - else the session's `active_org_id`;
  - else the first active membership.

  A suspended user, org or membership gets 403 `{"detail":"…suspended"}`. Instance admins get every permission in any org.
- FastAPI dependencies:
  - `current_identity()`: 401 JSON `{"detail":"Not authenticated"}` when missing;
  - `require(permission)`: 403 `{"detail":"Missing permission: <name>"}`.
- `enforce_csrf(request, identity)`: a cookie-authenticated unsafe method needs `Origin` in `allowed_origins` **and** the header `X-Session-API-Key` or `X-Requested-With`; otherwise 403 `{"detail":"Cross-site request blocked"}`.

- [ ] **Step 1: Write the failing tests:**
  - `test_role_matrix_exact`: asserts each role's set exactly as in design §6.
  - `test_cookie_identity_and_active_org`
  - `test_bearer_key_identity`
  - `test_bound_key_wrong_org_header_403`
  - `test_placeholder_key_is_not_a_credential`
  - `test_suspended_org_403`
  - `test_member_lacks_members_manage`
  - `test_instance_admin_all_permissions`
  - `test_csrf_blocks_cross_origin_cookie_write`
  - `test_csrf_allows_bearer_write`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expect PASS.
- [ ] **Step 5: Commit** with `feat(edition): org roles, permissions, request identity, CSRF`.

### Task 5: Sign-in pages and routes, bootstrap, invitations

**Files:**
- Create:
  - `web/pages.py`
  - `web/templates/{base,login,invite}.html`
  - `api/auth.py`
  - `bootstrap.py`
- Test: `tests/test_auth_flow.py`

**Interfaces:**

| Method + path | Behaviour |
|---|---|
| `GET /login?returnTo=` | HTML. The password form appears when `allow_password_login`; there is an empty SSO list (phase 3). |
| `POST /api/edition/v1/auth/login` | Form or JSON `{email, password, returnTo?}`. Success sets the cookie and gives 303 to `safe_return_to()` (form) or 200 `{user_id}` (JSON). Failure gives 401 `{"detail":"Invalid email or password"}`. |
| `POST /api/edition/v1/auth/logout` | 204; revokes and clears. `GET /logout` also works (form-free) and redirects to `/login`. |
| `GET /invite/{token}` | HTML: accept, plus a set-password form for a new account. |
| `POST /api/edition/v1/invitations/accept` | `{token, password?, display_name?}` |

- `safe_return_to(v: str | None) -> str` accepts only a relative path starting with exactly one `/`; anything else returns `/`.
- `async bootstrap(db, settings, log) -> None`. If there are no instance admins and `bootstrap_admin_email` is set, it creates the admin, the `bootstrap_org_name` org (admin as owner) and an org LLM settings row from the `EDITION_DEFAULT_LLM_*` env if present. With no password set, it logs `Edition setup link: <public_url>/invite/<token>`. It is idempotent.

- [ ] **Step 1: Write the failing tests:**
  - `test_login_sets_httponly_lax_cookie`
  - `test_login_rejects_offsite_return_to`: parametrize `https://evil.example`, `//evil.example`, `/\evil`
  - `test_bad_login_same_message`
  - `test_logout_revokes`
  - `test_bootstrap_once_and_setup_link`
  - `test_invite_accept_new_user_sets_password_and_membership`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.** Jinja2 autoescape, minimal inline CSS, no external assets.
- [ ] **Step 4: Run them.** Expect PASS.
- [ ] **Step 5: Commit** with `feat(edition): sign-in, logout, invitations, first-admin bootstrap`.

### Task 6: Edition API: me, capabilities, orgs, members, invitations, API keys, audit, org LLM default

**Files:**
- Create: `api/{me,orgs,api_keys,audit}.py`
- Test: `tests/test_edition_api.py`

**Interfaces** (all JSON under `/api/edition/v1`):

| Method + path | Permission | Response |
|---|---|---|
| `GET /capabilities` | none | `{"edition":"multi-user","version":"<pkg version>","features":{"teams":false,"sso":false,"budgets":false,"sharing":false,"bots":false},"auth":{"password":bool,"sso_providers":[]}}` |
| `GET /me` | identity | `{user:{id,email,display_name,is_instance_admin}, active_org:{id,name,role,permissions:[...]}, orgs:[{id,name,role}]}` |
| `POST /session/active-org` `{org_id}` | identity, member | 204; updates the session. API keys get 400. |
| `GET/POST /orgs` | identity / instance admin | list / create |
| `GET/PATCH/DELETE /orgs/{id}` | `org.view` / `org.edit` / `org.delete` | PATCH accepts `name` and the `settings` policy keys |
| `GET /orgs/{id}/members?query&limit&cursor` | `members.view` | `{items:[{user_id,email,display_name,role,status,managed_by_sso}], next_cursor}` |
| `PATCH /orgs/{id}/members/{uid}` `{role?,status?}` | `members.manage`; owners need `members.manage_owners` | member; 409 for the last owner |
| `DELETE /orgs/{id}/members/{uid}` | `members.manage`, or self | 204; 409 for the last owner |
| `GET/POST /orgs/{id}/invitations`, `DELETE …/{inv}` | `members.manage` | POST returns `invite_url` once |
| `GET/POST /api-keys`, `DELETE /api-keys/{id}` | identity | POST `{name, org_id?, expires_in_days?}` returns `key` once |
| `GET /orgs/{id}/audit?cursor&limit&action` | `audit.view` | events, newest first |
| `GET/PUT /orgs/{id}/llm-default` | `llm.manage` | `{provider, model, base_url, api_key_set}`; PUT accepts `api_key` (write-only) |

Every state-changing route writes an audit event.

- [ ] **Step 1: Write the failing tests**, one per row, plus:
  - `test_member_cannot_invite_403`
  - `test_admin_cannot_grant_owner_403`
  - `test_cannot_remove_last_owner_409`
  - `test_active_org_switch_changes_me`
  - `test_api_key_shown_once`
  - `test_llm_default_never_returns_key`
  - `test_audit_written_for_role_change`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expect PASS.
- [ ] **Step 5: Commit** with `feat(edition): edition admin API`.

### Task 7: Workspaces: Docker driver, manager, LLM setup in the workspace

**Files:**
- Create:
  - `workspaces/{driver,docker_driver,manager,llm_setup}.py`
  - `tests/fakes/fake_driver.py`
- Test:
  - `tests/test_workspaces.py`
  - `tests/integration/test_docker_real.py` (`@pytest.mark.docker`; skipped when there's no daemon or image)

**Interfaces:**
- `WorkspaceDriver(Protocol)`:
  - `async ensure_network(ws) -> str`
  - `async start(ws, env: dict[str,str]) -> str`, returning the container ref
  - `async stop(ws)`
  - `async status(ws) -> Literal['running','stopped','missing']`
  - `async internal_base_url(ws) -> str`, e.g. `http://oh-ws-<id>:8000`
  - `async remove(ws, *, keep_volume=True)`
- `DockerWorkspaceDriver(settings)`:
  - **Container name:** `oh-ws-<workspace_id>`.
  - **Volumes:** `oh-ws-<id>-home` mounted at `/home/openhands/.openhands`, and `oh-ws-<id>-workspace` at `/workspace`.
  - **Network:** a dedicated bridge network named `oh-ws-<id>`, on a `/28` subnet allocated from `docker_subnet_pool` (skipping ones in use). The gateway container joins every workspace network, aliased `gateway`. When the gateway is not in Docker (dev/tests), the driver falls back to publishing port 8000 on `127.0.0.1` only.
  - **Labels:** `edition.workspace_id`, `edition.user_id`, `edition.org_id`.
  - **Env:**
    - `LOCAL_BACKEND_API_KEY` = the workspace session key
    - `AUTOMATION_BASE_URL` = `<public_url>/w/<id>`
    - `OH_WEBHOOKS_0_BASE_URL` = `http://gateway:<port>/internal/workspaces/<id>/webhooks`
    - `OH_WEBHOOKS_0_HEADERS` = `{"X-Edition-Webhook-Token": "<token>"}`
    - `OH_ENABLE_VSCODE` = `true`
  - Hardening flags are added in phase 6 (Task list there).
- `WorkspaceManager(db, driver, settings, crypto)`:
  - `async get_or_create(user, org) -> Workspace`
  - `async ensure_running(ws) -> str`, returning the base URL:
    - a per-workspace `asyncio.Lock` plus a DB row status transition, so concurrent callers start it only once;
    - waits for `GET {base}/api/automation/health` and `GET {base}/alive` within `workspace_start_timeout_s`;
    - then calls `llm_setup.apply(ws)`.
  - `async touch(ws)`: updates `last_active_at` at most once a minute.
  - `async stop_idle()`: stops running workspaces idle longer than `workspace_idle_minutes` that have no running conversations, checked via `GET {base}/api/conversations/search?status=running` or the equivalent.
  - `async session_key(ws) -> str`.
- `llm_setup.apply(ws)`:
  - upserts the agent-server LLM profile `org-default` via `POST {base}/api/profiles/org-default` with `{model:"litellm_proxy/default", base_url:"http://gateway:<port>/llm", api_key:<workspace LLM key>}`;
  - activates it via `POST {base}/api/profiles/org-default/activate`;
  - only when the org has an LLM default configured.

- [ ] **Step 1: Write the failing tests:**
  - `test_get_or_create_unique`
  - `test_concurrent_ensure_running_single_container`: two concurrent `ensure_running` calls give one `driver.start`.
  - `test_ensure_running_waits_for_health_then_llm_setup`
  - `test_env_contains_session_key_webhook_and_automation_url`
  - `test_idle_stop_skips_running_conversations`
  - `test_subnet_allocation_skips_used`
  - Real-Docker tests in `integration/test_docker_real.py`:
    - `test_real_workspace_starts_and_answers_alive`
    - `test_missing_container_recreated_from_volume`: create a conversation file, remove the container, call `ensure_running` again, and the conversation is still present.
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q` and `uv run pytest -q -m docker tests/integration`. Expect PASS. The real test pulls `ghcr.io/openhands/agent-canvas:1.47.0`.
- [ ] **Step 5: Commit** with `feat(edition): per-person Docker workspaces`.

### Task 8: LLM gateway (pass-through) and workspace LLM keys

**Files:**
- Create: `llm/{keys,gateway}.py`, `tests/fakes/fake_llm.py`
- Test: `tests/test_llm_gateway.py`

**Interfaces:**
- `issue_workspace_llm_key(ws) -> str`: rotated on each `llm_setup.apply`; stored as `llm_key_hash`.
- `authenticate_llm_key(raw) -> Workspace | None`.
- Routes, mounted at `/llm`. All require `Authorization: Bearer <workspace LLM key>`.
  - `POST /llm/v1/chat/completions` and `POST /llm/chat/completions`:
    - map the alias `default` to the org's `org_llm_settings`;
    - call `litellm.acompletion(model=<provider/model>, api_key=<decrypted>, api_base=<base_url>, **body)`;
    - stream the SSE chunks through, with `stream_options.include_usage=true` forced;
    - return `x-litellm-response-cost`.
  - `POST /llm/v1/responses` and `POST /llm/responses`: `litellm.aresponses`, same pattern.
  - `GET /llm/v1/model/info`: `{"data":[{"model_name":"default","litellm_params":{"model":"<upstream>"},"model_info":{...litellm.get_model_info if known...,"supported_endpoints":["/v1/chat/completions"] (+"/v1/responses" when the upstream supports it)}}]}`.
- Not configured gives 503 `{"error":{"message":"No LLM configured for this organization","type":"configuration_error"}}`.

- [ ] **Step 1: Write the failing tests:**
  - `test_rejects_missing_or_bad_key_401`
  - `test_chat_completion_passthrough_uses_org_key`: a fake upstream with respx asserts the `Authorization` header carries the org key, never the workspace key.
  - `test_streaming_passthrough_has_usage_chunk_and_done`
  - `test_model_info_shape`
  - `test_no_llm_configured_503`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expect PASS.
- [ ] **Step 5: Commit** with `feat(edition): pass-through LLM gateway with per-workspace keys`.

### Task 9: Proxy (HTTP, SSE, WebSocket), Canvas serving, internal webhooks

**Files:**
- Create:
  - `proxy/{http_proxy,ws_proxy,routes}.py`
  - `web/canvas.py`
  - `web/templates/starting.html`
  - `api/internal.py`
  - `tests/fakes/fake_workspace_app.py`
- Test: `tests/test_proxy.py`

**Interfaces:**
- **Route precedence:** the gateway's own paths come first:
  - `/healthz`, `/login`, `/logout`, `/invite/*`
  - `/api/edition/*`, `/llm/*`, `/internal/*`, `/w/{wid}/api/automation/v1/events/*` (phase 8)
  - `/hooks/*` (phase 7)

  Then the proxy takes `/api/*`, `/sockets/*` and `/vscode/*`. Everything else is Canvas static.
- **HTTP proxy:**
  - streams the request body upstream with httpx and streams the response back (SSE-safe, no buffering);
  - strips the hop-by-hop headers, `Cookie`, `Authorization` and `X-Session-API-Key`;
  - adds `X-Session-API-Key: <workspace session key>`;
  - calls `manager.touch(ws)`;
  - if the workspace is not running, awaits `ensure_running` for at most 30 s, else 503 `{"detail":"Workspace is starting","retry_after":5}` with `Retry-After: 5`.
- **WebSocket proxy:**
  - authenticates by cookie or key on the handshake;
  - connects upstream to `ws://<ws-base>/sockets/...`, forwarding query params but replacing `session_api_key` if present;
  - **rewrites** the first client text frame when it parses as `{"type":"auth",...}`, setting `session_api_key` to the workspace key;
  - relays frames both ways and closes both ends together.
- **Canvas:**
  - serves `canvas_dir/index.html` for page routes, with an inline script injected before the first `<script>` setting:
    - `window.__AGENT_CANVAS_SESSION_API_KEY__="edition-session"`
    - `window.__AGENT_CANVAS_VSCODE_BASE_PATH__="/vscode"`
    - `window.__AGENT_CANVAS_DO_NOT_TRACK__=true` when configured
  - serves static assets with immutable caching;
  - an unauthenticated page load redirects 302 to `/login?returnTo=<path>`;
  - an unauthenticated `/api/*` call gets 401 JSON.
- **Internal webhooks:**
  - `POST /internal/workspaces/{wid}/webhooks/conversations` and `POST /internal/workspaces/{wid}/webhooks/events/{conversation_hex}`;
  - authenticated by `X-Edition-Webhook-Token`, compared with `webhook_token_hash` (401 otherwise);
  - upsert `conversations(id, workspace_id, user_id, org_id, title)` and `touch` the workspace;
  - return 200 `{}`.

- [ ] **Step 1: Write the failing tests** against `fake_workspace_app`: an ASGI app echoing headers, streaming SSE and a WS echo, reached through a test driver whose `internal_base_url` points at it with httpx's ASGI transport plus an in-process WS server.
  - `test_http_proxy_swaps_credentials`: upstream sees the workspace key and no cookie or Authorization.
  - `test_sse_streams_incrementally`
  - `test_ws_auth_frame_rewritten`
  - `test_ws_routes_only_to_callers_workspace`
  - `test_expired_session_api_401_json`
  - `test_page_load_redirects_to_login`
  - `test_canvas_index_injection`: `edition-session` and the vscode base path are present.
  - `test_gateway_paths_not_proxied` (`/api/edition/v1/me` stays local)
  - `test_internal_webhook_records_conversation_owner`
  - `test_internal_webhook_bad_token_401`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expect PASS.
- [ ] **Step 5: Commit** with `feat(edition): workspace proxy, Canvas serving, internal webhooks`.

### Task 10: Canvas edition UI, phase-1 scope

**Files** (Canvas repo root):
- Create:
  - `src/api/edition/edition-service.api.ts`
  - `src/api/edition/edition.types.ts`
  - `src/hooks/query/use-edition-capabilities.ts`
  - `src/hooks/query/use-edition-me.ts`
  - `src/hooks/mutation/use-edition-*.ts` (switch org, invite, update member, remove member, create/revoke API key)
  - `src/components/features/edition/edition-org-switcher.tsx`
  - `src/routes/edition-members.tsx`
  - `src/routes/edition-api-keys.tsx`
  - `src/mocks/edition-handlers.ts` (registered in `src/mocks/handlers.ts`)
  - fixtures in `src/fixtures/edition.ts`
- Modify:
  - `src/routes.ts` (two settings child routes: `settings/members`, `settings/api-keys`)
  - `src/hooks/use-settings-nav-items.ts`
  - `src/constants/settings-nav.tsx` (an `EDITION_NAV_ITEMS` group shown only with capabilities)
  - `src/i18n/translation.json` (new keys in all locales)
  - `src/api/no-direct-agent-server-calls.test.ts` allow-list (add the edition service, if its guard requires it)
- Test:
  - `__tests__/api/edition/edition-service.test.ts`
  - `__tests__/hooks/query/use-edition-capabilities.test.tsx`
  - `__tests__/routes/edition-members.test.tsx`
  - `__tests__/hooks/use-settings-nav-items.test.tsx` (extend)

**Interfaces:**
- `EDITION_API_PREFIX = "/api/edition/v1"`. Calls are same-origin `fetch` with `credentials: "same-origin"` and the header `X-Requested-With: openhands-edition`.
- `useEditionCapabilities()`:
  - a `404`, a non-JSON body or a network error means "not an edition";
  - cached for the session;
  - query key from `query-keys.ts` helpers.
- Nav items are shown only when capabilities are present and `/me` grants the permission:
  - Members: `members.view`, editing with `members.manage`;
  - API keys: everyone.
- Org switcher: in the settings sidebar header and the user menu. Switching calls `POST /session/active-org`, then `window.location.reload()`.
- Read the frontend-development and frontend-api-contracts skills first.

- [ ] **Step 1: Write the failing tests:**
  - `edition capabilities absent → no edition nav items` (non-edition Canvas unchanged)
  - `capabilities present + members.view → Members item listed`
  - `members page lists, invites (invite URL shown once), changes role, shows 409 last-owner error`
  - `api keys page shows key once`
  - `org switcher posts and reloads`
- [ ] **Step 2: Run** `npx vitest run <files>`. Expect FAIL.
- [ ] **Step 3: Implement.** Add i18n keys in every locale, then run `npm run make-i18n`.
- [ ] **Step 4: Run** `npm run lint && npm test && npm run build && npm run build:lib && node scripts/check-translation-completeness.cjs`. Expect PASS. The 2 pre-existing static-server MARS timeouts are allowed and documented.
- [ ] **Step 5: Commit** with `feat(edition): Canvas org switcher, members and API keys screens`.

### Task 11: End-to-end harness and phase-1 scenarios

**Files:**
- Create:
  - `edition/gateway/Dockerfile` (multi-stage: Node 24 builds Canvas with `npm ci && npm run build`; then a Python 3.13 slim runtime with the gateway and the `build/` copied into `canvas_dir`)
  - `edition/e2e/docker-compose.e2e.yml` (services: `postgres`, `mock-llm`, `gateway`; the gateway mounts `/var/run/docker.sock` and joins a `control` network)
  - `edition/e2e/run.sh`
  - `edition/e2e/pytest/test_phase1_api.py`
  - `edition/e2e/playwright/phase1.spec.ts`
  - `edition/e2e/playwright.config.ts`
- The mock LLM is this repo's `tests/e2e/mock-llm/scripts/mock-llm-server.py`, run in a `python:3.13-slim` container with `openhands-sdk==1.65.0` installed. Its trajectory replies `MOCK_LLM_E2E_REPLY_OK`.

**Scenarios:**
1. **API (pytest + httpx):**
   - the bootstrap admin logs in;
   - sets the org LLM default to `openai/mock` at `http://mock-llm:9999/v1`;
   - invites Bob, who accepts and logs in;
   - each starts a conversation through the proxy (`POST /api/conversations` with the agent-server body Canvas sends) and waits for the reply;
   - each `GET /api/conversations/search` lists only their own;
   - Bob's `GET /api/conversations/<alice_id>` → 404;
   - the gateway DB `conversations` table has the right owners;
   - two workspace containers exist, each with its own network.
2. **Browser (Playwright, Chromium):**
   - Alice and Bob in separate contexts log in and see Canvas load;
   - each starts a chat from the home input and sees the mock reply;
   - the conversation panel of each shows only their chat;
   - Alice opens Settings → Members and changes Bob's role;
   - Bob's Members page shows no edit controls.

- [ ] **Step 1: Write the scenarios.**
- [ ] **Step 2: Run** `edition/e2e/run.sh phase1`. It builds the images, `up --wait`s, runs pytest, then Playwright, then `down -v`. Expect FAIL until the earlier tasks are complete. Fix any defect in the owning task's files, with a regression test added there.
- [ ] **Step 3: Run it again.** Expect all PASS. Save the Playwright trace and logs under `edition/e2e/.state/` (gitignored), and screenshots for the report under `edition/e2e/evidence/phase1/` (committed, small PNGs).
- [ ] **Step 4: Write** `edition/README.md` (quickstart: install, first admin, invite, set LLM) and `edition/gateway/README.md` (dev setup, tests).
- [ ] **Step 5: Commit** with `test(edition): phase 1 end-to-end harness and scenarios`, then push: `git push -u origin claude/stoic-edison-6w7cqy`.
