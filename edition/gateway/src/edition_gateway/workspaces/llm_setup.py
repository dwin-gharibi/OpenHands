"""Point a workspace's Agent Server at the gateway's LLM endpoint.

Idempotent, and it never overrides a choice the person made in their workspace, so a restart
after an idle stop cannot silently move someone off their own key or profile onto the org's
budget:

1. Always upsert the gateway-owned LLM profile ``org-default`` (the workspace's LLM key, the
   gateway's ``/llm``). The key is per workspace; the org's real provider key never leaves the
   gateway.
2. Activate ``org-default`` only when no profile is active, the active one no longer exists, or
   ``org-default`` already is active (activating copies the profile into the settings, so this
   keeps that copy current).
3. The agent profile ``default`` (conversations launch from the active agent profile): create it
   when missing, and point it at ``org-default`` only when its reference is empty or dangling. A
   repair changes ``llm_profile_ref`` and nothing else: persona, tools, skills, condenser and the
   reference lists stay as the person left them. Then activate it only when no agent profile is
   active or ``default`` already is; never switch away from another profile the person
   activated. The requests follow ``ensureMockLLMAgentProfile`` in
   ``tests/e2e/mock-llm/utils/mock-llm-helpers.ts``, except that a created ``default`` never has a
   tri-state reference field set to ``[]``: for ``secret_refs`` (like ``integration_refs`` and
   ``mcp_server_refs``) null means all of the person's saved items and ``[]`` means none. When
   the Agent Server's profile limit refuses to create ``default`` (409), the setup logs it and
   goes on: the person's other profiles still work.

Every call carries ``X-Session-API-Key``. Errors name the request and status only, never a secret.
"""

import logging
from typing import Any

import httpx

log = logging.getLogger("edition.workspaces")

ORG_PROFILE = "org-default"
AGENT_PROFILE = "default"
LLM_MODEL = "litellm_proxy/default"
# Server-managed: the path names the profile; the server keeps the id and bumps the revision.
SERVER_MANAGED_FIELDS = ("id", "name", "revision")


class LlmSetupError(RuntimeError):
    """A workspace Agent Server refused part of the LLM setup."""


def org_profile_body(llm_base_url: str, llm_key: str) -> dict[str, Any]:
    return {
        "llm": {"model": LLM_MODEL, "base_url": llm_base_url, "api_key": llm_key},
        "include_secrets": True,
    }


def agent_profile_body() -> dict[str, Any]:
    # secret_refs null exposes all of the person's saved secrets; [] would hide every one.
    return {"agent_kind": "openhands", "llm_profile_ref": ORG_PROFILE, "secret_refs": None}


class _AgentServer:
    def __init__(self, http: httpx.AsyncClient, ingress_url: str, session_key: str) -> None:
        self._http = http
        self._base = ingress_url.rstrip("/")
        self._headers = {"X-Session-API-Key": session_key}

    async def get(self, path: str, *, missing_ok: bool = False) -> Any:
        response = await self._http.get(self._base + path, headers=self._headers)
        if missing_ok and response.status_code == 404:
            return None
        _check(response, "GET", path)
        return response.json()

    async def post(
        self, path: str, body: dict[str, Any] | None = None, *, conflict_ok: bool = False
    ) -> bool:
        """POST; False when ``conflict_ok`` and the server answered 409."""
        if body is None:
            response = await self._http.post(self._base + path, headers=self._headers)
        else:
            response = await self._http.post(self._base + path, headers=self._headers, json=body)
        if conflict_ok and response.status_code == 409:
            return False
        _check(response, "POST", path)
        return True


def _check(response: httpx.Response, method: str, path: str) -> None:
    if not response.is_success:
        raise LlmSetupError(f"{method} {path} answered {response.status_code}")


async def apply(
    http: httpx.AsyncClient, ingress_url: str, *, session_key: str, llm_key: str, llm_base_url: str
) -> None:
    server = _AgentServer(http, ingress_url, session_key)
    await server.post(f"/api/profiles/{ORG_PROFILE}", org_profile_body(llm_base_url, llm_key))

    listing = await server.get("/api/profiles")
    stored = {p.get("name") for p in listing.get("profiles") or []}
    active = listing.get("active_profile")
    if not active or active not in stored or active == ORG_PROFILE:
        await server.post(f"/api/profiles/{ORG_PROFILE}/activate")

    # Listing seeds and activates ``default`` when no agent profile is active.
    agents = await server.get("/api/agent-profiles")
    detail = await server.get(f"/api/agent-profiles/{AGENT_PROFILE}", missing_ok=True)
    profile = (detail or {}).get("profile")
    if profile is None:
        body = agent_profile_body()
    else:
        if profile.get("agent_kind", "openhands") != "openhands":
            return  # an ACP ``default`` has no LLM profile; it is the person's choice
        ref = profile.get("llm_profile_ref")
        if ref and ref in stored:
            return  # references a stored profile: leave it alone
        # Repair the dangling reference only; every other field stays as it is.
        body = {k: v for k, v in profile.items() if k not in SERVER_MANAGED_FIELDS}
        body["llm_profile_ref"] = ORG_PROFILE
    if not await server.post(f"/api/agent-profiles/{AGENT_PROFILE}", body, conflict_ok=True):
        log.warning(
            "The workspace refused to save agent profile %r (409, e.g. its profile limit); "
            "leaving it as it is",
            AGENT_PROFILE,
        )
        return

    names_by_id = {p.get("id"): p.get("name") for p in agents.get("profiles") or []}
    active_id = agents.get("active_agent_profile_id")
    if active_id in names_by_id and names_by_id[active_id] != AGENT_PROFILE:
        return  # another profile the person activated stays active
    # Activation needs the stable id; the save response only echoes the name.
    saved = await server.get(f"/api/agent-profiles/{AGENT_PROFILE}")
    profile_id = (saved.get("profile") or {}).get("id")
    if not profile_id:
        raise LlmSetupError(f"GET /api/agent-profiles/{AGENT_PROFILE} returned no id")
    await server.post(f"/api/agent-profiles/{profile_id}/activate", {})
