# Phase 1: Multi-user core implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** sandbox-server runs in an opt-in multi-user mode. People sign in with a password, a session or an API key, and belong to organizations with roles. Each person has their own separate chats, sandboxes, settings and secrets. They can share a chat read-only with specific people, with their whole org, or (if an admin allows it) through a public link. Agent Canvas can use the server as a "Cloud" backend.

**Architecture:** A new self-contained package `openhands/multi_user/` plugs into sandbox-server's existing extension points:

- `ServerConfig` (`user_auth_class`, settings and secrets store classes);
- `OH_*_KIND` injector overrides;
- an app entry point that adds routers;
- a lifespan subclass that runs its own Alembic environment.

Upstream files get only small, single-user-safe fixes and hooks. Single-user `openhands.app_server.app:app` must behave exactly as before.

**Tech Stack:** Python 3.13, FastAPI, SQLAlchemy 2 (async), Alembic, argon2-cffi, cryptography (Fernet), Jinja2, pytest (asyncio auto mode), SQLite in-memory for unit tests, PostgreSQL 16 for the optional store-test run.

**Spec:** `edition/docs/design.md` (§2, §3, §6, §10 "Ownership", §13 phase 1).

**Repo and branch:** `/home/user/refs/sandbox-server`, local branch `multi-user` (base `f56858646fa8732ff673d71baaac325aa90f2341`). Nothing is pushed. Patches are exported into `edition/patches/sandbox-server/` at the end (Task 12).

## Global Constraints

- **Never read, copy or adapt code from `/home/user/refs/enterprise` or `/home/user/refs/OpenHands-Cloud`:** different license. Compatibility comes only from Canvas's MIT client code (`/home/user/OpenHands/src/api/cloud/*`).
- **Multi-user mode is opt-in.** Its switches are:
  - `OPENHANDS_CONFIG_CLS=openhands.multi_user.server_config.MultiUserServerConfig`
  - the entry point `openhands.multi_user.app:app`

  Without them, all 1535 existing tests still pass and behaviour is unchanged.
- **A real user never resolves to `user_id=None`.** Upstream treats `None` as admin.
- **New tables use their own metadata.**
  - Models are declared on `MultiUserBase` (`openhands.multi_user.db.base`), not on upstream `Base`.
  - Migrations live in `openhands/multi_user/db/migrations/` with version table `alembic_version_multi_user`. They run after the upstream migrations.
  - There are no foreign keys across the two metadata objects.
- **Secrets:**
  - Only SHA-256 hashes of tokens (sessions, API keys, invitations, device codes) are stored, and they are compared in constant time.
  - Passwords are hashed with argon2id.
  - Secret values at rest use Fernet with the server's existing encryption key material.
- **Canvas contract strings are exact:**
  - Roles: `owner`, `admin`, `member`.
  - 403 details: `Organization is suspended` and `User membership is suspended`.
  - Personal org id equals the user id.
  - `/api/keys/current` returns `org_id: null` for user-wide keys.
  - The org list always has at least one org.
- **Environment prefix for new settings:** `OH_MU_`.
- **Every new dependency** must be permissively licensed and published at least 7 days ago. Phase 1 needs none beyond what is already installed (argon2-cffi, cryptography, jinja2, authlib come transitively). Declare the ones used directly in `pyproject.toml`.
- **Checks before every commit:**
  - `uv run --no-sync pytest -q -n 4 tests/unit` stays green;
  - `uv run --no-sync ruff check openhands/multi_user tests/unit/multi_user` and `ruff format --check` stay clean.

## Review Focus

1. **Same email, different case or whitespace** (`Alice@Example.com ` vs `alice@example.com`): one user, a single login works with either form, and an invitation to either form attaches to the same user. Test: `test_email_normalization_single_user` in Task 3.
2. **An API key bound to org A sent with `X-Org-Id: B`:** expect 403, never silently switched to B. Test: `test_bound_key_rejects_other_org_header` in Task 4.
3. **Removing or demoting the last owner of an org:** expect a clear 409, and the org keeps an owner. Test: `test_cannot_remove_last_owner` and `test_cannot_demote_last_owner` in Task 6.
4. **The sandbox webhook updating a conversation:** owner, org and `public` survive; today `public` is reset and the owner is dropped. Test: `test_webhook_update_preserves_owner_org_public` in Task 9.
5. **`returnTo` pointing off-site** (`https://evil.example`, `//evil.example`): the login redirect falls back to `/`. Test: `test_login_rejects_offsite_return_to` in Task 5.

---

## File Structure

```text
openhands/multi_user/
  __init__.py
  settings.py            MultiUserSettings: OH_MU_* env, validated once
  server_config.py       MultiUserServerConfig(ServerConfig): auth/store classes
  app.py                 ASGI entry: upstream app + routers + middleware tweaks
  lifespan.py            MultiUserLifespanService: upstream + mu migrations + bootstrap
  rbac.py                OrgRole, Permission, ROLE_PERMISSIONS, permissions_for()
  db/
    __init__.py
    base.py              MultiUserBase (separate MetaData)
    models.py            User, Org, OrgMember, ApiKey, UserSession, Invitation,
                         DeviceCode, ConversationAccess, UserSettingsRow, UserSecretsRow
    migrate.py           run_multi_user_migrations(sync_engine)
    migrations/env.py, script.py.mako, versions/0001_core.py
  security/
    passwords.py         hash_password, verify_password, needs_rehash
    tokens.py            new_token, hash_token, tokens_equal, ApiKeyParts
    crypto.py            encrypt_text, decrypt_text
  identity/
    users.py             UserService
    orgs.py              OrgService (orgs + memberships)
    api_keys.py          ApiKeyService
    sessions.py          SessionService
    invitations.py       InvitationService
    device_flow.py       DeviceFlowService
  auth/
    identity.py          RequestIdentity, resolve_identity()
    user_auth.py         MultiUserAuth(UserAuth)
    dependencies.py      require_identity, require_org, require_permission
    csrf.py              enforce_origin_for_cookie_writes
  stores/
    settings_store.py    DbSettingsStore(SettingsStore)
    secrets_store.py     DbSecretsStore(SecretsStore)
  scoping/
    conversations.py     MultiUserAppConversationInfoService (+ Injector)
    sandboxes.py         owner/org label constants + helpers
  routes/
    __init__.py          build_multi_user_router()
    auth_routes.py       /api/auth/*, /api/authenticate, /api/analytics/events
    pages.py             /login, /invite/{token}, /oauth/device/verify (HTML)
    org_routes.py        /api/organizations/** (orgs, me, members, invitations)
    key_routes.py        /api/keys, /api/keys/current
    device_routes.py     /oauth/device/authorize, /oauth/device/token,
                         /oauth/device/verify-authenticated
    admin_routes.py      /api/admin/users (instance admins)
  web_client.py          MultiUserWebClientConfigInjector (+ flags model)
  templates/             base.html, login.html, invite.html, device.html
tests/unit/multi_user/
  conftest.py            engines, sessions, app/client factories, user fixtures
  test_*.py              one file per task area (named below)
```

