"""SafeFetcher: download one public web page for KRIS, and nothing else.

Safety rules (Phase 7 Step 1):
- Only https:// by default (http:// only when allow_http=True), only ports 80/443, no user:password@ URLs.
- SSRF guard: the host is resolved and EVERY address must be public. Loopback, private (10.x, 172.16-31.x,
  192.168.x), link-local, multicast, reserved and unspecified addresses are refused, so a web page can never
  make KRIS talk to this PC, the router, Ollama or the KRIS web server. The check runs inside connect(), on the
  address actually used, so it also covers every redirect and DNS answers that change between lookups.
- At most 3 redirects; each one is re-checked.
- Time limit per request, size limit per download, and an allow-list of content types.
- System proxy settings are ignored, and responses / HTTP errors are always closed.
"""

from __future__ import annotations

import datetime as dt
import http.client
import ipaddress
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Optional

USER_AGENT = "KRIS-AI-Research/0.1 (personal research assistant)"
DEFAULT_TIMEOUT = 15.0
DEFAULT_MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3
ALLOWED_PORTS = frozenset({80, 443})

HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
TEXT_TYPES = frozenset({"text/plain", "text/markdown", "application/json", "application/xml", "text/xml",
                        "application/atom+xml", "application/rss+xml"})
PDF_TYPE = "application/pdf"
ALLOWED_CONTENT_TYPES = HTML_TYPES | TEXT_TYPES | {PDF_TYPE}


class FetchError(ValueError):
    """A page could not be fetched; the message is safe to show to the user."""


class BlockedAddressError(FetchError):
    """The URL points at this PC, the local network or another non-public address."""


@dataclass(frozen=True)
class FetchedPage:
    url: str
    final_url: str
    status: int
    content_type: str
    charset: Optional[str]
    body: bytes
    truncated: bool
    retrieved_at: str

    def text(self) -> str:
        return self.body.decode(self.charset or "utf-8", errors="replace")


def is_public_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def resolve_public_address(host: str, port: int) -> tuple[str, int]:
    """Resolve host and return one address to connect to, refusing if ANY answer is non-public."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise FetchError(f"Could not find the site '{host}'.") from None
    addresses = [info[4][0] for info in infos]
    if not addresses:
        raise FetchError(f"Could not find the site '{host}'.")
    for address in addresses:
        if not is_public_address(address):
            raise BlockedAddressError(
                f"Refused: '{host}' points to a private or local address. KRIS only reads public web pages."
            )
    return addresses[0], port


def check_url(url: str, allow_http: bool = False) -> urllib.parse.SplitResult:
    """Validate a URL's shape before any network access. Returns the parsed URL."""
    if not isinstance(url, str) or not url.strip():
        raise FetchError("No URL given.")
    try:
        parts = urllib.parse.urlsplit(url.strip())
        port = parts.port
    except ValueError:
        raise FetchError("That is not a valid web address.") from None
    allowed = {"https", "http"} if allow_http else {"https"}
    if parts.scheme.lower() not in allowed:
        raise FetchError("Only https:// web pages can be read." if not allow_http
                         else "Only http:// and https:// web pages can be read.")
    if not parts.hostname:
        raise FetchError("That web address has no site name.")
    if parts.username is not None or parts.password is not None:
        raise FetchError("Web addresses with a user name or password are not allowed.")
    if port is not None and port not in ALLOWED_PORTS:
        raise FetchError("Only standard web ports (80 and 443) are allowed.")
    return parts


class _GuardedHTTPSConnection(http.client.HTTPSConnection):
    def connect(self) -> None:
        address = resolve_public_address(self.host, self.port)
        sock = socket.create_connection(address, self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except Exception:
            sock.close()
            raise


class _GuardedHTTPConnection(http.client.HTTPConnection):
    def connect(self) -> None:
        address = resolve_public_address(self.host, self.port)
        self.sock = socket.create_connection(address, self.timeout)


class _GuardedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req: urllib.request.Request) -> Any:
        return self.do_open(_GuardedHTTPSConnection, req, context=self._context)


