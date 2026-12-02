import { useQuery } from "@tanstack/react-query";
import EditionService, {
  shouldRetryEditionRequest,
} from "#/api/edition/edition-service.api";
import { EDITION_QUERY_KEYS } from "./query-keys";

/**
 * An org's open invitations. The gateway lists them only to people with
 * `members.manage`, so callers enable the query for them alone.
 */
export const useEditionInvitations = (
  orgId: string,
  { enabled }: { enabled: boolean },
) =>
  useQuery({
    queryKey: EDITION_QUERY_KEYS.invitations(orgId),
    queryFn: () => EditionService.listInvitations(orgId),
    select: (list) => list.items,
    enabled,
    retry: shouldRetryEditionRequest,
    meta: { disableToast: true },
  });