Upstream files touched, each with a small change only:

- `openhands/app_server/utils/sql_utils.py`
- `openhands/app_server/sandbox/docker_sandbox_service.py`
- `openhands/app_server/sandbox/kubernetes_sandbox_service.py`
- `openhands/app_server/pending_messages/pending_message_router.py`
- `openhands/app_server/middleware.py`
- `pyproject.toml`

---

### Task 1: Package skeleton, settings, metadata, migrations, lifespan, entry point

**Files:**
- Create:
  - `openhands/multi_user/__init__.py`
  - `settings.py`
  - `server_config.py`
  - `app.py`
  - `lifespan.py`
  - `db/__init__.py`
  - `db/base.py`
  - `db/models.py` (models only; services come in Task 3)
  - `db/migrate.py`
  - `db/migrations/env.py`
  - `db/migrations/script.py.mako`
  - `db/migrations/versions/0001_core.py`
- Modify: `pyproject.toml` (declare `argon2-cffi`, `cryptography`, `jinja2`, `itsdangerous` if used; `openhands/**/*` already packages the new folder).
- Test:
  - `tests/unit/multi_user/conftest.py`
  - `tests/unit/multi_user/test_bootstrap_app.py`

**Interfaces:**
- Produces:
  - `MultiUserSettings` (pydantic `BaseSettings`, `env_prefix='OH_MU_'`). Fields:
    - `public_url: str`
    - `allowed_origins: list[str] = []`, defaulting to `[public_url]`
    - `session_ttl_seconds: int = 7*24*3600`
    - `session_idle_seconds: int = 24*3600`
    - `allow_password_login: bool = True`
    - `personal_orgs: bool = True`
    - `allow_org_creation: bool = False`
    - `bootstrap_admin_email: str | None`
    - `bootstrap_admin_password: SecretStr | None`
    - `bootstrap_org_name: str = 'Default'`
    - `cookie_name: str = 'openhands_auth'`. This exact name is required: the automation service forwards this cookie to `GET /api/v1/users/me`.
    - `service_api_key: SecretStr | None`. Shared with the automation service as `AUTOMATION_SERVICE_KEY`; it authenticates `/api/service/*`.
    - `cookie_secure: bool | None = None`, which means: derive from `public_url` scheme
  - `get_mu_settings() -> MultiUserSettings`, cached.
  - `MultiUserBase(DeclarativeBase)` with its own `MetaData(naming_convention=...)`.
  - `run_multi_user_migrations(sync_engine) -> None`: upgrade to head with `version_table='alembic_version_multi_user'`.
  - `MultiUserServerConfig(ServerConfig)`: `verify_config()` is a no-op; it sets `user_auth_class`, `settings_store_class` and `secret_store_class` to the Task 4/8 classes.
  - `MultiUserLifespanService(OssAppLifespanService)`: `__aenter__` runs upstream alembic, then the multi-user migrations, then `bootstrap_instance()` from Task 5. Task 1 adds a stub that does nothing.
  - `openhands.multi_user.app.app`: the upstream `app` with the multi-user router included ahead of any `/` mount. In Task 1 the router is empty apart from `GET /api/mu/health` → `{"multi_user": true}`.

- [ ] **Step 1: Write failing tests** in `test_bootstrap_app.py`:

```python
def test_migrations_create_multi_user_tables(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    run_multi_user_migrations(engine)
    names = set(inspect(engine).get_table_names())
    assert {"mu_user", "mu_org", "mu_org_member", "mu_api_key", "mu_user_session",
            "mu_invitation", "mu_device_code", "mu_conversation_access",
            "mu_user_settings", "mu_user_secrets",
            "alembic_version_multi_user"} <= names

def test_migrations_are_idempotent(tmp_path): ...  # second run is a no-op

def test_multi_user_app_serves_health(mu_client):
    assert mu_client.get("/api/mu/health").json() == {"multi_user": True}

def test_single_user_app_has_no_multi_user_routes():
    from openhands.app_server.app import app as base_app
    paths = {r.path for r in base_app.routes}
    assert "/api/mu/health" not in paths
```

- [ ] **Step 2: Run them** with `uv run --no-sync pytest tests/unit/multi_user/test_bootstrap_app.py -q`. Expect FAIL (`ModuleNotFoundError: openhands.multi_user`).
- [ ] **Step 3: Implement the files listed.**
  - `conftest.py` provides:
    - `sqlite_async_engine`: in-memory SQLite with `StaticPool`, creating upstream `Base.metadata` and `MultiUserBase.metadata`.
    - `db_session`.
    - `mu_settings`: monkeypatches `OH_MU_PUBLIC_URL=http://testserver` and clears the settings cache.
    - `mu_client`: a `TestClient` on `openhands.multi_user.app:app` whose upstream `get_global_config().db_session` points at the test engine. Follow `test_alembic_migrations.py`'s monkeypatch pattern.
    - Postgres when `MU_TEST_DATABASE_URL` is set.
- [ ] **Step 4: Run** the task's tests and the full suite with `uv run --no-sync pytest -q -n 4 tests/unit`. Expect PASS, 1535 + new.
- [ ] **Step 5: Commit** with `feat(multi-user): package skeleton, settings, own migrations, app entry`.

### Task 2: Security primitives

**Files:**
- Create:
  - `openhands/multi_user/security/passwords.py`
  - `security/tokens.py`
  - `security/crypto.py`
- Test: `tests/unit/multi_user/test_security.py`

**Interfaces:**
- Produces:
  - `hash_password(pw: str) -> str` (argon2id)
  - `verify_password(pw: str, hashed: str) -> bool`, never raising on mismatch
  - `needs_rehash(hashed) -> bool`
  - `new_token(nbytes: int = 32) -> str`, URL-safe
  - `hash_token(token: str) -> str` (hex SHA-256)
  - `tokens_equal(a: str, b: str) -> bool` (`hmac.compare_digest`)
  - `ApiKeyParts`:
    - `format(key_id: str, secret: str) -> str` returns `ohk_<key_id>_<secret>`
    - `parse(raw: str) -> ApiKeyParts | None`
  - `new_user_code() -> str`: 8 chars from `BCDFGHJKLMNPQRSTVWXZ` formatted `XXXX-XXXX`
  - `encrypt_text(plain: str) -> str` and `decrypt_text(token: str) -> str`. Fernet; the key comes from the server's JWT secret material (`JWT_SECRET` env, else `{persistence_dir}/.keys`, via `openhands.app_server.utils.encryption_key`). Raises `ValueError` on a bad token.

