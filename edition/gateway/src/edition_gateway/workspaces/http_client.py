"""What every HTTP client that reaches workspaces shares."""

from http.cookiejar import Cookie, CookieJar


class KeepNoCookies(CookieJar):
    """A cookie jar that keeps nothing. The gateway's clients talk to many people's workspaces:
    a kept cookie would go out with later requests, to other workspaces too, and in host mode
    every workspace is on 127.0.0.1, where cookies ignore the port."""

    def set_cookie(self, cookie: Cookie) -> None:
        pass

    def extract_cookies(self, response: object, request: object) -> None:
        pass
