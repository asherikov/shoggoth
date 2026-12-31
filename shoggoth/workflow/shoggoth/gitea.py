"""Part of the shoggoth workflow package; see the package __init__ for the module map."""
import base64
import json
import sys
from urllib.parse import quote, urlencode, urlparse
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

from .http import HttpApiClient
from .util import decode_payload, die, log
from .state import params, secrets_store

class Gitea(HttpApiClient):
    def __init__(self, read_tokens=True):
        # Lazy validation: ``Parameters`` doesn't make GITEA_SERVER_URL
        # required because not every entrypoint instantiates a
        # ``Gitea`` client. When the program does construct one, the
        # env var must be set or every API call would silently target
        # ``/api/v1`` (a nonsensical URL on an empty API base). Fail
        # loudly at this natural boundary instead.
        if not params.gitea_server_url:
            die("GITEA_SERVER_URL is required for Gitea-using commands")
        self.api_url = params.gitea_server_url + "/api/v1"
        # Read the Gitea token from K8s. The ``server`` token carries the
        # site-admin scopes the maintenance scripts need. When the client
        # runs against the api-proxy the proxy replaces whatever
        # Authorization header we send with the real slave token, so an
        # empty token is acceptable in that case — see the lenience block
        # below.
        #
        # ``read_tokens=False`` skips the token read; the
        # api-proxy injects the bearer token for callers that use it.
        if read_tokens:
            self.token = (secrets_store.read("gitea/server-token",
                                             key="token") or "")
        else:
            self.token = ""
        if not self.token:
            hostname = urlparse(self.api_url).hostname or ""
            if hostname.startswith("api."):
                log("No Gitea client token configured; relying on api service proxy to inject Authorization")
            else:
                die("gitea-server-token is not readable from K8s; "
                    "grant the script's SA `get` on that Secret")
        self.domain = params.shoggoth_domain
        # Initialise to ``{}`` (not ``None``) so the ``get_*`` payload
        # accessors (``get_repo_full_name`` / ``get_pr_number`` / etc.)
        # don't ``AttributeError: 'NoneType' object has no attribute
        # 'get'`` if ``load_payload`` is never called. Callers whose
        # payload accessors read keys that may legitimately be absent
        # skip ``load_payload`` on purpose, so this default matters
        # for them too.
        self._payload = {}

    def _auth_header(self):
        """Gitea auth scheme: ``Authorization: token <T>``.

        Returned in two roles:
          - merged into ``_headers()`` (base class) for JSON endpoints
          - called directly by endpoints that build their own Request
            (e.g. ``.diff`` which wants accept: application/vnd.gitea.diff)
        """
        if self.token:
            return {"Authorization": f"token {self.token}"}
        return {}

    def _basic_headers(self):
        """HTTP Basic auth for endpoints that don't accept token auth.

        Used for /users/{name}/tokens, which requires basic auth in
        addition to the admin role.
        """
        if not self.token:
            return {"Content-Type": "application/json",
                    "accept": "application/json"}
        creds = base64.b64encode(f"admin:{self.token}".encode()).decode()
        return {"Authorization": f"Basic {creds}",
                "Content-Type": "application/json",
                "accept": "application/json"}

    # ----- payload (workflow context) --------------------------------

    def load_payload(self):
        self._payload = decode_payload(params.gitea_payload)

    def get_repo_full_name(self):
        return self._payload.get("repository", {}).get("full_name", "")

    def get_pr_action(self):
        return self._payload.get("action", "")

    def get_pr_url(self):
        return self._payload.get("pull_request", {}).get("html_url", "")

    def get_pr_number(self):
        return self._payload.get("pull_request", {}).get("number")

    def get_pr_branch(self):
        return self._payload.get("pull_request", {}).get("head", {}).get("ref", "")

    def has_review(self):
        # Gitea serialises the review field without ``omitempty``, so
        # pull_request_review_request events arrive here as
        # ``"review": null`` — the key is
        # present but the value is None. ``dict.get("review")`` returns None in
        # that case (the default-{} only fires when the key is *absent*); a
        # truthiness check is the predicate the rest of this class already
        # relies on via ``_payload.get("review") or {}``. Without the
        # truthiness check, ``is_event_by_slave_user()`` crashes with
        # AttributeError: 'NoneType' object has no attribute 'get'.
        return bool(self._payload.get("review"))

    def is_event_by_slave_user(self):
        slave_user = params.shoggoth_slave_user
        if not slave_user:
            return False
        review = self._payload.get("review") or {}
        comment = self._payload.get("comment") or {}
        sender = self._payload.get("sender") or {}
        logins = (
            (review.get("user") or {}).get("login"),
            (comment.get("user") or {}).get("login"),
            sender.get("login"),
        )
        return any(
            login == slave_user
            or (login and login.startswith("slave@"))
            for login in logins)

    def is_slave_user_reviewer(self):
        slave_user = params.shoggoth_slave_user
        candidates = {u for u in (slave_user,) if u}
        pr = self._payload.get("pull_request", {})
        requested = pr.get("requested_reviewers", [])
        if any(r.get("login") in candidates for r in requested):
            return True
        return False

    def get_ci_conclusion(self):
        return self._payload.get("workflow_run", {}).get("conclusion", "")

    def get_ci_sha(self):
        return self._payload.get("workflow_run", {}).get("head_sha", "")

    def get_ci_branch(self):
        run = self._payload.get("workflow_run") or {}
        branch = run.get("head_branch")
        if branch:
            return branch
        sha = run.get("head_sha")
        if not sha:
            return ""
        matches = [
            pr for pr in run.get("pull_requests") or []
            if isinstance(pr, dict)
            and (pr.get("head") or {}).get("sha") == sha
        ]
        branches = {
            (pr.get("head") or {}).get("ref") for pr in matches
        }
        branches.discard(None)
        branches.discard("")
        if len(matches) == 1 and len(branches) == 1:
            return branches.pop()
        return ""

    def get_ci_run_url(self):
        return self._payload.get("workflow_run", {}).get("html_url", "")

    def get_ci_run_id(self):
        return self._payload.get("workflow_run", {}).get("id")

    def get_ci_run_attempt(self):
        return self._payload.get("workflow_run", {}).get("run_attempt")

    def get_ci_workflow_name(self):
        return self._payload.get("workflow", {}).get("name", "")

    def get_ci_workflow_path(self):
        return self._payload.get("workflow", {}).get("path", "")

    def get_open_pull_requests(self, repo):
        items, error = self.get_list(
            f"repos/{repo}/pulls", params={"state": "open"})
        if error is not None:
            die(f"failed to list open pull requests for {repo}: {error}")
        return items

    def merge_pull_request(self, repo, number, head_commit_id):
        result = self.post(f"repos/{repo}/pulls/{number}/merge", {
            "do": "fast-forward-only",
            "head_commit_id": head_commit_id,
        })
        if result is None:
            die(f"failed to merge pull request #{number} for {repo}")
        return result

    # get/post/patch/delete/put/status inherited from HttpApiClient.

    # ----- CI logs (workflow) ----------------------------------------

    def get_ci_jobs(self, repo, run_id, run_attempt=None):
        jobs = []
        page = 1
        path = f"repos/{repo}/actions/runs/{run_id}/jobs"
        if run_attempt and run_attempt > 0:
            path = f"repos/{repo}/actions/runs/{run_id}/attempts/{run_attempt}/jobs"
        while True:
            data = self.get(
                path,
                params={"page": page, "limit": 50})
            if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
                die(f"failed to list CI jobs for {repo} run {run_id}")
            batch = data["jobs"]
            jobs.extend(batch)
            if len(batch) < 50:
                return jobs
            page += 1

    def get_ci_job_log(self, repo, job_id):
        if not job_id:
            die("CI logs unavailable: no job ID")
        url = f"{self.api_url}/repos/{repo}/actions/jobs/{job_id}/logs"
        req = Request(url, headers=self._auth_header())
        try:
            with urlopen(req, timeout=HttpApiClient.HTTP_TIMEOUT) as resp:
                return resp.read().decode(errors="replace")
        except HTTPError as e:
            if e.code == 404:
                return None
            die(f"CI logs unavailable for job {job_id}: {e}")
        except (URLError, OSError) as e:
            die(f"CI logs unavailable for job {job_id}: {e}")

    # ----- repo file lookup (workflow) -------------------------------

    def get_file(self, repo, filepath, ref=None):
        params = {}
        if ref:
            params["ref"] = ref
        url, headers = self._resolve(
            f"repos/{repo}/contents/{filepath}", headers=self._headers())
        if params:
            url += "?" + urlencode(params)
        log(f"GET {url}")
        try:
            with urlopen(Request(url, headers=headers),
                         timeout=self.HTTP_TIMEOUT) as response:
                data = json.loads(response.read().decode())
                log(f"GET {url} -> {response.status}")
        except HTTPError as error:
            if error.code == 404:
                return None
            die(f"failed to read {filepath} from {repo}: HTTP {error.code}")
        except (URLError, OSError, json.JSONDecodeError) as error:
            die(f"failed to read {filepath} from {repo}: {error}")
        if not isinstance(data, dict) or not isinstance(data.get("content"), str):
            die(f"invalid contents response for {filepath} from {repo}")
        try:
            return base64.b64decode(
                "".join(data["content"].split()), validate=True).decode()
        except (ValueError, UnicodeError) as error:
            die(f"invalid contents encoding for {filepath} from {repo}: {error}")

    # ----- repo helpers (workflow) -----------------------------------

    def find_repo(self, query, limit=50):
        def fetch_page(page, limit):
            data = self.get("repos/search",
                            params={"q": query, "limit": limit, "page": page})
            if data is None:
                return None
            return data.get("data", [])
        repos = self._paginate(fetch_page, limit)

        if len(repos) == 0:
            die(f"no repository found in gitea for project '{query}'")
        if len(repos) > 1:
            names = ", ".join(r.get("full_name", "?") for r in repos)
            die(f"multiple repositories found for project '{query}': {names}")

        clone_url = repos[0].get("ssh_url")
        if not clone_url:
            die(f"repository '{repos[0].get('full_name', '?')}' has no SSH clone URL")
        return clone_url, repos[0].get("full_name")

    def get_default_branch(self, repo_full):
        data = self.get(f"repos/{repo_full}")
        if data is None:
            return "main"
        return data.get("default_branch", "main")

    def get_repo(self, repo_full):
        return self.get(f"repos/{repo_full}")

    def compare_commits(self, repo_full, base, head, page=1, limit=50):
        path = (f"repos/{repo_full}/compare/"
                f"{quote(base, safe='')}...{quote(head, safe='')}")
        data = self.get(path, params={"page": page, "limit": limit})
        if not isinstance(data, dict) or not isinstance(data.get("commits"), list):
            return None
        return data["commits"]

    def can_push(self, repo_full):
        """True if the authenticated user has push permission on
        ``repo_full``. Reads the Gitea ``permissions`` block in the
        repo metadata (``GET /repos/{owner}/{repo}``); the field is
        present when the caller has any access to the repo and
        names ``pull`` / ``push`` / ``admin`` / ``maintain`` /
        ``triage`` booleans.

        Returns ``None`` (not False) on lookup failure — the
        caller distinguishes "Gitea said no" from "we don't know".
        """
        data = self.get_repo(repo_full)
        if not data:
            return None
        perms = data.get("permissions") or {}
        return bool(perms.get("push"))

    def ensure_pull_requests_enabled(self, repo_full):
        data = self.get(f"repos/{repo_full}")
        if data is None:
            return
        if data.get("has_pull_requests"):
            return
        log(f"ensure_pull_requests_enabled: enabling pulls on {repo_full}")
        result = self.patch(f"repos/{repo_full}", {"has_pull_requests": True})
        if result is None:
            print(f"WARNING: failed to enable pulls on {repo_full}", file=sys.stderr)
            return
        return result

    @staticmethod
    def review_comment_anchor(comment):
        position = comment.get("position") or 0
        original_position = comment.get("original_position") or 0
        if position:
            return comment.get("path", "unknown"), position, False
        if original_position:
            return comment.get("path", "unknown"), original_position, True
        return comment.get("path", "unknown"), None, False

    @staticmethod
    def _matches_review_anchor(comment, path, line, original):
        if comment.get("path") != path:
            return False
        if original:
            return (not (comment.get("position") or 0)
                    and (comment.get("original_position") or 0) == line)
        return (comment.get("position") or 0) == line

    def get_unresolved_review_comments(self, repo, pr_number,
                                       is_command_comment=None):
        """Return the PR's unresolved review-comment threads.

        Each returned thread is a dict with ``id`` (the root
        comment's id, the resolve target), ``review_id``, ``path``,
        ``line`` (the ``position`` value for current-side comments or
        ``original_position`` for old-side comments), ``original``
        (whether the anchor is on the old side), ``body`` (comment
        bodies combined and sorted by comment id) and ``commit_id``
        (the root comment's ``CommitSHA``). Threads are scoped by
        review, path, line and side, matching Gitea's conversation
        model.
        Resolution is evaluated per THREAD using its top-most
        comment: only a resolver on the root comment closes the
        conversation. Resolver metadata on a reply does not
        resolve the thread.

        ``is_command_comment`` is an optional predicate applied to
        each comment body: comments that are slash-command
        invocations are triggers for the command handlers, not
        review comments to address, so they are dropped from the
        thread bodies (and a thread left with nothing but
        commands is dropped entirely).
        """
        slave_user = params.shoggoth_slave_user
        all_reviews = self._paginate(lambda page, limit: self.get(
            f"repos/{repo}/pulls/{pr_number}/reviews",
            params={"page": page, "limit": limit}))

        trusted_users = set(
            params.shoggoth_trusted_users.split(","))
        trusted_users.discard(slave_user)

        threads = {}
        for review in all_reviews:
            review_id = review.get("id")
            if review_id is None:
                continue
            comments = self._paginate(lambda page, limit: self.get(
                f"repos/{repo}/pulls/{pr_number}/reviews/{review_id}/comments",
                params={"page": page, "limit": limit}))
            for c in comments:
                path, line, original = self.review_comment_anchor(c)
                comment_id = c.get("id") if line is None else None
                thread_key = (review_id, path, line, original, comment_id)
                threads.setdefault(thread_key, []).append(c)

        result = []
        for thread_key, thread_comments in threads.items():
            thread_comments.sort(key=lambda c: c.get("id", 0))
            if thread_comments[0].get("resolver"):
                continue
            if is_command_comment is not None:
                thread_comments = [
                    c for c in thread_comments
                    if not is_command_comment(c.get("body", ""))]
                if not thread_comments:
                    continue
            review_id, path, line, original, _ = thread_key
            has_trusted = any(
                c.get("user", {}).get("login") in trusted_users
                for c in thread_comments)
            if not has_trusted:
                continue

            combined_body = "\n\n".join(
                c.get("body", "") for c in thread_comments)
            root_comment = thread_comments[0]
            result.append({
                "id": root_comment.get("id"),
                "review_id": review_id,
                "path": path,
                "line": line,
                "original": original,
                "body": combined_body,
                "commit_id": root_comment.get("commit_id") or "",
            })

        return result

    def get_pr_review_comments(self, repo, pr_number, review_id):
        return self._paginate(lambda page, limit: self.get(
            f"repos/{repo}/pulls/{pr_number}/reviews/{review_id}/comments",
            params={"page": page, "limit": limit}))

    def get_pr_review_thread(self, repo, pr_number, review_id, path, line,
                             is_command_comment=None, original=False):
        """Fetch a SINGLE review-comment thread on a PR,
        identified by its ``(review_id, path, line)`` anchor.
        Returns a thread dict with the combined body of all
        participants, or ``None`` if no such thread exists
        (or its top-most comment is resolved).

        The Gitea REST API exposes comments for one review via
        ``GET /repos/{owner}/{repo}/pulls/{index}/reviews/{id}/comments``.
        Replies retain the parent comment's review id, so fetching
        that review and filtering to ``(path, line)`` returns exactly
        the requested conversation.

        Returned thread dict shape (matches
        ``get_unresolved_review_comments`` so the
        downstream ``/do`` handler can use either
        source interchangeably). ``original`` selects
        old-side anchors stored in ``original_position``:

          - ``id``: the id of the FIRST comment in
            the thread (used by ``resolve_comment``
            to mark the thread resolved)
          - ``review_id``: the review id of the
            first comment
          - ``path``: the path (always equal to the
            ``path`` arg)
          - ``line``: the line (always equal to the
            ``line`` arg)
          - ``body``: combined comment bodies, format
            ``body1\\n\\nbody2\\n…``, sorted by comment id
            ascending

        Returns ``None`` if the PR has no review comments at
        the requested ``(review_id, path, line)`` anchor, the
        thread's top-most comment is resolved, or every comment
        in it is a slash-command invocation dropped by
        ``is_command_comment``.
        """
        if review_id is None:
            return None
        comments = self._paginate(lambda page, limit: self.get(
            f"repos/{repo}/pulls/{pr_number}/reviews/{review_id}/comments",
            params={"page": page, "limit": limit}))
        thread_comments = sorted(
            [c for c in comments
             if self._matches_review_anchor(c, path, line, original)],
            key=lambda c: c.get("id", 0))

        if not thread_comments or thread_comments[0].get("resolver"):
            return None

        if is_command_comment is not None:
            thread_comments = [
                c for c in thread_comments
                if not is_command_comment(c.get("body", ""))]

        if not thread_comments:
            return None

        combined_body = "\n\n".join(
            c.get("body", "") for c in thread_comments)
        root_comment = thread_comments[0]
        return {
            "id": root_comment.get("id"),
            "review_id": review_id,
            "path": path,
            "line": line,
            "original": original,
            "body": combined_body,
            "commit_id": root_comment.get("commit_id") or "",
        }

    def find_review_comment_by_id(self, repo, pr_number, comment_id):
        """Return the ``PullReviewComment`` dict for the given
        database id, or ``None`` if no review comment with that
        id exists on the PR.

        The webhook payload for an inline review comment carries only
        the comment ``id`` — ``path``/``position`` are not serialised
        on that path — so the inline anchor is recovered here by id
        lookup rather than read off the payload.

        Gitea does not expose a "review comment by id"
        endpoint — the only list-comment route is
        ``GET /repos/{o}/{r}/pulls/{n}/reviews/{id}/comments``,
        which requires the review id in the path. This method
        enumerates reviews and per-review comments looking for
        a match. Single-shot match by ``comment.id`` is the
        cheapest reliable signal; the alternative — relying on
        a heuristic like "newest code comment in this PR" —
        would race against pending agent runs from a parallel
        trigger.

        Returns ``None`` when:
          - ``comment_id`` is falsy (no id on the webhook, e.g.
            a deleted-comment payload, or a non-PR-comment
            event that shares the dispatch path),
          - the PR has no reviews (so the enumeration is empty),
          - the id does not appear in any review's comment list
            — typical for a top-level PR comment whose
            ``Type == CommentTypeComment`` and which therefore
            is never returned by ``/reviews/{id}/comments``.
        """
        if not comment_id:
            return None
        all_reviews, error = self.get_list(
            f"repos/{repo}/pulls/{pr_number}/reviews")
        if error is not None:
            die(f"failed to look up review comment {comment_id}: {error}")
        for review in all_reviews:
            review_id = review.get("id")
            if review_id is None:
                continue
            comments, error = self.get_list(
                f"repos/{repo}/pulls/{pr_number}/reviews/{review_id}/comments")
            if error is not None:
                die(f"failed to look up review comment {comment_id}: {error}")
            for c in comments:
                if c.get("id") == comment_id:
                    return c
        return None

    def resolve_comment(self, repo, comment_id):
        """Mark the review-comment thread rooted at ``comment_id`` resolved.

        Gitea answers this endpoint with an EMPTY body (the resolve is
        applied and the thread closes, but no resource is rendered
        back), so the JSON-body ``post()`` helper cannot be used here:
        its ``json.loads`` on the empty body raises
        ``JSONDecodeError``, ``_http_warn`` swallows it and returns
        ``None``, which would report a SUCCESSFUL resolve as
        "resolve failed".

        ``_send_status`` keys the outcome off the HTTP status code
        instead of the body, and returns ``True`` on a 2xx — the
        """
        return self._send_status(
            "POST", f"repos/{repo}/pulls/comments/{comment_id}/resolve", {})

    def get_pr(self, repo, pr_number):
        return self.get(f"repos/{repo}/pulls/{pr_number}")

    def list_pr_reviews(self, repo, pr_number):
        """Fetch every review on the PR, including pending
        drafts.

        Hits ``GET /repos/{repo}/pulls/{n}/reviews``
        paginated by the same ``_paginate`` pattern used
        by the other list endpoints in this class — the
        route returns the full list in one page on Gitea,
        but paging future-proofs the call against a
        higher review count).

        Each list item carries at least:
          - ``id`` (int64)
          - ``user`` with ``login``
          - ``state`` — one of the ``ReviewStateType``
            constants defined in
            ``modules/structs/pull_review.go``: ``PENDING``
            (a draft the user hasn't submitted; does NOT
            count as "review submitted"), ``COMMENT``,
            ``APPROVED``, ``REQUEST_CHANGES``,
            ``REQUEST_REVIEW`` (a re-request; Gitea uses
            this state for a reviewer who's been
            re-requested after their previous submission,
            so it does NOT indicate a fresh review is
            available)
          - ``commit_id`` (the head SHA the review was
            posted against; only present for submitted
            reviews — pending drafts omit it)
          - ``submitted_at``

        ``REQUEST_REVIEW`` and ``PENDING`` count as
        not-submitted, so a pending draft or a
        previously-dismissed re-request leaves the door
        open for a fresh review.

        Returns ``[]`` on transport failure: a failed
        listing is reported as "no reviews", which errs
        on the side of running again rather than skipping
        a real first request.
        """
        reviews = self._paginate(lambda page, limit: self.get(
            f"repos/{repo}/pulls/{pr_number}/reviews",
            params={"page": page, "limit": limit}))
        return reviews if reviews is not None else []

    # States that count as "review submitted" per the
    # ``ReviewStateType`` enum in Gitea's
    # ``modules/structs/pull_review.go``. ``PENDING`` and
    # ``REQUEST_REVIEW`` are intentionally excluded:
    #   - ``PENDING`` is a draft the user hasn't published.
    #   - ``REQUEST_REVIEW`` is the placeholder row Gitea
    #     creates when a reviewer is requested; a
    #     re-request can also yield a fresh ``REQUEST_REVIEW``
    #     row even after a previous submission, so trusting
    #     it would incorrectly skip a re-review of a new
    #     head.
    _SUBMITTED_REVIEW_STATES = frozenset(
        {"COMMENT", "APPROVED", "REQUEST_CHANGES"})

    def resolve_submitted_review(self, repo, pr_number, review):
        review_id = review.get("id")
        is_review_comment = review.get("type") == "pull_request_review_comment"
        if (review_id is not None
                and not is_review_comment
                and review.get("state") in self._SUBMITTED_REVIEW_STATES):
            return review

        reviews = self.list_pr_reviews(repo, pr_number) or []
        if review_id is not None and not is_review_comment:
            for candidate in reviews:
                if (candidate.get("id") == review_id
                        and candidate.get("state") in self._SUBMITTED_REVIEW_STATES):
                    return candidate
            return None

        pr = self._payload.get("pull_request") or {}
        head_sha = (review.get("commit_id")
                    or (pr.get("head") or {}).get("sha"))
        submitted_at = (review.get("submitted_at")
                        or review.get("updated_at"))
        author = ((review.get("user") or {}).get("login")
                  or (self._payload.get("sender") or {}).get("login"))
        if not author or not head_sha:
            return None
        candidates = [
            candidate for candidate in reviews
            if candidate.get("state") in self._SUBMITTED_REVIEW_STATES
            and (candidate.get("user") or {}).get("login") == author
            and candidate.get("commit_id") == head_sha
        ]
        if review.get("state") in self._SUBMITTED_REVIEW_STATES:
            candidates = [
                candidate for candidate in candidates
                if candidate.get("state") == review.get("state")
            ]
        has_body = "body" in review or "content" in review
        if has_body:
            review_body = review.get("body")
            if review_body is None:
                review_body = review.get("content")
            candidates = [
                candidate for candidate in candidates
                if candidate.get("body") == review_body
            ]
        if submitted_at:
            candidates = [
                candidate for candidate in candidates
                if submitted_at in (candidate.get("submitted_at"),
                                    candidate.get("updated_at"))
            ]
        if len(candidates) != 1:
            return None
        return candidates[0]

    def slave_has_submitted_review_on_head(self, slave_user, head_sha):
        """Return ``True`` iff ``slave_user`` has at least
        one submitted review on the PR's current head
        SHA.

        "Submitted" is the union of the states that
        Gitea's ``ReviewStateType`` enum marks as final
        reviewer output (``COMMENT`` / ``APPROVED`` /
        ``REQUEST_CHANGES``). The check is additionally
        scoped to ``commit_id == head_sha`` so that a
        previously-submitted review against an older head
        does NOT count as covering the current head — a
        push between the submission and the re-request
        drops the old review out of scope, even though
        the row still sits in the table.

        Returns ``False`` when:
          - ``list_pr_reviews`` returned ``[]`` (e.g.
            the API call failed, which reads as "no submitted
            review" — the safe default for a first
            request),
          - the slave has no rows at all on this PR,
          - every slave row is a ``PENDING`` /
            ``REQUEST_REVIEW`` placeholder,
          - every submitted row targets a different head
            SHA.
        """
        if not slave_user or not head_sha:
            return False
        pr = self._payload.get("pull_request", {}) or {}
        repo = pr.get("base", {}).get("repo", {}).get("full_name", "")
        pr_number = pr.get("number")
        if not repo or not pr_number:
            return False
        reviews = self.list_pr_reviews(repo, pr_number) or []
        for r in reviews:
            if (r.get("state") in self._SUBMITTED_REVIEW_STATES
                    and r.get("commit_id") == head_sha
                    and (r.get("user") or {}).get("login") == slave_user):
                return True
        return False

    def get_pr_files(self, repo, pr_number):
        return self._paginate(lambda page, limit: self.get(
            f"repos/{repo}/pulls/{pr_number}/files",
            params={"page": page, "limit": limit}))

    def get_pr_diff_text(self, repo, pr_number):
        """Fetch the unified diff rendered by Gitea at .diff endpoint.
        Returns the diff as a string, or None on failure.
        """
        url = f"{self.api_url}/repos/{repo}/pulls/{pr_number}.diff"
        req = Request(url, headers={**self._auth_header(),
                                     "accept": "application/vnd.gitea.diff"})
        try:
            with urlopen(req, timeout=HttpApiClient.HTTP_TIMEOUT) as resp:
                return resp.read().decode()
        except (HTTPError, URLError, OSError) as e:
            log(f"get_pr_diff_text: failed to fetch {url}: {e}")
            return None

    def post_pr_review(self, repo, pr_number, body, event="COMMENT"):
        return self.post(f"repos/{repo}/pulls/{pr_number}/reviews", {
            "body": body,
            "event": event,
        })

    def reply_to_pr_review_comment(self, repo, pr_number, comment_id, body):
        return self.post(
            f"repos/{repo}/pulls/{pr_number}/comments/{comment_id}/replies",
            {"body": body})

    def post_pr_review_with_inline(self, repo, pr_number, body, event,
                                    comments, commit_id):
        """Post a single review carrying the summary body plus a list
        of inline comments anchored to diff positions.

        ``comments`` is a list of dicts, each ``{path, body,
        new_position}`` (Gitea also accepts ``old_position`` or
        ``position``; the format helper here only emits
        ``new_position`` because the agent's ``line`` is the new-
        file line number). ``commit_id`` is the head SHA the
        comments anchor against; without it Gitea 422s on the
        first inline comment.

        Returns the parsed JSON response on success, or
        ``None`` on any HTTP / network failure (handled by
        ``http_post_json``). Gitea rejects the whole review
        when any inline comment references a non-existent
        ``(path, position)``, so a failure here means every
        inline comment in the batch was rejected — the caller
        falls back to ``post_pr_review_chunked`` (body only)
        and the inline comments are lost.
        """
        payload = {
            "body": body,
            "event": event,
            "commit_id": commit_id,
            "comments": comments,
        }
        return self.post(f"repos/{repo}/pulls/{pr_number}/reviews",
                          payload)

    def post_pr_review_chunked(self, repo, pr_number, body, event="COMMENT",
                               chunk_size=60000):
        if len(body) <= chunk_size:
            return self.post_pr_review(repo, pr_number, body, event)
        parts = []
        remaining = body
        while remaining:
            if len(remaining) <= chunk_size:
                parts.append(remaining)
                break
            cut = remaining.rfind("\n\n", 0, chunk_size)
            if cut == -1:
                cut = remaining.rfind("\n", 0, chunk_size)
            if cut == -1:
                cut = chunk_size
            parts.append(remaining[:cut])
            remaining = remaining[cut:].lstrip("\n")
        total = len(parts)
        for i, part in enumerate(parts):
            prefix = f"**Part {i+1}/{total}**\n\n" if total > 1 else ""
            evt = event if i == 0 else "COMMENT"
            log(f"pr-review: posting review part {i+1}/{total} "
                f"(length={len(part)})")
            result = self.post_pr_review(repo, pr_number, prefix + part, evt)
            if result is None:
                return None
        return True

    # ----- slash command helpers (workflow) --------------------------

    def request_reviewer(self, repo, pr_number, username):
        """Request a review from ``username`` on the given PR.

        Re-requests are handled by gating on the slave's existing
        review state (see
        ``slave_has_submitted_review_on_head``); no symmetric
        DELETE clears the request.
        symmetric DELETE.
        """
        return self.post(
            f"repos/{repo}/pulls/{pr_number}/requested_reviewers",
            {"reviewers": [username]})

    def post_pr_comment(self, repo, pr_number, body):
        """Post an issue-style comment on a PR.

        Distinct from ``post_pr_review`` (which posts a review with a
        verdict on the PR's review tab). Issue comments are top-level
        top-level timeline comments.
        """
        return self.post(f"repos/{repo}/issues/{pr_number}/comments",
                          {"body": body})

    def get_pr_comment_body(self):
        """Return the body of the comment in the current PR payload.

        Returns an empty string when the payload has no comment field
        (e.g. a non-comment PR event). Caller is responsible for
        stripping whitespace.
        """
        comment = self._payload.get("comment") or {}
        return comment.get("body") or ""

    def get_pr_commenter_login(self):
        """Return the login of the user who submitted the comment
        that triggered the workflow event.

        Reads ``payload.sender.login`` — Gitea populates ``sender``
        for every ``pull_request_comment`` / ``pull_request_review``
        / ``issues`` / ``pull_request`` event. Returns the empty
        string when the payload has no ``sender`` (e.g. a
        synthetic / non-user event); the empty string means no
        attribution is available.
        """
        return self._payload.get("sender", {}).get("login", "")

    def post_pr_comment_attributed(self, repo, pr_number, body):
        """Post a slash-command response comment prefixed with the
        triggering commenter's login.

        Prefixes the body with ``@user,`` so the PR-thread
        reader (and the Gitea notification fan-out, which
        fires on the ``@`` mention) can tell at a glance
        which slash command invocation the bot is
        responding to. Multiple users can post slash commands
        on the same PR over its lifetime, and each response is
        otherwise indistinguishable without the attribution.

        Empty ``sender`` (synthetic event, unrecognised
        payload) falls through to a plain ``post_pr_comment`` —
        the prefix is suppressed rather than emitting a stray
        ``@``.

        Returns the ``post_pr_comment`` result unchanged (the
        underlying comment JSON or ``None`` on failure).
        """
        commenter = self.get_pr_commenter_login()
        if not commenter:
            return self.post_pr_comment(repo, pr_number, body)
        attributed = f"@{commenter}, {body}"
        return self.post_pr_comment(repo, pr_number, attributed)

    # ----- orgs / org-hooks (maintenance) ----------------------------

    def list_orgs(self):
        return self._paginate(lambda page, limit: self.get(
            "orgs", params={"page": page, "limit": limit}))

    def list_org_repos(self, org):
        return self._paginate(lambda page, limit: self.get(
            f"orgs/{org}/repos", params={"page": page, "limit": limit}))

    def list_org_hooks(self, org):
        return self._paginate(lambda page, limit: self.get(
            f"orgs/{org}/hooks", params={"page": page, "limit": limit}))

    def delete_org_hook(self, org, hook_id):
        return self.delete(f"orgs/{org}/hooks/{hook_id}")

    def create_org_hook(self, org, url, events, secret=None):
        config = {"content_type": "json", "url": url}
        if secret:
            config["secret"] = secret
        return self.post(f"orgs/{org}/hooks", {
            "active": True,
            "config": config,
            "events": events,
            "type": "gitea",
        })

    def create_org(self, username, full_name=None):
        return self.post("orgs", {"username": username, "full_name": full_name or username})

    def list_branches(self, repo_full):
        return self._paginate(lambda page, limit: self.get(
            f"repos/{repo_full}/branches", params={"page": page, "limit": limit}))

    def list_tags(self, repo_full):
        return self._paginate(lambda page, limit: self.get(
            f"repos/{repo_full}/tags", params={"page": page, "limit": limit}))

    # ----- branch protection (maintenance) ---------------------------
    #
    # Gitea stores per-branch protection rules in
    # ``/repos/{owner}/{repo}/branch_protections``. The relevant
    # fields for the slave's force-push path are ``enable_push``
    # (whether push is restricted to the whitelist), ``enable_force_push``
    # (whether force-push is allowed for those who can push),
    # ``whitelist_users`` (the explicit allow-list of users when
    # ``enable_push`` is true) and ``whitelist_teams`` (same, for
    # teams). The list endpoint paginates, the get/patch endpoints
    # are keyed on the protected branch name and *not* on a numeric
    # id — the path is ``/branch_protections/{name}`` with ``name``
    # URL-encoded. PATCH on an existing rule is a partial update;
    # any field omitted from the body is left unchanged.
    #
    # The ``slave-access`` step calls these to ensure the slave can
    # force-push to any protected branch in any mirrored repo: it
    # sets ``enable_force_push=true`` (so a ``write`` user can
    # force-push when ``enable_push`` is false) and appends the
    # slave to ``whitelist_users`` (so the slave can force-push
    # when ``enable_push`` is true and the whitelist is the only
    # path to push at all).

    def list_branch_protections(self, repo_full):
        return self._paginate(lambda page, limit: self.get(
            f"repos/{repo_full}/branch_protections",
            params={"page": page, "limit": limit}))

    def get_branch_protection(self, repo_full, branch_name):
        return self.get(
            f"repos/{repo_full}/branch_protections/{branch_name}")

    def update_branch_protection(self, repo_full, branch_name, **fields):
        """PATCH ``/repos/{owner}/{repo}/branch_protections/{branch}``.

        Accepts any subset of the Gitea protection fields. Pass
        ``whitelist_users=[...]`` to replace the list (Gitea
        treats the field as a full set on PATCH, not a diff); the
        caller is responsible for computing the desired end state
        and passing the merged list in one call.
        """
        return self.patch(
            f"repos/{repo_full}/branch_protections/{branch_name}",
            fields)

    def is_org_member(self, org, username):
        return self.status(f"orgs/{org}/members/{username}") == 204

    def list_org_teams(self, org):
        return self._paginate(lambda page, limit: self.get(
            f"orgs/{org}/teams", params={"page": page, "limit": limit}))

    def add_org_member(self, org, username):
        teams = self.list_org_teams(org)
        if not teams:
            print(f"WARNING: No teams found for org '{org}'", file=sys.stderr)
            return False
        ok = True
        for team in teams:
            permission = team.get("permission", "")
            if permission in ("owner", "admin"):
                continue
            team_id = team.get("id")
            if team_id is None:
                continue
            if not self.put(f"teams/{team_id}/members/{username}"):
                ok = False
        return ok

    def find_team_by_name(self, org, name):
        """Return the team dict for ``org``/``name`` or ``None``.

        Uses ``GET /orgs/{org}/teams/search?q={name}`` and matches on
        the exact lowercased team name. Gitea's search endpoint
        returns up to 10 teams whose name, description, or lower_name
        contain the query; the case-insensitive equality check is
        the only safe way to avoid a "shoggoth-slave-push" prefix
        matching "shoggoth-slave-push-archive". Returns ``None``
        on 404, on a non-200 status, on a transport failure, or when
        the search returns no team with that exact name — callers
        treat every ``None`` outcome identically and fall through to
        the create path. Distinguishing "found a team" from
        "anything else" is the caller's only contract here.

        The response is the ``SearchTeam`` envelope
        ``{"data": [...], "ok": true}`` (Gitea wraps the
        /orgs/:org/teams/search result the same way the users
        search endpoint does — without unwrapping this, a 200 OK
        with a real team is misread as "no team found" and the
        422-recovery path in SlaveAccess._ensure_push_teams
        fails to recover from a concurrent create).
        """
        data = self.get(f"orgs/{org}/teams/search",
                        params={"q": name, "limit": 10})
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            data = data["data"]
        if not isinstance(data, list):
            return None
        want = name.lower()
        for team in data:
            if (team.get("name", "").lower() == want
                    or team.get("lower_name") == want):
                return team
        return None

    def create_team(self, org, name, permission="write",
                    includes_all_repositories=True,
                    units=None):
        """Create ``name`` in ``org`` with the given permission and
        team-repo scope. Returns the new team dict on 201, ``None``
        on any other outcome (the 422 "team already exists" is the
        expected outcome on a re-run and the caller must check
        ``find_team_by_name`` to recover).

        ``includes_all_repositories=True`` (the default) makes the
        team auto-grant access to every existing and future repo in
        the org, so the script does not have to add the team to each
        repo individually. ``NewTeam`` walks the org repos and
        calls ``addRepositoryToTeam`` (which calls
        ``RecalculateTeamAccesses``) for each one, so the
        ``Access`` table is populated for every existing repo at
        create-time. Future repos picked up by the
        ``includes_all_repositories`` watch are not visible here,
        but the in-org mirror-sync adds them to the team's
        ``team_repo`` rows anyway and triggers a recalc through
        the same path.
        """
        payload = {
            "name": name,
            "permission": permission,
            "includes_all_repositories": includes_all_repositories,
            "units": units or ["repo.code", "repo.issues",
                               "repo.pulls", "repo.releases"],
        }
        return self.post(f"orgs/{org}/teams", payload)

    def update_team(self, team_id, **fields):
        """PATCH ``/teams/{id}`` with ``fields`` (permission, units,
        includes_all_repositories, etc.). Returns the parsed
        response body on 200, ``None`` on any other outcome. Used
        to upgrade an existing team to ``includes_all_repositories``
        if it was created without that flag.
        """
        return self.patch(f"teams/{team_id}", fields)

    def migrate_repo(self, clone_addr, repo_name, repo_owner, description=""):
        return self.post("repos/migrate", {
            "clone_addr": clone_addr,
            "description": description,
            "issues": False,
            "labels": False,
            "milestones": False,
            "mirror": False,
            "private": False,
            "pull_requests": False,
            "releases": False,
            "repo_name": repo_name,
            "repo_owner": repo_owner,
            "service": "git",
            "wiki": False,
        })

    def add_repo_collaborator(self, repo_full, username, permission="write"):
        return self.put(f"repos/{repo_full}/collaborators/{username}",
                        payload={"permission": permission})

    def is_repo_collaborator(self, repo_full, username):
        code = self.status(f"repos/{repo_full}/collaborators/{username}")
        return code == 204

    def delete_repo_collaborator(self, repo_full, username):
        """``DELETE /repos/{owner}/{repo}/collaborators/{username}``.

        Returns ``True`` on 204 (the user was a collaborator and
        is now gone) and ``True`` on 404 (the user was not a
        collaborator — idempotent). ``False`` on any other
        transport / status error.
        """
        # ``_send_status`` returns ``True`` on 2xx and ``None``
        # (via ``_http_warn``) on HTTPError/URLError/OSError.
        # Gitea returns 204 on a successful delete and 404 when
        # the user was not a collaborator; both are acceptable
        # outcomes for the force-refresh path. We can't tell 204
        # and 404 apart with the boolean ``_send_status`` returns
        # (it collapses 2xx to True and 4xx/5xx to None), so a
        # more nuanced check is not possible without a status-code
        # variant. The boolean is enough here: the request only
        # needs to reach Gitea and either delete the
        # collaborator or confirm absence.
        return bool(self._send_status(
            "DELETE", f"repos/{repo_full}/collaborators/{username}"))

    def get_repo_collaborator_permission(self, repo_full, username):
        """Return ``username``'s effective permission on ``repo_full``.

        Calls ``GET /repos/{owner}/{repo}/collaborators/{collaborator}/permission``
        which returns the *effective* role — the maximum of the direct
        collaborator permission and any team-based permission the user
        inherits through org membership. Gitea documents the role as
        one of ``read`` / ``write`` / ``admin`` / ``owner``.

        Returns the role string when the user has any access; ``None``
        when the user is not a collaborator (404) or the lookup failed
        (HTTP/URL/OS error). Callers that need to distinguish "not a
        collaborator" from "lookup failed" should fall through to the
        ``add_repo_collaborator`` path: the PUT endpoint is idempotent
        and accepts an existing collaborator, so retrying with a write
        payload upgrades their permission on success and surfaces the
        underlying transport error on failure.
        """
        url, hdrs = self._resolve(
            f"repos/{repo_full}/collaborators/{username}/permission")
        try:
            with urlopen(Request(url, headers=hdrs),
                         timeout=HttpApiClient.HTTP_TIMEOUT) as resp:
                body = resp.read().decode()
                log(f"GET {url} -> {resp.status}")
                if not body:
                    return None
                data = json.loads(body)
        except HTTPError as e:
            if e.code == 404:
                log(f"GET {url} -> 404 (not a collaborator)")
                return None
            self._http_warn(f"GET {url}", e)
            return None
        except (URLError, OSError, json.JSONDecodeError) as e:
            self._http_warn(f"GET {url}", e)
            return None
        role = data.get("role") if isinstance(data, dict) else None
        return role if isinstance(role, str) else None

    # ----- user tokens / SSH keys / admin (maintenance) --------------

    def list_user_tokens(self, username):
        return self._paginate(lambda page, limit: self.get(
            f"users/{username}/tokens",
            headers=self._basic_headers(),
            params={"page": page, "limit": limit}))

    def create_user_token(self, username, name, scopes):
        return self.post(
            f"users/{username}/tokens",
            {"name": name, "scopes": scopes},
            headers=self._basic_headers())

    def delete_user_token(self, username, token_id):
        return self.delete(
            f"users/{username}/tokens/{token_id}",
            headers=self._basic_headers())

    def list_user_ssh_keys(self, username):
        return self._paginate(lambda page, limit: self.get(
            f"users/{username}/keys",
            params={"page": page, "limit": limit}))

    def create_user_ssh_key(self, username, title, key):
        url = f"{self.api_url}/admin/users/{username}/keys"
        status, body, parsed = self.http_post_json_with_status(
            url,
            {"title": title, "key": key},
            headers={"Authorization": f"token {self.token}"})
        if 200 <= status < 300:
            return True, status, body, parsed
        print(f"WARNING: HTTP POST {url} failed: {status}: {body}",
              file=sys.stderr)
        return False, status, body, parsed

    def list_admin_keys(self):
        return self._paginate(lambda page, limit: self.get(
            "admin/keys", params={"page": page, "limit": limit}))

    def delete_admin_key(self, key_id):
        return self.delete(f"admin/keys/{key_id}")

    def list_admin_users(self):
        first = self.get("admin/users", params={"page": 1, "limit": 1})
        if not isinstance(first, list):
            return None
        if len(first) == 0:
            return []
        return self._paginate(lambda page, limit: self.get(
            "admin/users", params={"page": page, "limit": limit}))
