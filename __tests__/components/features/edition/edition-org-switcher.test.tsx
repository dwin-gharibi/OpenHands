import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import { server } from "#/mocks/node";
import { EditionOrgSwitcher } from "#/components/features/edition/edition-org-switcher";
import { EDITION_QUERY_KEYS } from "#/hooks/query/query-keys";
import { I18nKey } from "#/i18n/declaration";
import type { EditionMe } from "#/api/edition/edition.types";
import {
  MOCK_EDITION_CAPABILITIES,
  MOCK_EDITION_ORGS,
  buildMockEditionMe,
} from "#/fixtures/edition";

const V1 = "*/api/edition/v1";
const ORIGINAL_LOCATION = window.location;

function stubLocationAssign() {
  const assign = vi.fn();
  Object.defineProperty(window, "location", {
    configurable: true,
    value: { ...ORIGINAL_LOCATION, assign },
  });
  return assign;
}

function serveEdition(me: EditionMe) {
  server.use(
    http.get(`${V1}/capabilities`, () =>
      HttpResponse.json(MOCK_EDITION_CAPABILITIES),
    ),
    http.get(`${V1}/me`, () => HttpResponse.json(me)),
  );
}

function renderSwitcher(
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  }),
) {
  return render(
    <QueryClientProvider client={queryClient}>
      <EditionOrgSwitcher />
    </QueryClientProvider>,
  );
}

describe("EditionOrgSwitcher", () => {
  afterEach(() => {
    Object.defineProperty(window, "location", {
      configurable: true,
      value: ORIGINAL_LOCATION,
    });
  });

  it("switches the session to the chosen organization, then reloads Canvas at /", async () => {
    // Arrange
    const events: string[] = [];
    const switchedTo: unknown[] = [];
    const assign = stubLocationAssign();
    assign.mockImplementation((url: string) => events.push(`navigate ${url}`));
    serveEdition(buildMockEditionMe({ orgs: MOCK_EDITION_ORGS }));
    server.use(
      http.post(`${V1}/session/active-org`, async ({ request }) => {
        switchedTo.push(await request.json());
        events.push("switch");
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const user = userEvent.setup();
    renderSwitcher();
    const picker = await screen.findByRole("combobox", {
      name: I18nKey.EDITION$ORGANIZATION,
    });

    // Act
    await user.selectOptions(picker, MOCK_EDITION_ORGS[1].id);

    // Assert
    await waitFor(() => expect(events).toEqual(["switch", "navigate /"]));
    expect(switchedTo).toEqual([{ org_id: MOCK_EDITION_ORGS[1].id }]);
  });

  it("names the organization without a picker when the person has only one", async () => {
    // Arrange
    serveEdition(buildMockEditionMe({ orgs: [MOCK_EDITION_ORGS[0]] }));

    // Act
    renderSwitcher();

    // Assert
    expect(
      await screen.findByText(MOCK_EDITION_ORGS[0].name),
    ).toBeInTheDocument();
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
  });

  it("stays on the page and says so when the switch is refused", async () => {
    // Arrange
    const assign = stubLocationAssign();
    serveEdition(buildMockEditionMe({ orgs: MOCK_EDITION_ORGS }));
    server.use(
      http.post(`${V1}/session/active-org`, () =>
        HttpResponse.json(
          { detail: "Not a member of this organization" },
          { status: 403 },
        ),
      ),
    );
    const user = userEvent.setup();
    renderSwitcher();
    const picker = await screen.findByRole("combobox", {
      name: I18nKey.EDITION$ORGANIZATION,
    });

    // Act
    await user.selectOptions(picker, MOCK_EDITION_ORGS[1].id);

    // Assert
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(picker).toHaveValue(MOCK_EDITION_ORGS[0].id);
    expect(assign).not.toHaveBeenCalled();
  });

  it("renders nothing and never asks for the person outside an edition", async () => {
    // Arrange
    let meRequests = 0;
    server.use(
      http.get(`${V1}/capabilities`, () =>
        HttpResponse.json({ detail: "Not Found" }, { status: 404 }),
      ),
      http.get(`${V1}/me`, () => {
        meRequests += 1;
        return HttpResponse.json(buildMockEditionMe());
      }),
    );
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });

    // Act
    const { container } = renderSwitcher(queryClient);
    await waitFor(() =>
      expect(
        queryClient.getQueryState(EDITION_QUERY_KEYS.capabilities)?.status,
      ).toBe("success"),
    );
    await act(async () => {});

    // Assert
    expect(container).toBeEmptyDOMElement();
    expect(meRequests).toBe(0);
  });
});
