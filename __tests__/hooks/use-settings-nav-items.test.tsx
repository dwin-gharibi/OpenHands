import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { type PropsWithChildren, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { OSS_NAV_ITEMS } from "#/constants/settings-nav";
import {
  SettingsNavRenderedItem,
  useSettingsNavItems,
} from "#/hooks/use-settings-nav-items";
import { useEditionCapabilities } from "#/hooks/query/use-edition-capabilities";
import { useEditionMe } from "#/hooks/query/use-edition-me";
import { WebClientConfig } from "#/api/option-service/option.types";
import { server } from "#/mocks/node";
import {
  MOCK_EDITION_CAPABILITIES,
  buildMockEditionMe,
} from "#/fixtures/edition";

const useConfigMock = vi.fn();
const useSettingsMock = vi.fn();
const useActiveBackendMock = vi.fn<
  () => { backend: { kind: "local" | "cloud" }; orgId: string | null }
>(() => ({
  backend: { kind: "local" },
  orgId: null,
}));
const useActiveAgentProfileMock = vi.fn<
  () => { activeProfile: { agent_kind: string; name: string } | null }
>(() => ({ activeProfile: null }));

vi.mock("#/hooks/query/use-config", () => ({
  useConfig: () => useConfigMock(),
}));

vi.mock("#/hooks/query/use-settings", () => ({
  useSettings: () => useSettingsMock(),
}));

vi.mock("#/contexts/active-backend-context", () => ({
  useActiveBackend: () => useActiveBackendMock(),
}));

vi.mock("#/hooks/use-active-agent-profile", () => ({
  useActiveAgentProfile: () => useActiveAgentProfileMock(),
}));

const createConfig = (
  feature_flags: Partial<WebClientConfig["feature_flags"]> = {},
): WebClientConfig => ({
  feature_flags: {
    hide_llm_settings: false,
    hide_users_page: true,
    ...feature_flags,
  },
  providers_configured: [],
  maintenance_start_time: null,
  recaptcha_site_key: null,
  faulty_models: [],
  error_message: null,
  updated_at: new Date().toISOString(),
});

const openHandsSettings = {
  agent_settings: { agent_kind: "openhands" },
};

function QueryWrapper({ children }: PropsWithChildren) {
  const [queryClient] = useState(
    () => new QueryClient({ defaultOptions: { queries: { retry: false } } }),
  );
  return (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
}

const navPaths = (items: SettingsNavRenderedItem[]) =>
  items.flatMap((entry) => (entry.type === "item" ? [entry.item.to] : []));

describe("useSettingsNavItems", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useSettingsMock.mockReturnValue({ data: openHandsSettings });
    useActiveBackendMock.mockReturnValue({
      backend: { kind: "local" },
      orgId: null,
    });
    useActiveAgentProfileMock.mockReturnValue({ activeProfile: null });
  });

  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("returns the LLM settings item unchanged on local backends", () => {
    useConfigMock.mockReturnValue({ data: createConfig() });

    const { result } = renderHook(() => useSettingsNavItems(), {
      wrapper: QueryWrapper,
    });
    const llmItem = result.current.find(
      (item) => item.type === "item" && item.item.to === "/settings/llm",
    );

    const baseLlm = OSS_NAV_ITEMS.find((item) => item.to === "/settings/llm")!;
    expect(llmItem).toEqual({
      type: "item",
      item: baseLlm,
    });
  });

  it("keeps the generic LLM settings item on cloud backends", () => {
    useConfigMock.mockReturnValue({ data: createConfig() });
    useActiveBackendMock.mockReturnValue({
      backend: { kind: "cloud" },
      orgId: "org-123",
    });

    const { result } = renderHook(() => useSettingsNavItems(), {
      wrapper: QueryWrapper,
    });

    // Agent profiles are available on cloud too (OpenHands #15060), so every
    // OSS item is present except Experimental (experimental features live on a local
    // agent server); the `/settings` LLM-Profiles rename stays local-only, so
    // on cloud every other item is passed through unchanged.
    expect(result.current).toEqual(
      OSS_NAV_ITEMS.filter((item) => item.to !== "/settings/experimental").map(
        (item) => ({ type: "item", item }),
      ),
    );
  });

  it("shows a single Agent item (the profile library) on both local and cloud", () => {
    useConfigMock.mockReturnValue({ data: createConfig() });

    for (const kind of ["local", "cloud"] as const) {
      useActiveBackendMock.mockReturnValue({
        backend: { kind },
        orgId: kind === "cloud" ? "org-123" : null,
      });
      const paths = renderHook(() => useSettingsNavItems(), {
        wrapper: QueryWrapper,
      })
        .result.current.filter((item) => item.type === "item")
        .map((item) => (item.type === "item" ? item.item.to : null));
      // "Agent" IS the profile library; the old standalone /settings/agent
      // global-agent form + separate /settings/agents "Agent profiles" item
      // were collapsed into one.
      expect(paths).toContain("/settings/agents");
      expect(paths).not.toContain("/settings/agent");
      expect(paths.filter((p) => p === "/settings/agents")).toHaveLength(1);
    }
  });

  it("filters hidden routes from the OSS settings items", () => {
    useConfigMock.mockReturnValue({
      data: createConfig({ hide_llm_settings: true }),
    });

    const { result } = renderHook(() => useSettingsNavItems(), {
      wrapper: QueryWrapper,
    });
    const paths = result.current
      .filter((item) => item.type === "item")
      .map((item) => (item.type === "item" ? item.item.to : null));

    expect(paths).not.toContain("/settings/llm");
    expect(paths).toContain("/settings/app");
    expect(paths).toContain("/settings/secrets");
  });

  it("never lists removed settings sub-pages", () => {
    useConfigMock.mockReturnValue({ data: createConfig() });

    const { result } = renderHook(() => useSettingsNavItems(), {
      wrapper: QueryWrapper,
    });
    const paths = result.current
      .filter((item) => item.type === "item")
      .map((item) => (item.type === "item" ? item.item.to : null));

    expect(paths).not.toContain("/settings/agent-server");
    expect(paths).not.toContain("/settings/integrations");
    expect(paths).not.toContain("/settings/skills");
    expect(paths).not.toContain("/settings/mcp");
  });

  it("keeps every settings library enabled while an ACP profile is active", () => {
    useConfigMock.mockReturnValue({ data: createConfig() });
    useSettingsMock.mockReturnValue({
      data: {
        agent_settings: { agent_kind: "acp", acp_server: "claude-code" },
      },
    });
    useActiveAgentProfileMock.mockReturnValue({
      activeProfile: { agent_kind: "acp", name: "MyClaude" },
    });

    const { result } = renderHook(() => useSettingsNavItems(), {
      wrapper: QueryWrapper,
    });
    const byPath = new Map(
      result.current
        .filter((item) => item.type === "item")
        .map(
          (item) => [item.type === "item" ? item.item.to : "", item] as const,
        ),
    );

    for (const path of ["/settings/llm", "/settings/verification"]) {
      const renderedItem = byPath.get(path);
      expect(renderedItem).toEqual({
        type: "item",
        item: OSS_NAV_ITEMS.find((item) => item.to === path),
      });
    }
  });

  it("lists the Condenser page only on cloud backends", () => {
    useConfigMock.mockReturnValue({ data: createConfig() });
    const paths = () =>
      renderHook(() => useSettingsNavItems(), {
        wrapper: QueryWrapper,
      }).result.current.map((item) =>
        item.type === "item" ? item.item.to : null,
      );

    expect(paths()).not.toContain("/settings/condenser");

    useActiveBackendMock.mockReturnValue({
      backend: { kind: "cloud" },
      orgId: null,
    });
    expect(paths()).toContain("/settings/condenser");
  });

  it("lists only the Application page when the canvas is locked to a Cloud host", () => {
    // Arrange — SaaS / self-hosted OHE serve the canvas with `--lock-to-cloud`;
    // the OHE settings shell ("All Cloud Settings") owns every other page.
    vi.stubEnv("VITE_LOCK_TO_CLOUD", "https://app.all-hands.dev");
    useConfigMock.mockReturnValue({ data: createConfig() });
    useActiveBackendMock.mockReturnValue({
      backend: { kind: "cloud" },
      orgId: "org-123",
    });

    // Act
    const { result } = renderHook(() => useSettingsNavItems(), {
      wrapper: QueryWrapper,
    });

    // Assert
    const paths = result.current
      .filter((item) => item.type === "item")
      .map((item) => (item.type === "item" ? item.item.to : null));
    expect(paths).toEqual(["/settings/app"]);
  });

  describe("edition pages", () => {
    const CAPABILITIES_URL = "*/api/edition/v1/capabilities";
    const ME_URL = "*/api/edition/v1/me";

    beforeEach(() => {
      useConfigMock.mockReturnValue({ data: createConfig() });
    });

    it("adds nothing when Canvas is not served by an edition gateway", async () => {
      // Arrange
      useActiveBackendMock.mockReturnValue({
        backend: { kind: "cloud" },
        orgId: "org-123",
      });
      server.use(
        http.get(CAPABILITIES_URL, () =>
          HttpResponse.json({ detail: "Not Found" }, { status: 404 }),
        ),
      );

      // Act
      const { result } = renderHook(
        () => ({
          items: useSettingsNavItems(),
          edition: useEditionCapabilities(),
        }),
        { wrapper: QueryWrapper },
      );
      await waitFor(() => expect(result.current.edition.isFetched).toBe(true));

      // Assert: exactly the Canvas navigation of a cloud backend.
      expect(result.current.items).toEqual(
        OSS_NAV_ITEMS.filter(
          (item) => item.to !== "/settings/experimental",
        ).map((item) => ({ type: "item", item })),
      );
    });

    it("lists Members and API keys for a person who can view members", async () => {
      // Arrange
      server.use(
        http.get(CAPABILITIES_URL, () =>
          HttpResponse.json(MOCK_EDITION_CAPABILITIES),
        ),
        http.get(ME_URL, () =>
          HttpResponse.json(buildMockEditionMe({ role: "member" })),
        ),
      );

      // Act
      const { result } = renderHook(() => useSettingsNavItems(), {
        wrapper: QueryWrapper,
      });

      // Assert
      await waitFor(() =>
        expect(navPaths(result.current).slice(-2)).toEqual([
          "/settings/members",
          "/settings/api-keys",
        ]),
      );
    });

    it("lists only API keys for a person outside any organization", async () => {
      // Arrange
      server.use(
        http.get(CAPABILITIES_URL, () =>
          HttpResponse.json(MOCK_EDITION_CAPABILITIES),
        ),
        http.get(ME_URL, () =>
          HttpResponse.json({
            ...buildMockEditionMe(),
            active_org: null,
            orgs: [],
          }),
        ),
      );

      // Act
      const { result } = renderHook(
        () => ({ items: useSettingsNavItems(), me: useEditionMe() }),
        { wrapper: QueryWrapper },
      );
      await waitFor(() => expect(result.current.me.isSuccess).toBe(true));

      // Assert
      expect(navPaths(result.current.items)).toContain("/settings/api-keys");
      expect(navPaths(result.current.items)).not.toContain("/settings/members");
    });
  });
});