- [ ] **Step 1: Write failing tests:**
  - `test_password_roundtrip`
  - `test_wrong_password_false`
  - `test_hash_is_argon2id`: the prefix is `$argon2id$`
  - `test_api_key_format_parse_roundtrip`
  - `test_parse_rejects_garbage`: inputs `"", "ohk_", "Bearer x", "ohk_a"`
  - `test_user_code_alphabet_and_shape`: matches `^[B-DF-HJ-NP-TV-XZ]{4}-[B-DF-HJ-NP-TV-XZ]{4}$`
  - `test_encrypt_roundtrip_and_tamper_detected`
- [ ] **Step 2: Run them.** Expect FAIL (module missing).
- [ ] **Step 3: Implement** with argon2-cffi `PasswordHasher` and cryptography `Fernet`. The Fernet key is the urlsafe-b64 SHA-256 of the server secret material, with a domain label `b"openhands-multi-user/v1"`.
- [ ] **Step 4: Run them.** Expect PASS.
- [ ] **Step 5: Commit** with `feat(multi-user): password hashing, tokens, encryption`.

### Task 3: Data model and identity services

**Files:**
- Modify: `openhands/multi_user/db/models.py` (complete), `db/migrations/versions/0001_core.py` (matching DDL).
- Create:
  - `identity/users.py`
  - `identity/orgs.py`
  - `identity/api_keys.py`
  - `identity/sessions.py`
  - `identity/invitations.py`
  - `identity/device_flow.py`
- Test:
  - `tests/unit/multi_user/test_identity_users_orgs.py`
  - `test_identity_tokens.py`

**Interfaces:**
- **Models** (all ids are `str` UUIDs unless noted; timestamps use `UtcDateTime`):

| Table | Columns | Notes |
|---|---|---|
| `mu_user` | `id`, `email` (unique, normalized), `display_name`, `password_hash`, `status` ∈ {`active`,`suspended`}, `is_instance_admin`, `default_org_id`, `created_at`, `last_login_at` | |
| `mu_org` | `id`, `name`, `is_personal`, `status` ∈ {`active`,`suspended`}, `enable_shared_conversation_discovery`, `created_at` | |
| `mu_org_member` | `org_id`, `user_id`, `role`, `status`, `created_at` | PK (`org_id`, `user_id`) |
| `mu_api_key` | `id`, `user_id`, `org_id` (nullable = user-wide), `name`, `secret_hash`, `created_at`, `last_used_at`, `expires_at`, `revoked_at` | |
| `mu_user_session` | `id`, `user_id`, `token_hash` (unique), `created_at`, `last_seen_at`, `expires_at`, `revoked_at`, `user_agent` | |
| `mu_invitation` | `id`, `org_id`, `email`, `role`, `token_hash`, `invited_by`, `created_at`, `expires_at`, `accepted_at`, `revoked_at` | |
| `mu_device_code` | `device_code_hash`, `user_code` (unique), `status` ∈ {`pending`,`approved`,`denied`,`consumed`}, `user_id`, `org_id`, `created_at`, `expires_at`, `last_polled_at` | |
| `mu_conversation_access` | `conversation_id` (PK), `owner_user_id`, `org_id`, `created_at` | Used by Task 9 |
| `mu_user_settings` | `user_id` (PK), `data` (JSON text) | Used by Task 8 |
| `mu_user_secrets` | `user_id` (PK), `ciphertext` | Used by Task 8 |

- **Services** take an `AsyncSession` and do not commit; the caller's session lifecycle commits. Signatures:
  - `normalize_email(email: str) -> str`: strip and lower-case. Raise `ValueError` if there is no single `@`.
  - **`UserService`:**
    - `create(email, display_name=None, password=None, is_instance_admin=False) -> User`. Raises `DuplicateEmailError`.
    - `get(user_id) -> User | None`, `get_by_email(email) -> User | None`
    - `set_password(user, pw)`, `check_password(email, pw) -> User | None` (returns None for suspended users)
    - `set_status(user, status)`, `any_instance_admin() -> bool`
  - **`OrgService`:**
    - `create_org(name, owner: User, is_personal=False, org_id=None) -> Org`
    - `ensure_personal_org(user) -> Org`: the id equals `user.id`; this is a no-op if `personal_orgs` is false.
    - `list_for_user(user) -> list[tuple[Org, OrgMember]]`: active memberships only; for instance admins, all orgs with role `owner`.
    - `get_membership(org_id, user_id) -> OrgMember | None`
    - `add_member(org, user, role)`, `set_role(org, user_id, role)`, `remove_member(org, user_id)`. The last two raise `LastOwnerError` when it would leave zero active owners.
    - `rename(org, name)`, `set_status(org, status)`, `delete_org(org)`. `delete_org` raises `PersonalOrgError` for a personal org.
  - **`ApiKeyService`:**
    - `create(user, name, org_id: str|None, expires_at=None) -> tuple[ApiKey, str]`. The second value is the raw key, returned once.
    - `authenticate(raw: str) -> ApiKey | None`: checks expiry, revocation and suspension, and updates `last_used_at` at most once a minute.
    - `list_for_user(user)`, `revoke(user, key_id) -> bool`
  - **`SessionService`:**
    - `create(user, user_agent) -> tuple[UserSession, str]`
    - `authenticate(raw) -> UserSession | None`: enforces absolute and idle expiry and slides `last_seen_at`.
    - `revoke(raw)`, `revoke_all(user)`
  - **`InvitationService`:**
    - `create(org, email, role, invited_by, ttl=7d) -> tuple[Invitation, str]`
    - `get_valid(raw) -> Invitation | None`
    - `accept(raw, user) -> OrgMember`: idempotent; it fails if the email does not match unless the user is an instance admin.
    - `list_for_org(org)`, `revoke(org, inv_id)`
  - **`DeviceFlowService`:**
    - `start() -> tuple[DeviceCode, raw_device_code]` with `expires_in` 600 and `interval` 5.
    - `poll(raw_device_code) -> Literal['authorization_pending','slow_down','expired_token','access_denied'] | tuple[Literal['ok'], DeviceCode]`
    - `approve(user_code, user, org_id|None)`, `deny(user_code, user)`, `consume(code) -> None`

- [ ] **Step 1: Write failing tests.** Key ones:

