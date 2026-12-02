/**
 * Wire types of the edition gateway's admin API (`/api/edition/v1`). The
 * gateway, not the Agent Server, owns this contract: see
 * `edition/gateway/src/edition_gateway/api/` in this repository.
 */

/** Org roles, exactly as the gateway names them. */
export const EDITION_ORG_ROLES = ["owner", "admin", "member"] as const;
export type EditionOrgRole = (typeof EDITION_ORG_ROLES)[number];

export type EditionMemberStatus = "active" | "suspended";

/** Org permission names (design §6), a stable API exposed to Canvas. */
export const EDITION_PERMISSIONS = {
  ORG_VIEW: "org.view",
  ORG_EDIT: "org.edit",
  ORG_DELETE: "org.delete",
  MEMBERS_VIEW: "members.view",
  MEMBERS_MANAGE: "members.manage",
  MEMBERS_MANAGE_OWNERS: "members.manage_owners",
  TEAMS_VIEW: "teams.view",
  TEAMS_MANAGE: "teams.manage",
  LLM_VIEW_MODELS: "llm.view_models",
  LLM_MANAGE: "llm.manage",
  BUDGETS_VIEW_ORG: "budgets.view_org",
  BUDGETS_MANAGE: "budgets.manage",
  SSO_MANAGE: "sso.manage",
  BOTS_MANAGE: "bots.manage",
  AUDIT_VIEW: "audit.view",
  WORKSPACES_MANAGE: "workspaces.manage",
} as const;
export type EditionPermission =
  (typeof EDITION_PERMISSIONS)[keyof typeof EDITION_PERMISSIONS];

/** `GET /capabilities`: present only when an edition gateway serves Canvas. */
export interface EditionCapabilities {
  edition: string;
  version: string;
  features: {
    teams: boolean;
    sso: boolean;
    budgets: boolean;
    sharing: boolean;
    bots: boolean;
  };
  auth: { password: boolean; sso_providers: unknown[] };
}

export interface EditionUser {
  id: string;
  email: string;
  display_name: string | null;
  is_instance_admin: boolean;
}

export interface EditionActiveOrg {
  id: string;
  name: string;
  /** `null` for an instance admin who is not a member of the org. */
  role: EditionOrgRole | null;
  permissions: EditionPermission[];
}

export interface EditionOrgSummary {
  id: string;
  name: string;
  role: EditionOrgRole;
}

/** `GET /me`: the signed-in person, their active org and their orgs. */
export interface EditionMe {
  user: EditionUser;
  active_org: EditionActiveOrg | null;
  orgs: EditionOrgSummary[];
}

export interface EditionMember {
  user_id: string;
  email: string;
  display_name: string | null;
  role: EditionOrgRole;
  status: EditionMemberStatus;
  managed_by_sso: boolean;
}

export interface EditionMembersPage {
  items: EditionMember[];
  next_cursor: string | null;
}

export interface EditionMemberPatch {
  role?: EditionOrgRole;
  status?: EditionMemberStatus;
}

export interface EditionInvitation {
  id: string;
  email: string;
  role: EditionOrgRole;
  invited_by: string | null;
  created_at: string;
  expires_at: string;
}

export interface EditionInvitationCreate {
  email: string;
  role: EditionOrgRole;
}

/** The create answer: the only time the gateway returns the invite URL. */
export interface EditionCreatedInvitation extends EditionInvitation {
  invite_url: string;
}

export interface EditionApiKey {
  id: string;
  name: string;
  /** The org the key is bound to; `null` for every org of the person. */
  org_id: string | null;
  created_at: string;
  expires_at: string | null;
  last_used_at: string | null;
}

export interface EditionApiKeyCreate {
  name: string;
  org_id: string | null;
}

/** The create answer: the only time the gateway returns the raw key. */
export interface EditionCreatedApiKey extends EditionApiKey {
  key: string;
}

export interface EditionList<T> {
  items: T[];
}
