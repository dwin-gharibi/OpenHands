import { useQuery } from "@tanstack/react-query";
import EditionService, {
  isServedByEditionGateway,
} from "#/api/edition/edition-service.api";
import { EDITION_QUERY_KEYS } from "./query-keys";

/**
 * What the edition gateway serving this Canvas offers. `data` is `null` when
 * no gateway serves it, which keeps every edition screen hidden and the rest
 * of Canvas unchanged. Only a page that carries the gateway's flag probes
 * the gateway, once per session; any other page sends no request.
 */
export const useEditionCapabilities = () => {
  const servedByGateway = isServedByEditionGateway();
  return useQuery({
    queryKey: EDITION_QUERY_KEYS.capabilities,
    queryFn: EditionService.getCapabilities,
    enabled: servedByGateway,
    // Without the flag the answer is already known: not an edition.
    initialData: servedByGateway ? undefined : null,
    retry: false,
    staleTime: Infinity,
    gcTime: Infinity,
    meta: { disableToast: true },
  });
};