```python
async def test_email_normalization_single_user(db_session):
    users = UserService(db_session)
    await users.create("Alice@Example.com ", password="pw-123456")
    assert await users.get_by_email("alice@example.com") is not None
    with pytest.raises(DuplicateEmailError):
        await users.create("ALICE@example.com")
    assert (await users.check_password("  alice@EXAMPLE.com", "pw-123456")) is not None

async def test_personal_org_id_equals_user_id(db_session): ...
async def test_last_owner_guard_on_remove_and_demote(db_session): ...  # LastOwnerError
async def test_api_key_bound_and_user_wide(db_session): ...  # org_id None vs set
async def test_api_key_expired_or_revoked_rejected(db_session): ...
async def test_session_idle_and_absolute_expiry(db_session, frozen_time): ...
async def test_invitation_accept_idempotent_and_email_bound(db_session): ...
async def test_device_flow_states(db_session, frozen_time):
    # pending -> slow_down (polled faster than 5s) -> approved -> ok -> consumed -> expired_token
```

- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement the models**, migration `0001_core` (create every table above, using `batch_alter_table`-safe DDL so it works on SQLite and Postgres), and the services.
- [ ] **Step 4: Run them**, also against Postgres with `MU_TEST_DATABASE_URL=postgresql+asyncpg://postgres:postgres@127.0.0.1:55432/mu_test`, started via `docker run -d -p 55432:5432 -e POSTGRES_PASSWORD=postgres postgres:16`. Expect PASS on both.
- [ ] **Step 5: Commit** with `feat(multi-user): users, orgs, memberships, keys, sessions, invitations, device codes`.

### Task 4: RBAC, request identity, `MultiUserAuth`, dependencies

**Files:**
- Create:
  - `openhands/multi_user/rbac.py`
  - `auth/identity.py`
  - `auth/user_auth.py`
  - `auth/dependencies.py`
- Test:
  - `tests/unit/multi_user/test_rbac.py`
  - `test_auth_identity.py`

**Interfaces:**
- `OrgRole = Literal['owner','admin','member']`.
- `class Permission(StrEnum)` with exactly these values:
  - `view_org_settings`, `edit_org_settings`
  - `view_members`, `manage_members`, `manage_owners`
  - `view_teams`, `manage_teams`
  - `view_org_usage`, `manage_budgets`
  - `view_automations`, `manage_automations`
  - `manage_bots`, `delete_org`
  - `manage_super_admins`
- `ROLE_PERMISSIONS: dict[OrgRole, frozenset[Permission]]`, as in the design §6.3 table.
- `permissions_for(role: OrgRole, *, is_instance_admin: bool) -> frozenset[Permission]`. Instance admins add `manage_super_admins`.
- `RequestIdentity` (frozen dataclass):
  - `user: User`
  - `org: Org | None`
  - `membership: OrgMember | None`
  - `auth_kind: Literal['session','api_key','mcp']`
  - `api_key: ApiKey | None`
  - `permissions: frozenset[Permission]`
