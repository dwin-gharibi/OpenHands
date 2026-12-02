import { useMutation, useQueryClient } from "@tanstack/react-query";
import EditionService from "#/api/edition/edition-service.api";
import type { EditionMemberPatch } from "#/api/edition/edition.types";
import { EDITION_QUERY_KEYS } from "#/hooks/query/query-keys";

export interface UpdateEditionMemberVariables {
  orgId: string;
  userId: string;
  patch: EditionMemberPatch;
}

/**
 * Changes a member's role or status. It settles once the member list (and
 * the caller's own permissions, which a role change can alter) is fresh.
 */
export const useEditionUpdateMember = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ orgId, userId, patch }: UpdateEditionMemberVariables) =>
      EditionService.updateMember(orgId, userId, patch),
    onSuccess: (_member, { orgId }) =>
      Promise.all([
        queryClient.invalidateQueries({
          queryKey: EDITION_QUERY_KEYS.members(orgId),
        }),
        queryClient.invalidateQueries({ queryKey: EDITION_QUERY_KEYS.me }),
      ]),
    meta: { disableToast: true },
  });
};
