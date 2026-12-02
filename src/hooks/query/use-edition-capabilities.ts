import { useQuery } from "@tanstack/react-query";
import EditionService from "#/api/edition/edition-service.api";
import { EDITION_QUERY_KEYS } from "./query-keys";

/**
 * What the edition gateway serving this Canvas offers. `data` is `null` when
 * no gateway serves it, which keeps every edition screen hidden and the rest
 * of Canvas unchanged. The answer is probed once and kept for the session.
 */
export const useEditionCapabilities = () =>
  useQuery({
    queryKey: EDITION_QUERY_KEYS.capabilities,
    queryFn: EditionService.getCapabilities,
    retry: false,
    staleTime: Infinity,
    gcTime: Infinity,
    meta: { disableToast: true },
  });