- `async resolve_identity(request, db) -> RequestIdentity | None`:
  1. `Authorization: Bearer ohk_…` → API key.
  2. Otherwise the session cookie.
  3. Otherwise `X-Session-API-Key`, as returned by `get_mcp_api_key` (the user's MCP key).

  It then chooses the org:
  - the key's bound org, where `X-Org-Id` must match or the request gets 403;
  - else `X-Org-Id`;
  - else the user's `default_org_id`;
  - else the first membership.

  Membership must exist (instance admins may act in any org) or the request gets 403. A suspended org or membership gets 403 with the exact Canvas strings.
- `MultiUserAuth(UserAuth)`:
  - `get_instance(request)` calls `resolve_identity`. With no identity it raises `AuthenticationError` (the existing 401 handler).
  - `get_user_id` returns `identity.user.id`; `get_user_email` returns the user's email.
  - `get_user_settings_store` and `get_secrets_store` return the Task 8 stores for `user.id`.
  - `get_provider_tokens` reads them from the secrets.
  - `get_mcp_api_key` returns a per-user key (an `ApiKey` named `mcp`, user-wide, created lazily).
  - `get_effective_org_id` returns `org.id`.
  - `get_for_user(user_id)` builds the same auth with `org=user.default_org`, for background jobs.
- `MultiUserAuthUserContext(AuthUserContext)`, exposing:
  - `get_effective_org_id()`;
  - `get_identity() -> RequestIdentity`;
  - `get_sandbox_owner_labels() -> dict[str,str]` (used in Task 10).
- Its injector, `MultiUserAuthUserContextInjector(AuthUserContextInjector)`, is selected with `OH_USER_KIND=openhands.multi_user.auth.user_auth.MultiUserAuthUserContextInjector`. It reuses a preset `state.user_context` exactly as upstream does.
- FastAPI dependencies:
  - `require_identity() -> RequestIdentity` (401 if missing)
  - `require_org(path_org_id: str) -> RequestIdentity`: the identity re-resolved for the path org, ignoring `X-Org-Id`. A bound key on another org gets 403.
  - `require_permission(perm: Permission)`: a dependency factory that returns 403 `{"detail":"Missing permission: <perm>"}`.

- [ ] **Step 1: Write failing tests:**
  - `test_role_matrix_matches_design`: assert the exact sets for owner, admin and member, from the §6.3 table.
  - `test_member_cannot_manage_members`
  - `test_instance_admin_gets_manage_super_admins`
  - `test_bearer_key_identity_and_org`
  - `test_cookie_session_identity`
  - `test_bound_key_rejects_other_org_header`: 403
  - `test_suspended_org_detail_string`: detail equals `"Organization is suspended"`
  - `test_suspended_membership_detail_string`
  - `test_no_credentials_is_401`
  - `test_user_auth_get_for_user_uses_default_org`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expect PASS.
- [ ] **Step 5: Commit** with `feat(multi-user): roles, permissions, request identity, UserAuth`.

### Task 5: Sign-in routes, pages, CSRF, bootstrap

**Files:**
- Create:
  - `openhands/multi_user/routes/__init__.py`
  - `routes/auth_routes.py`
  - `routes/pages.py`
  - `auth/csrf.py`
  - `templates/base.html`
  - `templates/login.html`
  - `templates/invite.html`
- Modify:
  - `lifespan.py`: add the real `bootstrap_instance()`.
  - `app.py`: include the router.
- Test:
  - `tests/unit/multi_user/test_auth_routes.py`
  - `test_bootstrap.py`

**Interfaces:**

| Method + path | Behaviour |
|---|---|
| `GET /login?returnTo=` | HTML with a password form (when allowed) and a placeholder list for SSO buttons, filled in phase 2. |
| `POST /api/auth/login` | Form or JSON `{email, password, returnTo?}`. On success it sets the session cookie, then returns **303** to a safe `returnTo` for forms or **200** `{user_id, email}` for JSON. Bad credentials return **401** `{"detail":"Invalid email or password"}` with no user enumeration. |
| `POST /api/auth/logout` | Returns 204, revokes the session and clears the cookie. |
| `POST /api/authenticate` | 200 `{user_id, email}` or 401 (Canvas cookie probe). |
| `GET /api/auth/me` | `{user_id, email, display_name, is_instance_admin, orgs:[{id,name,role,is_personal}]}` |
| `POST /api/analytics/events` | 204, ignores the body. |
| `GET /invite/{token}` | HTML: accept, plus a set-password form for a new user. |
| `POST /api/invitations/accept` | `{token, password?, display_name?}` |

- Signatures:
  - `safe_return_to(value: str | None) -> str`: allows only a relative path starting with a single `/`; otherwise returns `/`.
  - `enforce_origin_for_cookie_writes(request)`: for unsafe methods authenticated by cookie, `Origin` (or `Referer`) must be in `allowed_origins`; otherwise 403 `{"detail":"Origin not allowed"}`.
  - `async bootstrap_instance(db) -> None`. If `bootstrap_admin_email` is set and `any_instance_admin()` is false, it creates the instance-admin user and the `bootstrap_org_name` org with that user as owner. If `bootstrap_admin_password` is unset, it logs one line `Multi-user setup link: <public_url>/invite/<token>`; the invitation token has a 24 h TTL. It is idempotent.

- [ ] **Step 1: Write failing tests:**
  - `test_password_login_sets_httponly_cookie`: the `Set-Cookie` header contains `HttpOnly` and `SameSite=lax`.
  - `test_login_rejects_offsite_return_to`: parametrize `https://evil.example`, `//evil.example` and `/\evil`; each gives `Location == "/"`.
  - `test_login_invalid_same_message_for_unknown_user_and_bad_password`
  - `test_authenticate_200_then_401_after_logout`
  - `test_cookie_write_without_allowed_origin_is_403`
  - `test_bearer_write_ignores_origin`
  - `test_bootstrap_creates_admin_once`
  - `test_bootstrap_without_password_logs_setup_link`
  - `test_invite_accept_creates_user_and_membership`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.** Use Jinja2 templates loaded from the package with autoescape on. Pages carry no external assets and use inline minimal CSS.
- [ ] **Step 4: Run them.** Expect PASS.
- [ ] **Step 5: Commit** with `feat(multi-user): password login, sessions, invitations, bootstrap`.

### Task 6: Org, member, invitation, API-key and admin routes (Canvas contract)

**Files:**
- Create:
  - `openhands/multi_user/routes/org_routes.py`
  - `routes/key_routes.py`
  - `routes/admin_routes.py`
- Test:
  - `tests/unit/multi_user/test_org_routes.py`
  - `test_key_routes.py`

**Interfaces:** all JSON. Responses follow Canvas's types in `src/api/cloud/types.ts`.

| Method + path | Permission | Response / rules |
|---|---|---|
| `GET /api/organizations` | identity | `{items:[{id,name,is_personal,is_visible:true,enable_shared_conversation_discovery}], current_org_id}`. Never empty: the personal org is created on demand when `personal_orgs`. |
| `POST /api/organizations` `{name}` | instance admin or `allow_org_creation` | Created org; the caller becomes owner. |
| `GET /api/organizations/{id}` | membership | Org. |
| `PATCH /api/organizations/{id}` `{name?, enable_shared_conversation_discovery?}` | `edit_org_settings` | Org. |
| `DELETE /api/organizations/{id}` | `delete_org` | 204; 409 for a personal org. |
| `GET /api/organizations/{id}/me` | membership | `{org_id,user_id,email,role,permissions:[...]}` |
| `GET /api/organizations/{id}/members?limit=50&page_id=&query=` | `view_members` | `{items:[{org_id,user_id,email,display_name,role,status}], next_page_id}`. The page id is an opaque offset. |
| `GET /api/organizations/{id}/members/{user_id}` | `view_members` | Member, or 404. |
| `PATCH /api/organizations/{id}/members/{user_id}` `{role?, status?}` | `manage_members`; changing to or from `owner` also needs `manage_owners` | Member; 409 for the last owner. |
| `DELETE /api/organizations/{id}/members/{user_id}` | `manage_members`, or self | 204; 409 for the last owner. |
| `POST /api/organizations/{id}/invitations` `{email, role}` | `manage_members`; role `owner` also needs `manage_owners` | `{id,email,role,expires_at,invite_url}`, where `invite_url` is shown once. |
| `GET /api/organizations/{id}/invitations` | `manage_members` | Open invitations. |
| `DELETE /api/organizations/{id}/invitations/{inv_id}` | `manage_members` | 204 |
| `GET /api/keys` | identity | The caller's keys (no secrets). |
| `POST /api/keys` `{name, org_id?, expires_in_days?}` | identity, and a member of `org_id` | `{id,name,key,org_id,created_at,expires_at}` |
| `DELETE /api/keys/{id}` | owner of the key | 204 |
| `GET /api/keys/current` | identity | `{id,name,org_id,user_id,auth_type}`. `org_id` is `null` for user-wide keys and sessions. |
| `GET /api/admin/users?query=&limit=&page_id=` | instance admin | Users. |
| `PATCH /api/admin/users/{id}` `{status?, is_instance_admin?}` | instance admin | User. An admin cannot demote themselves if they are the last instance admin (409). |

- [ ] **Step 1: Write failing tests**, one per row, with these key ones:
  - `test_org_list_never_empty_and_personal_id_is_user_id`
  - `test_me_returns_permissions_array`
  - `test_member_cannot_invite`: 403
  - `test_admin_cannot_grant_owner`: 403
  - `test_cannot_remove_last_owner`: 409
  - `test_cannot_demote_last_owner`: 409
  - `test_keys_current_user_wide_is_null_org`
  - `test_raw_key_shown_once`: a list after creating it never contains `key`
  - `test_last_instance_admin_cannot_self_demote`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expect PASS.
- [ ] **Step 5: Commit** with `feat(multi-user): organization, member, invitation, API key routes`.

### Task 7: Device authorization flow (RFC 8628)

**Files:**
- Create:
  - `openhands/multi_user/routes/device_routes.py`
  - `templates/device.html`
- Modify: `routes/pages.py`: add `GET /oauth/device/verify`.
- Test: `tests/unit/multi_user/test_device_flow_routes.py`

**Interfaces:**

| Method + path | Request | Response |
|---|---|---|
| `POST /oauth/device/authorize` | JSON `{}` or form | `{device_code, user_code, verification_uri: <public_url>/oauth/device/verify, verification_uri_complete: …?user_code=<code>, expires_in:600, interval:5}` |
| `POST /oauth/device/token` | form `grant_type=urn:ietf:params:oauth:grant-type:device_code&device_code=…` | 200 `{access_token, token_type:"Bearer", expires_in:null}`, which mints a user-wide API key named `Agent Canvas`. Errors are **400** `{error}` with `error` ∈ `authorization_pending`, `slow_down` (plus `interval`), `expired_token`, `access_denied`, `invalid_grant`. A second exchange returns `invalid_grant`. |
| `GET /oauth/device/verify?user_code=` | session | Redirects to `/login?returnTo=` when signed out; otherwise a confirm page with Approve / Deny forms. |
| `POST /oauth/device/verify-authenticated` | form `user_code` | Cookie session plus origin check; approves (this is the path Canvas's own verify page posts to). Returns 200 HTML. |
| `POST /oauth/device/deny` | form `user_code` | Denies. |

- [ ] **Step 1: Write failing tests:**
  - `test_full_device_flow_issues_working_key`: the access token then works on `GET /api/keys/current`
  - `test_token_before_approval_is_authorization_pending`
  - `test_fast_polling_slow_down`
  - `test_expired_code`
  - `test_denied_code`
  - `test_code_single_use`
  - `test_verify_requires_login_redirect`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expect PASS.
- [ ] **Step 5: Commit** with `feat(multi-user): RFC 8628 device authorization`.

### Task 8: Per-user settings and secrets stores, encryption bug fix

**Files:**
- Create:
  - `openhands/multi_user/stores/settings_store.py`
  - `stores/secrets_store.py`
- Modify: `openhands/app_server/utils/sql_utils.py`: rename the four `process_result_param` methods to `process_result_value` (the SQLAlchemy hook name).
- Test:
  - `tests/unit/multi_user/test_stores.py`
  - `tests/unit/app_server/test_sql_utils.py` (new upstream-style test)

**Interfaces:**
- `DbSettingsStore(SettingsStore)`:
  - `get_instance(user_id)` raises `ValueError` if `user_id` is None.
  - `load()` returns `Settings.model_validate_json(row.data)` or None. Secrets inside settings (`agent_settings.llm.api_key`, `search_api_key`, profile keys) are stored encrypted with `encrypt_text`. Serialize with `context={'expose_secrets': True}` before encrypting, and decrypt on load.
  - `store(settings)`.
  - `get_org_marketplaces()` returns `[]`.

  It uses its own short-lived session from `get_global_config().db_session.get_async_session_maker()`, because callers invoke the store outside request DI (`live_status` L2254, `webhook_router` L350).
- `DbSecretsStore(SecretsStore)`: the same shape; the whole `Secrets` JSON is encrypted into `mu_user_secrets.ciphertext`.
- The `sql_utils.py` fix: `StoredSecretStr` decrypts on read, and `UtcDateTime` returns aware UTC datetimes.

- [ ] **Step 1: Write failing tests:**
  - `test_settings_isolated_per_user`: A stores a model, B loads None.
  - `test_secrets_isolated_and_encrypted_at_rest`: the raw row does not contain the secret value.
  - `test_get_instance_none_user_rejected`
  - `test_stored_secret_str_decrypts_on_read` (the upstream fix)
  - `test_utc_datetime_aware_on_read`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them and the full upstream suite (`-n 4 tests/unit`). Expect PASS; the fix must not break existing tests.
- [ ] **Step 5: Commit** with `feat(multi-user): per-user encrypted settings and secrets; fix(sql_utils): use process_result_value`.

### Task 9: Conversation ownership and org scoping

**Files:**
- Create: `openhands/multi_user/scoping/conversations.py`
- Modify: `openhands/app_server/pending_messages/pending_message_router.py`. Queueing checks that the conversation is visible to the caller through `app_conversation_info_service.get_app_conversation_info`; otherwise 404. Single-user behaviour is unchanged.
- Test:
  - `tests/unit/multi_user/test_conversation_scoping.py`
  - `tests/unit/app_server/test_pending_message_router.py` (extend)

**Interfaces:**
- `MultiUserAppConversationInfoService(SQLAppConversationInfoService)`, with fields `user_id: str | None` and `org_id: str | None`, where None means ADMIN:
  - `_secure_select()` joins `mu_conversation_access` on `conversation_id` and filters `owner_user_id == user_id AND org_id == org_id` for non-admins.
  - `count_app_conversation_info` uses the same filter.
  - `delete_app_conversation_info` deletes only visible rows, and deletes the access row too.
  - `save_app_conversation_info(info)` upserts the access row on first save: owner is `info.created_by_user_id` or the current user, org is the current org. On later saves it never changes owner or org. It preserves the stored `public` when `info.public is None`.
  - `_to_info` returns `created_by_user_id = access.owner_user_id`.
- `MultiUserAppConversationInfoServiceInjector`, selected with `OH_APP_CONVERSATION_INFO_KIND=openhands.multi_user.scoping.conversations.MultiUserAppConversationInfoServiceInjector`. It gets `user_id` from the user context and `org_id` from `get_effective_org_id()`. ADMIN context gives `None`/`None`.

- [ ] **Step 1: Write failing tests:**
  - `test_user_b_cannot_list_get_count_or_delete_user_a_conversation`
  - `test_same_user_other_org_does_not_see_conversation`
  - `test_admin_context_sees_all`
  - `test_webhook_update_preserves_owner_org_public`: save with `public=True`, then save a webhook-shaped info with `public=None`; `public`, owner and org are unchanged.
  - `test_pending_message_to_foreign_conversation_404`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them** and the full suite. Expect PASS.
- [ ] **Step 5: Commit** with `feat(multi-user): conversation ownership and org scoping`.

### Task 9b: Sharing conversations (people, org, optional public link)

**Files:**
- Create:
  - `openhands/multi_user/sharing/__init__.py`
  - `sharing/service.py`
  - `sharing/routes.py`
- Modify:
  - `db/models.py` and a new migration `versions/0002_sharing.py`;
  - `routes/__init__.py`: include the sharing routes.
- Test: `tests/unit/multi_user/test_sharing.py`

**Interfaces:**
- Table `mu_conversation_share`:

| Column | Type / values |
|---|---|
| `id` | |
| `conversation_id` | |
| `org_id` | |
| `scope` | `'user'`, `'org'`, `'public'`; `'team'` is added in phase 4 |
| `target_user_id` | nullable |
| `created_by` | |
| `created_at` | |

  Unique constraint: (`conversation_id`, `scope`, `target_user_id`).
- Org setting columns on `mu_org`:
  - `allow_sharing: bool = True`
  - `allow_public_links: bool = False`
- `SharingService(db)`:
  - `share(conversation_id, actor: RequestIdentity, scope, target_user_id=None) -> Share`:
    - only the owner or someone with `manage_members` may share;
    - the target must be an active member of the conversation's org;
    - `public` scope requires `org.allow_public_links`;
    - with `allow_sharing` false, sharing raises `SharingDisabledError`, which the routes turn into a 403.
  - `unshare(share_id, actor)`.
  - `list_shares(conversation_id, actor)`.
  - `visible_shared_ids(identity) -> select()`: a subquery of conversation ids shared with the caller:
    - org scope in the caller's active org;
    - user scope targeting the caller;
    - excluding the caller's own conversations;
    - excluding owners who are no longer active members.
  - `can_view(conversation_id, identity_or_none) -> bool`: true for the owner, a matching share, or a public share. For a public share, `identity_or_none` may be `None`.
- The upstream `public` column is mirrored. In `MultiUserAppConversationInfoService.save_app_conversation_info`, `public=True` upserts an org-scope share and `public=False` deletes it. Canvas's "Share with Org users" toggle (`PATCH {public}`) therefore works unchanged.
- Routes. All return Canvas's `SharedConversation` shape (`src/api/cloud/shared-conversation-service.api.ts`).

| Method + path | Behaviour |
|---|---|
| `GET /api/shared-conversations?ids=` | `(SharedConversation\|null)[]`, in the same order as `ids`. `null` when the caller can't view it. |
| `GET /api/shared-conversations/search?limit=&page_id=` | `{items, next_page_id}`: conversations shared with the caller, newest first. |
| `GET /api/shared-events/search?conversation_id=&limit=&page_id=` | `{items, next_page_id}`. Requires `can_view`. Events are read through the event service in ADMIN context, using the conversation owner's path. No anonymous access unless a public share exists. |
| `GET /api/v1/app-conversations/{id}/shares` | Owner or org admin. `[{id, scope, target_user_id, target_email, created_at}]` |
| `POST /api/v1/app-conversations/{id}/shares` `{scope, target_user_id?}` | Owner or org admin. Returns 201 with the share; repeating the same share returns the existing row (idempotent). |
| `DELETE /api/v1/app-conversations/{id}/shares/{share_id}` | Owner or org admin. 204 |
| `POST /api/v1/app-conversations/{id}/copy` | Viewer with `can_view`. Starts a new conversation owned by the caller, seeded with the shared conversation's title, repository and branch, and an initial message that summarises the shared chat. Returns the start task. Uses the existing start flow. |

- [ ] **Step 1: Write failing tests:**
  - `test_shared_with_person_visible_only_to_that_person`
  - `test_org_share_via_public_toggle_visible_to_org_members_not_other_orgs`
  - `test_shared_view_is_read_only`: send-message, patch and delete from a viewer give 404.
  - `test_unshare_removes_access`
  - `test_member_cannot_share_someone_elses_chat`
  - `test_public_link_requires_org_setting`
  - `test_sharing_disabled_org_rejects_new_shares`
  - `test_owner_left_org_shares_stop_working`
  - `test_copy_creates_new_conversation_owned_by_viewer`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them** and the full suite. Expect PASS.
- [ ] **Step 5: Commit** with `feat(multi-user): share conversations with people, the org, or a public link`.

### Task 10: Sandbox ownership (Docker, Kubernetes; process refused)

**Files:**
- Create: `openhands/multi_user/scoping/sandboxes.py`.
- Modify:
  - `openhands/app_server/sandbox/docker_sandbox_service.py`:
    - add the dataclass field `owner_labels: dict[str, str] = field(default_factory=dict)` and the predicate field `owner_filter: dict[str, str] | None = None`;
    - merge `owner_labels` into the container labels at start;
    - in `search_sandboxes`, `get_sandbox` and the session-key lookup, skip containers whose labels do not match `owner_filter`;
    - `_container_to_sandbox_info` reads `created_by_user_id` from label `openhands.owner_user_id`.
  - `openhands/app_server/sandbox/kubernetes_sandbox_service.py`: the same, for claim labels, and `_list_claims_sync(extra_selector)` uses the filter.
  - The injectors in both files read optional `owner_labels`/`owner_filter` from a new hook, `UserContext.get_sandbox_owner_labels() -> dict[str,str]`. The default `{}` keeps single-user behaviour unchanged.
- Test:
  - `tests/unit/multi_user/test_sandbox_ownership.py`
  - extend `tests/unit/app_server/test_docker_sandbox_service.py` and `test_kubernetes_sandbox_service.py`

**Interfaces:**
- Constants: `OWNER_LABEL = 'openhands.owner_user_id'`, `ORG_LABEL = 'openhands.org_id'`.
- `MultiUserAuthUserContext` (from `auth/user_auth.py`) implements `get_sandbox_owner_labels()`, returning `{OWNER_LABEL: user_id, ORG_LABEL: org_id}`. ADMIN returns `{}` and sees everything.
- The process backend: in multi-user mode, `MultiUserLifespanService.__aenter__` raises `RuntimeError("process sandboxes are not supported in multi-user mode")` when the configured sandbox injector is the process one.

- [ ] **Step 1: Write failing tests** with the docker client mocked, as in the existing tests:
  - `test_started_container_has_owner_and_org_labels`
  - `test_search_hides_other_owners_containers`
  - `test_get_other_owner_sandbox_returns_none`
  - `test_session_key_lookup_scoped_to_owner`
  - `test_admin_sees_all`
  - `test_single_user_unchanged_no_labels_no_filter`
  - `test_k8s_claim_labels_and_selector`
  - `test_process_backend_refused_in_multi_user`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them** and the full suite. Expect PASS.
- [ ] **Step 5: Commit** with `feat(multi-user): sandbox ownership labels and filtering`.

### Task 11: Web-client flags, CORS, rate limiting behind a proxy

**Files:**
- Create: `openhands/multi_user/web_client.py`.
- Modify:
  - `openhands/app_server/middleware.py`. `InMemoryRateLimiter` keys by the first `X-Forwarded-For` hop only when the client IP is in `OH_TRUSTED_PROXY_IPS`; `OH_RATE_LIMIT_ENABLED=false` disables it. Defaults are unchanged.
  - `openhands/multi_user/app.py`:
    - enforce a non-empty CORS allow-list from `allowed_origins`, allowing the headers `Authorization, X-Org-Id, Content-Type, X-Session-API-Key, X-OpenHands-Client, X-OpenHands-Client-Version, X-OpenHands-Telemetry-Distinct-Id`;
    - exempt `/api/llm-gateway/` from rate limiting (used in phase 3).
- Test:
  - `tests/unit/multi_user/test_web_client_and_cors.py`
  - extend `tests/unit/app_server/test_middleware.py`

**Interfaces:**
- `MultiUserFeatureFlags(WebClientFeatureFlags)` adds:
  - `enable_multi_user_admin: bool = True`
  - `enable_teams: bool = False` (phase 4)
  - `enable_budgets: bool = False` (phase 3)
  - `enable_sso: bool = False` (phase 2)
  - `enable_bots: bool = False` (phase 6)

  Defaults: `deployment_mode='self_hosted'`, `hide_users_page=False`.
- `MultiUserWebClientConfigInjector`, selected by `OH_WEB_CLIENT_KIND`, returns a `WebClientConfig` with those flags.

- [ ] **Step 1: Write failing tests:**
  - `test_web_client_config_has_multi_user_flags`: `feature_flags.deployment_mode == "self_hosted"` and `enable_multi_user_admin is True`
  - `test_cors_rejects_unknown_origin_with_credentials`
  - `test_cors_allows_configured_origin_and_x_org_id_header`
  - `test_rate_limit_uses_forwarded_for_from_trusted_proxy`
  - `test_rate_limit_ignores_forwarded_for_from_untrusted`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expect PASS.
- [ ] **Step 5: Commit** with `feat(multi-user): web client flags, strict CORS, proxy-aware rate limit`.

### Task 11b: Calls the automation service makes (users/me, service keys, membership)

**Files:**
- Create:
  - `openhands/multi_user/routes/automation_compat_routes.py`
  - `routes/service_routes.py`
- Modify: `app.py`. Insert the multi-user `/api/v1/users/me` route **ahead of** the upstream route of the same path, so the first match wins.
- Test: `tests/unit/multi_user/test_automation_compat.py`

**Interfaces** (the contract comes from `automation/openhands/automation/auth.py`, `utils/api_key.py`, `utils/enterprise_client.py`, all MIT):

| Method + path | Auth | Response |
|---|---|---|
| `GET /api/v1/users/me` | Bearer key, the `openhands_auth` cookie, or `X-Org-Id` | `{id, org_id, email, role, permissions:[...], llm_profiles:{profiles:{<name>:{model}}, active}}` plus the upstream `UserInfo` settings fields. A key bound to an org resolves to that org **without** `X-Org-Id`. |
| `GET /api/v1/users/me?expose_secrets=true` | `X-Session-API-Key` of a RUNNING sandbox owned by the caller | Upstream behaviour (LLM fields, `mcp_config`). Phase 4 rewrites the LLM fields to the gateway. |
| `POST /api/service/users/{user_id}/orgs/{org_id}/api-keys` `{name}` | `X-Service-API-Key` | `{"key"}`: a key bound to that org, expiring in 24 h, named `automation:<name>`. 401 for a wrong service key; 404 or 403 when the user is not an active member. |
| `GET /api/service/users/{user_id}/orgs/{org_id}/membership` | `X-Service-API-Key` | `{user_id, org_id, account_type:"human", role, status}`, or 404. |
| `POST /api/service/users/{user_id}/orgs/{org_id}/secret-lookups` | `X-Service-API-Key` | 404 `{"detail":"Not Found"}`, which the service reads as "unsupported". |
| `POST /api/service/orgs/{org_id}/factories/{factory_id}/deleted` | `X-Service-API-Key` | 204 |
| `GET /api/agent-profiles` | identity | `{profiles: [], active_agent_profile_id: null}` (full profiles come in phase 4) |
| `GET /api/agent-profiles/{name}` | identity | 404 |

- `require_service_key`: compares `X-Service-API-Key` in constant time with `MultiUserSettings.service_api_key`. If no key is configured, every `/api/service/*` route returns 404.

- [ ] **Step 1: Write failing tests:**
  - `test_users_me_shape_for_automation_service`: `id` and `org_id` are UUID strings, and `permissions` contains `view_automations`.
  - `test_users_me_org_bound_key_without_header`
  - `test_users_me_with_openhands_auth_cookie`
  - `test_service_key_mint_requires_service_key`: a missing or wrong key gives 401.
  - `test_service_key_mint_non_member_404`
  - `test_minted_key_works_and_is_org_bound`
  - `test_membership_lookup`
  - `test_secret_lookups_unsupported_404`
  - `test_agent_profiles_empty`
- [ ] **Step 2: Run them.** Expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expect PASS. Also run the automation service's own `tests/test_auth.py` against a live server in the phase 2 harness.
- [ ] **Step 5: Commit** with `feat(multi-user): automation service compatibility endpoints`.

### Task 12: Phase 1 integration test, Canvas compatibility audit, patch export

**Files:**
- Create:
  - `tests/unit/multi_user/test_phase1_integration.py`
  - `/home/user/OpenHands/edition/docs/canvas-compat.md`
  - `/home/user/OpenHands/edition/versions.json`
  - `/home/user/OpenHands/edition/patches/sandbox-server/*.patch`
  - `/home/user/OpenHands/edition/patches/README.md`
- Test: the integration file above.

**Interfaces:**
- The integration test drives `openhands.multi_user.app:app` with `TestClient`, using SQLite and a docker mock:
  1. Bootstrap admin, then log in.
  2. Create org "Acme", then invite Bob as a member. Bob accepts and logs in.
  3. Both create API keys.
  4. Canvas probes: `/api/organizations` with `X-Org-Id`, `/me`, `/members/{id}`, `/api/keys/current`.
  5. Bob cannot see the admin's conversation, settings or secrets.
  6. Bob gets 403 on member management.
  7. The device flow issues a key that works.
- `canvas-compat.md` lists every Cloud endpoint from the Canvas contract (Canvas research report §1), each marked "served by phase N", "served upstream" or "flag-off". Endpoints not yet served are not called, because the flags that gate them stay off.
- `versions.json`: `{ "sandbox-server": {"repo": "https://github.com/OpenHands/sandbox-server", "commit": "f56858646fa8732ff673d71baaac325aa90f2341"}, "software-agent-sdk": {...c7669f4...}, "automation": {...61051ca...}, "extensions": {...8a97e9b...} }`.

- [ ] **Step 1: Write the integration test.** Expect FAIL only if an earlier task left a gap; fix it in that task's files.
- [ ] **Step 2: Run** `uv run --no-sync pytest -q -n 4 tests/unit`. Expect all PASS (1535 upstream + phase 1). Run `ruff check` and `ruff format --check` on the touched paths. Expect clean.
- [ ] **Step 3: Export the patches:** `git -C /home/user/refs/sandbox-server format-patch f56858646fa8732ff673d71baaac325aa90f2341..multi-user -o /home/user/OpenHands/edition/patches/sandbox-server/`.
- [ ] **Step 4: Verify the patches apply cleanly** on a fresh clone at the base commit: `git am` in a temp dir, then run the test command there. Expect PASS.
- [ ] **Step 5: Commit in the fork** with `feat(edition): phase 1 multi-user core patches, versions, compat audit`.
