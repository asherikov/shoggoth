"""Part of the shoggoth workflow package; see the package __init__ for the module map."""
import json
import os
import socket
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, parse_http_list, parse_keqv_list, urlopen

from ..state import params
from ..util import die

MANIFEST_ACCEPT = (
    "application/vnd.oci.image.manifest.v1+json, "
    "application/vnd.oci.image.index.v1+json, "
    "application/vnd.docker.distribution.manifest.v2+json, "
    "application/vnd.docker.distribution.manifest.list.v2+json"
)

INDEX_MEDIA_TYPES = frozenset({
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
})

# A manifest GET drives zot's on-demand sync, which runs on a context
# detached from the request with its own budget (3h by default), so it
# commits even after the client that started it disconnects: a client
# timeout is not a sync failure, and the image may still land in the
# cache. A single-arch image manifest is answered only once the whole
# image (config + layers) has been copied; an index/list is answered as
# soon as its root manifest is cached, with the per-arch children left
# uncached (see _pull_manifest). The DELETE only drops the tag
# reference and answers immediately.
PULL_TIMEOUT = 600
DELETE_TIMEOUT = 60
CHECK_TIMEOUT = 60

# Total time one manifest request -- the tag itself, or one index child
# -- may take: the first PULL_TIMEOUT attempt plus the wait for zot's
# detached sync to commit. The default covers zot's 3h sync budget plus
# the initial attempt. Override with SHOGGOTH_REGISTRY_PULL_WAIT (seconds).
PULL_WAIT = PULL_TIMEOUT + 3 * 3600
POLL_INTERVAL = 15
SYNC_RETRY_INTERVAL = 60
SYNC_RETRY_WAIT = 30 * 60

# 404 is the "tag not cached" case and is idempotent; any other
# code is a failure.
DELETE_ACCEPTED = {200, 202, 204, 404}
DOCKER_HUB_HOST = "registry-1.docker.io"
DOCKER_HUB_HOSTS = frozenset({
    "docker.io",
    "index.docker.io",
    DOCKER_HUB_HOST,
})


def _env_seconds(name, default):
    raw = os.environ.get(name, "")
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        die(f"container-pull: {name} must be an integer number of "
            f"seconds, got {raw!r}")
    if value < PULL_TIMEOUT:
        die(f"container-pull: {name} must be at least {PULL_TIMEOUT} "
            f"(the first attempt's timeout), got {value}")
    return value


