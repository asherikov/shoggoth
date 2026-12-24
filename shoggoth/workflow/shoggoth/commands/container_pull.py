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
    "application/vnd.oci.artifact.manifest.v1+json, "
    "application/vnd.docker.distribution.manifest.v2+json, "
    "application/vnd.docker.distribution.manifest.list.v2+json"
)

ARTIFACT_MEDIA_TYPE = "application/vnd.oci.artifact.manifest.v1+json"

INDEX_MEDIA_TYPES = frozenset({
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
})

# A manifest HEAD or GET drives zot's on-demand sync, which runs on a context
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
        failed = 0
        for index, ref in enumerate(refs, 1):
            print(f"[{index}/{total}] {ref}", flush=True)
            if not self._refresh(ref):
                failed += 1
        if failed:
            die("container-pull: "
                f"{failed} of {len(refs)} ref(s) failed:\n"
                + "\n".join(f"  - {ref}: {reason}"
                            for ref, reason in self.failures))

    def _refresh(self, ref):
        try:
            name, reference, host, remote_name = self._parse_ref(ref)
        except ValueError as error:
            self._fail(ref, str(error))
            return False
        path = f"/v2/{name}/manifests/{reference}"
        local_url = f"{self.registry_url}{path}"
        print(f"  local check: HEAD {local_url}", flush=True)
        status, local_digest, _, error = self._head(
            local_url, CHECK_TIMEOUT)
        if status == 404:
            print("  local: HTTP 404 (not cached)", flush=True)
            return self._repull(ref)
        if status in (0, 503):
            reason = error or f"HTTP {status}"
            self._fail(ref, f"local HEAD unavailable ({reason})")
            return False
        if status != 200:
            self._fail(ref, error or f"local HEAD returned HTTP {status}")
            return False
        if not local_digest:
            self._fail(ref, "local HEAD returned no digest")
            return False
        print(f"  local: HTTP {status} {local_digest}", flush=True)

        upstream_path = f"/v2/{remote_name}/manifests/{reference}"
        upstream_url = f"https://{host}{upstream_path}"
        print(f"  upstream check: HEAD {upstream_url}", flush=True)
        status, remote_digest, error = self._head_upstream(
            host, remote_name, reference)
        if status != 200:
            self._fail(ref, error or f"upstream HEAD returned HTTP {status}")
            return False
        if not remote_digest:
            self._fail(ref, "upstream HEAD returned no digest")
            return False
        print(f"  upstream: HTTP {status} {remote_digest}", flush=True)

        if local_digest == remote_digest:
            print("  remove: skipped (unchanged)", flush=True)
            print("  pull: verifying cached manifest and children", flush=True)
            return self._repull(ref)

        print(f"  remove: DELETE {local_url}", flush=True)
        if self._evict(ref):
            print(f"  pull: GET {local_url}", flush=True)
            return self._repull(ref)
        return False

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
        return self._pull_manifest(ref, name, reference, set(), ref)

    def _pull_manifest(self, ref, name, reference, seen, label):
        """GET one manifest and materialize each non-attestation child."""
        path = f"/v2/{name}/manifests/{reference}"
        result = self._get_manifest(path, label)
        status, body, media_type, timed_out, elapsed, last_status = result
        if status != 200:
            self._fail(ref, f"{label}: {self._reason(
                status, timed_out, elapsed, last_status)}")
            return False

        media_type = media_type.split(";")[0].strip()
        if media_type in INDEX_MEDIA_TYPES:
            print(f"index cached {label} (HTTP 200)")
            children = self._index_children(media_type, body)
            if children is None:
                self._fail(ref, f"{label}: index manifest body is invalid")
                return False
            complete = True
            for child in children:
                digest = child["digest"]
                if digest in seen:
                    continue
                seen.add(digest)
                child_label = self._child_label(ref, child)
                if self._is_attestation(child):
                    print(f"skipped attestation {child_label}")
                    continue
                if not self._pull_manifest(
                        ref, name, digest, seen, child_label):
                    complete = False
            if complete:
                print(f"index complete {label}")
            return complete

        if media_type == ARTIFACT_MEDIA_TYPE:
            print(f"artifact cached {label} (HTTP 200)")
            if not self._verify_artifact_blobs(ref, name, body, label):
                return False
            print(f"artifact complete {label}")
            return True

        print(f"manifest cached {label} (HTTP 200)")
        if not self._verify_image_blobs(ref, name, body, label):
            return False
        print(f"image complete {label}")
        return True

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
        started = time.monotonic()
        pull_deadline = started + self.pull_wait
        sync_retry_deadline = None
        last_result = (0, b"", "", True)
        last_completed_status = None
        timeout_logged = False
        while True:
            deadline = pull_deadline
            if sync_retry_deadline is not None:
                deadline = min(deadline, sync_retry_deadline)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                elapsed = int(time.monotonic() - started)
                return (*last_result, elapsed, last_completed_status)
            result = self._request(
                "GET", path, min(PULL_TIMEOUT, remaining))
            status, _, _, timed_out = result
            if status != 503 and not (status == 0 and timed_out):
                elapsed = int(time.monotonic() - started)
                return (*result, elapsed, last_completed_status)
            last_result = result
            now = time.monotonic()
            if status == 503:
                last_completed_status = status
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
                elapsed = int(time.monotonic() - started)
                return (*last_result, elapsed, last_completed_status)
            time.sleep(min(interval, remaining))

    def _reason(self, status, timed_out, elapsed, last_status):
        if timed_out:
            reason = f"GET timed out after {elapsed}s"
            if last_status is not None:
                reason += (f" (last completed response: HTTP "
                           f"{last_status})")
            return reason
        if status == 0:
            reason = "GET failed without an HTTP response"
            if last_status is not None:
                reason += (f" (last completed response: HTTP "
                           f"{last_status})")
            return reason
        return f"GET returned HTTP {status}"

    @staticmethod
    def _index_children(media_type, body):
        """Child descriptors of an index/list; empty for an image."""
        if media_type.split(";")[0].strip() not in INDEX_MEDIA_TYPES:
            return []
        try:
            payload = json.loads(body)
        except (TypeError, ValueError):
            return None
        if not isinstance(payload, dict):
            return None
        manifests = payload.get("manifests")
        if not isinstance(manifests, list):
            return None
        if not all(isinstance(manifest, dict)
                   and isinstance(manifest.get("digest"), str)
                   and manifest["digest"] for manifest in manifests):
            return None
        return manifests

    @staticmethod
    def _is_attestation(descriptor):
        platform = descriptor.get("platform") or {}
        if isinstance(platform, dict):
            if (platform.get("architecture") == "unknown"
                    and platform.get("os") == "unknown"):
                return True
        annotations = descriptor.get("annotations") or {}
        return (isinstance(annotations, dict)
                and annotations.get("vnd.docker.reference.type")
                == "attestation-manifest")

    @staticmethod
    def _child_label(ref, descriptor):
        platform = descriptor.get("platform") or {}
        if not isinstance(platform, dict):
            platform = {}
        architecture = platform.get("architecture") or "unknown"
        os_name = platform.get("os") or "unknown"
        media_type = descriptor.get("mediaType") or "unknown-media-type"
        return (f"{ref} child {descriptor['digest']} "
                f"({os_name}/{architecture}, {media_type})")

    @staticmethod
    def _is_nondistributable(descriptor):
        media_type = descriptor.get("mediaType", "")
        if not isinstance(media_type, str):
            return False
        return ("nondistributable" in media_type
                or "foreign.diff.tar" in media_type
                or bool(descriptor.get("urls")))

    def _verify_artifact_blobs(self, ref, name, body, label):
        try:
            manifest = json.loads(body)
        except (TypeError, ValueError):
            self._fail(ref, f"{label}: artifact manifest body is invalid")
            return False
        if not isinstance(manifest, dict):
            self._fail(ref, f"{label}: artifact manifest body is invalid")
            return False

        blobs = manifest.get("blobs")
        if not isinstance(blobs, list):
            self._fail(ref, f"{label}: artifact manifest has no blobs")
            return False
        if not all(isinstance(blob, dict) for blob in blobs):
            self._fail(ref, f"{label}: artifact manifest blob is invalid")
            return False

        descriptors = [("blob", blob) for blob in blobs]
        if "config" in manifest:
            if not isinstance(manifest["config"], dict):
                self._fail(ref, f"{label}: artifact manifest config is invalid")
                return False
            descriptors.append(("config", manifest["config"]))
        return self._verify_blobs(ref, name, descriptors, label)

    def _verify_image_blobs(self, ref, name, body, label):
        try:
            manifest = json.loads(body)
        except (TypeError, ValueError):
            self._fail(ref, f"{label}: image manifest body is invalid")
            return False
        if not isinstance(manifest, dict):
            self._fail(ref, f"{label}: image manifest body is invalid")
            return False

        config = manifest.get("config")
        layers = manifest.get("layers")
        if not isinstance(config, dict) or not isinstance(layers, list):
            self._fail(ref, f"{label}: image manifest has no config or layers")
            return False

        blobs = [("config", config)]
        for layer in layers:
            if not isinstance(layer, dict):
                self._fail(ref, f"{label}: image manifest layer is invalid")
                return False
            if not self._is_nondistributable(layer):
                blobs.append(("layer", layer))

        return self._verify_blobs(ref, name, blobs, label)

    def _verify_blobs(self, ref, name, blobs, label):
        for kind, descriptor in blobs:
            digest = descriptor.get("digest")
            size = descriptor.get("size")
            if not isinstance(digest, str) or not digest:
                self._fail(ref, f"{label}: image manifest {kind} has no "
                          "digest")
                return False
            if not isinstance(size, int) or size < 0:
                self._fail(ref, f"{label}: image manifest {kind} has invalid "
                          "size")
                return False
            url = f"{self.registry_url}/v2/{name}/blobs/{digest}"
            status, _, headers, error = self._head(url, CHECK_TIMEOUT)
            if status != 200:
                reason = error or f"HEAD returned HTTP {status}"
                self._fail(ref, f"{label}: {kind} {digest} unavailable: "
                          f"{reason}")
                return False
            length = headers.get("Content-Length") if headers else None
            try:
                actual_size = int(length)
            except (TypeError, ValueError):
                self._fail(ref, f"{label}: {kind} {digest} HEAD returned "
                          f"invalid Content-Length {length!r}")
                return False
            if actual_size != size:
                self._fail(ref, f"{label}: {kind} {digest} size mismatch: "
                          f"expected {size}, got {actual_size}")
                return False
        return True

    def _fail(self, ref, reason):
        self.failures.append((ref, reason))
        print(f"ERROR: {ref}: {reason}", file=sys.stderr)

    @staticmethod
    def _parse_ref(ref):
        if "://" in ref:
            try:
                parsed = urlsplit(ref)
            except ValueError as error:
                raise ValueError(
                    f"container-pull: invalid image URL {ref!r}") from error
            if (parsed.scheme not in ("http", "https")
                    or not parsed.netloc or not parsed.path
                    or parsed.query or parsed.fragment
                    or parsed.username is not None
                    or parsed.password is not None):
                raise ValueError(
                    f"container-pull: invalid image URL {ref!r}")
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
            raise ValueError(
                f"container-pull: invalid image ref {ref!r}")

        first, _, rest = name.partition("/")
        host = first.lower()
        if host in DOCKER_HUB_HOSTS:
            if not rest:
                raise ValueError(
                    f"container-pull: image ref has no repository: {ref!r}")
            return rest, reference, DOCKER_HUB_HOST, rest
        if "." in first or ":" in first or host == "localhost":
            if not rest:
                raise ValueError(
                    f"container-pull: image ref has no repository: {ref!r}")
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
