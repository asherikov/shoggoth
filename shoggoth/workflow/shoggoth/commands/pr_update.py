"""Part of the shoggoth workflow package; see the package __init__ for the module map."""
import json
import os
import re
import sys
import tempfile
import time
import uuid

from ..agent import Agent
from ..git import Git
from ..memory import memory_load_prompt, memory_update_prompt
from ..util import die, log
from .base import CommandBase
from ..state import params


SQUASH_MESSAGE_SCHEMA = {
    "type": "object",
    "properties": {
        "subject": {"type": "string", "minLength": 1, "maxLength": 72},
        "body": {"type": "string"},
    },
    "required": ["subject", "body"],
    "additionalProperties": False,
}

REBASE_AGENT_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {
            "type": "string",
            "enum": ["learned", "resolved", "blocked", "ok", "fixed"],
        },
        "summary": {"type": "string"},
    },
    "required": ["status", "summary"],
    "additionalProperties": False,
}

REVIEW_LINE_CONTEXT_MAX_BYTES = 4096


class PrUpdateCommand(CommandBase):
    # Slash command regex: a comment whose body is exactly
    # ``/command_name`` — no leading/trailing whitespace, no other
    # content. The ``\w+`` class excludes slashes / spaces so a
    # ``/command extra`` comment falls through to the normal
    # ``_pr_comment`` review-comments flow. ``action == "created"``
    # is enforced in ``_detect_slash_command`` so edits / deletes
    # do not re-fire commands (only the original invocation does).
    SLASH_COMMAND_RE = re.compile(r"^/(\w+)$")

    # ``/do`` is the bare trigger: it carries no instructions
    # itself. Posting ``/do`` on a PR tells the agent to
    # re-read the PR's comment thread and execute the
    # instructions left there — even instructions that were
    # left by the slave user (which the regular review-
    # comments flow ignores via the trusted-user filter).
    # ``SLASH_DO_RE`` matches just the bare command word
    # (with optional trailing whitespace); any text after
    # ``/do`` falls through to the regular review-comments
    # path so ``/do something`` is treated as a normal
    # comment, not a trigger.
    SLASH_DO_RE = re.compile(r"^/do\s*$")

    SLASH_SANDBOX_RE = re.compile(r"^/sandbox(?:\s|$)")

    # ``/drop SHA1 [SHA2 ...]`` -- accepts a space-separated
    # list of commit SHAs to remove from the PR branch. The
    # regex constrains the body shape upfront: at least one
    # SHA, each SHA is 7-40 hex chars (Git's accepted SHA
    # length range -- 7 is the abbreviated form, 40 is the
    # full SHA-1; SHA-256 repos are not in use here), no
    # surrounding whitespace, no other content after the
    # SHAs. A ``/drop`` with no SHAs (or with non-hex args,
    # or with mixed text and SHAs) is rejected here so the
    # handler never has to defend against malformed input.
    # 7-40 hex chars covers every realistic form a user
    # would type (the abbrev SHA the gitea web UI shows, a
    # ``git log --oneline`` short SHA, a full ``git rev-parse
    # HEAD`` output) without accepting accidental matches
    # (e.g. a hex-shaped word inside a sentence).
    SLASH_DROP_RE = re.compile(
        r"^/drop(\s+[0-9a-f]{7,40}){1,}\s*$",
        re.IGNORECASE)

    # Which slash commands this worker handles is defined by the
    # slash-command catalog: ``slash_commands.SUPPORTED_COMMANDS``
    # is the single source of truth for the handler/worker split,
    # and ``slash_commands.format_help_text`` renders it for
    # ``/help``. This worker does not consult either, so any
    # command it does not know produces a silent no-op
    # (see ``_handle_slash_command``).

    def __init__(self, shoggoth, gitea, redmine, agent):
        super().__init__(gitea, redmine, agent, shoggoth=shoggoth)

    def execute(self):
        action = self.gitea.get_pr_action()
        log(f"pr-update: action={action}")
        if action in ("review_request_removed", "synchronize"):
            return

        pr_url = self.gitea.get_pr_url()
        pr_number = self.gitea.get_pr_number()
        log(f"pr-update: pr_url={pr_url}")

        if action == "deleted":
            # DEFENCE IN DEPTH: re-run the PR comment check on a
            # comment-deletion event. This branch is not expected to
            # run — the event is filtered upstream — so the
            # distinctive log line ("DEFENCE IN DEPTH") makes any such
            # execution visible in the Argo log. The log line is also
            # the load-bearing audit trail if ``_pr_comment`` ever
            # throws on a non-Gitea code path (Redmine updates, etc.)
            # — the operator can grep for it in the workflow log.
            print(f"=== DEFENCE IN DEPTH: PR COMMENT CHECK "
                  f"AFTER COMMENT DELETION: pr={pr_url} "
                  f"repo={self.shoggoth.working_repo} ===",
                  flush=True)
            self._pr_comment(pr_number, pr_url)
            return

        if self.gitea.has_review():
            if self.gitea.is_review_by_slave_user():
                log("pr-update: review is by slave user, skipping")
            else:
                print(f"=== PR COMMENT ADDRESSING: pr={pr_url} "
                      f"repo={self.shoggoth.working_repo} ===", flush=True)
                self._pr_comment(self.gitea.get_pr_number(), pr_url)
        elif action == "review_requested" and self.gitea.is_slave_user_reviewer():
            # Gitea fires ``review_requested`` for both the
            # first request and any re-request, so the
            # ``is_slave_user_reviewer`` test alone is not
            # enough: a re-request after the slave already
            # submitted a review on the same head would
            # cause the slave to re-run the same review
            # over again. The state-based guard below
            # looks up the slave's existing review rows
            # on the current head SHA and skips the
            # re-run when one of them is a submitted
            # state (``COMMENT`` / ``APPROVED`` /
            # ``REQUEST_CHANGES``). PENDING and
            # REQUEST_REVIEW rows do not count — a draft
            # or a fresh re-request placeholder still
            # leaves the door open. When the head SHA
            # changes (a push), the previous submission's
            # ``commit_id`` no longer matches and the
            # slave will re-review the new commit.
            head_sha = (self.gitea._payload
                        .get("pull_request", {})
                        .get("head", {})
                        .get("sha", ""))
            slave_user = params.shoggoth_slave_user
            if (head_sha and slave_user
                    and self.gitea.slave_has_submitted_review_on_head(
                        slave_user, head_sha)):
                log(f"pr-update: slave already submitted a review on "
                    f"head={head_sha}; skipping re-request")
                otlp = self.agent.otlp
                if otlp is not None:
                    otlp._push_line(
                        f"pr-update: slave already submitted a review on "
                        f"head={head_sha}; skipping re-request")
                return
            print(f"=== PR REVIEW: pr={pr_url} "
                  f"repo={self.shoggoth.working_repo} ===", flush=True)
            self._pr_review(pr_url)
        else:
            # Slash-command dispatch fires before the generic
            # review-comments walk so a comment whose body is just
            # ``/command_name`` is consumed by the command handler
            # instead of being treated as a (text-only) review
            # comment that has nothing to address.
            if action == "created":
                slash_command = self._detect_slash_command()
                if slash_command:
                    print(f"=== PR SLASH COMMAND: pr={pr_url} "
                          f"repo={self.shoggoth.working_repo} "
                          f"command=/{slash_command} ===", flush=True)
                    self._handle_slash_command(slash_command,
                                               pr_number, pr_url)
                    return
            print(f"=== PR COMMENT CHECK: pr={pr_url} "
                  f"repo={self.shoggoth.working_repo} ===", flush=True)
            self._pr_comment(self.gitea.get_pr_number(), pr_url)

    def _pr_review(self, pr_url):
        pr_repo = self.shoggoth.working_repo
        pr_number = self.gitea.get_pr_number()
        log(f"pr-review: repo={pr_repo} pr={pr_number}")

        pr_data = self.gitea.get_pr(pr_repo, pr_number)
        pr_title = pr_data.get("title", "") if pr_data else ""
        pr_base = pr_data.get("base", {}).get("ref", "") if pr_data else ""
        pr_sha = pr_data.get("head", {}).get("sha", "") if pr_data else ""

        self.agent.start_session("pr-review")
        otlp = self.agent.otlp
        otlp._push_line(
            f"pr-review: starting review pr={pr_number} repo={pr_repo} "
            f"title={pr_title!r} base={pr_base} head={pr_sha}")

        review_repo_dir = self.shoggoth._resolve_review_repo_dir(pr_repo, pr_number)
        otlp._push_line(f"pr-review: resolved review_repo_dir={review_repo_dir}")

        self.shoggoth._unshallow(review_repo_dir)
        otlp._push_line(f"pr-review: _unshallow done for {review_repo_dir}")

        self.shoggoth._ensure_remote_ref(review_repo_dir, pr_base, pr_number)
        otlp._push_line(f"pr-review: _ensure_remote_ref base={pr_base} done")

        if pr_sha:
            self.shoggoth._ensure_remote_ref(review_repo_dir, pr_sha, pr_number)
            otlp._push_line(f"pr-review: _ensure_remote_ref head={pr_sha} done")

        diff_path = f"/tmp/shoggoth-pr-{pr_number}-{uuid.uuid4().hex[:8]}.diff"
        diff_size, diff_source = self.shoggoth._write_pr_diff(
            review_repo_dir, pr_base, pr_sha, diff_path, pr_repo, pr_number)
        otlp._push_line(
            f"pr-review: diff={diff_size} bytes source={diff_source or 'none'} "
            f"path={diff_path}")
        # ``_format_review_json`` only consults ``diff_text is not None``
        # to decide whether to render inline-comment placeholders in
        # the body and emit a parallel ``inline_comments`` list; the
        # actual content of the diff is never inspected. Pass a
        # sentinel rather than reading the file's contents into
        # memory (a multi-MB diff would otherwise be held in the
        # Python process through to the end of ``_pr_review`` for
        # no functional reason). ``None`` triggers the body-only
        # path; any non-``None`` value triggers the inline path.
        inline_comments_enabled = True if diff_size > 0 else None

        wt_path, diff_source = self.shoggoth._apply_pr_to_worktree(
            self.shoggoth.repo_dir, pr_base, pr_sha,
            review_repo_dir, pr_number)
        if wt_path is None:
            otlp.last_error = "could not create review worktree with PR diff applied"
            self.agent.stop_session()
            die(f"pr-review: failed to set up review worktree")
        otlp._push_line(
            f"pr-review: worktree ready at {wt_path} "
            f"(diff_source={diff_source})")

        try:
            review_prompt = (
                f"You are reviewing PR {pr_url} (repo: {pr_repo}, "
                f"PR #{pr_number}).\n"
                f"Title: {pr_title}\n"
                f"Base: {pr_base}\n"
                f"Head SHA: {pr_sha}\n\n"
                f"The PR has been applied as UNCOMMITTED changes to a "
                f"git worktree at: {wt_path}\n"
                f"This is the source tree you must review. Read files from "
                f"this path; do NOT read from any other checkout.\n\n"
                f"The unified diff is also preserved at: {diff_path} "
                f"({diff_size} bytes) for line-number references.\n\n"
                f"To inspect the change:\n"
                f"  - `git -C {wt_path} status` to see modified files\n"
                f"  - `git -C {wt_path} diff` to see the full diff against "
                f"the base\n"
                f"  - read the modified files directly to understand "
                f"context, callers, and existing patterns\n\n"
                f"You may use the codebase-memory MCP tools "
                f"(search_graph, get_code_snippet, trace_path) for context "
                f"lookups; the indexed code path is "
                f"{self.shoggoth.repo_dir}, so cross-reference by reading "
                f"matching files from the worktree path.\n"
                f"{memory_load_prompt(self.shoggoth.project, self.shoggoth.task_subject)}\n\n"
                f"Produce a code review focused on:\n"
                f"- correctness (logic bugs, off-by-one, edge cases)\n"
                f"- security (input validation, secrets in code, race "
                f"conditions)\n"
                f"- maintainability (clarity, naming, coupling)\n"
                f"- test coverage gaps (does the change add or modify code "
                f"without tests?)\n"
                f"- adherence to project conventions (look at neighbouring "
                f"code in the same files)\n\n"
                f"Do NOT make code changes. Do NOT post comments or reviews "
                f"via Gitea MCP tools — only the workflow script posts the "
                f"final review.\n\n"
                f"When done, output a single JSON object inside a ```json "
                f"fenced block, followed by the literal line END_OF_REVIEW "
                f"on its own line. The JSON shape is:\n"
                f"```\n"
                f"{{\n"
                f'  "verdict": "approve" | "request_changes" | "comment",\n'
                f'  "summary": "one-paragraph summary of the change",\n'
                f'  "findings": [\n'
                f"    {{\n"
                f'      "severity": "critical" | "high" | "medium" | '
                f'"low" | "info",\n'
                f'      "path": "relative/path/to/file (relative to the '
                f'worktree)",\n'
                f'      "line": 42,\n'
                f'      "body": "description of the issue and concrete '
                f"fix\"\n"
                f"    }}\n"
                f"  ]\n"
                f"}}\n"
                f"```\n\n"
                f"If the change is sound and small, output verdict "
                f'"approve" with an empty findings list. If you find any '
                f"critical or high-severity issue, output verdict "
                f'"request_changes".\n\n'
                f"Important: do not skip the END_OF_REVIEW line — it tells "
                f"the workflow script your review is complete."
            )

            log(f"pr-review: invoking agent prompt "
                f"(diff_source={diff_source}, diff={diff_size} bytes)")
            otlp._push_line(
                f"pr-review: invoking agent prompt "
                f"(diff_source={diff_source} diff_size={diff_size} "
                f"prompt_chars={len(review_prompt)})")

            t0 = time.time()
            rc = self.agent.prompt_with_retry(review_prompt,
                                              timeout=Agent.AGENT_TIMEOUT,
                                              cwd=wt_path,
                                              retry_label="pr-review")
            elapsed = time.time() - t0

            otlp._push_line(
                f"pr-review: agent prompt finished rc={rc} "
                f"elapsed={elapsed:.1f}s "
                f"assistant_chars="
                f"{sum(len(t) for t in otlp.assistant_text)}")

            if rc == 124:
                self._handle_timeout(pr_repo, pr_number, pr_url, [])
                return
            if rc != 0:
                otlp.last_error = f"agent prompt exited with code {rc}"
                otlp._push_line(
                    f"pr-review: ERROR agent prompt exited with code {rc} "
                    f"last_error={otlp.last_error}")
                self.agent.stop_session()
                die(f"pr-review: agent exited with code {rc}")

            review_text = otlp.get_review_text()
            otlp.last_result = review_text
            otlp._push_line(
                f"pr-review: extracted review_text length={len(review_text)}")

            review_data = self.agent._extract_review_json(review_text)
            inline_comments = []
            if review_data is not None:
                review_md, inline_comments = self.agent._format_review_json(
                    review_data, pr_title, pr_url,
                    diff_text=inline_comments_enabled)
                otlp._push_line(
                    f"pr-review: parsed JSON review "
                    f"verdict={review_data.get('verdict', '?')!r} "
                    f"findings="
                    f"{len(review_data.get('findings') or [])} "
                    f"inline_comments={len(inline_comments)}")
            else:
                otlp._push_line(
                    "pr-review: no JSON block found in agent output; "
                    "posting raw assistant text as Markdown")
                review_md = review_text.strip() if review_text else ""

            if not review_md:
                log("pr-review: no review text captured from agent")
                otlp._push_line(
                    "pr-review: no review text captured from agent")
                self.agent.stop_session()
                return

            log(f"pr-review: posting review to gitea "
                f"(length={len(review_md)}, inline_comments="
                f"{len(inline_comments)})")
            otlp._push_line(
                f"pr-review: posting review to gitea "
                f"(length={len(review_md)}, inline_comments="
                f"{len(inline_comments)})")
            if inline_comments and pr_sha:
                result = self.gitea.post_pr_review_with_inline(
                    pr_repo, pr_number, review_md, "COMMENT",
                    inline_comments, pr_sha)
                if result is None:
                    log("pr-review: inline review post failed; "
                        "falling back to body-only review")
                    otlp._push_line(
                        "pr-review: inline review post failed; "
                        "falling back to body-only review")
                    # ``review_md`` was rendered with the inline
                    # flag (``inline_comments_enabled is True``),
                    # so every anchored finding's line lost its
                    # full text (the text lives only in the
                    # inline-comment payload Gitea rejected).
                    # Regenerate the body without the flag so the
                    # findings carry full text — the fallback
                    # must not leave location-only lines behind.
                    if review_data is not None:
                        review_md = self.agent._format_review_json(
                            review_data, pr_title, pr_url)
                    result = self.gitea.post_pr_review_chunked(
                        pr_repo, pr_number, review_md)
                # No follow-up comment on the inline path. A
                # clickable index of the inline comments is not
                # posted as a second comment here: Gitea's
                # POST-reviews response carries no per-comment
                # ids, so the index would need a follow-up GET,
                # and its header re-renders the verdict and
                # summary the review body already carries — the
                # review thread would hold two comments with the
                # same information and only one unique payload
                # (the link list). The review body's location
                # list plus the inline comments at their diff
                # anchors are the complete result.
            else:
                # ``pr_sha`` is empty (or ``inline_comments``
                # empty), so the inline post was skipped — but the
                # ``review_md`` was already rendered with the
                # inline flag set, so every anchored finding's
                # line lost its full text (it lives only in the
                # inline-comment payload that will never go
                # anywhere). Regenerate without the flag so
                # the body carries full text.
                if review_data is not None:
                    review_md = self.agent._format_review_json(
                        review_data, pr_title, pr_url)
                result = self.gitea.post_pr_review_chunked(
                    pr_repo, pr_number, review_md)
            if result is None:
                otlp.last_error = "failed to post review to gitea"
                self.agent.stop_session()
                die("pr-review: failed to post review to gitea")
            otlp._push_line("pr-review: review posted to gitea")
        finally:
            log(f"pr-review: removing review worktree {wt_path}")
            self.shoggoth._remove_review_worktree(wt_path)
            otlp._push_line(f"pr-review: removed worktree {wt_path}")

        otlp._push_line(
            f"pr-review: session done elapsed={time.time() - t0:.1f}s "
            f"review_chars={len(review_md)}")
        self.agent.stop_session()

    def _resolve_task(self, branch):
        task = self.redmine.find_task_for_branch(
            branch, self.shoggoth.working_repo)
        if task is None:
            return None
        return task.get("id")

    def _is_trusted_commenter(self):
        comment = self.gitea._payload.get("comment") or {}
        author = (comment.get("user") or {}).get("login") or ""
        trusted_users = set(
            (params.shoggoth_trusted_users or "").split(","))
        trusted_users.discard("")
        trusted_users.discard(params.shoggoth_slave_user)
        return bool(author) and author in trusted_users

    def _is_command_comment(self, body):
        # A comment whose body is a slash-command invocation is a
        # trigger for the command handlers, not a review comment to
        # address: the addressing flows must not feed ``/do`` (or
        # ``/review``, ``/drop <sha>``, ...) to the agent as if it
        # were an instruction -- that is how a ``/do`` reply inside
        # a conversation ends up "addressed" as a review comment.
        # The shapes mirror the command dispatch regexes so
        # the two can never disagree about what is a command;
        # ``/do something`` deliberately stays a regular comment
        # (the documented contract of SLASH_DO_RE).
        body = (body or "").strip()
        return bool(
            self.SLASH_COMMAND_RE.match(body)
            or self.SLASH_DO_RE.match(body)
            or self.SLASH_SANDBOX_RE.match(body)
            or self.SLASH_DROP_RE.match(body))

    def _trigger_review_thread(self, pr_repo, pr_number):
        # The payload's comment struct carries only the id (no
        # path/position -- see Gitea.find_review_comment_by_id), so
        # the anchor is recovered by id-lookup and the thread is
        # then fetched by (review id, path, position): the same
        # two-step path the /do dispatcher uses. Returns None
        # whenever the trigger cannot be scoped to a single
        # unresolved thread (no comment on the payload, top-level
        # PR comment, deleted comment, or an already-resolved
        # thread), which sends the caller to the full unresolved-
        # thread sweep.
        comment = self.gitea._payload.get("comment") or {}
        comment_id = comment.get("id")
        if comment_id is None:
            return None
        match = self.gitea.find_review_comment_by_id(
            pr_repo, pr_number, comment_id)
        if match is None:
            return None
        return self.gitea.get_pr_review_thread(
            pr_repo, pr_number, match.get("pull_request_review_id"),
            match.get("path"), match.get("position"),
            is_command_comment=self._is_command_comment)

    # git blame failures Gitea itself treats as "comment
    # invalidated" (isErrBlameInvalidated in
    # services/pull/review.go): the path is gone from the head
    # tree, the line is past EOF, or the object is missing.
    BLAME_INVALIDATED_ERRORS = ("no such path", "has only", "bad object")

    def _filter_outdated(self, threads, pr_repo, pr_number):
        """Drop the threads Gitea would render as outdated.

        Gitea marks a code comment invalidated when its anchor no
        longer blames to the comment's commit on the PR head:
        ``checkInvalidation`` blames ``TreePath`` at
        ``UnsignedLine()`` on the head ref and invalidates on blame
        failure or when the blamed commit differs from
        ``CommitSHA``. The REST API does not expose that flag
        (``PullReviewComment`` carries no invalidated field), so
        the check is replicated here with ``git blame`` in the
        worker's checkout: same path, same line, same head sha,
        same comparison.

        A thread is only dropped when it can be POSITIVELY proven
        outdated. Every undeterminable case (no head sha, head sha
        not present locally after a fetch attempt, comment without
        ``commit_id``/line, unparsable blame output, blame failing
        for a non-invalidation reason, blame landing on a
        shallow-clone boundary commit) keeps the thread, so a
        harness problem can never silently discard work.
        """
        if not threads:
            return threads
        head_sha = ((self.gitea._payload.get("pull_request") or {})
                    .get("head") or {}).get("sha") or ""
        if not head_sha:
            pr_data = self.gitea.get_pr(pr_repo, pr_number) or {}
            head_sha = ((pr_data.get("head") or {}).get("sha") or "")
        if not head_sha:
            log("pr-comment: outdated check skipped (no head sha)")
            return threads
        repo_dir = self.shoggoth._resolve_review_repo_dir(pr_repo,
                                                          pr_number)
        if not repo_dir or not os.path.isdir(os.path.join(repo_dir,
                                                          ".git")):
            log(f"pr-comment: outdated check skipped "
                f"(no git repo at {repo_dir})")
            return threads
        # Sub-repositories are materialized as shallow clones
        # (wshandler update -p shallow) and blame against a
        # grafted history stops at the boundary commit -- every
        # line then attributes to the tip, so a comment made on
        # any commit other than the tip falsely looks outdated.
        # Fetch full history first: the call is an idempotent
        # no-op for full clones (the same one _pr_review makes on
        # this tree), and _thread_outdated still treats a
        # boundary attribution as inconclusive when the fetch
        # fails.
        self.shoggoth._unshallow(repo_dir)
        git = Git(repo_dir)
        # Blame marks boundary commits with a ``^`` prefix. Inside
        # a still-shallow clone that is a graft point -- the walk
        # stopped at the truncated history, so the line may
        # predate the blamed commit and the attribution proves
        # nothing. Outside a shallow clone the only boundary is
        # the repository's root commit, whose attribution is
        # conclusive. The flag is read AFTER the unshallow so a
        # successful fetch flips it to the conclusive case.
        shallow = (git.raw("rev-parse", "--is-shallow-repository",
                           check=False).stdout.strip() == "true")
        verify = f"{head_sha}^{{commit}}"
        if git.raw("rev-parse", "--verify", verify,
                   check=False).returncode != 0:
            head_ref = ((self.gitea._payload.get("pull_request") or {})
                        .get("head") or {}).get("ref") or ""
            fetched = (self.shoggoth._ensure_remote_ref(
                repo_dir, head_ref, pr_number) if head_ref else False)
            if not fetched or git.raw("rev-parse", "--verify", verify,
                                      check=False).returncode != 0:
                log(f"pr-comment: outdated check skipped "
                    f"(head {head_sha[:12]} unavailable in {repo_dir})")
                return threads
        kept = []
        for thread in threads:
            path = thread.get("path")
            line = thread.get("line")
            commit_id = thread.get("commit_id") or ""
            if not path or not line or not commit_id:
                kept.append(thread)
                continue
            if self._thread_outdated(git, head_sha, path, line,
                                     commit_id, shallow):
                log(f"pr-comment: skipping outdated thread "
                    f"{path}:{line} (comment commit {commit_id[:12]})")
                continue
            kept.append(thread)
        return kept

    def _thread_outdated(self, git, head_sha, path, line, commit_id,
                         shallow):
        result = git.raw("blame", "-L", f"{line},{line}", head_sha,
                         "--", path, check=False)
        if result.returncode != 0:
            stderr = result.stderr or ""
            return any(msg in stderr
                       for msg in self.BLAME_INVALIDATED_ERRORS)
        first_line = (result.stdout or "").split("\n", 1)[0]
        if first_line.startswith("^"):
            # Boundary commit. In a still-shallow clone the blame
            # walk stopped at the graft point, so the line may
            # predate the blamed commit -- Gitea blames against
            # full history and would attribute it further back,
            # so the comparison can neither prove nor disprove
            # outdatedness and the thread is kept. Outside a
            # shallow clone the boundary is the repository's root
            # commit and the attribution is conclusive.
            if shallow:
                return False
            first_line = first_line[1:]
        m = re.match(r"^([0-9a-f]{7,40})\b", first_line)
        if m is None:
            return False
        blamed = m.group(1)
        return not (blamed == commit_id
                    or commit_id.startswith(blamed)
                    or blamed.startswith(commit_id))

    def _review_line_context(self, pr_repo, path, line):
        if not path or not line:
            return ""
        repo_root = os.path.realpath(
            self.shoggoth._resolve_working_repo_dir(pr_repo))
        file_path = os.path.realpath(os.path.join(repo_root, path))
        if os.path.commonpath([repo_root, file_path]) != repo_root:
            return ""
        try:
            with open(file_path, "rb") as f:
                for number in range(1, line + 1):
                    data = f.readline(REVIEW_LINE_CONTEXT_MAX_BYTES + 1)
                    if not data:
                        return ""
                    line_complete = data.endswith(b"\n")
                    truncated = False
                    while not line_complete:
                        remainder = f.readline(65536)
                        if not remainder:
                            truncated = len(data) > REVIEW_LINE_CONTEXT_MAX_BYTES
                            break
                        line_complete = remainder.endswith(b"\n")
                        if number == line and len(data) <= REVIEW_LINE_CONTEXT_MAX_BYTES:
                            data += remainder[
                                :REVIEW_LINE_CONTEXT_MAX_BYTES + 1 - len(data)]
                        if len(data) > REVIEW_LINE_CONTEXT_MAX_BYTES:
                            truncated = True
                    if number == line:
                        text = data[:REVIEW_LINE_CONTEXT_MAX_BYTES].decode(
                            "utf-8", errors="ignore").rstrip("\r\n")
                        if truncated:
                            text += "\n... [truncated]"
                        return text if text.strip() else ""
        except OSError:
            pass
        return ""

    def _pr_comment(self, pr_number, pr_url):
        pr_repo = self.shoggoth.working_repo
        pr_branch = self.shoggoth.working_branch
        task_subject = self.shoggoth.task_subject
        log(f"pr-comment: repo={pr_repo} pr={pr_number} branch={pr_branch}")

        # Trigger-scoped addressing: when the triggering comment is
        # an unresolved review comment from a trusted user, address
        # only its thread. Every other trigger (top-level PR
        # comment, review / review-request events with no comment
        # field, untrusted author, resolved thread) falls back to
        # the full unresolved-thread sweep, preserving the
        # backlog behaviour for comments posted while no workflow
        # ran.
        thread = self._trigger_review_thread(pr_repo, pr_number)
        if thread is not None and self._is_trusted_commenter():
            unresolved = [thread]
            log(f"pr-comment: addressing triggering thread only "
                f"({thread.get('path')}:{thread.get('line')})")
        else:
            unresolved = self.gitea.get_unresolved_review_comments(
                pr_repo, pr_number,
                is_command_comment=self._is_command_comment)
            log(f"pr-comment: unresolved comments="
                f"{len(unresolved) if unresolved else 0}")
            # Outdated threads (their anchor line no longer blames
            # to the comment's commit on the PR head) are dropped
            # from the backlog sweep: Gitea itself renders them as
            # invalidated and the anchor is no longer actionable.
            # The trigger-scoped branch above is deliberately NOT
            # filtered -- a trusted user commenting in a stale
            # thread is a fresh instruction that outranks the
            # staleness of its anchor.
            unresolved = self._filter_outdated(unresolved, pr_repo,
                                               pr_number)

        if not unresolved:
            print("No unresolved review comments")
            return

        resolved_comments = []
        deferred_resolves = []
        redmine_task_id = None
        redmine_note = None
        changes_produced = False

        self.agent.start_session("pr-comment")

        try:
            mem_prompt = memory_load_prompt(self.shoggoth.project,
                                            task_subject)
            rc = self.agent.prompt_with_retry(mem_prompt,
                                              retry_label="pr-comment-mem")
            if rc != 0:
                die(f"qwen agent exited with code {rc}")

            for comment in unresolved:
                c_path = comment.get("path", "unknown")
                c_line = comment.get("line")
                c_body = comment.get("body", "")
                comment_id = comment.get("id")
                if not c_body:
                    if comment_id is not None:
                        deferred_resolves.append(comment_id)
                    resolved_comments.append(comment)
                    continue
                location = f"{c_path}:{c_line}" if c_line is not None else c_path
                task_context = (
                    f" for the task \"{task_subject}\""
                    if task_subject else "")
                line_context = self._review_line_context(
                    pr_repo, c_path, c_line)
                context_block = (
                    f"Source line {c_line}:\n{line_context}\n\n"
                    if line_context else "")
                prompt = (
                    f"Address the following review comment on the "
                    f"PR{task_context} (file: {location}):\n\n"
                    f"{context_block}"
                    f"{c_body}. Use the codebase-memory skill to understand "
                    f"the code context around the comment. "
                    f"Leave all changes uncommitted in the working tree. "
                    f"Do not post comments, reviews, or replies via Gitea MCP tools."
                )
                rc = self.agent.prompt_with_retry(prompt, resume=True,
                                                  timeout=Agent.AGENT_TIMEOUT,
                                                  retry_label="pr-comment")
                if rc == 124:
                    self._handle_timeout(pr_repo, pr_number, pr_url, resolved_comments)
                if rc != 0:
                    die(f"qwen agent exited with code {rc}")

                summary = self.agent.otlp.get_review_text().strip()
                summary_lines = summary.split("\n") if summary else []
                body_first_line = c_body.split("\n")[0].strip()
                commit_subject = body_first_line[:72]
                comment_link = f"{pr_url}#issuecomment-{comment_id}" if comment_id is not None else pr_url
                run_url = params.shoggoth_argo_run_url
                run_url_line = f"\nArgo run: {run_url}" if run_url else ""
                if summary_lines:
                    commit_body = summary[-1000:]
                    if len(summary) > 1000:
                        commit_body = "... (truncated)\n" + commit_body
                    commit_msg = f"{commit_subject}\n\n{comment_link}{run_url_line}\n\n{commit_body}"
                else:
                    commit_msg = f"{commit_subject}\n\n{comment_link}{run_url_line}"
                committed = self._commit_only(commit_msg)
                if committed:
                    resolved_comments.append(comment)
                    if comment_id is not None:
                        deferred_resolves.append(comment_id)

            rc = self.agent.prompt_with_retry(
                memory_update_prompt(self.shoggoth.project),
                resume=True, timeout=Agent.AGENT_TIMEOUT,
                retry_label="pr-comment-finalize")
            if rc == 124:
                self._handle_timeout(pr_repo, pr_number, pr_url, resolved_comments)
            if rc != 0:
                die(f"qwen agent exited with code {rc}")

            if task_subject:
                rc = self.agent.prompt_with_retry(
                    memory_update_prompt(self.shoggoth.project, task_subject),
                    resume=True, timeout=Agent.AGENT_TIMEOUT,
                    retry_label="pr-comment-finalize-task")
                if rc == 124:
                    self._handle_timeout(pr_repo, pr_number, pr_url, resolved_comments)
                if rc != 0:
                    die(f"qwen agent exited with code {rc}")

            self.agent.stop_session()

            changes_produced = len(resolved_comments) > 0
            log(f"pr-comment: resolved_comments={len(resolved_comments)}")

            redmine_task_id = self._resolve_task(pr_branch)
            log(f"pr-comment: redmine_task_id={redmine_task_id} changes_produced={changes_produced}")
            if redmine_task_id:
                note = f"Review comments on {pr_url} have been addressed."
                run_url = params.shoggoth_argo_run_url
                if run_url:
                    note += f" Argo run: {run_url}."
                redmine_note = note
        finally:
            self._push_pending_commits()
            for comment_id in deferred_resolves:
                r = self.gitea.resolve_comment(pr_repo, comment_id)
                if r is None:
                    log(f"pr-comment: WARNING resolve failed for comment {comment_id}")
                else:
                    log(f"pr-comment: resolved comment {comment_id}")
            if redmine_task_id and redmine_note is not None:
                if changes_produced:
                    self.redmine.update_issue(redmine_task_id,
                         "--status", "Resolved",
                         "--note", redmine_note)
                else:
                    self.redmine.update_issue(redmine_task_id,
                         "--note", redmine_note)

    # ----- slash commands (workflow) ---------------------------------

    def _detect_slash_command(self):
        """Return the slash-command name (without the leading ``/``)
        if the current PR comment is a slash command, otherwise
        ``None``.

        Matches ``SLASH_COMMAND_RE`` against the stripped body of the
        ``comment`` field in the webhook payload. ``action ==
        "created"`` is enforced so an ``edited``/``deleted`` comment
        does not re-fire the command — only the original invocation
        counts, mirroring how GitHub slash-command bots typically
        gate on ``action == "created"``.

        The check is deliberately strict (``^/(\\w+)$``, no
        content besides the command name) per the spec:
        surrounding whitespace is stripped first (so an accidental
        newline before ``/help`` is still recognised) but anything
        after the command — e.g. ``/help please`` — falls through
        to ``_pr_comment`` as a normal PR comment.

        ``/do`` is matched by the separate ``SLASH_DO_RE`` first;
        it's a bare trigger (no trailing text), and the handler
        reads the comment thread rather than executing the
        command body itself. A ``/do something`` body does NOT
        match ``SLASH_DO_RE`` and falls through to the normal
        review-comments path as a regular comment.

        ``/drop <sha1> [<sha2> ...]`` is matched by
        ``SLASH_DROP_RE``. The caller (see
        ``_handle_slash_command``) re-parses the body to
        extract the SHA list -- this function only returns
        the command name string, the SHA extraction
        happens at the call site because the args dict
        would otherwise need to be threaded through every
        consumer of ``_detect_slash_command``.
        """
        if self.gitea.get_pr_action() != "created":
            return None
        body = self.gitea.get_pr_comment_body().strip()
        if self.SLASH_DO_RE.match(body):
            return "do"
        if self.SLASH_DROP_RE.match(body):
            return "drop"
        m = self.SLASH_COMMAND_RE.match(body)
        return m.group(1) if m else None

    def _handle_slash_command(self, command, pr_number, pr_url):
        """Dispatch ``/command`` to its handler.

        Looks up ``_slash_<command>`` on this class; unknown
        names silently no-op (a log line is recorded but no
        PR-visible response is posted). Users who want to
        discover what's supported post ``/help`` explicitly.
        Handler exceptions are caught, posted as a PR
        comment, and then the workflow ``die()``s so the
        failure is visible in the Argo log and the step is
        marked Failed — a slash command that half-ran
        (e.g. force-pushed a squashed branch but failed
        before reporting back) must not return success to
        the workflow template.

        Special case: ``/drop <sha1> [<sha2> ...]`` carries
        arguments (the SHAs to remove) that the simple
        ``_slash_<command>`` dispatch cannot see. The
        ``SLASH_DROP_RE`` check below runs FIRST -- if the
        body matches, we re-parse it here to extract the
        SHAs and call ``_slash_drop`` directly without
        consulting the ``getattr(self, f"_slash_{command}",
        None)`` lookup. The trust check below is reached
        first (it inspects ``command`` for the audit log
        and verifies the author) and the body is then
        re-fetched from the gitea payload to extract the
        SHA list -- the re-fetch is cheap (it's already
        loaded into ``self.gitea._payload``) and avoids
        threading a parallel args dict through
        ``_detect_slash_command`` / the executor.
        """
        pr_repo = self.shoggoth.working_repo
        log(f"slash-command: command=/{command} repo={pr_repo} "
            f"pr={pr_number}")

        # /drop carries args; re-check the body shape and
        # extract the SHAs before the trust check below
        # (the trust check still applies, and is the
        # authoritative gate -- a non-trusted user posting
        # ``/drop <sha>`` still gets silently dropped).
        drop_shas = None
        if command == "drop":
            body = self.gitea.get_pr_comment_body().strip()
            m_drop = self.SLASH_DROP_RE.match(body)
            if m_drop:
                # Strip the leading "/drop" + whitespace, split
                # on whitespace, keep the order the user typed
                # (the order doesn't matter for the rebase
                # logic but matches what the user sees in
                # the audit log).
                drop_shas = body.split()[1:]

        # Trust check: only ``shoggoth_trusted_users`` can
        # drive ANY slash command. Implemented here (rather
        # than in execute()) so any future dispatch path
        # also inherits the gate without having to
        # remember to add it. The check is silent on
        # rejection — posting a PR-visible "not
        # authorized" message would leak the existence of
        # the command names and give unauthenticated
        # users a probe channel. The Argo log line is
        # sufficient for the trusted user auditing what
        # happened.
        #
        # In particular the slave user (the agent's own
        # account) is NOT allowed to trigger slash
        # commands. The trust model requires a trusted
        # human in the loop. ``/do`` is reply-only — the
        # trusted human replies to a review comment with
        # ``/do`` to drive the agent on that thread —
        # so the slave's own comments inside the thread
        # still surface (they are part of the thread
        # body), but only the trusted human can press
        # the trigger.
        comment = self.gitea._payload.get("comment") or {}
        author = (comment.get("user") or {}).get("login") or ""
        trusted_users = set(
            (params.shoggoth_trusted_users or "").split(","))
        trusted_users.discard("")
        if not author or author not in trusted_users:
            log(f"slash-command: rejecting /{command} from "
                f"non-trusted user {author!r} "
                f"(allowed={sorted(trusted_users)})",
                file=sys.stderr)
            return

        # /drop carries arguments (the SHAs) so the simple
        # ``_slash_<command>`` lookup can't see them.
        # Dispatch directly to ``_slash_drop`` here, after
        # the trust check (a non-trusted user's ``/drop
        # <sha>`` is silently dropped above; this branch
        # only runs for trusted authors). Empty ``drop_shas``
        # means the body didn't match ``SLASH_DROP_RE`` (it
        # was something like ``/drop foo`` or
        # ``/dropplease``) -- fall through to the
        # "no handler" branch, which logs and silently
        # no-ops.
        if command == "drop":
            if drop_shas:
                return self._slash_drop(pr_repo, pr_number, pr_url,
                                          drop_shas)
            # ``/drop`` with no valid SHAs: fall through to
            # the no-handler path so the user gets the same
            # silent no-op as a typo.
            log(f"slash-command: /drop body did not match "
                f"SLASH_DROP_RE (no SHAs); treating as "
                f"unknown command")
            return

        handler = getattr(self, f"_slash_{command}", None)
        if handler is None:
            # INTENTIONAL DESIGN: silent no-op for unknown
            # slash commands. The commands this path handles
            # are the worker-owned ones in the slash-command
            # catalog (see ``slash_commands.SUPPORTED_COMMANDS``);
            # everything else falls through to this branch and
            # produces no PR-visible response. Posting a "Unknown
            # command" PR comment surfaces noise on every
            # typo (including ones the user wrote in a quoted
            # code block in the conversation, never meant as
            # a command). The documented contract: silence is
            # the default; users discover the supported set
            # via ``/help`` explicitly.
            #
            # The same silent no-op covers any
            # dispatcher-owned command (``/help``,
            # ``/sandbox``) that reaches this path. The
            # worker has no ``_slash_help`` or
            # ``_slash_sandbox`` method, so the
            # unknown-command branch logs the no-op and
            # returns — same observable effect as a
            # dispatcher short-circuit, but with no catalog
            # import on the worker side.
            log(f"slash-command: no handler for /{command}; "
                f"silently no-op (no PR-visible response)")
            return
        # ``/do`` needs the inline review anchor for the thread
        # the user replied to. The webhook
        # payload's ``IssueCommentPayload.Comment`` struct
        # (Gitea ``modules/structs/issue_comment.go``) is
        # the stripped-down ``*api.Comment`` — it carries
        # only ``id`` (plus body, user, urls, timestamps);
        # ``path`` and ``position`` are NOT serialised
        # because replies to inline review comments are
        # dispatched through
        # ``notify_service.CreateIssueComment`` with
        # ``convert.ToAPIComment`` rather than through
        # ``PullRequestReview`` with
        # ``*api.PullReviewComment``. Reading ``comment.path``/
        # ``comment.position`` from the webhook always
        # returns ``None`` — see the inline comments on
        # ``Gitea.find_review_comment_by_id`` for the full
        # trace through the Gitea source.
        #
        # Recovery: take the reply's ``comment.id`` (which
        # IS the database id of the row created by
        # ``CreateCodeComment(..., replyReviewID=parent.ReviewID, ...\,
        # parent.Line, parent.TreePath, ...)``) and id-match
        # it against ``/reviews/{id}/comments``. The matched
        # row carries the same review id, ``path``/``position``
        # as the parent comment (the reply row inherits them from
        # the parent at creation time — see
        # ``services/pull/review.go``'s
        # ``CreateCodeComment``), which is exactly
        # the thread anchor ``get_pr_review_thread`` filters
        # on.
        #
        # When the lookup returns ``None`` — top-level PR
        # comments (``Type == CommentTypeComment``, which the
        # review-comments endpoint never surfaces), or
        # ``comment.id`` is absent on the payload, or the id
        # belongs to a deleted comment — ``thread_path``,
        # ``thread_line`` and ``thread_review_id`` stay ``None``
        # and the existing gate inside ``_slash_do`` silently
        # drops the trigger. That matches the "no parent thread
        # = no-op" policy and recovers ``/do`` on inline replies,
        # which a Webhook-only lookup silently no-op'd on.
        thread_path = None
        thread_line = None
        thread_review_id = None
        if command == "do":
            comment_id = comment.get("id")
            if comment_id is not None:
                match = self.gitea.find_review_comment_by_id(
                    pr_repo, pr_number, comment_id)
                if match is not None:
                    thread_path = match.get("path")
                    thread_line = match.get("position")
                    thread_review_id = match.get("pull_request_review_id")
        try:
            if command == "do":
                handler(pr_repo, pr_number, pr_url,
                        thread_path, thread_line, thread_review_id,
                        comment_id)
            else:
                handler(pr_repo, pr_number, pr_url)
        except Exception as e:
            log(f"slash-command: command=/{command} failed: {e}",
                file=sys.stderr)
            if (command == "do" and thread_path and thread_line
                    and thread_review_id is not None):
                # ``/do`` reports every failure in the review
                # thread the trigger replied to (see
                # ``_post_do_failure``), so the unexpected-
                # exception path posts there too instead of
                # falling back to a top-level comment.
                self._post_do_failure(pr_repo, pr_number, comment_id)
            else:
                # One generic failure message per command: the
                # per-mode detail (the exception, git stderr,
                # the agent's exit code) stays in the Argo log,
                # which is where an operator reads it. The PR
                # thread carries exactly two messages per
                # command — the success confirmation and this
                # failure — and the ``die()`` below still
                # surfaces the exception text in the workflow
                # log and marks the step Failed.
                self._post_slash_response(pr_repo, pr_number,
                    f"`/{command}` failed. "
                    f"See the workflow log for details.")
            # Fail the workflow, not just the command. The PR
            # comment above gives the user a clean pointer to the
            # reason; dying surfaces the same reason in the Argo
            # log (which the workflow template displays prominently
            # and which Argo uses to mark the step as Failed) and
            # stops the rest of the dispatch path from running on
            # a half-completed state. Silently continuing hides
            # the very bugs the user is trying to debug.
            die(f"slash-command: /{command} failed: {e}")

    def _post_slash_response(self, pr_repo, pr_number, body,
                              fatal=False, command=None):
        """Post a slash-command response as an issue-style comment.

        Used by every ``_slash_*`` handler to confirm success or
        explain failure. A ``None`` return from ``post_pr_comment``
        is logged but does not raise — the original command may
        already have made destructive changes (e.g. force-push on
        ``/squash``) and the workflow should not abort at that
        point on a comment-post failure alone.

        When ``fatal=True`` the caller is reporting a failure that
        the workflow must not return success on (a soft failure
        path: handler caught the error, posted a comment, returned
        without raising). After posting, this calls ``die()`` so
        the Argo step is marked Failed and the user sees the same
        message in the workflow log; ``command`` names the slash
        command for the die line. Returning from the handler
        normally and letting the workflow succeed masks
        destructive partial state
        (e.g. ``/squash`` with a successful ``git reset --soft`` +
        ``git commit`` but a rejected ``git push``: the local
        branch is squashed, the remote is not, the next push is a
        force-push onto a divergence the user did not intend).

        The response is posted via
        ``post_pr_comment_attributed`` so the comment
        thread carries an ``@<commenter>,`` prefix —
        the worker runs in response to a single
        comment event per workflow, and
        ``payload.sender.login`` is the user who
        posted the slash command. Non-slash-command PR
        comments (e.g. ``_pr_review``'s review body)
        keep the plain ``post_pr_comment`` so the
        bot's review is not misattributed to
        whichever user last commented.
        """
        result = self.gitea.post_pr_comment_attributed(
            pr_repo, pr_number, body)
        if result is None:
            log(f"slash-command: WARNING failed to post response "
                f"comment to {pr_repo}#{pr_number}",
                file=sys.stderr)
        if fatal:
            label = f"/{command}" if command else "(unknown)"
            die(f"slash-command: {label} failed: workflow halted after "
                f"posted failure response")
        return result

    def _slash_failed(self, pr_repo, pr_number, command):
        """Post the one generic failure comment for a slash command.

        ``/squash``, ``/rebase`` and ``/drop`` post exactly two
        messages over their lifetime: the success confirmation and
        this failure. Every handled failure mode (a rejected
        pre-flight push, a git command that failed, the agent
        producing an unusable message, an unreadable permission
        set, a drop whose range does not resolve) is funnelled
        into this one generic comment instead of a per-mode
        wording — a per-mode message would carry git stderr or a
        multi-paragraph recovery recipe and make the PR thread
        the place to diff bot behaviour instead of the workflow
        log. The detail stays in the Argo log, which this message
        points at; the thread stays at two messages.

        Fatal by construction (``_post_slash_response``'s
        ``fatal=True``): every caller is a failure path that must
        not let the workflow return success on a partial state.
        """
        run_url = params.shoggoth_argo_run_url
        run_url_suffix = f" Argo run: {run_url}." if run_url else ""
        self._post_slash_response(
            pr_repo, pr_number,
            f"`/{command}` failed. See the workflow log for details."
            f"{run_url_suffix}",
            fatal=True, command=command)

    def _slash_do(self, pr_repo, pr_number, pr_url,
                  thread_path=None, thread_line=None,
                  thread_review_id=None, thread_comment_id=None):
        """``/do`` — execute the instructions in the
        inline-review-comment conversation the user
        replied to.

        ``/do`` is REPLY-ONLY on a Gitea "conversation".
        Gitea's "conversation" data structure is
        defined exclusively for inline review comments
        (``CommentTypeCode``), grouped by review, path and
        line — see ``models/issues/comment_code.go`` and
        ``models/issues/review.go`` (the
        ``MarkConversation`` function explicitly
        checks ``comment.Type != CommentTypeCode``
        and returns early for anything else).
        Issue comments on a PR are rendered as a flat
        chronological list with NO parent-of-reply
        relationship in Gitea's data model, so they
        have no "conversation" to target. The
        ``if thread cannot be identified do nothing``
        rule is therefore load-bearing for the
        issue-comment case: the thread cannot be
        identified (Gitea has no concept of an issue
        comment thread), so the handler does nothing.

        The webhook payload's comment carries only its id on
        this path. The workflow recovers the review id, path and
        position by matching that id against the per-review
        comments endpoints. Top-level issue comments (and
        replies to them, which are also top-level issue
        comments) have no review anchor; ``/do`` posted there is
        dropped on the floor with a log line and no response
        comment (the gate is silent, matching the trust-gate
        pattern).

        Once the review anchor is recovered, the workflow asks
        Gitea for JUST that conversation via
        ``get_pr_review_thread`` (a single-conversation query —
        not a "list all + filter" roundtrip) and feeds the
        conversation's combined body, review anchor, and non-empty
        source line to the agent as the prompt. The agent prompt
        identifies the exact ``path:line`` location, but contains no
        PR URL, other comments, or references to them.
        The agent's working tree has the PR diff
        applied (set up elsewhere in the workflow)
        and the codebase is available via the
        agent's normal tools; the anchor and comment body
        identify what the user wants changed.

        One commit per ``/do`` invocation, covering
        whatever the agent changed. The
        conversation's root comment id is recorded
        in the commit body so the link back to the
        originating comment stays intact. The
        conversation is resolved only if the agent
        produced a non-empty commit (mirrors the
        ``_pr_comment`` discipline: failed/no-op
        runs leave the conversation unresolved for
        the next ``/do`` invocation).

        No success comment is posted — same
        discipline as ``_slash_review``'s review
        request: the commit and the resolved
        conversation are the visible outcome in the
        PR thread, and the user who typed ``/do``
        already knows they asked for it, so an
        "Executed ..." confirmation adds noise
        without information. Success is reported by
        the conversation being RESOLVED (closed) once
        a non-empty commit lands, and by nothing
        else.

        Failure is reported by exactly one message,
        posted as a reply to the triggering review comment
        (see ``_post_do_failure``): agent timeout,
        non-zero agent exit, or an unexpected
        exception. The message is generic — the agent
        output, the exit code and the exception stay
        in the Argo log, which the message points at.
        A ``/do`` with no unresolved comments at the
        anchor posts nothing at all: there is nothing
        to report that the already-resolved thread
        does not already say, and the log line
        carries the no-op for the workflow log.
        """
        # Conversation-identification gate. Gitea
        # defines a "conversation" only for inline
        # review comments, scoped by review, path and
        # position; issue comments are flat chronological
        # lists with no parent relation, so they have no
        # conversation to address. A ``/do`` posted as a
        # reply to an issue comment (or as a top-level
        # issue comment) reaches here without a review
        # anchor, and the handler silently returns.
        if (thread_path is None or thread_line is None
                or thread_review_id is None):
            log(f"slash-do: /do without identifiable thread "
                f"(thread_path={thread_path!r} "
                f"thread_line={thread_line!r} "
                f"thread_review_id={thread_review_id!r}); ignoring")
            return

        log(f"slash-do: fetching conversation at "
            f"review={thread_review_id} {thread_path}:{thread_line} "
            f"for pr={pr_url}")
        thread = self.gitea.get_pr_review_thread(
            pr_repo, pr_number, thread_review_id, thread_path, thread_line,
            is_command_comment=self._is_command_comment)
        if thread is None:
            # No unresolved comments at this anchor
            # (the conversation was the only one and
            # is now resolved, or the anchor doesn't
            # match any review comment). Nothing to
            # execute, so nothing to report: the
            # already-resolved thread says more than
            # any comment this handler could post,
            # and the log line below carries the no-op
            # for the workflow log.
            log(f"slash-do: no unresolved review comments in the "
                f"conversation at review={thread_review_id} "
                f"{thread_path}:{thread_line}; nothing to execute")
            return

        # The body is the conversation's combined
        # body: ``body1\n\nbody2\n…``
        # All participants (slave, trusted humans,
        # replies in the same review) are included. The agent sees
        # the body, its review anchor, and the non-empty source
        # line, not the PR URL or the rest of the PR's comments.
        location = f"{thread_path}:{thread_line}"
        line_context = self._review_line_context(
            pr_repo, thread_path, thread_line)
        context_block = (
            f"Source line {thread_line}:\n{line_context}\n\n"
            if line_context else "")
        prompt = (
            f"Address the following review comment at {location}:\n\n"
            f"{context_block}"
            f"Comment:\n{thread.get('body', '')}"
        )
        thread_id = thread.get("id")

        self.agent.start_session("pr-do")
        deferred_resolves = []
        try:
            # ``resume=False`` (NOT ``True``): the session was
            # JUST minted by ``start_session("pr-do")`` a
            # microsecond ago, so qwen has no on-disk record
            # to look up under ``--resume``. ``Agent.prompt``
            # maps ``resume=False`` to ``--session-id <uuid>``,
            # which tells qwen to create a fresh on-disk
            # session under our chosen uuid (the only way to
            # establish the session in the first place).
            # ``resume=True`` here would be wrong for this
            # handler: ``_pr_comment`` chains several
            # prompts and needs ``--resume`` to keep them in
            # one conversation; ``_slash_do`` makes a single
            # prompt then ``stop_session``s immediately, so there
            # is no chain to rejoin. Passing ``resume=True``
            # against a brand-new session id surfaces as
            # ``qwen --resume`` failing with
            # "No saved session found with ID <uuid>",
            # ``qwen exited with code 1``, and the run dying
            # in ``die(f"qwen agent exited with code {rc}")``
            # below — even though the conversation was
            # correctly identified and the prompt body
            # faithfully built.
            rc = self.agent.prompt_with_retry(
                prompt,
                timeout=Agent.AGENT_TIMEOUT,
                retry_label="pr-do")
            if rc != 0:
                # One failure path for both failure
                # modes — the retry wrapper's timeout
                # (rc == 124) and any other non-zero
                # exit. One generic message, posted
                # INTO the conversation this ``/do``
                # was replying to (see
                # ``_post_do_failure``); the agent
                # output and the exit code stay in
                # the workflow log. The ``finally``
                # block below still pushes any
                # pending commits and stops the agent
                # session as the ``SystemExit`` from
                # ``die()`` unwinds through it.
                self._post_do_failure(pr_repo, pr_number,
                                      thread_comment_id)
                die(f"qwen agent exited with code {rc}")

            summary = self.agent.otlp.get_review_text().strip()
            # One commit per /do invocation. The
            # subject pins the command and the
            # conversation location; the body
            # carries the link back to the
            # originating review comment and
            # (optionally) the Argo run URL and
            # the agent's summary.
            commit_subject = (
                f"do: instruction(s) from PR comment conversation at "
                f"`{thread_path}:{thread_line}`"
            )
            comment_links = ""
            if thread_id is not None:
                comment_links = (
                    f"- {pr_url}#issuecomment-{thread_id}\n")
            run_url = params.shoggoth_argo_run_url
            run_url_line = (f"\nArgo run: {run_url}"
                             if run_url else "")
            summary_section = (
                f"\n\nAgent summary:\n\n{summary[:2000]}"
                if summary else ""
            )
            commit_msg = (
                f"{commit_subject}\n\n"
                f"{comment_links}{run_url_line}"
                f"{summary_section}"
            ).rstrip() + "\n"
            committed = self._commit_only(commit_msg)
            # Only resolve the conversation if a
            # non-empty commit actually landed. A
            # no-op agent run leaves the
            # conversation unresolved for the next
            # ``/do`` invocation — same discipline
            # as ``_pr_comment``.
            if committed and thread_id is not None:
                deferred_resolves.append(thread_id)
        finally:
            self._push_pending_commits()
            for comment_id in deferred_resolves:
                r = self.gitea.resolve_comment(pr_repo, comment_id)
                if r is None:
                    log(f"slash-do: WARNING resolve failed for "
                        f"comment {comment_id}")
            self.agent.stop_session()

    def _post_do_failure(self, pr_repo, pr_number, thread_comment_id):
        """Post the generic ``/do`` failure into the triggering thread."""
        body = "`/do` failed. See the workflow log for details."
        run_url = params.shoggoth_argo_run_url
        if run_url:
            body += f" Argo run: {run_url}."
        if thread_comment_id is not None:
            result = self.gitea.reply_to_pr_review_comment(
                pr_repo, pr_number, thread_comment_id, body)
            if result is not None:
                return
            log(f"slash-do: reply failed; falling back to a PR comment",
                file=sys.stderr)
        self.gitea.post_pr_comment_attributed(pr_repo, pr_number, body)

    def _slash_review(self, pr_repo, pr_number, pr_url):
        """``/review`` — request a review from the slave user.

        Identical to assigning a review request to ``slave_user`` via
        the Gitea UI: posts to
        ``/repos/{repo}/pulls/{n}/requested_reviewers`` which fires
        a ``pull_request_review_request`` webhook. The existing
        review handler in ``execute()`` picks that up and runs the
        normal review flow. Only the REVIEW RESULT is posted back
        to the PR — there is intentionally no "Review requested
        from ..." confirmation comment because that message would
        sit next to the actual review in the PR thread and add
        noise without information (the user already knows they
        asked for a review, and the Gitea UI shows the reviewer
        assignment in the sidebar).

        Failure modes that DO post:
          * ``request_reviewer`` returned ``None`` (Gitea
            rejected the add) — fatal comment, then ``die()`` so
            the workflow is marked Failed.
          * The slave user is the PR author — Gitea would 422
            the reviewer-add with ``poster of pr can't be
            reviewer``, so the webhook never fires and the
            review never runs. Detect this from the loaded
            webhook payload and run the review directly via
            ``_pr_review`` (no PR comment — the review itself
            posts the result).
        """
        slave_user = params.shoggoth_slave_user
        pr_poster = ((self.gitea._payload.get("pull_request") or {})
                     .get("user") or {}).get("login") or ""
        if not pr_poster:
            # ``issue_comment`` webhooks on a PR also carry the PR
            # under ``issue``; fall back to that key.
            pr_poster = ((self.gitea._payload.get("issue") or {})
                         .get("user") or {}).get("login") or ""
        if slave_user and pr_poster and pr_poster == slave_user:
            log(f"slash-review: {slave_user} is the author of "
                f"{pr_repo}#{pr_number}; running review directly "
                f"instead of the request_reviewer webhook round-trip",
                file=sys.stderr)
            self._pr_review(pr_url)
            return
        log(f"slash-review: requesting review from {slave_user} "
            f"on {pr_repo}#{pr_number}")
        result = self.gitea.request_reviewer(pr_repo, pr_number, slave_user)
        if result is None:
            log(f"slash-review: request_reviewer returned None",
                file=sys.stderr)
            self._post_slash_response(pr_repo, pr_number,
                f"Failed to request review from `{slave_user}`.",
                fatal=True, command="review")
            return
        # No success comment posted: the
        # ``pull_request_review_request`` webhook fires
        # next, the existing review handler runs, and
        # that handler's output IS the result the user
        # sees in the PR thread. A "Review requested
        # from ..." comment here would be redundant
        # noise between the user's ``/review`` command
        # and the review itself.

    def _slash_squash(self, pr_repo, pr_number, pr_url):
        """``/squash`` — squash all PR commits into one.

        Two-stage flow: (1) an agent generates a commit message from
        the cumulative diff (subject + Markdown body), (2) a soft
        ``git reset`` to the merge-base with the target branch
        followed by a single ``git commit`` with the generated
        message. The squashed branch is then force-pushed.

        ccws note: this operates on the repository that holds the
        working branch -- the workspace root for a PR against the
        workspace itself, the sub-repository for a PR against one
        of its sub-repositories, which is the only place the task
        flow ever creates and pushes the branch (``wshandler branch
        new`` / ``push`` never touch the workspace root). Squashing
        a sub-repo PR therefore rewrites that sub-repo's branch
        exactly; a PR against the workspace itself leaves the
        sub-repositories' own history untouched. For standalone
        repos the repo is the only repo and the squash is exact.
        """
        repo_dir = self.shoggoth._resolve_working_repo_dir(pr_repo)
        pr_branch = self.shoggoth.working_branch
        pr_data = self.gitea.get_pr(pr_repo, pr_number)
        if not pr_data:
            log(f"slash-squash: get_pr returned no data",
                file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "squash")
            return
        base_ref = (pr_data.get("base") or {}).get("ref", "")
        if not base_ref:
            log(f"slash-squash: no base ref in PR data",
                file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "squash")
            return

        log(f"slash-squash: base={base_ref} branch={pr_branch} "
            f"repo={repo_dir}")
        self.shoggoth._unshallow(repo_dir)
        self.shoggoth._ensure_remote_ref(repo_dir, base_ref, pr_number)
        base_sha = self._resolve_remote_ref(repo_dir, f"origin/{base_ref}")
        if not base_sha:
            log(f"slash-squash: failed to resolve origin/{base_ref}",
                file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "squash")
            return

        diff_path = self._pr_diff_file(repo_dir, pr_repo,
                                       pr_number, base_ref)
        if not diff_path:
            self._slash_failed(pr_repo, pr_number, "squash")
            return

        commit_msg = self._agent_generate_squash_message(
            pr_url, pr_repo, pr_number, pr_branch, base_ref,
            diff_path, repo_dir)
        if commit_msg is None:
            return  # _agent_generate_squash_message already posted failure (fatal)

        # Pre-flight: verify the push would succeed before doing any
        # destructive local work (``git reset --soft`` + ``git
        # commit``). If the server would reject the push, bail out
        # with the local branch in its pre-squash state so the user
        # can fix the permission and retry.
        if not self._preflight_push(pr_repo, pr_number, pr_branch,
                                     repo_dir, "squash"):
            return  # _preflight_push already posted a fatal failure

        g = Git(repo_dir)
        reset = g.reset_soft(base_sha, check=False)
        if reset.returncode != 0:
            log(f"slash-squash: git reset --soft failed: "
                f"{reset.stderr.strip()[:200]}", file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "squash")
            return

        cached = g.diff_cached_name_only(check=False)
        if not cached.stdout.strip():
            log(f"slash-squash: nothing staged after reset "
                f"(branch already at base)")
            # No comment: nothing happened, and a
            # "nothing to squash" message is a
            # no-op report the branch itself
            # already conveys. Same discipline as
            # ``/do``'s no-op gate — the log line
            # above carries it for the workflow
            # log.
            return

        commit = g.commit(commit_msg, check=False)
        if commit.returncode != 0:
            log(f"slash-squash: git commit failed: "
                f"{commit.stderr.strip()[:200]}", file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "squash")
            return

        push = g.push("origin", pr_branch, force_with_lease=True,
                       check=False)
        if push.returncode != 0:
            stderr = (push.stderr or "").strip()[:500]
            log(f"slash-squash: git push failed: {stderr}",
                file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "squash")
            return

        log(f"slash-squash: successfully squashed {pr_branch}")
        self._post_slash_response(pr_repo, pr_number,
            f"Branch `{pr_branch}` squashed into a single commit "
            f"and force-pushed.")

    def _agent_generate_squash_message(self, pr_url, pr_repo, pr_number,
                                        pr_branch, base_ref, diff_path,
                                        repo_dir):
        """Invoke the agent to produce a squash commit message.

        Returns the commit message string (subject + body, separated
        by a blank line) on success, or ``None`` if the agent
        failed — in which case a failure response has already been
        posted via ``_slash_failed``.

        ``tool_profile`` defaults to ``"full"`` (the agent is free
        to inspect the workspace for context); ``cwd`` is the repo
        directory so file references in the prompt resolve to the
        PR branch's checkout.
        """
        self.agent.start_session("pr-squash")
        try:
            prompt = (
                f"Generate a git commit message for squashing all "
                f"commits in PR {pr_url} (repo `{pr_repo}`, "
                f"PR #{pr_number}, branch `{pr_branch}`, target "
                f"`{base_ref}`).\n\n"
                f"The cumulative diff is stored in `{diff_path}`. "
                f"Read that file before generating the message.\n\n"
                f"Use a concise imperative subject of 50-72 characters "
                f"with no trailing period. Summarize the change in under "
                f"10 lines, wrapping at 72 characters. Markdown is allowed; "
                f"avoid bullet padding, preambles, and \"this commit\" "
                f"phrasing. Return the result through the structured "
                f"output schema.\n"
            )
            rc = self.agent.prompt_with_retry(
                prompt, timeout=Agent.AGENT_TIMEOUT,
                cwd=repo_dir, retry_label="pr-squash",
                json_schema=SQUASH_MESSAGE_SCHEMA)
            if rc != 0:
                log(f"slash-squash: agent rc={rc}", file=sys.stderr)
                self._slash_failed(pr_repo, pr_number, "squash")
                return None
            data = self.agent.otlp.structured_result
            if not isinstance(data, dict):
                log("slash-squash: agent returned no structured result",
                    file=sys.stderr)
                self._slash_failed(pr_repo, pr_number, "squash")
                return None
            subject = (data.get("subject") or "").strip()
            body = (data.get("body") or "").strip()
            if not subject:
                log(f"slash-squash: agent returned empty subject",
                    file=sys.stderr)
                self._slash_failed(pr_repo, pr_number, "squash")
                return None
            return f"{subject}\n\n{body}" if body else subject
        finally:
            self.agent.stop_session()

    def _slash_rebase(self, pr_repo, pr_number, pr_url):
        """Study the target, rebase, then analyze the complete PR."""
        repo_dir = self.shoggoth._resolve_working_repo_dir(pr_repo)
        pr_branch = self.shoggoth.working_branch
        pr_data = self.gitea.get_pr(pr_repo, pr_number)
        if not pr_data:
            log(f"slash-rebase: get_pr returned no data",
                file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "rebase")
            return
        base_ref = (pr_data.get("base") or {}).get("ref", "")
        if not base_ref:
            log(f"slash-rebase: no base ref in PR data",
                file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "rebase")
            return

        log(f"slash-rebase: base={base_ref} branch={pr_branch}")
        self.shoggoth._unshallow(repo_dir)
        self.shoggoth._ensure_remote_ref(repo_dir, base_ref, pr_number)

        g = Git(repo_dir)
        fetch = g.fetch(remote="origin", ref=base_ref, check=False)
        if fetch.returncode != 0:
            log(f"slash-rebase: fetch failed: "
                f"{fetch.stderr.strip()[:200]}", file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "rebase")
            return

        rebase_env = {**os.environ, "GIT_EDITOR": "true"}
        if not self._preflight_push(pr_repo, pr_number, pr_branch,
                                     repo_dir, "rebase"):
            return

        context = self._prepare_rebase_context(
            repo_dir, pr_url, base_ref, pr_branch)
        if not context:
            self._slash_failed(pr_repo, pr_number, "rebase")
            return
        self.agent.start_session("pr-rebase")
        try:
            if not self._learn_rebase_target(
                    repo_dir, pr_url, pr_branch, context):
                self._slash_failed(pr_repo, pr_number, "rebase")
                return
            resolved = self._rebase_with_agent(
                repo_dir, pr_url, rebase_env, context)
            if not resolved:
                if self._rebase_in_progress(repo_dir):
                    g.rebase_abort(env=rebase_env, check=False)
                log(f"slash-rebase: rebase failed; aborted",
                    file=sys.stderr)
                self._slash_failed(pr_repo, pr_number, "rebase")
                return
            if not self._analyze_rebased_pr(repo_dir, pr_url, context):
                self._slash_failed(pr_repo, pr_number, "rebase")
                return
        finally:
            self.agent.stop_session()
            self._remove_rebase_temp_file(context["target_diff"])
            self._remove_rebase_temp_file(context["original_diff"])

        self._push_force(pr_repo, pr_number, pr_branch, repo_dir,
                          f"Branch `{pr_branch}` rebased onto "
                          f"`{base_ref}`, validated as a complete PR, "
                          f"and force-pushed.",
                          command="rebase")

    def _slash_drop(self, pr_repo, pr_number, pr_url, shas):
        """``/drop SHA1 [SHA2 ...]`` -- remove the listed commits
        from the PR branch.

        Args:
            shas: list of commit SHAs (7-40 hex chars each,
                already validated by ``SLASH_DROP_RE`` in
                ``_handle_slash_command``) to remove. The
                order is irrelevant -- the handler sorts the
                SHAs into the branch's own chronological
                order before constructing the rebase plan.

        Implementation outline:

          1. ``git rev-parse --verify`` each SHA so a typo
             is caught before the rebase rather than during
             (``git rebase -i`` with a non-existent SHA
             errors with a less helpful message). Any
             failure here is a fatal PR comment -- the
             rebase must not start with a half-validated
             input set.
          2. Deduplicate (defence-in-depth; ``SLASH_DROP_RE``
             allows repeated hex strings if the user types
             them). ``git rebase -i`` with a duplicate
             ``pick`` line aborts, so the dedup is also
             load-bearing for the rebase.
          3. Confirm each SHA is an ancestor of HEAD (the
             PR branch tip) AND not an ancestor of the
             merge-base with the target branch. A SHA on
             the base branch cannot be dropped without
             rewriting shared history, and a SHA outside
             the PR branch is a user error (typo /
             cross-PR mixup).
          4. ``git rebase --interactive`` with a custom
             ``GIT_SEQUENCE_EDITOR`` that walks the
             rebase's todo list and rewrites every
             listed SHA's action to ``drop`` (everything
             else stays ``pick``). The rebase upstream is
             the parent of the earliest dropped commit;
             the editor is a small shell script written
             to a tmpfile so the path with no spaces can
             be passed via the env var.
          5. On success, ``_push_force`` to the remote
             with ``--force-with-lease``. On any rebase
             failure (conflict, non-cherry-pickable
             dependency) the rebase is aborted and the
             branch is left in its pre-drop state -- the
             user can resolve manually or pick a
             different SHA set.

        Why ``rebase -i`` rather than ``reset --hard`` +
        ``commit``: ``reset --hard`` only handles the
        contiguous-range case (everything from the
        merge-base to HEAD is replaced) and loses the
        non-contiguous case. The rebase supports both
        (and contiguous is a strict subset). The
        pre-flight ``_preflight_push`` call (same as
        ``/squash`` and ``/rebase``) catches the
        "shoggoth slave lacks push permission on the
        repo" case before the destructive local ops --
        the local branch stays in its pre-drop state on
        a preflight failure.

        SHA preflight (step 1) is intentionally NOT
        delegated to ``git rebase -i``'s own error
        handling: the rebase's error message for an
        unknown SHA ("fatal: invalid upstream
        '<sha>...'") leaks the rebase's internals and
        is harder to map back to "you typed a wrong
        SHA" than a per-SHA ``rev-parse --verify`` loop
        with a clear "SHA '<bad>' does not exist in this
        repo" line in the workflow log. The PR comment
        is the generic ``/drop`` failure (see
        ``_slash_failed``); the per-SHA detail lives in
        the log.
        """
        if not shas:
            # Defensive: ``_handle_slash_command`` should
            # have rejected an empty body before getting
            # here, but a future refactor that builds
            # ``shas`` programmatically (e.g. a tests
            # path) could end up here. Fail loud rather
            # than running a no-op rebase.
            self._slash_failed(pr_repo, pr_number, "drop")
            return

        repo_dir = self.shoggoth._resolve_working_repo_dir(pr_repo)
        pr_branch = self.shoggoth.working_branch
        pr_data = self.gitea.get_pr(pr_repo, pr_number)
        if not pr_data:
            log(f"slash-drop: get_pr returned no data",
                file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "drop")
            return
        base_ref = (pr_data.get("base") or {}).get("ref", "")
        if not base_ref:
            log(f"slash-drop: no base ref in PR data",
                file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "drop")
            return

        log(f"slash-drop: base={base_ref} branch={pr_branch} "
            f"requested_shas={shas}")
        self.shoggoth._unshallow(repo_dir)
        self.shoggoth._ensure_remote_ref(repo_dir, base_ref, pr_number)

        g = Git(repo_dir)
        fetch = g.fetch(remote="origin", ref=base_ref, check=False)
        if fetch.returncode != 0:
            log(f"slash-drop: fetch failed: "
                f"{fetch.stderr.strip()[:200]}", file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "drop")
            return

        # Step 1: verify every SHA exists in the repo.
        # ``rev-parse --verify`` fails loudly on a
        # missing/ambiguous ref; we treat any non-zero rc
        # as a hard error so the user gets a precise
        # "which SHA was wrong" diagnostic rather than
        # the rebase's "invalid upstream" generic
        # message.
        missing = [s for s in shas
                   if g.rev_parse_verify_quiet(s, check=False).returncode != 0]
        if missing:
            log(f"slash-drop: SHA(s) do not exist in this repo: "
                f"{missing}", file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "drop")
            return

        # Step 2: deduplicate (preserve first-seen order
        # so the audit log is reproducible).
        seen = set()
        unique_shas = []
        for s in shas:
            if s not in seen:
                seen.add(s)
                unique_shas.append(s)
        if len(unique_shas) != len(shas):
            log(f"slash-drop: deduplicated shas: "
                f"{shas} -> {unique_shas}")
            shas = unique_shas

        # Step 3: every SHA must be an ancestor of HEAD
        # (i.e. on the PR branch) AND not an ancestor of
        # the merge-base (i.e. not on the base branch).
        # The merge-base is the closest common commit; a
        # SHA on the base side of the merge-base is part
        # of the target branch's history and dropping it
        # would force-push onto the base -- dangerous.
        merge_base = g.raw("merge-base", "HEAD",
                            f"origin/{base_ref}", check=False)
        if merge_base.returncode != 0 or not merge_base.stdout.strip():
            log(f"slash-drop: merge-base failed: "
                f"{merge_base.stderr.strip()[:200]}", file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "drop")
            return
        merge_base_sha = merge_base.stdout.strip().splitlines()[0]

        not_on_branch = []
        on_base = []
        for s in shas:
            # is_ancestor(ancestor=s, descendant=HEAD):
            # 0 if s is an ancestor of HEAD
            is_ancestor_head = g.merge_base_is_ancestor(
                s, "HEAD", check=False).returncode
            is_ancestor_base = g.merge_base_is_ancestor(
                s, merge_base_sha, check=False).returncode
            if is_ancestor_head != 0:
                not_on_branch.append(s)
            elif is_ancestor_base == 0:
                on_base.append(s)
        if not_on_branch:
            log(f"slash-drop: SHA(s) not on this PR's branch: "
                f"{not_on_branch}", file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "drop")
            return
        if on_base:
            log(f"slash-drop: SHA(s) on the base branch: "
                f"{on_base}", file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "drop")
            return

        # Step 3.5: ordering. The rebase needs to know
        # the parent of the EARLIEST dropped commit (for
        # ``git rebase -i <earliest_parent>``). Resolve
        # each user-supplied SHA to its full SHA, then
        # sort by committer date ascending.
        full_shas = [g.rev_parse(s, check=False).stdout.strip()
                     for s in shas]
        # ``git for-each-ref``-style ordering: use
        # ``git log --reverse --format=%H`` over the
        # range [merge_base, HEAD] to enumerate the
        # PR's commits in chronological order, then
        # filter to the user-supplied SHAs (preserving
        # that chronological order).
        log_range = f"{merge_base_sha}..HEAD"
        pr_log = g.raw("log", "--reverse", "--format=%H",
                        log_range, check=False)
        if pr_log.returncode != 0:
            log(f"slash-drop: git log failed: "
                f"{pr_log.stderr.strip()[:200]}", file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "drop")
            return
        pr_shas = set(pr_log.stdout.split())
        # Verify every user-supplied SHA appears in the
        # PR's commit list (we already proved they're
        # on the branch and not on the base, so this is
        # a redundant check that catches a corner case:
        # a SHA that's an ancestor of the merge-base
        # AND an ancestor of HEAD -- impossible by
        # ``is_ancestor`` semantics unless the SHA IS
        # the merge-base, which step 3.6 below catches).
        if not set(full_shas).issubset(pr_shas):
            log(f"slash-drop: SHA(s) not in the PR's commit range "
                f"({merge_base_sha[:12]}..HEAD): "
                f"{sorted(set(full_shas) - pr_shas)}",
                file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "drop")
            return

        # 3.6: don't drop the merge-base. If a user
        # passed the merge-base SHA, the rebase would
        # have no upstream to rebase onto. Catch it
        # explicitly so the error message is
        # "you can't drop the merge-base" rather than
        # the rebase's "invalid upstream" or
        # "does not have a valid upstream".
        # ``pr_log`` is in chronological order
        # (``--reverse``); the first line is the
        # earliest PR commit, which we re-derive here
        # (the variable name ``earliest_in_range`` is
        # unused below but kept for the log line so
        # the operator can see the relationship
        # between the drop set and the PR's full
        # commit list).
        if not pr_log.stdout.strip():
            log(f"slash-drop: pr_log returned empty "
                f"for {merge_base_sha[:12]}..HEAD; no "
                f"commits to rebase",
                file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "drop")
            return
        earliest_pr_commit = pr_log.stdout.splitlines()[0]
        if merge_base_sha in full_shas:
            log(f"slash-drop: refusing to drop the merge-base "
                f"commit {merge_base_sha[:12]}", file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "drop")
            return
        log(f"slash-drop: full_shas={full_shas} "
            f"merge_base={merge_base_sha[:12]} "
            f"earliest_pr_commit={earliest_pr_commit[:12]}")

        # The rebase upstream is the parent of the
        # EARLIEST PR COMMIT (not the earliest dropped
        # commit). This is the correct choice for
        # both the contiguous and non-contiguous
        # cases:
        #
        #   * Contiguous drop (drop feat2+feat3 from
        #     [feat1, feat2, feat3]): upstream =
        #     parent-of-feat1 = main2; the rebase
        #     operates on [feat1, feat2, feat3] and
        #     drops feat2+feat3, leaving [feat1].
        #     HEAD moves to feat1.
        #
        #   * Non-contiguous drop (drop only feat2
        #     from [feat1, feat2, feat3]): same
        #     upstream = main2; the rebase operates
        #     on the full list and drops only feat2,
        #     leaving [feat1, feat3] (feat1 and
        #     feat3 are preserved). HEAD moves to
        #     feat3 with feat1 still in the history.
        #
        # Choosing the parent of the earliest
        # DROPPED commit instead would be wrong for
        # the non-contiguous case: if the user
        # drops feat2 (parent = feat1), upstream =
        # feat1, the rebase operates on [feat2,
        # feat3] and drops feat2, leaving only
        # [feat3] -- feat1 is silently lost.
        # ``git rev-parse <earliest_pr_commit>^``
        # gives the parent; for the root commit of
        # the branch this returns the empty string
        # (no parent) which is fatal for the
        # rebase. Catch it explicitly.
        parent = g.raw("rev-parse",
                        f"{earliest_pr_commit}^", check=False)
        if parent.returncode != 0 or not parent.stdout.strip():
            log(f"slash-drop: no parent for the earliest PR commit "
                f"{earliest_pr_commit[:12]} (rc="
                f"{parent.returncode})", file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "drop")
            return
        upstream = parent.stdout.strip().splitlines()[0]

        # Step 4: pre-flight the push (same as
        # ``/squash`` / ``/rebase``) before running the
        # destructive rebase.
        if not self._preflight_push(pr_repo, pr_number, pr_branch,
                                     repo_dir, "drop"):
            return  # _preflight_push already posted a fatal failure

        # Build the GIT_SEQUENCE_EDITOR script. The script
        # is Python (not sed) for the following reasons:
        #
        #   1. ``git rebase -i`` writes the rebase's todo
        #      list with ABBREVIATED SHAs (typically 7
        #      chars, sometimes longer if the rebase is
        #      larger and the abbrev needs to be unique),
        #      not the full 40-char SHA the user typed.
        #      A sed pattern built from the full SHA
        #      silently fails to match (the rebase
        #      appears to succeed but no commits are
      #      dropped, which is the bug the standalone
        #      temp-repo smoke test caught -- see the
        #      long comment in the ``GIT_SEQUENCE_EDITOR``
        #      tmpfile's docstring for the failure mode).
        #      The Python script matches against a SHA
        #      prefix derived from the user's input,
        #      so it works whether the rebase uses 7-char
        #      or longer abbreviations.
        #
        #   2. The Python script is unambiguous about
        #      what "match" means (full-string prefix on
        #      the second whitespace-delimited token),
        #      whereas sed regex escaping for alternation
        #      groups is easy to get wrong, and a sed
        #      bug here would silently drop the wrong
        #      commits -- a destructive outcome the user
        #      has no way to notice in the PR comment.
        import stat
        import tempfile
        # The user can supply SHAs at any length from 7
        # to 40 chars; build a Python set of the full
        # SHAs and match the second token of each todo
        # line against any of them (full-string equality
        # for the full SHAs, or by prefix on the
        # abbreviated SHAs the rebase writes). We
        # additionally pass the prefix lengths of the
        # user-supplied SHAs so a 12-char user SHA
        # matches a 7-char abbrev (the prefix is the
        # first N chars of the full SHA, where N is the
        # length the user typed).
        drop_fulls = sorted(set(full_shas))
        drop_prefixes = sorted({s for s in shas})
        # Embed the SHAs as JSON lists in the env vars so
        # the editor script can read them without needing
        # to know the tmpfile paths. The list encoding
        # matters: ``json.loads(env)`` returns a list, and
        # ``for full in fulls`` iterates the SHAs -- NOT
        # a dict, where the same line would yield the
        # keys ``"fulls"`` / ``"prefixes"`` instead of
        # any SHA. The env vars: the full
        # 40-char SHAs (for prefix match against the
        # rebase todo's abbreviated SHAs) and the
        # user-typed lengths (so a too-short abbrev in
        # the todo that happens to match a 7-char
        # prefix of a different commit cannot drop the
        # wrong thing).
        import json
        script = (
            "#!/usr/bin/env python3\n"
            "import json, os, re, sys\n"
            "todo_path = sys.argv[1]\n"
            "fulls = json.loads(os.environ['DROP_SHAS_FULLS'])\n"
            "prefixes = json.loads(os.environ['DROP_SHAS_PREFIXES'])\n"
            "full_set = set(fulls)\n"
            "# For prefix matching, the user-typed SHA is\n"
            "# a prefix of the full SHA. The rebase's\n"
            "# abbreviated SHA is ALSO a prefix of the\n"
            "# full SHA. So: an abbrev in the todo file\n"
            "# matches iff it is a prefix of some full\n"
            "# SHA in the drop set, AND the abbrev's\n"
            "# length is >= the user-typed length for\n"
            "# that full SHA (avoids matching a longer\n"
            "# abbrev against a shorter user-typed SHA\n"
            "# that happens to be a prefix by accident).\n"
            "with open(todo_path) as f:\n"
            "    lines = f.readlines()\n"
            "new_lines = []\n"
            "for line in lines:\n"
            "    stripped = line.lstrip()\n"
            "    # Comments and blank lines: pass through.\n"
            "    if not stripped or stripped.startswith('#'):\n"
            "        new_lines.append(line)\n"
            "        continue\n"
            "    parts = stripped.split(None, 2)\n"
            "    if len(parts) < 2:\n"
            "        new_lines.append(line)\n"
            "        continue\n"
            "    action, abbrev = parts[0], parts[1]\n"
            "    if action != 'pick':\n"
            "        new_lines.append(line)\n"
            "        continue\n"
            "    # Check if ``abbrev`` matches any full\n"
            "    # SHA in the drop set as a prefix. We\n"
            "    # also require the abbrev's length to be\n"
            "    # >= the shortest user-typed SHA that\n"
            "    # also prefixes this full SHA -- this is\n"
            "    # to avoid dropping a commit when the\n"
            "    # user typed a 7-char SHA that happens\n"
            "    # to be a 7-char prefix of a different\n"
            "    # commit's full SHA. Inside a rebase's\n"
            "    # todo list the abbrev is unambiguous\n"
            "    # (git chose it to be unique), so the\n"
            "    # abbrev -> full mapping is\n"
            "    # one-to-one for the commits in this\n"
            "    # rebase.\n"
            "    matched = False\n"
            "    for full in fulls:\n"
            "        if full.startswith(abbrev):\n"
            "            # Sanity check: at least one\n"
            "            # user-typed SHA must also be a\n"
            "            # prefix of ``full`` (defence\n"
            "            # against an oddly-abbreviated\n"
            "            # todo entry that doesn't match\n"
            "            # what the user typed).\n"
            "            if any(full.startswith(p)\n"
            "                   for p in prefixes):\n"
            "                matched = True\n"
            "                break\n"
            "    if matched:\n"
            "        # Preserve the original leading\n"
            "        # whitespace (git's todo file is\n"
            "        # left-padded to align the action\n"
            "        # column) and the subject text.\n"
            "        leading = line[:len(line) - len(stripped)]\n"
            "        subject = parts[2] if len(parts) >= 3 else ''\n"
            "        if subject:\n"
            "            new_lines.append(\n"
            "                f'{leading}drop {abbrev} {subject}\\n')\n"
            "        else:\n"
            "            new_lines.append(\n"
            "                f'{leading}drop {abbrev}\\n')\n"
            "    else:\n"
            "        new_lines.append(line)\n"
            "with open(todo_path, 'w') as f:\n"
            "    f.writelines(new_lines)\n"
        )
        with tempfile.NamedTemporaryFile(
                mode="w", suffix=".py", delete=False) as sf:
            sf.write(script)
            editor_path = sf.name
        os.chmod(editor_path,
                  os.stat(editor_path).st_mode | stat.S_IEXEC)

        rebase_env = {**os.environ,
                      "GIT_EDITOR": "true",
                      "GIT_SEQUENCE_EDITOR": editor_path,
                      "DROP_SHAS_FULLS": json.dumps(drop_fulls),
                      # Re-serialise prefixes (the
                      # user-typed list, not the full
                      # list -- these are the lengths
                      # the user actually saw and
                      # validated).
                      "DROP_SHAS_PREFIXES": json.dumps(drop_prefixes)}
        try:
            rebase = g.rebase(upstream, env=rebase_env, check=False)
        finally:
            # The tmpfile is no longer needed once the
            # rebase has either completed or aborted
            # (the editor process exits after rewriting
            # the todo list; any later ``rebase
            # --continue`` reuses GIT_EDITOR for the
            # commit message but not GIT_SEQUENCE_EDITOR,
            # so the script doesn't need to be on disk
            # after the initial edit pass).
            try:
                os.unlink(editor_path)
            except OSError:
                pass
        if rebase.returncode != 0:
            # A rebase conflict on a ``drop`` action
            # is unusual (drops don't generate conflicts
            # for the drop itself, but downstream
            # commits may conflict with the new history
            # if the dropped commit carried context
            # they relied on). Abort and ask the user
            # to resolve manually. The local branch is
            # now in mid-rebase state -- abort restores
            # the pre-rebase HEAD so the user can
            # retry with a different SHA set or
            # resolve the conflict by hand.
            g.rebase_abort(env=rebase_env, check=False)
            stderr = (rebase.stderr or "").strip()[:500]
            log(f"slash-drop: rebase failed: {stderr}",
                file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, "drop")
            return

        # Step 5: force-push. The branch now has the
        # dropped commits removed; force-push with
        # ``--force-with-lease`` (which the helper
        # already uses) so we don't accidentally
        # overwrite an unseen divergence.
        short_shas = ", ".join(f"`{s[:12]}`" for s in full_shas)
        self._push_force(
            pr_repo, pr_number, pr_branch, repo_dir,
            f"Dropped {len(full_shas)} commit(s) "
            f"({short_shas}) from `{pr_branch}` and "
            f"force-pushed.",
            command="drop")

    def _push_force(self, pr_repo, pr_number, pr_branch, repo_dir,
                     success_msg, command="rebase"):
        """Force-push ``pr_branch`` from ``repo_dir``; post
        ``success_msg`` on success or an error comment on failure.

        ``--force-with-lease`` (not ``--force``) refuses the push
        when the upstream branch has moved since the last fetch —
        matching the existing ``_commit_only``+``_push_pending_commits``
        philosophy of safe force-pushes for the workflow script.
        """
        push = Git(repo_dir).push("origin", pr_branch,
                                   force_with_lease=True, check=False)
        if push.returncode != 0:
            stderr = (push.stderr or "").strip()[:500]
            log(f"slash-{command}: push failed: {stderr}",
                file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, command)
            return False
        log(f"slash-{command}: force-push of {pr_branch} OK")
        self._post_slash_response(pr_repo, pr_number, success_msg)
        return True

    def _preflight_push(self, pr_repo, pr_number, pr_branch, repo_dir,
                        command):
        """Verify the push would succeed before any destructive local
        op. Two layered checks:

        1. ``Gitea.can_push`` — a Gitea-API call to read the
           authenticated user's ``permissions.push`` on the repo.
           The most reliable signal for the "User permission
           denied for writing" case (a server-side ACL the
           receiving end runs on every push before any hook
           fires). Returns ``False`` on a clean "no" and
           ``None`` on a lookup failure — the second is treated
           as fail-closed.

        2. ``git push --dry-run --force-with-lease`` against the
           actual remote. Catches network errors, missing remote
           refs, and any ACL/branch-protection check the server
           runs on dry-runs.

        On either failure, posts a fatal slash response and dies.
        The caller MUST NOT have run ``git reset --soft``,
        ``git commit`` or ``git rebase`` at this point — a
        destructive local state on a branch whose push the server
        rejects is what we are guarding against: the local branch
        diverges from the remote in a way no other machine can
        resolve without manual intervention. Failing here keeps
        the local branch in its pre-destructive state so the user
        can fix the permission/branch-protection and retry.

        The actual ``git push`` at the end of the handler is
        still the authoritative check — pre-receive hooks do not
        fire on dry-runs (verified empirically), and a hook
        verdict that depends on server state not visible to the
        client will only surface there. The preflight is a
        fast-fail, not a guarantee.
        """
        # Check 1: Gitea API permission (most reliable for the
        # ACL case the user reported).
        can_push = self.gitea.can_push(pr_repo)
        if can_push is False:
            log(f"slash-{command}: preflight denied by Gitea API "
                f"(no push permission on {pr_repo})", file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, command)
            return False
        if can_push is None:
            log(f"slash-{command}: preflight could not read "
                f"permissions from Gitea API; failing closed",
                file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, command)
            return False

        # Check 2: dry-run push (catches network / ref / branch-
        # protection cases the API check misses).
        g = Git(repo_dir)
        dry_run = g.push("origin", pr_branch, force_with_lease=True,
                          dry_run=True, check=False)
        if dry_run.returncode != 0:
            stderr = (dry_run.stderr or "").strip()[:500]
            log(f"slash-{command}: preflight push rejected: {stderr}",
                file=sys.stderr)
            self._slash_failed(pr_repo, pr_number, command)
            return False
        log(f"slash-{command}: preflight OK (Gitea push perm + "
            f"dry-run push)")
        return True

    def _prepare_rebase_context(self, repo_dir, pr_url, base_ref, pr_branch):
        g = Git(repo_dir)
        target_ref = f"origin/{base_ref}"
        merge_base = g.raw("merge-base", "HEAD", target_ref, check=False)
        if merge_base.returncode != 0 or not merge_base.stdout.strip():
            log(f"slash-rebase: cannot find target-branch merge-base",
                file=sys.stderr)
            return None
        merge_base_sha = merge_base.stdout.strip()
        commits = g.raw(
            "rev-list", "--reverse", f"{merge_base_sha}..HEAD", check=False)
        target_log = g.raw(
            "log", "--oneline", "--reverse",
            f"{merge_base_sha}..{target_ref}", check=False)
        target_diff = g.diff(
            f"{merge_base_sha}..{target_ref}", check=False)
        original_diff = g.diff(
            f"{merge_base_sha}..HEAD", check=False)
        original_head = g.rev_parse_verify("HEAD", check=False)
        if (commits.returncode != 0 or target_log.returncode != 0
                or target_diff.returncode != 0
                or original_diff.returncode != 0
                or original_head.returncode != 0
                or not original_head.stdout.strip()):
            log(f"slash-rebase: cannot build rebase context",
                file=sys.stderr)
            return None

        paths = []
        try:
            for prefix, commits_text, diff_text in (
                    ("target", target_log.stdout, target_diff.stdout),
                    ("original", "", original_diff.stdout)):
                fd, path = tempfile.mkstemp(
                    prefix=f"shoggoth-rebase-{prefix}-", suffix=".diff")
                paths.append(path)
                with os.fdopen(fd, "w") as f:
                    if commits_text:
                        f.write("Target commits:\n")
                        f.write(commits_text)
                        f.write("\nTarget diff:\n")
                    f.write(diff_text)
        except OSError as e:
            log(f"slash-rebase: cannot write rebase context: {e}",
                file=sys.stderr)
            for path in paths:
                self._remove_rebase_temp_file(path)
            return None

        return {
            "pr_url": pr_url,
            "base_ref": base_ref,
            "pr_branch": pr_branch,
            "target_ref": target_ref,
            "merge_base": merge_base_sha,
            "original_head": original_head.stdout.strip(),
            "commits": commits.stdout.splitlines(),
            "target_diff": paths[0],
            "original_diff": paths[1],
        }

    @staticmethod
    def _remove_rebase_temp_file(path):
        if not path:
            return
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError as e:
            log(f"slash-rebase: cannot remove temporary file {path}: {e}",
                file=sys.stderr)

    def _rebase_agent_result(self, prompt, repo_dir, resume, label):
        rc = self.agent.prompt_with_retry(
            prompt, timeout=Agent.AGENT_TIMEOUT, cwd=repo_dir,
            resume=resume, retry_label=label, json_schema=REBASE_AGENT_SCHEMA)
        if rc != 0:
            log(f"slash-rebase: {label} agent rc={rc}", file=sys.stderr)
            return None
        data = self.agent.otlp.structured_result
        if (not isinstance(data, dict)
                or not isinstance(data.get("status"), str)
                or not isinstance(data.get("summary"), str)):
            log(f"slash-rebase: {label} returned invalid structured output",
                file=sys.stderr)
            return None
        return data

    def _learn_rebase_target(self, repo_dir, pr_url, pr_branch, context):
        prompt = (
            f"Study the target-branch changes before rebasing PR {pr_url}.\n\n"
            f"PR branch: `{pr_branch}`\n"
            f"Target branch: `{context['target_ref']}`\n"
            f"Merge-base: `{context['merge_base']}`\n"
            f"Target history and diff: `{context['target_diff']}`\n\n"
            f"Read the context file and inspect the repository. Build a "
            f"model of the target commits, refactors, moved or deleted "
            f"files, changed APIs, and invariants that the PR must "
            f"preserve. Later prompts will ask you to resolve conflicts "
            f"and validate the complete rebased PR against this model.\n\n"
            f"Useful commands include:\n"
            f"- `git log --oneline --reverse "
            f"{context['merge_base']}..{context['target_ref']}`\n"
            f"- `git diff --stat "
            f"{context['merge_base']}..{context['target_ref']}`\n"
            f"- `git diff {context['merge_base']}..{context['target_ref']}`\n\n"
            f"Do not modify files. Return status `learned` and a concise "
            f"summary of the target changes and risky areas.\n"
        )
        result = self._rebase_agent_result(
            prompt, repo_dir, resume=False, label="pr-rebase-target")
        if not result or result.get("status") != "learned":
            log(f"slash-rebase: target-branch study failed",
                file=sys.stderr)
            return False
        log(f"slash-rebase: target context learned: {result['summary']}")
        return True

    @staticmethod
    def _unmerged_paths(repo_dir):
        result = Git(repo_dir).diff_name_only_filter("U", check=False)
        if result.returncode != 0:
            log(f"slash-rebase: cannot list unmerged paths: "
                f"{result.stderr.strip()[:200]}", file=sys.stderr)
            return None
        return [path for path in result.stdout.splitlines() if path]

    def _continue_rebase(self, repo_dir, rebase_env):
        g = Git(repo_dir)
        cont = g.rebase_continue(env=rebase_env, check=False)
        if cont.returncode == 0:
            return True
        unmerged = self._unmerged_paths(repo_dir)
        if unmerged is None:
            return False
        if unmerged:
            return True
        stderr = (cont.stderr or "").lower()
        if "no changes" in stderr:
            skip = g.rebase_skip(env=rebase_env, check=False)
            if skip.returncode == 0:
                return True
            unmerged = self._unmerged_paths(repo_dir)
            if unmerged:
                return True
            log(f"slash-rebase: rebase --skip failed: "
                f"{(skip.stderr or '').strip()[:200]}", file=sys.stderr)
            return False
        log(f"slash-rebase: rebase --continue failed: "
            f"{(cont.stderr or '').strip()[:200]}", file=sys.stderr)
        return False

    @staticmethod
    def _untracked_paths(repo_dir):
        result = Git(repo_dir).raw(
            "status", "--porcelain", "-z", "--untracked-files=all",
            check=False)
        if result.returncode != 0:
            log(f"slash-rebase: cannot list untracked paths: "
                f"{result.stderr.strip()[:200]}", file=sys.stderr)
            return None
        return [entry[3:] for entry in result.stdout.split("\0")
                if entry.startswith("?? ")]

    def _stage_rebase_changes(self, repo_dir, preexisting_untracked):
        g = Git(repo_dir)
        add = g.add_tracked(check=False)
        if add.returncode != 0:
            log(f"slash-rebase: staging tracked changes failed: "
                f"{add.stderr.strip()[:200]}", file=sys.stderr)
            return False
        untracked = self._untracked_paths(repo_dir)
        if untracked is None:
            return False
        new_paths = sorted(
            path for path in set(untracked) - set(preexisting_untracked or ())
            if "__pycache__" not in path.split("/"))
        if new_paths:
            add = g.add(*new_paths, check=False)
            if add.returncode != 0:
                log(f"slash-rebase: staging new paths failed: "
                    f"{add.stderr.strip()[:200]}", file=sys.stderr)
                return False
        return True

    def _rebase_with_agent(self, repo_dir, pr_url, rebase_env, context):
        preexisting_untracked = self._untracked_paths(repo_dir)
        if preexisting_untracked is None:
            return False
        context["preexisting_untracked"] = preexisting_untracked
        g = Git(repo_dir)
        rebase = g.rebase(context["target_ref"], env=rebase_env, check=False)
        if rebase.returncode == 0:
            log("slash-rebase: rebase complete")
            return True
        unmerged = self._unmerged_paths(repo_dir)
        if not unmerged:
            log(f"slash-rebase: rebase failed to start: "
                f"{(rebase.stderr or '').strip()[:200]}",
                file=sys.stderr)
            return False

        max_conflicts = max(4, len(context.get("commits", [])))
        for step in range(max_conflicts):
            if not self._rebase_in_progress(repo_dir):
                log("slash-rebase: rebase complete")
                return True

            conflicted = self._unmerged_paths(repo_dir)
            if conflicted is None:
                return False
            if conflicted:
                if not self._resolve_rebase_conflicts(
                        repo_dir, conflicted, pr_url, context):
                    return False
                if not self._continue_rebase(repo_dir, rebase_env):
                    return False

        if not self._rebase_in_progress(repo_dir):
            log("slash-rebase: rebase complete")
            return True
        log(f"slash-rebase: hit conflict limit ({max_conflicts}), "
            f"giving up", file=sys.stderr)
        return False

    def _resolve_rebase_conflicts(self, repo_dir, conflicted, pr_url,
                                  context):
        paths = "\n".join(f"- `{path}`" for path in conflicted)
        prompt = (
            f"Resolve the current git rebase conflicts in PR {pr_url}.\n\n"
            f"Target branch: `{context['target_ref']}`\n"
            f"Merge-base: `{context['merge_base']}`\n"
            f"Target history and diff: `{context['target_diff']}`\n\n"
            f"Conflicted paths:\n{paths}\n\n"
            f"Re-read the target context and inspect `git status`, the "
            f"current commit being replayed, both sides of each conflict, "
            f"and the relevant target-branch code. Preserve the intent of "
            f"the PR commit while treating target-branch structure and "
            f"invariants as authoritative.\n\n"
            f"If the target branch relocated a file, apply the PR changes "
            f"at its new location and remove the obsolete old path. If the "
            f"target branch deleted a file, do not restore the old path "
            f"unless the PR intent genuinely requires it. Adapt the change "
            f"to the target design instead of mechanically merging text. "
            f"Do not add features or perform unrelated refactors.\n\n"
            f"Edit the working tree directly. Do not commit or push; leave "
            f"the resolution for the workflow to stage. Return status "
            f"`resolved` when the working tree has no conflicts, or "
            f"`blocked` if a safe reconciliation is not possible.\n"
        )
        result = self._rebase_agent_result(
            prompt, repo_dir, resume=True, label="pr-rebase-conflict")
        if not result or result.get("status") != "resolved":
            log(f"slash-rebase: conflict resolution failed: "
                f"{result.get('summary') if result else 'no result'}",
                file=sys.stderr)
            return False

        if not self._stage_rebase_changes(
                repo_dir, context.get("preexisting_untracked")):
            return False
        remaining = self._unmerged_paths(repo_dir)
        if remaining is None:
            return False
        if remaining:
            log(f"slash-rebase: conflicts remain: {remaining}",
                file=sys.stderr)
            return False
        log(f"slash-rebase: conflicts resolved: {result['summary']}")
        return True

    def _analyze_rebased_pr(self, repo_dir, pr_url, context):
        g = Git(repo_dir)
        prompt = (
            f"Analyze the complete rebased PR {pr_url}.\n\n"
            f"Target branch: `{context['target_ref']}`\n"
            f"Merge-base: `{context['merge_base']}`\n"
            f"Original PR head: `{context['original_head']}`\n"
            f"Target history and diff: `{context['target_diff']}`\n"
            f"Original PR diff: `{context['original_diff']}`\n\n"
            f"Inspect `git diff {context['target_ref']}..HEAD`, the "
            f"original PR diff, the target context, and relevant target "
            f"code. Verify that the complete PR preserves its original "
            f"intent without undoing or bypassing target-branch changes.\n\n"
            f"Check for files or code that the target branch moved, "
            f"deleted, renamed, or reshaped, changed APIs, callers, tests, "
            f"and target-branch fixes that the rebase could silently "
            f"break even when git reported no conflict.\n\n"
            f"If fixes are needed, edit the working tree and run relevant "
            f"checks. Do not leave unrelated generated artifacts. Do not "
            f"commit or push; the workflow will commit any adjustments. "
            f"Return status `fixed` with a summary, `ok` if no changes "
            f"are needed, or `blocked` if the PR cannot be reconciled "
            f"safely.\n"
        )
        result = self._rebase_agent_result(
            prompt, repo_dir, resume=True, label="pr-rebase-analysis")
        if not result:
            return False
        status = result.get("status")
        if status == "blocked":
            log(f"slash-rebase: PR analysis blocked: {result['summary']}",
                file=sys.stderr)
            return False
        if status not in ("ok", "fixed"):
            log(f"slash-rebase: invalid PR analysis status: {status}",
                file=sys.stderr)
            return False

        dirty = g.status_porcelain(check=False)
        if dirty.returncode != 0:
            log(f"slash-rebase: cannot inspect working tree: "
                f"{dirty.stderr.strip()[:200]}", file=sys.stderr)
            return False
        if status == "ok":
            if dirty.stdout.strip():
                log(f"slash-rebase: analysis returned ok with a dirty tree",
                    file=sys.stderr)
                return False
            log(f"slash-rebase: PR analysis ok: {result['summary']}")
            return True
        if not dirty.stdout.strip():
            log(f"slash-rebase: analysis returned fixed without changes",
                file=sys.stderr)
            return False

        if not self._stage_rebase_changes(
                repo_dir, context.get("preexisting_untracked")):
            return False
        commit = g.raw(
            "commit", "-m", "Adapt PR changes after rebase", check=False)
        if commit.returncode != 0:
            log(f"slash-rebase: committing analysis fixes failed: "
                f"{commit.stderr.strip()[:200]}", file=sys.stderr)
            return False
        log(f"slash-rebase: PR analysis fixed: {result['summary']}")
        return True

    @staticmethod
    def _rebase_in_progress(repo_dir):
        """Return True if ``repo_dir`` is in the middle of a rebase.

        Both ``git-rebase`` (``rebase-merge/``) and ``git-rebase
        --interactive``/``--apply`` (``rebase-apply/``) leave a
        marker under the git dir; checking both keeps the helper
        robust against the rebase backend ``git`` chose.

        ``git rev-parse --git-path <marker>`` is a path *resolver* —
        it always succeeds and prints the resolved path string
        regardless of whether the marker actually exists on disk —
        so we also ``os.path.exists`` the resolved path before
        claiming a rebase is in progress.
        """
        g = Git(repo_dir)
        for marker in ("rebase-merge", "rebase-apply"):
            probe = g.rev_parse_git_path(marker, check=False)
            if probe.returncode != 0 or not probe.stdout.strip():
                continue
            git_path = probe.stdout.strip()
            if not os.path.isabs(git_path):
                git_path = os.path.join(repo_dir, git_path)
            if os.path.exists(git_path):
                return True
        return False

    @staticmethod
    def _resolve_remote_ref(repo_dir, ref):
        """Resolve ``ref`` (e.g. ``origin/main``) to its SHA. ``None``
        on failure.

        Used by ``_slash_squash`` to turn the PR's base branch into
        the SHA for ``git reset --soft <base_sha>``. ``rev-parse
        --verify`` fails loudly on missing refs, so a non-zero
        rc is the right "not found" signal.
        """
        rev = Git(repo_dir).rev_parse_verify(ref, check=False)
        if rev.returncode == 0 and rev.stdout.strip():
            return rev.stdout.strip()
        return None

    def _pr_diff_file(self, repo_dir, pr_repo, pr_number, base_ref):
        """Write and return the cumulative PR diff path, or ``None``.

        Delegates to ``_write_pr_diff``, which owns the git-first diff and
        its Gitea ``.diff`` fallback, so the slash-command flows do not
        reinvent diff-fetching logic. The diff is the full ``base...head``
        patch retained for the agent to inspect.
        """
        diff_path = (f"/tmp/shoggoth-squash-{pr_number}-"
                     f"{uuid.uuid4().hex[:8]}.diff")
        diff_size, _ = self.shoggoth._write_pr_diff(
            repo_dir, base_ref, None, diff_path, pr_repo, pr_number)
        return diff_path if diff_size else None

    def _handle_timeout(self, pr_repo, pr_number, pr_url,
                        resolved_comments):
        """Post a timeout message and ``die()``.

        ``resolved_comments`` is the per-comment progress
        ``_pr_comment`` accumulated before the timeout. The
        message is per-comment framing ("Addressed N comment(s)
        before timeout") because ``_pr_comment`` is the only
        caller: ``/do`` posts its own generic failure into the
        review thread instead (see ``_post_do_failure``) — one
        failure message per command, and the ``/do`` one has to
        land in the conversation.

        ``die()`` fires after the body is posted, so the wording
        in the final line of ``timeout_msg`` is the last thing
        the workflow template surfaces — it must be accurate for
        the call site.
        """
        log(f"pr-comment: handling timeout"
            f"{(' resolved so far=' + str(len(resolved_comments))) if resolved_comments else ''}")
        self.agent.stop_session()
        resolved_count = len(resolved_comments) if resolved_comments else 0
        run_url = params.shoggoth_argo_run_url
        run_url_suffix = f" Argo run: {run_url}." if run_url else ""
        self._push_pending_commits()
        timeout_msg = (
            f"Agent timed out after {Agent.AGENT_TIMEOUT // 60} minutes. "
            f"Addressed {resolved_count} comment(s) before timeout. "
            f"Committed changes have been pushed."
            f"{run_url_suffix}"
        )
        self.gitea.post_pr_review_chunked(pr_repo, pr_number, timeout_msg)
        die(timeout_msg)
