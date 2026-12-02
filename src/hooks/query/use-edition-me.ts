import { useQuery } from "@tanstack/react-query";
import EditionService, {
  shouldRetryEditionRequest,
} from "#/api/edition/edition-service.api";
import { EDITION_QUERY_KEYS } from "./query-keys";
import { useEditionCapabilities } from "./use-edition-capabilities";

const EDITION_ME_STALE_TIME_MS = 60 * 1000;

/**
 * The signed-in person, their active org (with role and permissions) and
 * every org they can switch to. Never requested unless an edition gateway
 * serves Canvas.
 */
export const useEditionMe = () => {
  const { data: capabilities } = useEditionCapabilities();
  return useQuery({
    queryKey: EDITION_QUERY_KEYS.me,
    queryFn: EditionService.getMe,
    enabled: !!capabilities,
    retry: shouldRetryEditionRequest,
    staleTime: EDITION_ME_STALE_TIME_MS,
    meta: { disableToast: true },
  });
};
