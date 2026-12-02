import type {
  EditionApiKey,
  EditionCapabilities,
  EditionInvitation,
  EditionMe,
  EditionMember,
  EditionOrgRole,
  EditionPermission,
} from "#/api/edition/edition.types";

/**
 * Sets or clears the page flag an edition gateway injects into index.html
 * (`window.__AGENT_CANVAS_EDITION__ = true`), as the gateway would.
 */
export function setMockEditionGatewayFlag(served: boolean): void {
  const page = window as unknown as Record<string, unknown>;
  if (served) page.__AGENT_CANVAS_EDITION__ = true;
  else delete page.__AGENT_CANVAS_EDITION__;
}

/** What an edition gateway answers at `GET /api/edition/v1/capabilities`. */
export const MOCK_EDITION_CAPABILITIES: EditionCapabilities = {
  edition: "multi-user",
  version: "0.1.0",
  features: {
    teams: false,
    sso: false,
    budgets: false,
    sharing: false,
    bots: false,
  },
  auth: { password: true, sso_providers: [] },
};

/** Each org role's permissions, sorted as `GET /me` reports them. */
export const MOCK_EDITION_ROLE_PERMISSIONS: Record<
  EditionOrgRole,
  EditionPermission[]
> = {
  owner: [
    "audit.view",
    "bots.manage",
    "budgets.manage",
    "budgets.view_org",
    "llm.manage",
    "llm.view_models",
    "members.manage",
    "members.manage_owners",
    "members.view",
    "org.delete",
    "org.edit",
    "org.view",
    "sso.manage",
    "teams.manage",
    "teams.view",
    "workspaces.manage",
  ],
  admin: [
    "audit.view",
    "bots.manage",
    "budgets.manage",
    "budgets.view_org",
    "llm.manage",
    "llm.view_models",
    "members.manage",
    "members.view",
    "org.edit",
    "org.view",
    "teams.manage",
    "teams.view",
    "workspaces.manage",
  ],
  member: ["llm.view_models", "members.view", "org.view", "teams.view"],
};

export const MOCK_EDITION_ORGS = [
  { id: "org-acme", name: "Acme" },
  { id: "org-globex", name: "Globex" },
] as const;

export const MOCK_EDITION_MEMBERS: EditionMember[] = [
  {
    user_id: "user-owner",
    email: "alex@example.com",
    display_name: "Alex Rivera",
    role: "owner",
    status: "active",
    managed_by_sso: false,
  },
  {
    user_id: "user-admin",
    email: "sam@example.com",
    display_name: null,
    role: "admin",
    status: "active",
    managed_by_sso: false,
  },
  {
    user_id: "user-member",
    email: "jordan@example.com",
    display_name: "Jordan Lee",
    role: "member",
    status: "active",
    managed_by_sso: false,
  },
];

export const MOCK_EDITION_INVITATIONS: EditionInvitation[] = [
  {
    id: "inv-1",
    email: "casey@example.com",
    role: "member",
    invited_by: "user-owner",
    created_at: "2026-11-30T09:00:00Z",
    expires_at: "2026-12-07T09:00:00Z",
  },
];

export const MOCK_EDITION_API_KEYS: EditionApiKey[] = [
  {
    id: "key-1",
    name: "laptop",
    org_id: null,
    created_at: "2026-11-28T10:00:00Z",
    expires_at: null,
    last_used_at: "2026-11-30T16:20:00Z",
  },
];

/**
 * A `GET /me` answer for the person `member` signed in to `activeOrgId` with
 * `role`. `orgs` lists every org they belong to; the active one comes first.
 */
export function buildMockEditionMe({
  member = MOCK_EDITION_MEMBERS[0],
  role = member.role,
  orgs = [MOCK_EDITION_ORGS[0]],
}: {
  member?: EditionMember;
  role?: EditionOrgRole;
  orgs?: ReadonlyArray<{ id: string; name: string }>;
} = {}): EditionMe {
  const [activeOrg] = orgs;
  return {
    user: {
      id: member.user_id,
      email: member.email,
      display_name: member.display_name,
      is_instance_admin: false,
    },
    active_org: {
      id: activeOrg.id,
      name: activeOrg.name,
      role,
      permissions: MOCK_EDITION_ROLE_PERMISSIONS[role],
    },
    orgs: orgs.map((org) => ({ id: org.id, name: org.name, role })),
  };
}
