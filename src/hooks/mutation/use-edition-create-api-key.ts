import { useMutation, useQueryClient } from "@tanstack/react-query";
import EditionService from "#/api/edition/edition-service.api";
import type { EditionApiKeyCreate } from "#/api/edition/edition.types";
import { EDITION_QUERY_KEYS } from "#/hooks/query/query-keys";

/**
 * Creates a personal API key. The result carries the raw key, which the
 * gateway returns this once: it is shown from the mutation alone, never
 * written to the query cache (the list is refetched instead), and the
 * mutation is dropped as soon as nothing displays it.
 */
export const useEditionCreateApiKey = () => {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (apiKey: EditionApiKeyCreate) =>
      EditionService.createApiKey(apiKey),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: EDITION_QUERY_KEYS.apiKeys }),
    gcTime: 0,
    meta: { disableToast: true },
  });
};
