import { useMutation, useQueryClient } from "@tanstack/react-query";
import EditionService from "#/api/edition/edition-service.api";
import { EDITION_QUERY_KEYS } from "#/hooks/query/query-keys";

/** Revokes one of the person's API keys, so it stops working at once. */
export const useEditionRevokeApiKey = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (keyId: string) => EditionService.revokeApiKey(keyId),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: EDITION_QUERY_KEYS.apiKeys }),
    meta: { disableToast: true },
  });
};
