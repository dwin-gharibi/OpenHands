import { useQuery } from "@tanstack/react-query";
import EditionService, {
  shouldRetryEditionRequest,
} from "#/api/edition/edition-service.api";
import { EDITION_QUERY_KEYS } from "./query-keys";

/** The signed-in person's API keys (never their secrets). */
export const useEditionApiKeys = () =>
  useQuery({
    queryKey: EDITION_QUERY_KEYS.apiKeys,
    queryFn: EditionService.listApiKeys,
    select: (list) => list.items,
    retry: shouldRetryEditionRequest,
    meta: { disableToast: true },
  });