class ContainerPull:
    def __init__(self):
        self.images = os.environ.get("SHOGGOTH_REGISTRY_IMAGES", "")
        self.registry_url = f"http://registry:{params.shoggoth_registry_port}"
        self.pull_wait = _env_seconds("SHOGGOTH_REGISTRY_PULL_WAIT", PULL_WAIT)
        self.failures = []

    def execute(self):
        refs = [ref.strip() for ref in self.images.split(",") if ref.strip()]
        if not refs:
            die("container-pull: SHOGGOTH_REGISTRY_IMAGES is empty; pass "
                "a comma-separated list of repo:tag refs")
        total = len(refs)
        for index, ref in enumerate(refs, 1):
            print(f"[{index}/{total}] {ref}", flush=True)
            self._refresh(ref)
        if self.failures:
            die("container-pull: "
                f"{len(self.failures)} of {len(refs)} ref(s) failed:\n"
                + "\n".join(f"  - {ref}: {reason}"
                            for ref, reason in self.failures))

    def _refresh(self, ref):
        name, reference, host, remote_name = self._parse_ref(ref)
        path = f"/v2/{name}/manifests/{reference}"
        upstream_path = f"/v2/{remote_name}/manifests/{reference}"
        upstream_url = f"https://{host}{upstream_path}"
        print(f"  upstream check: HEAD {upstream_url}", flush=True)
        status, remote_digest, error = self._head_upstream(
            host, remote_name, reference)
        if status != 200:
            self._fail(ref, error or f"upstream HEAD returned HTTP {status}")
            return
        if not remote_digest:
            self._fail(ref, "upstream HEAD returned no digest")
            return
        print(f"  upstream: HTTP {status} {remote_digest}", flush=True)

        local_url = f"{self.registry_url}{path}"
        print(f"  local check: HEAD {local_url}", flush=True)
        status, local_digest, local_headers, error = self._head(
            local_url, CHECK_TIMEOUT)
        if status == 404:
            print("  local: HTTP 404 (not cached)", flush=True)
        elif status != 200:
            self._fail(ref, error or f"local HEAD returned HTTP {status}")
            return
        elif not local_digest:
            self._fail(ref, "local HEAD returned no digest")
            return
        else:
            print(f"  local: HTTP {status} {local_digest}", flush=True)

        if status == 200 and local_digest == remote_digest:
            media_type = (local_headers.get("Content-Type", "")
                          if local_headers else "")
            if (media_type
                    and media_type.split(";")[0].strip()
                    not in INDEX_MEDIA_TYPES):
                print("  remove: skipped (unchanged)", flush=True)
                print("  pull: skipped (unchanged)", flush=True)
                return
            print("  local: index root unchanged; checking child manifests",
                  flush=True)
            print("  remove: skipped (local index unchanged)", flush=True)
            print(f"  pull: GET {local_url}", flush=True)
            self._repull(ref)
            return

        print(f"  remove: DELETE {local_url}", flush=True)
        if self._evict(ref):
            print(f"  pull: GET {local_url}", flush=True)
            self._repull(ref)

    def _head(self, url, timeout, headers=None):
        request_headers = {"Accept": MANIFEST_ACCEPT}
        if headers:
            request_headers.update(headers)
        request = Request(url, method="HEAD", headers=request_headers)
        try:
            with urlopen(request, timeout=timeout) as response:
                return (response.status,
                        response.headers.get("Docker-Content-Digest", ""),
                        response.headers, None)
        except HTTPError as error:
            return error.code, "", error.headers, None
        except (URLError, OSError) as error:
            return 0, "", None, f"HEAD {url} failed: {error}"

    def _head_upstream(self, host, name, reference):
        url = f"https://{host}/v2/{name}/manifests/{reference}"
        status, digest, headers, error = self._head(url, CHECK_TIMEOUT)
        if status != 401:
            return status, digest, error

        challenge = headers.get("WWW-Authenticate", "") if headers else ""
        try:
            token = self._bearer_token(challenge)
        except ValueError as token_error:
            return status, "", str(token_error)
        status, digest, _, error = self._head(
            url, CHECK_TIMEOUT, {"Authorization": f"Bearer {token}"})
        return status, digest, error

    @staticmethod
    def _bearer_token(challenge):
        scheme, separator, parameters = challenge.partition(" ")
        if not separator or scheme.lower() != "bearer":
            raise ValueError("upstream requires unsupported authentication")
        values = parse_keqv_list(parse_http_list(parameters))
        realm = values.get("realm")
        if not realm:
            raise ValueError("upstream authentication challenge has no realm")
        query = {
            key: values[key]
            for key in ("service", "scope")
            if key in values
        }
        token_url = realm
        if query:
            token_url += ("&" if "?" in realm else "?") + urlencode(query)
        try:
            with urlopen(token_url, timeout=CHECK_TIMEOUT) as response:
                payload = json.load(response)
        except (HTTPError, URLError, OSError, ValueError) as error:
            raise ValueError(
                f"upstream token request failed: {error}") from error
        if not isinstance(payload, dict):
            raise ValueError("upstream token response is not an object")
        token = payload.get("token") or payload.get("access_token")
        if not token:
            raise ValueError("upstream token response has no token")
        return token

    def _evict(self, ref):
        path = self._manifest_path(ref)
        status, _, _, _ = self._request("DELETE", path, DELETE_TIMEOUT)
        if status in DELETE_ACCEPTED:
            if status == 404:
                print(f"not cached {ref} (HTTP 404)")
            else:
                print(f"evicted {ref} (HTTP {status})")
            return True
        self._fail(ref, f"DELETE returned HTTP {status}")
        return False

    def _repull(self, ref):
        name, reference = self._split_ref(ref)
        self._pull_manifest(ref, name, reference, set(), ref)

    def _pull_manifest(self, ref, name, reference, seen, label):
        """GET one manifest and, for an index, every child manifest.

        zot's on-demand sync answers a GET for a single-arch image only
        after copying the whole image, but an index/list as soon as its
        root is cached -- the per-arch children are fetched separately.
        GETting each child by digest drives a full sync of that image
        (config + layers), so success here means the image is really in
        the cache and not just its manifest list.
        """
        path = f"/v2/{name}/manifests/{reference}"
        status, body, media_type, timed_out = self._get_manifest(path, label)
        if status != 200:
            self._fail(label, self._reason(status, timed_out))
            return
        print(f"pulled {label} (HTTP 200)")
        for digest in self._index_children(media_type, body):
            if digest in seen:
                continue
            seen.add(digest)
            self._pull_manifest(ref, name, digest, seen,
                                f"{ref} child {digest}")

    def _get_manifest(self, path, label):
        """GET one manifest, waiting out zot's detached sync on timeout.

        The sync outlives the client that started it, so a timeout is
        followed by re-requests until the manifest resolves or the
        budget expires: a request that arrives while the sync is in
        flight joins it and is answered when it commits. A 503 is
        zot's opaque sync-failure response and may be transient, so it
        is retried once per minute for up to 30 minutes. Other
        completed responses are final.
        """
        pull_deadline = time.monotonic() + self.pull_wait
        sync_retry_deadline = None
        last_result = (0, b"", "", True)
        timeout_logged = False
        while True:
            deadline = pull_deadline
            if sync_retry_deadline is not None:
                deadline = min(deadline, sync_retry_deadline)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return last_result
            result = self._request(
                "GET", path, min(PULL_TIMEOUT, remaining))
            status, _, _, timed_out = result
            if status != 503 and not (status == 0 and timed_out):
                return result
            last_result = result
            now = time.monotonic()
            if status == 503:
                if sync_retry_deadline is None:
                    sync_retry_deadline = now + SYNC_RETRY_WAIT
                    print(f"registry returned HTTP 503 for {label}; "
                          f"retrying every {SYNC_RETRY_INTERVAL}s for up to "
                          f"{SYNC_RETRY_WAIT // 60} minutes")
                interval = SYNC_RETRY_INTERVAL
                deadline = min(pull_deadline, sync_retry_deadline)
            else:
                if not timeout_logged:
                    timeout_logged = True
                    print(f"waiting for {label}: zot's on-demand sync "
                          f"continues in the background, re-checking every "
                          f"{POLL_INTERVAL}s")
                interval = POLL_INTERVAL
                deadline = pull_deadline
                if sync_retry_deadline is not None:
                    deadline = min(deadline, sync_retry_deadline)
            remaining = deadline - now
            if remaining <= 0:
                return last_result
            time.sleep(min(interval, remaining))

    def _reason(self, status, timed_out):
        if timed_out:
            return f"GET timed out after {self.pull_wait}s"
        if status == 0:
            return "GET returned HTTP 0"
        return f"GET returned HTTP {status}"

    @staticmethod
    def _index_children(media_type, body):
        """Child manifest digests of an index/list; empty for an image."""
        if media_type.split(";")[0].strip() not in INDEX_MEDIA_TYPES:
            return []
        try:
            manifests = json.loads(body).get("manifests", [])
        except ValueError:
            return []
        return [m["digest"] for m in manifests if "digest" in m]

    def _fail(self, ref, reason):
        self.failures.append((ref, reason))
        print(f"ERROR: {ref}: {reason}", file=sys.stderr)

    @staticmethod
    def _parse_ref(ref):
        if "://" in ref:
            try:
                parsed = urlsplit(ref)
            except ValueError:
                die(f"container-pull: invalid image URL {ref!r}")
            if (parsed.scheme not in ("http", "https")
                    or not parsed.netloc or not parsed.path
                    or parsed.query or parsed.fragment
                    or parsed.username is not None
                    or parsed.password is not None):
                die(f"container-pull: invalid image URL {ref!r}")
            ref = f"{parsed.netloc}{parsed.path}"

        if "@" in ref:
            name, _, reference = ref.partition("@")
        else:
            slash = ref.rfind("/")
            colon = ref.rfind(":")
            if colon > slash:
                name, reference = ref[:colon], ref[colon + 1:]
            else:
                name, reference = ref, "latest"

        name = name.strip("/")
        if not name or not reference:
            die(f"container-pull: invalid image ref {ref!r}")

        first, _, rest = name.partition("/")
        host = first.lower()
        if host in DOCKER_HUB_HOSTS:
            if not rest:
                die(f"container-pull: image ref has no repository: {ref!r}")
            return rest, reference, DOCKER_HUB_HOST, rest
        if "." in first or ":" in first or host == "localhost":
            if not rest:
                die(f"container-pull: image ref has no repository: {ref!r}")
            return f"{host}/{rest}", reference, host, rest
        return name, reference, DOCKER_HUB_HOST, name

    @staticmethod
    def _split_ref(ref):
        name, reference, _, _ = ContainerPull._parse_ref(ref)
        return name, reference

    @staticmethod
    def _manifest_path(ref):
        name, reference = ContainerPull._split_ref(ref)
        return f"/v2/{name}/manifests/{reference}"

    def _request(self, method, path, timeout):
        url = f"{self.registry_url}{path}"
        req = Request(url, method=method,
                      headers={"Accept": MANIFEST_ACCEPT})
        try:
            with urlopen(req, timeout=timeout) as resp:
                return (resp.status, resp.read(),
                        resp.headers.get("Content-Type", ""), False)
        except HTTPError as e:
            return e.code, b"", "", False
        except (URLError, OSError) as e:
            print(f"ERROR: {method} {url} failed: {e}", file=sys.stderr)
            # A read timeout surfaces as a URLError wrapping
            # socket.timeout; anything else (refused, reset, DNS) is a
            # plain connectivity failure that waiting will not fix.
            reason = e.reason if isinstance(e, URLError) else e
            timed_out = isinstance(reason, (socket.timeout, TimeoutError))
            return 0, b"", "", timed_out
