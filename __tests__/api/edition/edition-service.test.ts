import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "#/mocks/node";
import EditionService, {
  EditionApiError,
} from "#/api/edition/edition-service.api";
import {
  MOCK_EDITION_CAPABILITIES,
  MOCK_EDITION_INVITATIONS,
  buildMockEditionMe,
} from "#/fixtures/edition";

const V1 = "*/api/edition/v1";

describe("EditionService", () => {
  describe("getCapabilities", () => {
    it("returns the gateway's capabilities", async () => {
      // Arrange
      server.use(
        http.get(`${V1}/capabilities`, () =>
          HttpResponse.json(MOCK_EDITION_CAPABILITIES),
        ),
      );

      // Act
      const capabilities = await EditionService.getCapabilities();

      // Assert
      expect(capabilities).toEqual(MOCK_EDITION_CAPABILITIES);
    });

    it.each([
      [
        "a non-2xx answer",
        () => HttpResponse.json({ detail: "Not Found" }, { status: 404 }),
      ],
      [
        "an HTML page served for every path",
        () => HttpResponse.html("<!doctype html><title>Canvas</title>"),
      ],
      ["JSON that is not a capabilities document", () => HttpResponse.json({})],
      ["a network error", () => HttpResponse.error()],
    ])("treats %s as not an edition", async (_case, resolver) => {
      // Arrange
      server.use(http.get(`${V1}/capabilities`, resolver));

      // Act
      const capabilities = await EditionService.getCapabilities();

      // Assert
      expect(capabilities).toBeNull();
    });
  });

  it("reads with the session cookie and the edition request header", async () => {
    // Arrange
    const me = buildMockEditionMe();
    let request: Request | undefined;
    server.use(
      http.get(`${V1}/me`, ({ request: received }) => {
        request = received;
        return HttpResponse.json(me);
      }),
    );

    // Act
    const result = await EditionService.getMe();

    // Assert
    expect(result).toEqual(me);
    expect(request?.credentials).toBe("same-origin");
    expect(request?.headers.get("X-Requested-With")).toBe("openhands-edition");
  });

  it("sends writes as JSON with the edition request header", async () => {
    // Arrange
    const created = {
      ...MOCK_EDITION_INVITATIONS[0],
      invite_url: "https://openhands.example.com/invite/raw-token",
    };
    let request: Request | undefined;
    let body: unknown;
    server.use(
      http.post(`${V1}/orgs/:orgId/invitations`, async ({ request: sent }) => {
        request = sent;
        body = await sent.json();
        return HttpResponse.json(created, { status: 201 });
      }),
    );

    // Act
    const result = await EditionService.createInvitation("org-acme", {
      email: created.email,
      role: "member",
    });

    // Assert
    expect(result).toEqual(created);
    expect(new URL(request!.url).pathname).toBe(
      "/api/edition/v1/orgs/org-acme/invitations",
    );
    expect(request?.headers.get("X-Requested-With")).toBe("openhands-edition");
    expect(request?.headers.get("Content-Type")).toContain("application/json");
    expect(body).toEqual({ email: created.email, role: "member" });
  });

  it("encodes ids in paths and passes the member page cursor", async () => {
    // Arrange
    let url: URL | undefined;
    server.use(
      http.get(`${V1}/orgs/:orgId/members`, ({ request }) => {
        url = new URL(request.url);
        return HttpResponse.json({ items: [], next_cursor: null });
      }),
    );

    // Act
    await EditionService.listMembers("org/1", { cursor: "a+b=" });

    // Assert
    expect(url?.pathname).toBe("/api/edition/v1/orgs/org%2F1/members");
    expect(url?.searchParams.get("cursor")).toBe("a+b=");
  });

  it("resolves an empty 204 answer", async () => {
    // Arrange
    let body: unknown;
    server.use(
      http.post(`${V1}/session/active-org`, async ({ request }) => {
        body = await request.json();
        return new HttpResponse(null, { status: 204 });
      }),
    );

    // Act
    const result = await EditionService.setActiveOrg("org-globex");

    // Assert
    expect(result).toBeUndefined();
    expect(body).toEqual({ org_id: "org-globex" });
  });

  it("rejects with the gateway's status and detail", async () => {
    // Arrange
    server.use(
      http.patch(`${V1}/orgs/:orgId/members/:userId`, () =>
        HttpResponse.json(
          { detail: "An organization must keep at least one active owner" },
          { status: 409 },
        ),
      ),
    );

    // Act
    const error = await EditionService.updateMember("org-acme", "user-owner", {
      role: "admin",
    }).catch((caught: unknown) => caught);

    // Assert
    expect(error).toBeInstanceOf(EditionApiError);
    expect(error).toMatchObject({
      status: 409,
      detail: "An organization must keep at least one active owner",
    });
  });
});
