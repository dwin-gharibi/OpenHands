import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { createRoutesStub } from "react-router";
import { afterEach, describe, expect, it } from "vitest";
import { server } from "#/mocks/node";
import EditionMembersScreen from "#/routes/edition-members";
import { I18nKey } from "#/i18n/declaration";
import type {
  EditionInvitation,
  EditionMember,
  EditionOrgRole,
} from "#/api/edition/edition.types";
import {
  MOCK_EDITION_CAPABILITIES,
  MOCK_EDITION_INVITATIONS,
  MOCK_EDITION_MEMBERS,
  buildMockEditionMe,
  setMockEditionGatewayFlag,
} from "#/fixtures/edition";

const V1 = "*/api/edition/v1";
const [OWNER, ADMIN, MEMBER] = MOCK_EDITION_MEMBERS;
const INVITE_URL = "https://openhands.example.com/invite/one-time-token";

/**
 * Plays the edition gateway (its page flag and API) for an active org that
 * lists `members`, seen by `viewer`.
 */
function serveEdition({
  viewer,
  role = viewer.role,
  members = MOCK_EDITION_MEMBERS,
  invitations = [],
}: {
  viewer: EditionMember;
  role?: EditionOrgRole;
  members?: EditionMember[];
  invitations?: EditionInvitation[];
}) {
  setMockEditionGatewayFlag(true);
  server.use(
    http.get(`${V1}/capabilities`, () =>
      HttpResponse.json(MOCK_EDITION_CAPABILITIES),
    ),
    http.get(`${V1}/me`, () =>
      HttpResponse.json(buildMockEditionMe({ member: viewer, role })),
    ),
    http.get(`${V1}/orgs/:orgId/members`, () =>
      HttpResponse.json({ items: members, next_cursor: null }),
    ),
    http.get(`${V1}/orgs/:orgId/invitations`, () =>
      HttpResponse.json({ items: invitations }),
    ),
  );
}

function renderMembersPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const RouterStub = createRoutesStub([
    {
      path: "/settings",
      Component: () => <div data-testid="settings-index" />,
    },
    { path: "/settings/members", Component: EditionMembersScreen },
  ]);
  render(
    <QueryClientProvider client={queryClient}>
      <RouterStub initialEntries={["/settings/members"]} />
    </QueryClientProvider>,
  );
  return { queryClient };
}

async function findRow(text: string) {
  const cell = await screen.findByText(text);
  return cell.closest("tr") as HTMLElement;
}

const optionValues = (select: HTMLElement) =>
  within(select)
    .getAllByRole("option")
    .map((option) => (option as HTMLOptionElement).value);

function storedEverywhere(queryClient: QueryClient) {
  const cached = queryClient
    .getQueryCache()
    .getAll()
    .map((query) => query.state.data);
  const stored = Object.keys(window.localStorage).map((key) =>
    window.localStorage.getItem(key),
  );
  return JSON.stringify([cached, stored]);
}

