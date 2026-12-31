import React from "react";
import { act, renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  __resetActiveStoreForTests,
  setActiveSelection,
  setRegisteredBackends,
} from "#/api/backend-registry/active-store";
import type { Backend } from "#/api/backend-registry/types";
import GitService from "#/api/git-service/git-service.api";
import { ActiveBackendProvider } from "#/contexts/active-backend-context";
import { useRepositoryBranchesPaginated } from "#/hooks/query/use-repository-branches";
import { useRepositoryDefaultBranch } from "#/hooks/query/use-repository-default-branch";
import { useSearchBranches } from "#/hooks/query/use-search-branches";
import { useSearchRepositories } from "#/hooks/query/use-search-repositories";

vi.mock("#/api/git-service/git-service.api", () => ({
  default: {
    searchGitRepositories: vi.fn(),
    searchRepositoryBranches: vi.fn(),
    getRepositoryBranches: vi.fn(),
    getRepositoryDefaultBranch: vi.fn(),
  },
}));

const firstCloud: Backend = {
  id: "cloud-1",
  name: "First",
  host: "https://first.example.test",
  apiKey: "first-key",
  kind: "cloud",
};

const secondCloud: Backend = {
  id: "cloud-2",
  name: "Second",
  host: "https://second.example.test",
  apiKey: "second-key",
  kind: "cloud",
};

const branch = (name: string) => ({
  name,
  commit_sha: "sha",
  protected: false,
});

const repository = (name: string) => ({
  id: name,
  full_name: name,
  git_provider: "github" as const,
  is_public: true,
});

const cases = [
  {
    name: "repository search",
    useNames: () =>
      useSearchRepositories("app", "github").data?.map(
        (repo) => repo.full_name,
      ),
    respondWith: (name: string) =>
      vi.mocked(GitService.searchGitRepositories).mockResolvedValue({
        items: [repository(name)],
        next_page_id: null,
      }),
  },
  {
    name: "branch search",
    useNames: () =>
      useSearchBranches("acme/app", "fix", 30, "github").data?.map(
        (item) => item.name,
      ),
    respondWith: (name: string) =>
      vi.mocked(GitService.searchRepositoryBranches).mockResolvedValue({
        items: [branch(name)],
        next_page_id: null,
      }),
  },
  {
    name: "branch list",
    useNames: () =>
      useRepositoryBranchesPaginated(
        "acme/app",
        30,
        "github",
      ).data?.pages.flatMap((page) => page.items.map((item) => item.name)),
    respondWith: (name: string) =>
      vi.mocked(GitService.getRepositoryBranches).mockResolvedValue({
        items: [branch(name)],
        next_page_id: null,
      }),
  },
  {
    name: "default branch",
    useNames: () => {
      const { data } = useRepositoryDefaultBranch("acme/app", "github", true);
      return data ? [data] : undefined;
    },
    respondWith: (name: string) =>
      vi.mocked(GitService.getRepositoryDefaultBranch).mockResolvedValue(name),
  },
];

const switches = [
  {
    target: "organization",
    selection: { backendId: firstCloud.id, orgId: "org-b" },
  },
  {
    target: "backend",
    selection: { backendId: secondCloud.id, orgId: "org-a" },
  },
];

describe("repository queries after an environment switch", () => {
  let queryClient: QueryClient;

  const wrapper = ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>
      <ActiveBackendProvider>{children}</ActiveBackendProvider>
    </QueryClientProvider>
  );

  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
    __resetActiveStoreForTests();
    setRegisteredBackends([firstCloud, secondCloud]);
    setActiveSelection({ backendId: firstCloud.id, orgId: "org-a" });
    queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
  });

  afterEach(() => {
    queryClient.clear();
    __resetActiveStoreForTests();
  });

  describe.each(switches)("to another $target", ({ selection }) => {
    it.each(cases)(
      "loads the $name again instead of showing the previous result",
      async ({ useNames, respondWith }) => {
        respondWith("from-first");
        const { result } = renderHook(useNames, { wrapper });
        await waitFor(() => expect(result.current).toEqual(["from-first"]));

        respondWith("from-second");
        act(() => setActiveSelection(selection));

        await waitFor(() => expect(result.current).toEqual(["from-second"]));
      },
    );
  });
});
