import { useMutation, useQueryClient } from "@tanstack/react-query";
import EditionService from "#/api/edition/edition-service.api";
import { EDITION_QUERY_KEYS } from "#/hooks/query/query-keys";

export interface RemoveEditionMemberVariables {
  orgId: string;
  userId: string;
}

/** Removes a member from the org; settles once the member list is fresh. */
export const useEditionRemoveMember = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ orgId, userId }: RemoveEditionMemberVariables) =>
      EditionService.removeMember(orgId, userId),
    onSuccess: (_result, { orgId }) =>
      Promise.all([
        queryClient.invalidateQueries({
          queryKey: EDITION_QUERY_KEYS.members(orgId),
        }),
        queryClient.invalidateQueries({ queryKey: EDITION_QUERY_KEYS.me }),
      ]),
    meta: { disableToast: true },
  });
};