class _GuardedHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, allow_http: bool) -> None:
        super().__init__()
        self.allow_http = allow_http

    def http_open(self, req: urllib.request.Request) -> Any:
        if not self.allow_http:
            raise FetchError("Only https:// web pages can be read.")
        return self.do_open(_GuardedHTTPConnection, req)


class _CheckedRedirectHandler(urllib.request.HTTPRedirectHandler):
    max_redirections = MAX_REDIRECTS

    def __init__(self, allow_http: bool) -> None:
        super().__init__()
        self.allow_http = allow_http

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        check_url(newurl, self.allow_http)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class SafeFetcher:
    def __init__(
        self,
        timeout: float = DEFAULT_TIMEOUT,
        max_bytes: int = DEFAULT_MAX_BYTES,
        allow_http: bool = False,
    ) -> None:
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.allow_http = allow_http
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _GuardedHTTPSHandler(context=ssl.create_default_context()),
            _GuardedHTTPHandler(allow_http),
            _CheckedRedirectHandler(allow_http),
        )

    def get(self, url: str, headers: Optional[dict[str, str]] = None) -> FetchedPage:
        check_url(url, self.allow_http)
        request_headers = {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,text/plain,application/pdf;q=0.9,*/*;q=0.1",
            "Accept-Encoding": "identity",
        }
        request_headers.update(headers or {})
        request = urllib.request.Request(url.strip(), headers=request_headers)
        try:
            resp = self._opener.open(request, timeout=self.timeout)
        except FetchError:
            raise
        except urllib.error.HTTPError as http_err:
            try:
                raise FetchError(f"The site answered with HTTP {http_err.code}.") from None
            finally:
                http_err.close()
        except urllib.error.URLError as url_err:
            if isinstance(url_err.reason, FetchError):
                raise url_err.reason from None
            if isinstance(url_err.reason, (TimeoutError, socket.timeout)):
                raise FetchError("The site took too long to answer.") from None
            raise FetchError(f"Could not reach the site ({type(url_err.reason).__name__}).") from None
        except (TimeoutError, socket.timeout):
            raise FetchError("The site took too long to answer.") from None
        except (OSError, http.client.HTTPException) as exc:
            raise FetchError(f"Could not reach the site ({type(exc).__name__}).") from None

        try:
            content_type, charset = _parse_content_type(resp.headers.get("Content-Type", ""))
            if content_type not in ALLOWED_CONTENT_TYPES:
                raise FetchError(
                    f"KRIS can't read this kind of content ({content_type or 'unknown type'}); "
                    "it reads web pages, plain text and PDFs."
                )
            declared = resp.headers.get("Content-Length")
            if content_type == PDF_TYPE and declared and declared.isdigit() and int(declared) > self.max_bytes:
                raise FetchError("This PDF is too large to read from the web.")
            try:
                body = resp.read(self.max_bytes + 1)
            except (TimeoutError, socket.timeout):
                raise FetchError("The site took too long to answer.") from None
            truncated = len(body) > self.max_bytes
            if truncated:
                if content_type == PDF_TYPE:
                    raise FetchError("This PDF is too large to read from the web.")
                body = body[: self.max_bytes]
            return FetchedPage(
                url=url.strip(),
                final_url=resp.geturl(),
                status=getattr(resp, "status", 200) or 200,
                content_type=content_type,
                charset=charset,
                body=body,
                truncated=truncated,
                retrieved_at=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            )
        finally:
            resp.close()


def _parse_content_type(header: str) -> tuple[str, Optional[str]]:
    main, _, params = (header or "").partition(";")
    charset = None
    for param in params.split(";"):
        key, _, value = param.strip().partition("=")
        if key.lower() == "charset" and value:
            charset = value.strip().strip('"').lower()
            try:
                "".encode(charset)
            except LookupError:
                charset = None
    return main.strip().lower(), charset
