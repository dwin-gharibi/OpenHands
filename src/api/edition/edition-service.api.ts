import type {
  EditionApiKey,
  EditionApiKeyCreate,
  EditionCapabilities,
  EditionCreatedApiKey,
  EditionCreatedInvitation,
  EditionInvitation,
  EditionInvitationCreate,
  EditionList,
  EditionMe,
  EditionMember,
  EditionMemberPatch,
  EditionMembersPage,
} from "./edition.types";

/**
 * The edition gateway's admin API. The gateway serves Canvas, so this is
 * always the page's own origin; these calls never go to an Agent Server.
 */
export const EDITION_API_PREFIX = "/api/edition/v1";

/**
 * Sent on every edition call. With the browser's `Origin`, it is what the
 * gateway's CSRF check requires of a cookie-authenticated write.
 */
const EDITION_REQUESTED_WITH = "openhands-edition";

// Window-global flag the edition gateway injects into index.html; read only by
// `isServedByEditionGateway()`. The MSW mock and tests set the literal.
const EDITION_WINDOW_KEY = "__AGENT_CANVAS_EDITION__";

/**
 * Whether an edition gateway serves this page. Without its injected flag,
 * Canvas never calls the edition API.
 */
export function isServedByEditionGateway(): boolean {
  return (
    typeof window !== "undefined" &&
    (window as unknown as Record<string, unknown>)[EDITION_WINDOW_KEY] === true
  );
}

/** A non-2xx answer from the edition API, with the gateway's `detail`. */
export class EditionApiError extends Error {
  readonly status: number;

  readonly detail: string | null;

  constructor(status: number, detail: string | null) {
    super(detail ?? `Edition API request failed with status ${status}`);
    this.name = "EditionApiError";
    this.status = status;
    this.detail = detail;
  }
}

export const isEditionApiError = (error: unknown): error is EditionApiError =>
  error instanceof EditionApiError;

const EDITION_QUERY_MAX_RETRIES = 2;

/**
 * Query retry policy: retry a dropped connection or a 5xx a couple of times;
 * never a 4xx, which the gateway will answer the same way again (a 401 ends
 * the session, see `EditionUnauthorizedRedirect`).
 */
export const shouldRetryEditionRequest = (
  failureCount: number,
  error: unknown,
): boolean =>
  failureCount < EDITION_QUERY_MAX_RETRIES &&
  !(isEditionApiError(error) && error.status < 500);

type Method = "GET" | "POST" | "PATCH" | "DELETE";

/** FastAPI errors carry `{"detail": "..."}`; anything else has no detail. */
async function readDetail(response: Response): Promise<string | null> {
  try {
    const body: unknown = await response.json();
    if (
      typeof body === "object" &&
      body !== null &&
      "detail" in body &&
      typeof body.detail === "string"
    ) {
      return body.detail;
    }
  } catch {
    // Not JSON: an HTML error page from a proxy, for example.
  }
  return null;
}

async function request<T>(
  method: Method,
  path: string,
  body?: unknown,
): Promise<T> {
  const headers: Record<string, string> = {
    "X-Requested-With": EDITION_REQUESTED_WITH,
  };
  if (body !== undefined) headers["Content-Type"] = "application/json";

  const response = await fetch(`${EDITION_API_PREFIX}${path}`, {
    method,
    credentials: "same-origin",
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    throw new EditionApiError(response.status, await readDetail(response));
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

const segment = (id: string) => encodeURIComponent(id);
const orgPath = (orgId: string) => `/orgs/${segment(orgId)}`;

function isEditionCapabilities(value: unknown): value is EditionCapabilities {
  return (
    typeof value === "object" &&
    value !== null &&
    "edition" in value &&
    typeof value.edition === "string"
  );
}

const EditionService = {
  /**
   * The gateway's capabilities, or `null` when no edition gateway serves
   * Canvas: any non-2xx answer, a non-JSON body (a server that answers every
   * path with index.html) or a failed request.
   */
  async getCapabilities(): Promise<EditionCapabilities | null> {
    try {
      const capabilities = await request<unknown>("GET", "/capabilities");
      return isEditionCapabilities(capabilities) ? capabilities : null;
    } catch {
      return null;
    }
  },

  getMe: () => request<EditionMe>("GET", "/me"),

  setActiveOrg: (orgId: string) =>
    request<void>("POST", "/session/active-org", { org_id: orgId }),

  listMembers(orgId: string, { cursor }: { cursor?: string } = {}) {
    const query = cursor ? `?${new URLSearchParams({ cursor })}` : "";
    return request<EditionMembersPage>(
      "GET",
      `${orgPath(orgId)}/members${query}`,
    );
  },

  updateMember: (orgId: string, userId: string, patch: EditionMemberPatch) =>
    request<EditionMember>(
      "PATCH",
      `${orgPath(orgId)}/members/${segment(userId)}`,
      patch,
    ),

  removeMember: (orgId: string, userId: string) =>
    request<void>("DELETE", `${orgPath(orgId)}/members/${segment(userId)}`),

  listInvitations: (orgId: string) =>
    request<EditionList<EditionInvitation>>(
      "GET",
      `${orgPath(orgId)}/invitations`,
    ),

  createInvitation: (orgId: string, invitation: EditionInvitationCreate) =>
    request<EditionCreatedInvitation>(
      "POST",
      `${orgPath(orgId)}/invitations`,
      invitation,
    ),

  revokeInvitation: (orgId: string, invitationId: string) =>
    request<void>(
      "DELETE",
      `${orgPath(orgId)}/invitations/${segment(invitationId)}`,
    ),

  listApiKeys: () => request<EditionList<EditionApiKey>>("GET", "/api-keys"),

  createApiKey: (apiKey: EditionApiKeyCreate) =>
    request<EditionCreatedApiKey>("POST", "/api-keys", apiKey),

  revokeApiKey: (keyId: string) =>
    request<void>("DELETE", `/api-keys/${segment(keyId)}`),
};

export default EditionService;
