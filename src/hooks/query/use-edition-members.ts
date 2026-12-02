import { useInfiniteQuery } from "@tanstack/react-query";
import EditionService, {
  shouldRetryEditionRequest,
} from "#/api/edition/edition-service.api";
import { EDITION_QUERY_KEYS } from "./query-keys";

/** An org's members, a page at a time in the gateway's order (by email). */
export const useEditionMembers = (orgId: string) =>
  useInfiniteQuery({
    queryKey: EDITION_QUERY_KEYS.members(orgId),
    queryFn: ({ pageParam }) =>
      EditionService.listMembers(orgId, { cursor: pageParam }),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    retry: shouldRetryEditionRequest,
    meta: { disableToast: true },
  });
