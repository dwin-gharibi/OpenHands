import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import type { PropsWithChildren } from "react";
import { describe, expect, it } from "vitest";
import { server } from "#/mocks/node";
import { createAgentServerQueryClient } from "#/query-client-config";
import { useEditionCapabilities } from "#/hooks/query/use-edition-capabilities";
import { MOCK_EDITION_CAPABILITIES } from "#/fixtures/edition";

const CAPABILITIES_URL = "*/api/edition/v1/capabilities";

function renderCapabilities(queryClient: QueryClient) {
  function Wrapper({ children }: PropsWithChildren) {
    return (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );
  }
  return renderHook(() => useEditionCapabilities(), { wrapper: Wrapper });
}

describe("useEditionCapabilities", () => {
  it("reports the capabilities of the gateway that serves Canvas", async () => {
    // Arrange
    server.use(
      http.get(CAPABILITIES_URL, () =>
        HttpResponse.json(MOCK_EDITION_CAPABILITIES),
      ),
    );

    // Act
    const { result } = renderCapabilities(createAgentServerQueryClient());

    // Assert
    await waitFor(() =>
      expect(result.current.data).toEqual(MOCK_EDITION_CAPABILITIES),
    );
  });

  it("probes once per session and keeps a failed probe as not an edition", async () => {
    // Arrange: the app's own query client, which retries failed queries.
    let probes = 0;
    server.use(
      http.get(CAPABILITIES_URL, () => {
        probes += 1;
        return HttpResponse.json({ detail: "Bad Gateway" }, { status: 502 });
      }),
    );
    const queryClient = createAgentServerQueryClient();

    // Act: probe, then mount a second consumer later in the session.
    const first = renderCapabilities(queryClient);
    await waitFor(() => expect(first.result.current.isSuccess).toBe(true));
    first.unmount();
    const second = renderCapabilities(queryClient);

    // Assert
    expect(first.result.current.data).toBeNull();
    expect(second.result.current.data).toBeNull();
    expect(second.result.current.isFetching).toBe(false);
    expect(probes).toBe(1);
  });
});
