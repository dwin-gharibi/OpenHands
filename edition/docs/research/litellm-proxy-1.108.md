# LiteLLM Proxy 1.108.3: OSS vs enterprise, behaviour, image, OpenHands SDK side

Researched 2026-12-02. Source tree: `.../edition/gateway/.venv/lib/python3.13/site-packages/litellm` (referred to as `L/`).
Paths under `L/proxy/` are shortened to `proxy/...`. Most claims were also verified **live** against the official image
(running with no `LITELLM_LICENSE`, so `premium_user=False`). Live tests used a fake OpenAI-compatible upstream, and
the model was priced with `input_cost_per_token=output_cost_per_token=0.001`.
Everything was created with label `edition.research=litellm` and has been removed. The image is still pulled.

## 0. Verdict table (A1-A11)

| # | Feature | Verdict | Evidence |
|---|---|---|---|
| A1 | Team `max_budget` + `budget_duration` (/team/new, /team/update) | **OSS** | `proxy/management_endpoints/team_endpoints.py:1555-1600` validates only. No premium check. Live 200. |
| A2 | Member budgets `max_budget_in_team` (/team/member_add, /team/member_update) | **OSS**, enforced pre-request | Gate only on `role=admin` (`team_endpoints.py:2869-2880, 3981`). Check at `proxy/auth/auth_checks.py:1439` -> `_check_team_member_budget` (6736, raise at 6817-6823) and `proxy/auth/user_api_key_auth.py:2960-3000`. Live: 422 `TeamMember=u:t`. A per-member `budget_duration` also works. `team_member_budget` on /team/new (default for all members) is OSS too. |
| A3 | Internal user `max_budget` + `budget_duration` | **OSS**. Applies to **personal keys only** unless `general_settings.apply_user_budget_to_team_keys: true` | `auth_checks.py:1359-1394` (line 1364 skips team keys). Live: team key was never blocked by the user budget; personal key was. With the flag on in config, the team key was blocked. |
| A4 | Key `max_budget` + `budget_duration` | **OSS** | `auth_checks.py:6380-6460`. Called from `user_api_key_auth.py:3038`. Live 422. Key and team `budget_limits` (multi-window, e.g. 1d + 7d) are also OSS (live 200). |
| A5 | Organizations (/organization/*, org budgets) | **ENTERPRISE** | `proxy/management_endpoints/organization_endpoints.py:98-112`: `_enterprise_license_required` is a router-wide dependency, 403. Live: /organization/new and /organization/list both 403. |
| A6 | Team `model_aliases`, key `aliases` | **OSS** | No gate. `team_endpoints.py:1764, 1991`. Alias resolution at `auth_checks.py:4878-4890`. Live: both aliases work for calls and appear in `/v1/models`. |
| A7 | Key `models`, team `models` | **OSS** | Live 403 `key_model_access_denied` / `team_model_access_denied`. |
| A8 | Key `key_type="llm_api"` / `allowed_routes` | **OSS** | `proxy/management_endpoints/key_management_endpoints.py:900-915`. Non-admins may only use presets (`:960-1015`). Live: llm_api key got 403 on /key/*, /user/*, /team/*, /spend/*, /health. |
| A9 | /key/block, /team/block | **OSS** | Live: key block is immediate. **Team block takes about 60 s to bite** (cached team object). |
| A10 | `STORE_MODEL_IN_DB=True` + /model/new,update,delete with provider api_key | **OSS**, encrypted with `LITELLM_SALT_KEY` (falls back to master key). **Model scoped to one team (`model_info.team_id`) = ENTERPRISE** | Encryption: `proxy/common_utils/encrypt_decrypt_utils.py:32-40, 135` (XSalsa20, or AES-GCM via `general_settings.encryption_algorithm`). Live: `LiteLLM_ProxyModelTable.litellm_params` holds ciphertext for model, api_key and api_base. Team gate: `proxy/management_endpoints/model_management_endpoints.py:2098, 2172`, live 403. |
| A11 | Custom CustomLogger with `async_pre_call_hook` via config `callbacks` | **OSS** | Live: hook mutated `max_tokens` and rejected a body with 403. Only specific enterprise hooks are gated (`proxy/common_utils/callback_utils.py:211-321`). |

Other ENTERPRISE gates seen live or in source (these matter for the design):
- Team `model_max_budget` and key `model_max_budget` (`proxy/management_endpoints/common_utils.py:88`, `key_management_endpoints.py:8177`).
- Team role `admin` (`team_endpoints.py:2872`).
- Key `tags` (`key_management_endpoints.py:1531`).
- /key/regenerate (`key_management_endpoints.py:6181`).
- `/spend/report` (`proxy/spend_tracking/spend_management_endpoints.py:1540`).
- `general_settings` `allowed_routes`, `public_routes`, `enforced_params`, `max_request_size_mb`.

## 1. B: behaviour in 1.108.3

### B1. Budget checks and what the client sees

**Error shape (all budgets).** HTTP **422** (not 429). `litellm.budget_exceeded_status_code = 422` is at `L/__init__.py:413`, with a comment saying to set it to 429 for the old behaviour. Wrapped by `proxy/auth/auth_exception_handler.py:49-57` and `ProxyException.to_dict` at `proxy/_types.py:3755+`:
```json
{"error":{"message":"Budget has been exceeded! Key=key (sk-...aNWQ) Current cost: 0.2, Max budget: 0.15","type":"budget_exceeded","param":null,"code":"422"}}
```

**Order of evaluation:**
1. **Key** `max_budget`. `user_api_key_auth.py:3038` runs only on LLM routes. Raise at `auth_checks.py:6451-6459`.
   Message: `Budget has been exceeded! Key=<alias or "key"> (sk-...xxxx) Current cost: X, Max budget: Y`.
   Observed with no alias: `Key=key (sk-...aNWQ)`.
2. **Team member**, pre-check in the key path (`user_api_key_auth.py:2992-3000`).
   Message: `Budget has been exceeded! TeamMember=<user>:<team> Current cost: X, Max budget: Y`.
3. **`common_checks`** (`auth_checks.py:1067`). The budget checks are built as one tuple and run with `asyncio.gather` (1396-1460). The first error in this order wins:
   - team `max_budget`: `Budget has been exceeded! Team=<id> Current cost: X, Max budget: Y` (6935)
   - team multi-window: `ExceededBudget: Team=<id> over <dur> budget. ...` (6972)
   - key multi-window (6495)
   - team soft budget (alert only)
   - org (7312, `Organization=<id>`, unreachable without enterprise)
   - tag, model-access-group
   - user: `ExceededBudget: User=<id> over budget. Spend=X, Budget=Y` (1392; skipped for team keys by default)
   - team member (6820)
   - end user: `ExceededBudget: End User=<id> over budget. Spend=..., Budget=...` (1912; needs the request `user` field or the customer header and a /customer/new budget)
4. Global `litellm.max_budget` (`auth_checks.py:898-912`).
5. **Budget reservation** (new in this version): `user_api_key_auth.py:3918-3960` and `proxy/spend_tracking/budget_reservation.py`. It reserves the estimated worst-case cost before the call. Output tokens default to 16384 or the request `max_tokens` (`budget_reservation.py:1648-1673`), and the reservation is resized to the remaining budget. Messages use the same "Budget has been exceeded! ..." format (210-225). Disable with `general_settings.disable_budget_reservation`. `fail_closed_budget_enforcement` gives 503 when counters are unavailable.

**Observed behaviour (live):**
- The check is pre-call on cumulative spend, so the request that crosses the cap succeeds and the next one is rejected.
- Spend counters update after the response, so a burst of concurrent requests can overshoot.
- A model that is explicitly priced at 0 skips every budget check (`is_model_cost_zero`, `auth_checks.py:535`, used at `user_api_key_auth.py:2925`). A model with no price (None) counts as having cost.
- `budget_duration` resets run in a scheduled job (`proxy_server.py:10861`, off with `general_settings.disable_reset_budget`). `"30d"` gives a reset 30 days out at midnight UTC, and `"1mo"` gives the next calendar month (live: `2027-01-01T00:00:00Z`).

### B2. What a non-admin virtual key can call

Live results, key created by master with `team_id=t1` and `user_id=u1` (user role `internal_user`). Route lists are in `proxy/_types.py:536-830` and `proxy/auth/route_checks.py:278-372`.

| Call | Default key | `key_type=llm_api` |
|---|---|---|
| /key/generate with no team_id | **200**, mints a personal key with `team_id=null` and `max_budget=null` | 403 route not allowed |
| /key/generate with team_id | 401 (team member permissions allow only /key/info and /key/health) | 403 |
| /key/update | 401 (team member perms) | 403 |
| /key/info | 200 (own key) | 403 |
| /user/info | 200 (own) | 403 |
| /user/update, /user/new, /user/list | 401 / 401 / 403 | 403 |
| /team/info?team_id=t1 | 200 (includes members and their budgets) | 403 |
| /team/new, /team/list, /team/update, /team/member_update | 401 / 401 / 403 / 403 | 403 |
| /model/new | 403 | 403 |
| /model/info, /v1/model/info, /v1/models, /model_group/info | 200 | 200 (llm_api routes include model_info_routes) |
| /spend/logs, /spend/tags | 200 (own, `[]`) | 403 |
| /health | 200 (lists deployments) | 403 |
| /global/spend*, /credentials, /get/config/* | 401 | 403 |
| /organization/* | 403 (enterprise) | 403 |

**Self-minting.** Yes: a default key can mint a **personal key with no budget and no team**. The minted key is owned by the same user, so only the user budget applies to it. That budget is `max_budget=None` unless one was set. Its spend does not count toward team or member budgets.

Ways to close it (all live-verified):
- Give workspace keys `key_type="llm_api"`.
- Make the user `user_role="internal_user_viewer"`. Then /key/generate returns 401, while chat, /v1/model/info, /v1/models and member budgets still work.
- A key with no `user_id` has role "unknown" and is also refused. This loses per-member budgets.
- Config `litellm_settings.key_generation_settings.personal_key_generation.allowed_user_roles: ["proxy_admin"]` gives 400 "Personal key creation has been restricted by admin" (`key_management_endpoints.py:786-800`).

### B3. /v1/model/info and /v1/models for such a key

- `/v1/models` returns an OpenAI-style list of `{id, object, created, owned_by}`. It includes key and team aliases.
- `/v1/model/info` (and /model/info) returns `model_name`, `litellm_params` and `model_info`.
  - **Scrubbed:** `api_key`, `client_secret`, `vertex_credentials`, `aws_access_key_id`, `aws_secret_access_key` are popped. Other fields are masked by a name-pattern masker. Function: `remove_sensitive_info_from_deployment`, `proxy/common_utils/openai_endpoint_utils.py:18-52`, with patterns in `L/litellm_core_utils/sensitive_data_masker.py:11-30`. Used at `proxy/proxy_server.py:15421, 17035`.
  - **Not scrubbed:** `litellm_params.api_base` (the internal upstream URL was visible live) and `litellm_params.model` (provider/model). Also pricing, `access_via_team_ids` and `supported_openai_params`.
- Key and team aliases are **not** listed in /v1/model/info or /model_group/info. Only real `model_name`s appear (live).
- Rows are filtered to models the key can access (`proxy_server.py:17087-17130`).

### B4. Request-body safety

`is_request_body_safe`, `proxy/auth/auth_utils.py:593-675`, banned list `:382-462`, checked by `_check_banned_params` (`:465-516`). It runs on the root body and on `extra_body`, `litellm_embedding_config`, `metadata`, `litellm_metadata` and fallbacks. Live result is a **401 "Authentication Error, Rejected Request: <param> is not allowed in request body ..."** for:
- `api_base`, `base_url`, `user_config`, `model_list`
- the aws_*, azure_ad_token and vertex_credentials families
- custom-pricing params (e.g. `input_cost_per_token`)
- observability params (e.g. `langfuse_host`)
- URL-valued fallback targets

Opt-ins that switch this off: `general_settings.allow_client_side_credentials` (proxy-wide) or per-deployment `configurable_clientside_auth_params`.

**Accepted (200) in the live tests:**
- `api_key` in the body **replaces** the upstream Authorization header: the fake upstream received `Bearer sk-client-supplied` in place of the stored key.
- `extra_headers` are forwarded upstream (including `Authorization` and `X-*`).
- `headers` and `extra_body` extras are forwarded (extra_body fields land in the upstream body).
- `litellm_params` in the body is forwarded as an ordinary body field (not applied).
- `custom_llm_provider` is accepted: it switched the call to Anthropic-style `/v1/messages` and sent the stored key in `x-api-key` to the configured api_base.
- `user` and `api_version` pass through.
- Arbitrary `model` values are rejected with 400 (not listed for the key).

**Redirect or exfiltration.** No default path to send the stored key to a client-chosen host: `api_base` and `base_url` are banned and the model must be a listed name. Residual risks:
- `custom_llm_provider` can change the protocol and header used with the stored key. If a deployment has no `api_base` (e.g. OpenRouter default), the stored key could go to another provider's default host. That host is not attacker-controlled.
- Clients can inject upstream headers.
- `/v1/model/info` exposes `api_base`.

### B5. /v1/responses

**OpenRouter and `openai/`-compatible deployments: native.** The upstream received `POST /v1/responses` (`L/llms/openrouter/responses/transformation.py`). With a deployment for Mistral, **bridged** to chat/completions; Anthropic is bridged to `/v1/messages` (live, fake upstream).

**`{"type":"mcp","server_url":"http://attacker"}` tool (live, fake upstream logging every hit):**
- Native providers (openai/openrouter): the tool is forwarded unchanged to the upstream. The LiteLLM proxy made **no** request to the URL. Whether the *provider* connects is the provider's behaviour.
- Mistral (bridged): forwarded as a chat `tools` entry. Anthropic: converted to `mcp_servers`. deepseek: 400 UnsupportedParamsError telling the client to register the server on the MCP gateway.
- The proxy only runs MCP itself for `server_url="litellm_proxy"` / `litellm_proxy/mcp/<name>` / `.../mcp/<name>` paths that resolve to **admin-registered** servers (`L/responses/mcp/litellm_proxy_mcp_handler.py:74-90, 140-190`). Arbitrary URLs are not fetched, so there is no proxy-side SSRF.
- To remove the forwarding risk: a custom `async_pre_call_hook` that strips or rejects `type: mcp` tools (A11, OSS). `drop_params: true` drops hosted MCP tools on bridged providers.

### B6. Spend tracking

- Records are written asynchronously in batches. `LiteLLM_SpendLogs` gets one row per request. Spend columns go to `LiteLLM_VerificationToken.spend`, `LiteLLM_UserTable.spend`, `LiteLLM_TeamTable.spend`, `LiteLLM_TeamMembership.spend` and `LiteLLM_EndUserTable.spend`, plus daily tables (`LiteLLM_DailyUserSpend`, `LiteLLM_DailyTeamSpend`, ...). Live: DB columns lagged real counters by up to about 1 min, while enforcement used in-memory counters.
- **Provider-reported cost wins over the price map** unless the deployment has custom pricing. `L/cost_calculator.py:2153-2167, 2243-2246` reads `additional_headers["llm_provider-x-litellm-response-cost"]`.
  - OpenRouter chat: `L/llms/openrouter/chat/transformation.py:166-170` sends `usage:{include:true}`, and `:205-226` stores `usage.cost`.
  - OpenRouter responses: `L/llms/openrouter/responses/transformation.py:62-117`.
  - Live: a key was charged 0.5 (chat) + 0.7 (responses) = 1.2, taken from `usage.cost`.
  - With `input_cost_per_token` set on the deployment (custom pricing), the price map is used instead. The fake `openai/` model was charged 0.2 and the `usage.cost` of 0.5 was ignored.
- **The 1.108.3 price map has no `openrouter/*` entries** (0 of 4256 keys). OpenRouter models therefore have no context window or max-token metadata, so set `model_info` (`max_input_tokens`, `max_output_tokens`, `supports_function_calling`, `supported_endpoints`, ...) in /model/new. Live: these came back in /v1/model/info.
- `LITELLM_LOCAL_MODEL_COST_MAP=True` makes the proxy use the packaged `model_prices_and_context_window_backup.json` and skip the GitHub fetch (`L/litellm_core_utils/get_model_cost_map.py:392, 676`). Without it, the default URL is `L/__init__.py:430-433` (`LITELLM_MODEL_COST_MAP_URL` overrides it). It retries 3 times (about 9 s) and falls back to the local backup.

### B7. Outbound traffic by default

| Item | Default | Switch |
|---|---|---|
| Model cost map download from raw.githubusercontent.com at import | **Yes**, falls back to local backup on failure (seen in container logs) | `LITELLM_LOCAL_MODEL_COST_MAP=True` (or point `LITELLM_MODEL_COST_MAP_URL` at an internal mirror) |
| Anonymous telemetry | **Off by default** (new `L/telemetry` + `proxy/telemetry`). Needs groups plus a destination, and the HTTP destination has no default URL (`proxy/telemetry/settings.py:12-47`) | `LITELLM_TELEMETRY_DISABLED=true` vetoes it |
| PostHog | None found in 1.108.3 | n/a |
| Blog RSS (docs.litellm.ai) | Only when the UI asks | `LITELLM_LOCAL_BLOG_POSTS=true` (`L/litellm_core_utils/get_blog_posts.py:132`) |
| GitHub latest-release check | UI endpoint only (`proxy/ui_crud_endpoints/latest_release_endpoints.py:20`) | `DISABLE_ADMIN_UI=true` |
| Anthropic beta headers, policy templates, autorouter presets | Remote fetch possible | `LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS`, `LITELLM_LOCAL_POLICY_TEMPLATES`, `LITELLM_LOCAL_AUTOROUTER_PRESETS` = true |
| Prisma engine download | **No**: image sets `PRISMA_OFFLINE_MODE=true`, engines under `/opt/prisma/binaries` | n/a |

### B8. Startup

- Live in the official image, on a Docker `--internal` network with no DNS: **healthy in 22 s** (`/health/liveliness` 200, `/health/readiness` `{"status":"healthy","db":"connected"}`). The only network need is Postgres. On a normal network the first start also took 22 s, and the extra delay of cost-map retries is hidden inside it.
- On startup it runs `prisma migrate deploy` itself (220 migrations applied from `litellm_proxy_extras`), with a migration lock, using the bundled Prisma CLI. No downloads.
- Required env: `DATABASE_URL` (needed for keys, teams, budgets), `LITELLM_MASTER_KEY`, `STORE_MODEL_IN_DB=True` (needed for /model/new). `LITELLM_SALT_KEY` is optional but strongly recommended: without it the master key is the encryption key (`encrypt_decrypt_utils.py:32-40`), and it cannot be changed after data is stored.
- Recommended extra env: `LITELLM_LOCAL_MODEL_COST_MAP=True`, `LITELLM_TELEMETRY_DISABLED=true`, `DISABLE_ADMIN_UI=true` if the UI is not needed.
- Ports: 4000. The image runs as **root** (`uid=0`). A `litellm-non_root` variant is mentioned in the release notes.

## 2. C: Docker image

- Image: `ghcr.io/berriai/litellm:v1.108.3` (plain `main-v1.108.3` does not exist).
- GitHub release v1.108.3 is "1.108.3 (LTS)", a stable release (not a pre-release), published **2026-11-07T19:05Z** (source: https://github.com/BerriAI/litellm/releases/tag/v1.108.3). That is 25 days before 2026-12-02. Exact tag usable.
- Index digest: `sha256:f14d0a035d84d1a8bc98538faf5999e456641fd4cfa191822fd4be1934c1f4f6`. linux/amd64, 1.81 GB on disk. Image created 2026-11-07T19:18:09Z, revision `b7d579fab2818968322ef96e5b8e98dc8178fafc`. The `lts` tag now points to a different digest (`sha256:3505cf3d...`), so pin the version tag or digest.
- Cosign: `cosign verify --key https://raw.githubusercontent.com/BerriAI/litellm/e82a3c646908ba0a6ee0beddc4310d7a6cac4065/cosign.pub ghcr.io/berriai/litellm:v1.108.3` (from the release notes; not run).
- **License of contents:** litellm and litellm-proxy-extras 1.108.3 are MIT (dist-info METADATA). The image **also contains proprietary code**: `/app/enterprise` (BerriAI Enterprise License, `LICENSE.md`) and the Python package `litellm_enterprise 0.1.79.post1` (`License-Expression: LicenseRef-Proprietary`). The enterprise license says it may only be used in production under BerriAI's Subscription Terms. `litellm[proxy]` declares `litellm-enterprise==0.1.79.post1` as a dependency, so a pip build has it too. The local `.venv` was installed without it. Using the image keyless and not enabling enterprise features is the plan, but this is a legal point for the MIT-only claim. Build a custom image without `litellm_enterprise`/`/app/enterprise` if a pure-MIT image is required (not tested: the proxy imports it at `proxy_server.py:1068`, apparently optional).
- Throwaway-Postgres start, as specified (postgres:16, throwaway network, env DATABASE_URL, LITELLM_MASTER_KEY, LITELLM_SALT_KEY, STORE_MODEL_IN_DB=True): healthy after **22.6 s**. It fetched nothing besides the model cost map attempt (failed in this sandbox, fell back to the local backup).

## 3. D: OpenHands SDK side (`/home/user/refs/software-agent-sdk`, pins `litellm>=1.108.3,<1.109`)

1. **Model info.** `openhands-sdk/openhands/sdk/llm/utils/model_info.py:101-170`. `GET {base_url}/v1/model/info` with `Authorization: Bearer <api_key>` (so `base_url` must not already end in `/v1`). Cached per hour.
   - Matches an entry where `model_name == <name without litellm_proxy/>` **or** `litellm_params.model == <name>` (first match used).
   - Uses `model_info` as-is: `max_input_tokens` (context window, validated against the minimum), `max_output_tokens`, `supports_*` flags (vision, reasoning_effort, prompt caching), `supported_endpoints`, `supported_openai_params` and `allowed_openai_params`. These are marked `_capability_source: "proxy"` and win over SDK defaults (`utils/model_features.py:338-440`).
   - **Alias that is not a listed `model_name`: no match.** Live with the SDK code against the gateway: key alias and team alias both returned `None` (a priced registration is also skipped), then it falls back to LiteLLM's local map with no result. So context window, vision and responses support are unknown. Calls still work. Use real `model_name`s, or set `max_input_tokens` and `capability_overrides` on the SDK side.
2. **Responses API.** Only when `api_mode="responses"`, or `api_mode="auto"` and `supports_responses_api` is true (`llm.py:3038-3044`). In auto mode that is true if proxy `model_info.supported_endpoints` is a list containing `/v1/responses` (`model_features.py:~430`), or the SDK pattern table matches (`gpt-5*`, `gpt-6*`, `codex-mini-latest`). Otherwise chat completions. Live: a listed model without `supported_endpoints` gave `responses=False`.
3. **`user` field.** **Not sent.** The SDK adds `extra_headers["x-litellm-session-id"] = <conversation_id>`, `prompt_cache_key` (when the model supports it), and for OpenRouter `session_id` in `extra_body` (`llm/call_context.py`, `llm/options/chat_options.py`). A `user` for end-user budgets would have to come from `litellm_extra_body` or `extra_headers`, or from a gateway hook.

## 4. Security notes

1. **Self-minting of budget-free keys** by a default workspace key (see B2). Fix with `key_type=llm_api` or `internal_user_viewer` plus `personal_key_generation.allowed_user_roles`.
2. **Enterprise code in the "MIT" image** (section 2).
3. `/v1/model/info` exposes the upstream `api_base` to every key.
4. Client-controlled `api_key`, `extra_headers`, `custom_llm_provider` and extra body fields are forwarded upstream. This does not leak the stored key to a client-chosen host, but it lets a workspace override the upstream auth header or protocol.
5. MCP tools are forwarded to the upstream provider (no proxy-side SSRF). Strip them in a hook if the provider executes them.
6. Team block lags about 60 s. Budgets are eventually consistent, so concurrent bursts can overshoot.
7. Enforcement skipped for models explicitly priced at 0.
8. The image runs as root and exposes the admin UI at /ui by default.
