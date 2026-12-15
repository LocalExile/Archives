"""Read-only GitHub access for discovery: bounded responses, bounded waiting, GitHub hosts only."""
import http.client
import json
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

API = "https://api.github.com"
ASSET_HOSTS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}
JSON = "application/vnd.github+json"
RAW = "application/vnd.github.raw+json"
BINARY = "application/octet-stream"


class NotFound(Exception):
    """GitHub answered clearly that the resource does not exist or is not public."""


class Unavailable(Exception):
    """No trustworthy answer right now. Callers keep what they already had."""


class Fatal(Exception):
    """The run cannot continue, for example rejected credentials."""


class TooLarge(Exception):
    """The response is larger than the caller allows."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # redirects are checked and followed by GitHub.get


_OPENER = urllib.request.build_opener(_NoRedirect)


def transport(url, headers, limit, timeout=30, deadline=180):
    """Fetch one URL without following redirects. Returns (status, headers, at most limit + 1 bytes)."""
    request = urllib.request.Request(url, headers=headers)
    end = time.monotonic() + deadline
    try:
        response = _OPENER.open(request, timeout=min(timeout, deadline))
    except urllib.error.HTTPError as error:
        response = error
    with response:
        status = response.status if hasattr(response, "status") else response.code
        head = {key.lower(): value for key, value in response.headers.items()}
        want = limit + 1 if status == 200 else 65536
        reader = getattr(response, "read1", None) or response.read
        chunks, size = [], 0
        while size < want:
            if getattr(response, "isclosed", lambda: False)():
                break
            left = end - time.monotonic()
            if left <= 0:
                raise TimeoutError("response took too long")
            raw = getattr(response, "fp", None)
            sock = getattr(getattr(raw, "raw", raw), "_sock", None)
            if sock is not None and getattr(sock, "fileno", lambda: 0)() != -1:
                sock.settimeout(min(timeout, left))
            chunk = reader(min(65536, want - size))
            if time.monotonic() > end:
                raise TimeoutError("response took too long")
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        expected = head.get("content-length", "").strip()
        if status == 200 and expected.isdigit() and size < min(want, int(expected)):
            raise http.client.IncompleteRead(b"")  # a cut-off body must never pass for the whole file
        return status, head, b"".join(chunks)


class GitHub:
    def __init__(self, token=None, transport=transport, sleep=time.sleep, clock=time.time,
                 max_requests=900, max_wait=120):
        self.token, self.transport, self.sleep, self.clock = token, transport, sleep, clock
        self.max_requests, self.max_wait = max_requests, max_wait
        self.requests = self.waited = 0
        self.down = None  # set once the run should stop asking GitHub

    @property
    def exhausted(self):
        """Why no further request can be answered in this run, or None."""
        if self.requests >= self.max_requests:
            return "the request budget for this run was used up"
        return self.down

    def _stop(self, reason):
        self.down = reason
        raise Unavailable(reason)

    def get(self, path, accept=JSON, limit=2 << 20, download=False):
        """Return the body of a 200 response from an api.github.com path."""
        url, redirects, problem = API + path, 0, "no response"
        for attempt in range(4):
            if self.down:
                raise Unavailable(self.down)
            if self.requests >= self.max_requests:  # not latched: the caller may hold a reserve
                raise Unavailable("the request budget for this run is used")
            self.requests += 1
            headers = {"Accept": accept, "User-Agent": "localexile-archives-discovery",
                       "X-GitHub-Api-Version": "2022-11-28"}
            if self.token and url.startswith(API + "/"):
                headers["Authorization"] = "Bearer " + self.token  # never sent to asset hosts
            try:
                status, head, body = self.transport(url, headers, limit)
            except ValueError as error:
                raise Unavailable("unexpected redirect") from error
            except (OSError, http.client.HTTPException) as error:
                problem = f"network error: {type(error).__name__}"
                if attempt < 3:
                    self.sleep(2 ** attempt)
                continue
            if status == 200:
                if len(body) > limit:
                    raise TooLarge(f"larger than {limit} bytes")
                return body
            if status in (301, 302, 307, 308):
                redirects += 1
                try:
                    target = urlsplit(head.get("location", ""))
                    port = target.port
                except ValueError as error:
                    raise Unavailable("unexpected redirect") from error
                hosts = {"api.github.com"} | (ASSET_HOSTS if download else set())
                if (target.scheme != "https" or target.hostname not in hosts or port
                        or target.username or redirects > 3):
                    raise Unavailable("unexpected redirect")
                url = target.geturl()
                continue
            if status in (404, 410, 451):
                raise NotFound(f"HTTP {status}")
            if status == 401:
                raise Fatal("GitHub rejected the token")
            if status in (403, 429):
                wait = self._rate_wait(status, head, body)
                if wait is None:
                    raise Unavailable(f"HTTP {status}")
                if wait > self.max_wait or self.waited + wait > self.max_wait * 3:
                    self._stop("GitHub rate limit reached")
                problem = "rate limited"
                if attempt < 3:
                    self.waited += wait
                    self.sleep(wait)
                continue
            if status >= 500:
                problem = f"HTTP {status}"
                if attempt < 3:
                    self.sleep(2 ** attempt)
                continue
            raise Unavailable(f"HTTP {status}")
        raise Unavailable(problem)

    def _rate_wait(self, status, head, body):
        try:
            if "retry-after" in head:
                return max(1, int(head["retry-after"]))
            if head.get("x-ratelimit-remaining") == "0":
                return max(1, int(head["x-ratelimit-reset"]) - int(self.clock()) + 1)
        except (KeyError, ValueError):
            return 60
        return 60 if status == 429 or b"rate limit" in body.lower() else None

    def json(self, path, limit=2 << 20):
        try:
            return json.loads(self.get(path, limit=limit))
        except (ValueError, RecursionError) as error:
            raise Unavailable("GitHub returned unreadable JSON") from error
