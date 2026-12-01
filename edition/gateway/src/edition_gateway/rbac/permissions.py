"""Org roles and permissions (design §6). Permission names are a stable API exposed to Canvas."""

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Literal

OrgRole = Literal["owner", "admin", "member"]


class OrgPermission(StrEnum):
    ORG_VIEW = "org.view"
    ORG_EDIT = "org.edit"
    ORG_DELETE = "org.delete"
    MEMBERS_VIEW = "members.view"
    MEMBERS_MANAGE = "members.manage"
    MEMBERS_MANAGE_OWNERS = "members.manage_owners"
    TEAMS_VIEW = "teams.view"
    TEAMS_MANAGE = "teams.manage"
    LLM_VIEW_MODELS = "llm.view_models"
    LLM_MANAGE = "llm.manage"
    BUDGETS_VIEW_ORG = "budgets.view_org"
    BUDGETS_MANAGE = "budgets.manage"
    SSO_MANAGE = "sso.manage"
    BOTS_MANAGE = "bots.manage"
    AUDIT_VIEW = "audit.view"
    WORKSPACES_MANAGE = "workspaces.manage"


ALL_ORG_PERMISSIONS: frozenset[OrgPermission] = frozenset(OrgPermission)
NO_PERMISSIONS: frozenset[OrgPermission] = frozenset()

_P = OrgPermission
# Keyed by OrgRole; read-only so the table cannot be changed at runtime.
ORG_ROLE_PERMISSIONS: Mapping[str, frozenset[OrgPermission]] = MappingProxyType(
    {
        "owner": ALL_ORG_PERMISSIONS,
        "admin": frozenset(
            {
                _P.ORG_VIEW,
                _P.ORG_EDIT,
                _P.MEMBERS_VIEW,
                _P.MEMBERS_MANAGE,
                _P.TEAMS_VIEW,
                _P.TEAMS_MANAGE,
                _P.LLM_VIEW_MODELS,
                _P.LLM_MANAGE,
                _P.BUDGETS_VIEW_ORG,
                _P.BUDGETS_MANAGE,
                _P.BOTS_MANAGE,
                _P.AUDIT_VIEW,
                _P.WORKSPACES_MANAGE,
            }
        ),
        "member": frozenset({_P.ORG_VIEW, _P.MEMBERS_VIEW, _P.TEAMS_VIEW, _P.LLM_VIEW_MODELS}),
    }
)


def permissions_for(role: str | None, *, instance_admin: bool = False) -> frozenset[OrgPermission]:
    """A role's org permissions. Instance admins hold all; no role or an unknown one holds none."""
    if instance_admin:
        return ALL_ORG_PERMISSIONS
    if role is None:
        return NO_PERMISSIONS
    return ORG_ROLE_PERMISSIONS.get(role, NO_PERMISSIONS)
