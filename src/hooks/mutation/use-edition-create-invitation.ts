import { useMutation, useQueryClient } from "@tanstack/react-query";
import EditionService from "#/api/edition/edition-service.api";
import type { EditionInvitationCreate } from "#/api/edition/edition.types";
import { EDITION_QUERY_KEYS } from "#/hooks/query/query-keys";

export interface CreateEditionInvitationVariables extends EditionInvitationCreate {
  orgId: string;
}

/**
 * Invites someone to the org. The result carries the invite URL, which the
 * gateway returns this once: it is shown from the mutation alone, never
 * written to the query cache (the list is refetched instead), and the
 * mutation is dropped as soon as nothing displays it.
 */
export const useEditionCreateInvitation = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ orgId, email, role }: CreateEditionInvitationVariables) =>
      EditionService.createInvitation(orgId, { email, role }),
    onSuccess: (_created, { orgId }) =>
      queryClient.invalidateQueries({
        queryKey: EDITION_QUERY_KEYS.invitations(orgId),
      }),
    gcTime: 0,
    meta: { disableToast: true },
  });
};
