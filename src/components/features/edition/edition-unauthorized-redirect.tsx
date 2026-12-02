import { useEffect } from "react";

/** The gateway's sign-in page; it sends the person back to `returnTo`. */
const EDITION_LOGIN_PATH = "/login";
const EDITION_LOGIN_RETURN_PARAM = "returnTo";

/** Paths the gateway authenticates: its own API and the workspace's. */
const GATEWAY_API_PATH_PREFIX = "/api/";
const GATEWAY_WORKSPACE_ROOT_PATHS = new Set([
  "/server_info",
  "/alive",
  "/health",
  "/ready",
]);

function requestUrl(input: RequestInfo | URL): URL | null {
  let href: string;
  if (typeof input === "string") href = input;
  else if (input instanceof URL) href = input.href;
  else href = input.url;
  try {
    return new URL(href, window.location.href);
  } catch {
    return null;
  }
}

/** A request to the edition API or the person's workspace, on this origin. */
function isGatewayRequest(input: RequestInfo | URL): boolean {
  const url = requestUrl(input);
  return (
    url !== null &&
    url.origin === window.location.origin &&
    (url.pathname.startsWith(GATEWAY_API_PATH_PREFIX) ||
      GATEWAY_WORKSPACE_ROOT_PATHS.has(url.pathname))
  );
}

/** The sign-in URL that returns the person to the page they are on. */
function buildEditionLoginUrl(): string {
  const { pathname, search, hash } = window.location;
  const params = new URLSearchParams({
    [EDITION_LOGIN_RETURN_PARAM]: `${pathname}${search}${hash}`,
  });
  return `${EDITION_LOGIN_PATH}?${params}`;
}

/**
 * Sends the browser to the gateway's sign-in page, and back here afterwards,
 * when the edition API or the person's workspace answers 401: the session
 * expired or was revoked. Mount it only when an edition gateway serves
 * Canvas; elsewhere a 401 means something else and is handled as today.
 *
 * Canvas reaches the workspace through the typed Agent Server client, which
 * makes its own `fetch` calls, so this observes the answers there. It leaves
 * every request and response untouched.
 */
export function EditionUnauthorizedRedirect() {
  useEffect(() => {
    const originalFetch = globalThis.fetch;
    let redirected = false;
    const observedFetch: typeof globalThis.fetch = async (input, init) => {
      const response = await originalFetch.call(globalThis, input, init);
      if (!redirected && response.status === 401 && isGatewayRequest(input)) {
        redirected = true;
        window.location.assign(buildEditionLoginUrl());
      }
      return response;
    };
    globalThis.fetch = observedFetch;
    return () => {
      if (globalThis.fetch === observedFetch) globalThis.fetch = originalFetch;
    };
  }, []);

  return null;
}
