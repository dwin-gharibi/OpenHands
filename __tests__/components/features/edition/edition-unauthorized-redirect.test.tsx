import { render } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import { server } from "#/mocks/node";
import { EditionUnauthorizedRedirect } from "#/components/features/edition/edition-unauthorized-redirect";

const ORIGINAL_LOCATION = window.location;

/** Puts the browser on `path` and returns the spy that observes navigation. */
function stubLocation(path: string) {
  const assign = vi.fn();
  const url = new URL(path, ORIGINAL_LOCATION.origin);
  Object.defineProperty(window, "location", {
    configurable: true,
    value: {
      ...ORIGINAL_LOCATION,
      href: url.href,
      pathname: url.pathname,
      search: url.search,
      hash: url.hash,
      assign,
    },
  });
  return assign;
}

const unauthorized = () =>
  HttpResponse.json({ detail: "Not authenticated" }, { status: 401 });

describe("EditionUnauthorizedRedirect", () => {
  afterEach(() => {
    Object.defineProperty(window, "location", {
      configurable: true,
      value: ORIGINAL_LOCATION,
    });
  });

  it.each([
    ["the edition API", "/api/edition/v1/me"],
    ["a workspace API", `${ORIGINAL_LOCATION.origin}/api/conversations/search`],
  ])(
    "sends the browser to sign in once, returning to the current page, on a 401 from %s",
    async (_api, url) => {
      // Arrange
      const assign = stubLocation("/settings/members?tab=pending#invites");
      server.use(
        http.get(
          `*${new URL(url, ORIGINAL_LOCATION.origin).pathname}`,
          unauthorized,
        ),
      );
      render(<EditionUnauthorizedRedirect />);

      // Act: several calls fail together when a session ends.
      await Promise.all([fetch(url), fetch(url)]);

      // Assert
      expect(assign).toHaveBeenCalledOnce();
      expect(assign).toHaveBeenCalledWith(
        "/login?returnTo=%2Fsettings%2Fmembers%3Ftab%3Dpending%23invites",
      );
    },
  );

  it("ignores a 401 from another origin and other failures", async () => {
    // Arrange
    const assign = stubLocation("/settings/api-keys");
    server.use(
      http.get("https://app.all-hands.dev/api/v1/users/me", unauthorized),
      http.get("*/api/edition/v1/orgs/:orgId/members", () =>
        HttpResponse.json(
          { detail: "Missing permission: members.view" },
          { status: 403 },
        ),
      ),
    );
    render(<EditionUnauthorizedRedirect />);

    // Act
    await fetch("https://app.all-hands.dev/api/v1/users/me");
    await fetch("/api/edition/v1/orgs/org-acme/members");

    // Assert
    expect(assign).not.toHaveBeenCalled();
  });

  it("stops listening once unmounted", async () => {
    // Arrange
    const assign = stubLocation("/settings/members");
    server.use(http.get("*/api/edition/v1/me", unauthorized));
    const { unmount } = render(<EditionUnauthorizedRedirect />);
    unmount();

    // Act
    await fetch("/api/edition/v1/me");

    // Assert
    expect(assign).not.toHaveBeenCalled();
  });
});