describe("Members page", () => {
  afterEach(() => {
    setMockEditionGatewayFlag(false);
  });

  it("lists the organization's members and gives a plain member no controls", async () => {
    // Arrange
    let invitationRequests = 0;
    serveEdition({ viewer: MEMBER });
    server.use(
      http.get(`${V1}/orgs/:orgId/invitations`, () => {
        invitationRequests += 1;
        return HttpResponse.json({ items: [] });
      }),
    );

    // Act
    renderMembersPage();

    // Assert
    const rows = await Promise.all(
      MOCK_EDITION_MEMBERS.map((member) => findRow(member.email)),
    );
    expect(within(rows[0]).getByText(I18nKey.EDITION$ROLE_OWNER)).toBeVisible();
    expect(within(rows[1]).getByText(I18nKey.EDITION$ROLE_ADMIN)).toBeVisible();
    expect(
      within(rows[2]).getByText(I18nKey.EDITION$ROLE_MEMBER),
    ).toBeVisible();
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: I18nKey.EDITION$INVITE }),
    ).not.toBeInTheDocument();
    expect(invitationRequests).toBe(0);
  });

  it("invites a person and shows the invite link only once", async () => {
    // Arrange
    let invitations: EditionInvitation[] = [];
    const sent: unknown[] = [];
    serveEdition({ viewer: ADMIN });
    server.use(
      http.get(`${V1}/orgs/:orgId/invitations`, () =>
        HttpResponse.json({ items: invitations }),
      ),
      http.post(`${V1}/orgs/:orgId/invitations`, async ({ request }) => {
        const body = (await request.json()) as {
          email: string;
          role: EditionOrgRole;
        };
        sent.push(body);
        const invitation = { ...MOCK_EDITION_INVITATIONS[0], ...body };
        invitations = [invitation];
        return HttpResponse.json(
          { ...invitation, invite_url: INVITE_URL },
          { status: 201 },
        );
      }),
    );
    const user = userEvent.setup();
    const { queryClient } = renderMembersPage();

    // Act
    await user.click(
      await screen.findByRole("button", { name: I18nKey.EDITION$INVITE }),
    );
    await user.type(
      screen.getByRole("textbox", { name: I18nKey.EDITION$EMAIL }),
      "casey@example.com",
    );
    await user.click(
      screen.getByRole("button", { name: I18nKey.EDITION$CREATE_INVITE_LINK }),
    );
    await screen.findByDisplayValue(INVITE_URL);
    await user.click(screen.getByRole("button", { name: I18nKey.BUTTON$COPY }));

    // Assert
    expect(sent).toEqual([{ email: "casey@example.com", role: "member" }]);
    expect(await navigator.clipboard.readText()).toBe(INVITE_URL);
    expect(await findRow("casey@example.com")).toBeInTheDocument();
    expect(storedEverywhere(queryClient)).not.toContain(INVITE_URL);

    await user.click(
      screen.getByRole("button", { name: I18nKey.EDITION$DONE }),
    );
    expect(screen.queryByDisplayValue(INVITE_URL)).not.toBeInTheDocument();
  });

  it("changes a member's role", async () => {
    // Arrange
    let members = MOCK_EDITION_MEMBERS;
    const patches: unknown[] = [];
    serveEdition({ viewer: ADMIN });
    server.use(
      http.get(`${V1}/orgs/:orgId/members`, () =>
        HttpResponse.json({ items: members, next_cursor: null }),
      ),
      http.patch(
        `${V1}/orgs/:orgId/members/:userId`,
        async ({ params, request }) => {
          const patch = (await request.json()) as Partial<EditionMember>;
          patches.push({ userId: params.userId, ...patch });
          members = members.map((member) =>
            member.user_id === params.userId ? { ...member, ...patch } : member,
          );
          return HttpResponse.json(
            members.find((member) => member.user_id === params.userId),
          );
        },
      ),
    );
    const user = userEvent.setup();
    renderMembersPage();
    const roleSelect = within(await findRow(MEMBER.email)).getByRole(
      "combobox",
    );

    // Act
    await user.selectOptions(roleSelect, "admin");

    // Assert
    await waitFor(() => expect(patches).toHaveLength(1));
    expect(patches).toEqual([{ userId: MEMBER.user_id, role: "admin" }]);
    await waitFor(() =>
      expect(
        within(screen.getByText(MEMBER.email).closest("tr")!).getByRole(
          "combobox",
        ),
      ).toHaveValue("admin"),
    );
  });

  it("explains that the organization's last owner cannot step down", async () => {
    // Arrange
    serveEdition({ viewer: OWNER });
    server.use(
      http.patch(`${V1}/orgs/:orgId/members/:userId`, () =>
        HttpResponse.json(
          { detail: "An organization must keep at least one active owner" },
          { status: 409 },
        ),
      ),
    );
    const user = userEvent.setup();
    renderMembersPage();
    const roleSelect = within(await findRow(OWNER.email)).getByRole("combobox");

    // Act
    await user.selectOptions(roleSelect, "admin");

    // Assert
    expect(await screen.findByRole("alert")).toHaveTextContent(
      I18nKey.EDITION$ERROR_LAST_OWNER,
    );
    expect(roleSelect).toHaveValue("owner");
  });

  it("offers admins no control over owners", async () => {
    // Arrange
    const ownerInvitation = {
      ...MOCK_EDITION_INVITATIONS[0],
      id: "inv-owner",
      email: "new-owner@example.com",
      role: "owner" as const,
    };
    serveEdition({
      viewer: ADMIN,
      invitations: [MOCK_EDITION_INVITATIONS[0], ownerInvitation],
    });
    const user = userEvent.setup();
    renderMembersPage();

    // Act
    const ownerRow = await findRow(OWNER.email);
    await user.click(
      screen.getByRole("button", { name: I18nKey.EDITION$INVITE }),
    );

    // Assert
    expect(within(ownerRow).queryByRole("combobox")).not.toBeInTheDocument();
    expect(within(ownerRow).queryByRole("button")).not.toBeInTheDocument();
    expect(
      optionValues(within(await findRow(MEMBER.email)).getByRole("combobox")),
    ).toEqual(["admin", "member"]);
    expect(
      optionValues(
        screen.getByRole("combobox", { name: I18nKey.EDITION$ROLE }),
      ),
    ).toEqual(["admin", "member"]);
    expect(
      within(await findRow(ownerInvitation.email)).queryByRole("button"),
    ).not.toBeInTheDocument();
    expect(
      within(await findRow(MOCK_EDITION_INVITATIONS[0].email)).getByRole(
        "button",
      ),
    ).toBeInTheDocument();
  });

  it("suspends a member and offers to reactivate them", async () => {
    // Arrange
    let members = MOCK_EDITION_MEMBERS;
    const patches: unknown[] = [];
    serveEdition({ viewer: ADMIN });
    server.use(
      http.get(`${V1}/orgs/:orgId/members`, () =>
        HttpResponse.json({ items: members, next_cursor: null }),
      ),
      http.patch(
        `${V1}/orgs/:orgId/members/:userId`,
        async ({ params, request }) => {
          const patch = (await request.json()) as Partial<EditionMember>;
          patches.push(patch);
          members = members.map((member) =>
            member.user_id === params.userId ? { ...member, ...patch } : member,
          );
          return HttpResponse.json(
            members.find((member) => member.user_id === params.userId),
          );
        },
      ),
    );
    const user = userEvent.setup();
    renderMembersPage();

    // Act
    await user.click(
      within(await findRow(MEMBER.email)).getByRole("button", {
        name: I18nKey.EDITION$SUSPEND_MEMBER,
      }),
    );

    // Assert
    await waitFor(() => expect(patches).toEqual([{ status: "suspended" }]));
    const row = await findRow(MEMBER.email);
    expect(
      await within(row).findByRole("button", {
        name: I18nKey.EDITION$REACTIVATE_MEMBER,
      }),
    ).toBeInTheDocument();
    expect(
      within(row).getByText(I18nKey.EDITION$STATUS_SUSPENDED),
    ).toBeVisible();
  });

  it("removes a member once confirmed", async () => {
    // Arrange
    let members = MOCK_EDITION_MEMBERS;
    const removed: unknown[] = [];
    serveEdition({ viewer: ADMIN });
    server.use(
      http.get(`${V1}/orgs/:orgId/members`, () =>
        HttpResponse.json({ items: members, next_cursor: null }),
      ),
      http.delete(`${V1}/orgs/:orgId/members/:userId`, ({ params }) => {
        removed.push(params.userId);
        members = members.filter((member) => member.user_id !== params.userId);
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const user = userEvent.setup();
    renderMembersPage();
    await user.click(
      within(await findRow(MEMBER.email)).getByRole("button", {
        name: I18nKey.EDITION$REMOVE_MEMBER,
      }),
    );

    // Act
    await user.click(
      within(screen.getByTestId("confirmation-modal")).getByRole("button", {
        name: I18nKey.COMMON$REMOVE,
      }),
    );

    // Assert
    await waitFor(() =>
      expect(screen.queryByText(MEMBER.email)).not.toBeInTheDocument(),
    );
    expect(removed).toEqual([MEMBER.user_id]);
  });

  it("revokes a pending invitation once confirmed", async () => {
    // Arrange
    let invitations = MOCK_EDITION_INVITATIONS;
    const revoked: unknown[] = [];
    serveEdition({ viewer: ADMIN });
    server.use(
      http.get(`${V1}/orgs/:orgId/invitations`, () =>
        HttpResponse.json({ items: invitations }),
      ),
      http.delete(
        `${V1}/orgs/:orgId/invitations/:invitationId`,
        ({ params }) => {
          revoked.push(params.invitationId);
          invitations = [];
          return new HttpResponse(null, { status: 204 });
        },
      ),
    );
    const user = userEvent.setup();
    renderMembersPage();
    const invitation = MOCK_EDITION_INVITATIONS[0];
    await user.click(
      within(await findRow(invitation.email)).getByRole("button", {
        name: I18nKey.EDITION$REVOKE_INVITATION,
      }),
    );

    // Act
    await user.click(
      within(screen.getByTestId("confirmation-modal")).getByRole("button", {
        name: I18nKey.EDITION$REVOKE,
      }),
    );

    // Assert
    await waitFor(() =>
      expect(screen.queryByText(invitation.email)).not.toBeInTheDocument(),
    );
    expect(revoked).toEqual([invitation.id]);
  });

  it("loads the next page of members on request", async () => {
    // Arrange
    const cursors: (string | null)[] = [];
    serveEdition({ viewer: MEMBER });
    server.use(
      http.get(`${V1}/orgs/:orgId/members`, ({ request }) => {
        const cursor = new URL(request.url).searchParams.get("cursor");
        cursors.push(cursor);
        return HttpResponse.json(
          cursor
            ? { items: [MEMBER], next_cursor: null }
            : { items: [OWNER, ADMIN], next_cursor: "page-2" },
        );
      }),
    );
    const user = userEvent.setup();
    renderMembersPage();
    await findRow(OWNER.email);

    // Act
    await user.click(
      screen.getByRole("button", { name: I18nKey.EDITION$LOAD_MORE }),
    );

    // Assert
    expect(await findRow(MEMBER.email)).toBeInTheDocument();
    expect(cursors).toEqual([null, "page-2"]);
    expect(
      screen.queryByRole("button", { name: I18nKey.EDITION$LOAD_MORE }),
    ).not.toBeInTheDocument();
  });

  it("returns to Settings when Canvas is not served by an edition gateway", async () => {
    // Arrange: no gateway injected its flag into the page.

    // Act
    renderMembersPage();

    // Assert
    expect(await screen.findByTestId("settings-index")).toBeInTheDocument();
  });
});
