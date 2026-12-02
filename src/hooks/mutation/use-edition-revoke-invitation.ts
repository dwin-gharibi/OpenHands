import { useMutation, useQueryClient } from "@tanstack/react-query";
import EditionService from "#/api/edition/edition-service.api";
import { EDITION_QUERY_KEYS } from "#/hooks/query/query-keys";

export interface RevokeEditionInvitationVariables {
  orgId: string;
  invitationId: string;
}

/** Revokes an open invitation, so its link stops working. */
export const useEditionRevokeInvitation = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ orgId, invitationId }: RevokeEditionInvitationVariables) =>
      EditionService.revokeInvitation(orgId, invitationId),
    onSuccess: (_result, { orgId }) =>
      queryClient.invalidateQueries({
        queryKey: EDITION_QUERY_KEYS.invitations(orgId),
      }),
    meta: { disableToast: true },
  });
};
