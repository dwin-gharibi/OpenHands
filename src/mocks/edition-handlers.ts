import { http, HttpResponse } from "msw";
import { EDITION_API_PREFIX } from "#/api/edition/edition-service.api";
import type {
  EditionApiKey,
  EditionApiKeyCreate,
  EditionInvitation,
  EditionInvitationCreate,
  EditionMember,
  EditionMemberPatch,
} from "#/api/edition/edition.types";
import {
  MOCK_EDITION_API_KEYS,
  MOCK_EDITION_CAPABILITIES,
  MOCK_EDITION_INVITATIONS,
  MOCK_EDITION_MEMBERS,
  MOCK_EDITION_ORGS,
  buildMockEditionMe,
  setMockEditionGatewayFlag,
} from "#/fixtures/edition";
import { randomUUID } from "#/utils/random-uuid";

/**
 * MSW handlers for the edition gateway's admin API, played as a gateway where
 * you own two organizations. State lives in memory and resets on reload.
 *
 * Canvas calls this API only on a page that carries the gateway's flag, so
 * mock mode and tests see the normal Canvas by default. To try the edition
 * screens in `npm run dev:mock`, set this localStorage key to "true" and
 * reload: `applyMockEditionOptIn` then sets the flag the gateway would inject.
 */
const MOCK_EDITION_ENABLED_STORAGE_KEY = "openhands-mock-edition";
/** The active org survives the reload that follows a switch. */
const MOCK_EDITION_ACTIVE_ORG_STORAGE_KEY = "openhands-mock-edition-active-org";

const V1 = `*${EDITION_API_PREFIX}`;
const INVITATION_TTL_MS = 7 * 24 * 60 * 60 * 1000;
const [MOCK_SIGNED_IN_MEMBER] = MOCK_EDITION_MEMBERS;

function readStorage(key: string): string | null {
  try {
    return globalThis.localStorage?.getItem(key) ?? null;
  } catch {
    return null;
  }
}

/**
 * Mock mode only, before the app renders: when the developer opted in, flag
 * the page as an edition gateway would.
 */
export function applyMockEditionOptIn(): void {
  if (readStorage(MOCK_EDITION_ENABLED_STORAGE_KEY) === "true") {
    setMockEditionGatewayFlag(true);
  }
}

function activeOrgId(): string {
  const stored = readStorage(MOCK_EDITION_ACTIVE_ORG_STORAGE_KEY);
  return MOCK_EDITION_ORGS.some((org) => org.id === stored)
    ? (stored as string)
    : MOCK_EDITION_ORGS[0].id;
}

// Per org: both orgs start with the same people; only the first has an
// open invitation.
const members: Record<string, EditionMember[]> = Object.fromEntries(
  MOCK_EDITION_ORGS.map((org) => [org.id, [...MOCK_EDITION_MEMBERS]]),
);
const invitations: Record<string, EditionInvitation[]> = Object.fromEntries(
  MOCK_EDITION_ORGS.map((org, index) => [
    org.id,
    index === 0 ? [...MOCK_EDITION_INVITATIONS] : [],
  ]),
);
let apiKeys: EditionApiKey[] = [...MOCK_EDITION_API_KEYS];

const detail = (status: number, message: string) =>
  HttpResponse.json({ detail: message }, { status });

const noContent = () => new HttpResponse(null, { status: 204 });

/** The org would be left without an active owner. */
function losesLastOwner(orgMembers: EditionMember[], next: EditionMember) {
  const isActiveOwner = (member: EditionMember) =>
    member.role === "owner" && member.status === "active";
  return (
    orgMembers.some(isActiveOwner) &&
    !orgMembers
      .map((member) => (member.user_id === next.user_id ? next : member))
      .some(isActiveOwner)
  );
}

