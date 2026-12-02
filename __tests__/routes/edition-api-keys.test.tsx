import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { createRoutesStub } from "react-router";
import { afterEach, describe, expect, it } from "vitest";
import { server } from "#/mocks/node";
import EditionApiKeysScreen from "#/routes/edition-api-keys";
import { I18nKey } from "#/i18n/declaration";
import type { EditionApiKey } from "#/api/edition/edition.types";
import {
  MOCK_EDITION_API_KEYS,
  MOCK_EDITION_CAPABILITIES,
  MOCK_EDITION_ORGS,
  buildMockEditionMe,
  setMockEditionGatewayFlag,
} from "#/fixtures/edition";

const V1 = "*/api/edition/v1";
const RAW_KEY = "ohk_one-time-secret";

/** Plays the edition gateway (its page flag and API) with `keys`. */
function serveEdition(keys: () => EditionApiKey[]) {
  setMockEditionGatewayFlag(true);
  server.use(
    http.get(`${V1}/capabilities`, () =>
      HttpResponse.json(MOCK_EDITION_CAPABILITIES),
    ),
    http.get(`${V1}/me`, () =>
      HttpResponse.json(buildMockEditionMe({ orgs: MOCK_EDITION_ORGS })),
    ),
    http.get(`${V1}/api-keys`, () => HttpResponse.json({ items: keys() })),
  );
}

function renderApiKeysPage() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const RouterStub = createRoutesStub([
    {
      path: "/settings",
      Component: () => <div data-testid="settings-index" />,
    },
    { path: "/settings/api-keys", Component: EditionApiKeysScreen },
  ]);
  render(
    <QueryClientProvider client={queryClient}>
      <RouterStub initialEntries={["/settings/api-keys"]} />
    </QueryClientProvider>,
  );
  return { queryClient };
}

async function findRow(text: string) {
  const cell = await screen.findByText(text);
  return cell.closest("tr") as HTMLElement;
}

describe("API keys page", () => {
  afterEach(() => {
    setMockEditionGatewayFlag(false);
  });

  it("creates a key for one organization and shows it only once", async () => {
    // Arrange
    let keys = MOCK_EDITION_API_KEYS;
    const sent: unknown[] = [];
    serveEdition(() => keys);
    server.use(
      http.post(`${V1}/api-keys`, async ({ request }) => {
        const body = (await request.json()) as {
          name: string;
          org_id: string | null;
        };
        sent.push(body);
        const created: EditionApiKey = {
          id: "key-2",
          name: body.name,
          org_id: body.org_id,
          created_at: "2026-12-01T12:00:00Z",
          expires_at: null,
          last_used_at: null,
        };
        keys = [...keys, created];
        return HttpResponse.json({ ...created, key: RAW_KEY }, { status: 201 });
      }),
    );
    const user = userEvent.setup();
    const { queryClient } = renderApiKeysPage();
    await findRow(MOCK_EDITION_API_KEYS[0].name);

    // Act
    await user.click(
      screen.getByRole("button", { name: I18nKey.EDITION$CREATE_API_KEY }),
    );
    await user.type(
      screen.getByRole("textbox", { name: I18nKey.SETTINGS$NAME }),
      "ci",
    );
    await user.selectOptions(
      screen.getByRole("combobox", { name: I18nKey.EDITION$ORGANIZATION }),
      MOCK_EDITION_ORGS[1].id,
    );
    await user.click(
      screen.getByRole("button", { name: I18nKey.EDITION$CREATE }),
    );
    await screen.findByDisplayValue(RAW_KEY);
    await user.click(screen.getByRole("button", { name: I18nKey.BUTTON$COPY }));

    // Assert
    expect(sent).toEqual([{ name: "ci", org_id: MOCK_EDITION_ORGS[1].id }]);
    expect(await navigator.clipboard.readText()).toBe(RAW_KEY);
    const newRow = await findRow("ci");
    expect(within(newRow).getByText(MOCK_EDITION_ORGS[1].name)).toBeVisible();
    const cachedAndStored = JSON.stringify([
      queryClient
        .getQueryCache()
        .getAll()
        .map((query) => query.state.data),
      Object.keys(window.localStorage).map((key) =>
        window.localStorage.getItem(key),
      ),
    ]);
    expect(cachedAndStored).not.toContain(RAW_KEY);

    await user.click(
      screen.getByRole("button", { name: I18nKey.EDITION$DONE }),
    );
    expect(screen.queryByDisplayValue(RAW_KEY)).not.toBeInTheDocument();
  });

  it("revokes a key once confirmed", async () => {
    // Arrange
    let keys = MOCK_EDITION_API_KEYS;
    const revoked: unknown[] = [];
    serveEdition(() => keys);
    server.use(
      http.delete(`${V1}/api-keys/:keyId`, ({ params }) => {
        revoked.push(params.keyId);
        keys = [];
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const user = userEvent.setup();
    renderApiKeysPage();
    const key = MOCK_EDITION_API_KEYS[0];
    await user.click(
      within(await findRow(key.name)).getByRole("button", {
        name: I18nKey.EDITION$REVOKE_API_KEY,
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
      expect(screen.queryByText(key.name)).not.toBeInTheDocument(),
    );
    expect(revoked).toEqual([key.id]);
  });

  it("returns to Settings when Canvas is not served by an edition gateway", async () => {
    // Arrange: no gateway injected its flag into the page.

    // Act
    renderApiKeysPage();

    // Assert
    expect(await screen.findByTestId("settings-index")).toBeInTheDocument();
  });
});
