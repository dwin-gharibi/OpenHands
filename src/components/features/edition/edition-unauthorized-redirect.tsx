import { useEffect } from "react";

/** The gateway's sign-in page; it sends the person back to `returnTo`. */
const EDITION_LOGIN_PATH = "/login";
const EDITION_LOGIN_RETURN_PARAM = "returnTo";

/**
 * The gateway marks its own "sign in first" 401s with this header and value.
 * A 401 it relays from a workspace never carries it.
 */
const EDITION_AUTH_HEADER = "X-Edition-Auth";
const EDITION_AUTH_LOGIN = "login";

function isSameOrigin(input: RequestInfo | URL): boolean {
  let href: string;
  if (typeof input === "string") href = input;
  else if (input instanceof URL) href = input.href;
  else href = input.url;
  try {
    return (
      new URL(href, window.location.href).origin === window.location.origin
    );
  } catch {
    return false;
  }
}

/** The gateway itself refused the call because the session is gone. */
function isGatewaySessionRequired(
  input: RequestInfo | URL,
  response: Response,
): boolean {
  return (
    response.status === 401 &&
    response.headers.get(EDITION_AUTH_HEADER) === EDITION_AUTH_LOGIN &&
    isSameOrigin(input)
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
 * when the gateway answers a call with its own session-required 401 (marked
 * `X-Edition-Auth: login`): the session expired or was revoked. A 401 relayed
 * from a workspace is left to the code that made the call, and nothing
 * redirects while the browser is already on the sign-in page. Mount it only
 * when an edition gateway serves Canvas.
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
      if (
        !redirected &&
        isGatewaySessionRequired(input, response) &&
        window.location.pathname !== EDITION_LOGIN_PATH
      ) {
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