export const EDITION_HANDLERS = [
  http.get(`${V1}/capabilities`, () =>
    HttpResponse.json(MOCK_EDITION_CAPABILITIES),
  ),

  http.get(`${V1}/me`, () => {
    const active = activeOrgId();
    return HttpResponse.json(
      buildMockEditionMe({
        orgs: [
          ...MOCK_EDITION_ORGS.filter((org) => org.id === active),
          ...MOCK_EDITION_ORGS.filter((org) => org.id !== active),
        ],
      }),
    );
  }),

  http.post(`${V1}/session/active-org`, async ({ request }) => {
    const { org_id: orgId } = (await request.json()) as { org_id: string };
    if (!MOCK_EDITION_ORGS.some((org) => org.id === orgId)) {
      return detail(403, "Not a member of this organization");
    }
    try {
      globalThis.localStorage?.setItem(
        MOCK_EDITION_ACTIVE_ORG_STORAGE_KEY,
        orgId,
      );
    } catch {
      // Without storage the switch lasts until the reload.
    }
    return noContent();
  }),

  http.get(`${V1}/orgs/:orgId/members`, ({ params }) =>
    HttpResponse.json({
      items: members[String(params.orgId)] ?? [],
      next_cursor: null,
    }),
  ),

  http.patch(
    `${V1}/orgs/:orgId/members/:userId`,
    async ({ params, request }) => {
      const orgMembers = members[String(params.orgId)] ?? [];
      const member = orgMembers.find(
        (candidate) => candidate.user_id === params.userId,
      );
      if (!member) return detail(404, "Member not found");
      const next = {
        ...member,
        ...((await request.json()) as EditionMemberPatch),
      };
      if (losesLastOwner(orgMembers, next)) {
        return detail(
          409,
          "An organization must keep at least one active owner",
        );
      }
      members[String(params.orgId)] = orgMembers.map((candidate) =>
        candidate.user_id === next.user_id ? next : candidate,
      );
      return HttpResponse.json(next);
    },
  ),

  http.delete(`${V1}/orgs/:orgId/members/:userId`, ({ params }) => {
    const orgMembers = members[String(params.orgId)] ?? [];
    const member = orgMembers.find(
      (candidate) => candidate.user_id === params.userId,
    );
    if (!member) return detail(404, "Member not found");
    if (losesLastOwner(orgMembers, { ...member, status: "suspended" })) {
      return detail(409, "An organization must keep at least one active owner");
    }
    members[String(params.orgId)] = orgMembers.filter(
      (candidate) => candidate !== member,
    );
    return noContent();
  }),

  http.get(`${V1}/orgs/:orgId/invitations`, ({ params }) =>
    HttpResponse.json({ items: invitations[String(params.orgId)] ?? [] }),
  ),

  http.post(`${V1}/orgs/:orgId/invitations`, async ({ params, request }) => {
    const orgId = String(params.orgId);
    const body = (await request.json()) as EditionInvitationCreate;
    const email = body.email.trim().toLowerCase();
    if (!email.includes("@")) return detail(422, "Invalid email");
    if (
      (members[orgId] ?? []).some(
        (member) => member.email === email && member.status === "active",
      )
    ) {
      return detail(409, "Already a member");
    }
    const now = Date.now();
    const invitation: EditionInvitation = {
      id: `inv-${randomUUID()}`,
      email,
      role: body.role,
      invited_by: MOCK_SIGNED_IN_MEMBER.user_id,
      created_at: new Date(now).toISOString(),
      expires_at: new Date(now + INVITATION_TTL_MS).toISOString(),
    };
    // Inviting the same email again replaces the open invitation.
    invitations[orgId] = [
      ...(invitations[orgId] ?? []).filter((open) => open.email !== email),
      invitation,
    ];
    const inviteUrl = `${new URL(request.url).origin}/invite/mock-${randomUUID()}`;
    return HttpResponse.json(
      { ...invitation, invite_url: inviteUrl },
      { status: 201 },
    );
  }),

  http.delete(`${V1}/orgs/:orgId/invitations/:invitationId`, ({ params }) => {
    const orgId = String(params.orgId);
    invitations[orgId] = (invitations[orgId] ?? []).filter(
      (invitation) => invitation.id !== params.invitationId,
    );
    return noContent();
  }),

  http.get(`${V1}/api-keys`, () => HttpResponse.json({ items: apiKeys })),

  http.post(`${V1}/api-keys`, async ({ request }) => {
    const body = (await request.json()) as EditionApiKeyCreate;
    const apiKey: EditionApiKey = {
      id: `key-${randomUUID()}`,
      name: body.name.trim(),
      org_id: body.org_id,
      created_at: new Date().toISOString(),
      expires_at: null,
      last_used_at: null,
    };
    apiKeys = [...apiKeys, apiKey];
    return HttpResponse.json(
      { ...apiKey, key: `ohk_mock_${randomUUID()}` },
      { status: 201 },
    );
  }),

  http.delete(`${V1}/api-keys/:keyId`, ({ params }) => {
    apiKeys = apiKeys.filter((apiKey) => apiKey.id !== params.keyId);
    return noContent();
  }),
];
