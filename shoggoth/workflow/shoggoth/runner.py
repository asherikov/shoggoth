"""Part of the shoggoth workflow package; see the package __init__ for the module map."""
import os
import re
import shutil
import sys
import uuid

from .git import Git, WsHandler
from .project import (
    ProjectResolver,
    agent_context,
    agent_timeout,
    feature_enabled,
    read_manifest,
    repo_type_from_manifest,
)
from .util import ci_source_branch, die, log, normalize_for_branch
from .workspace import (
    REPO_TYPE_WORKSPACE,
    materialize,
)
from .state import params

class Shoggoth:
    def __init__(self, redmine, gitea, args, task_id=None):
        self.project = None
        self.domain = params.shoggoth_domain
        self.github_org = params.shoggoth_github_org
        self.type = None
        self.working_repo = None
        self.working_branch = None
        self.checkout_branch = None
        self.project_repo = None
        self.manifest_repo = None
        self.clone_url = None
        self.repo_dir = None
        self.task_subject = None
        self.gitea = gitea
        self.manifest = None

        self.identify_project(redmine, gitea, args, task_id)
        self.identify_project_repo(
            redmine, gitea,
            fallback_to_working_repo=args.command == "ci-failure")
        self.load_manifest(gitea)

    def identify_project(self, redmine, gitea, args, task_id):
        log(f"identify_project: command={args.command}")
        if args.command == "task":
            task = redmine.get_issue(task_id)
            self._check_task_actionable(task, redmine)
            self.task_subject = task.get("subject", "")
            task_project = task.get("project", {}).get("name", "")
            if not task_project:
                die(f"task #{task_id} has no project assigned")
            self.project = normalize_for_branch(task_project)
            log(f"identify_project: project={self.project} subject={self.task_subject}")
            return
        self.working_repo = gitea.get_repo_full_name()
        if args.command == "ci-failure":
            self.working_branch = gitea.get_ci_branch()
        else:
            self.working_branch = gitea.get_pr_branch()
        self.checkout_branch = self.working_branch
        if args.command == "pr-merged":
            self.checkout_branch = None
        self.task_subject = ""
        source_branch = ci_source_branch(self.working_branch)
        if "/" in source_branch:
            self.task_subject = source_branch.split("/", 1)[1]
        if args.command == "ci-failure":
            resolver = ProjectResolver(gitea, redmine, self.domain)
            self.project = resolver.project_for_ci_branch(
                self.working_branch, self.working_repo)
        else:
            self.project = redmine.identify_project_from_branch(
                self.working_branch, self.working_repo)
        log(f"identify_project: repo={self.working_repo} "
            f"branch={self.working_branch} source_branch={source_branch} "
            f"project={self.project}")

    def _check_task_actionable(self, task, redmine):
        task_id = task.get("id")
        status_name = (task.get("status") or {}).get("name")
        slave_user_login = params.shoggoth_slave_user
        assigned_to = task.get("assigned_to") or {}
        assigned_to_id = assigned_to.get("id")
        assigned_to_login = assigned_to.get("login")
        if assigned_to_login is None and assigned_to_id is not None:
            assigned_to_login = redmine.get_user_login(assigned_to_id)
        if status_name != "In Progress":
            log(f"task: skipping #{task_id} status={status_name!r} (expected 'In Progress')")
            print(f"Task #{task_id} status is {status_name!r}, not 'In Progress' — skipping",
                  flush=True)
            sys.exit(0)
        if assigned_to_login != slave_user_login:
            log(f"task: skipping #{task_id} assignee_id={assigned_to_id!r} "
                f"assignee_login={assigned_to_login!r} (expected {slave_user_login!r})")
            print(f"Task #{task_id} assigned to {assigned_to_login!r}, "
                f"not {slave_user_login!r} — skipping",
                  flush=True)
            sys.exit(0)

    def identify_project_repo(self, redmine, gitea,
                              fallback_to_working_repo=False):
        resolver = ProjectResolver(gitea, redmine, self.domain)
        self.project_repo, self.clone_url, self.manifest, self.manifest_repo = (
            resolver.resolve_project_repo(
                self.project, self.working_repo,
                fallback_to_working_repo=fallback_to_working_repo))
        if not self.project_repo:
            log(f"identify_project_repo: no repository resolved "
                f"project={self.project!r} repo={self.working_repo!r} "
                f"fallback_to_working_repo={fallback_to_working_repo} "
                f"project_repo={self.project_repo!r} "
                f"clone_url={self.clone_url!r}")
            die(f"could not find redmine project for '{self.project}'")
        log(f"identify_project_repo: project_repo={self.project_repo} "
            f"clone_url={self.clone_url}")

    def load_manifest(self, gitea):
        if self.manifest is None:
            self.manifest = read_manifest(gitea, self.project_repo)
            self.manifest_repo = self.project_repo
        self.type = repo_type_from_manifest(
            self.manifest, gitea, self.project_repo)
        log(f"load_manifest: type={self.type}")

    def feature_enabled(self, name):
        return feature_enabled(self.manifest, name)

    def agent_timeout(self):
        return agent_timeout(self.manifest, params.shoggoth_agent_timeout)

    def agent_context(self, repo_dir=None):
        return agent_context(self.manifest, self.context_repo_dir(repo_dir))

    def context_repo_dir(self, repo_dir=None):
        if repo_dir is not None:
            return repo_dir
        if (self.type != REPO_TYPE_WORKSPACE
                or not self.manifest_repo
                or self.manifest_repo == self.project_repo):
            return self.repo_dir
        return self._workspace_repo_dir(self.manifest_repo)

    def checkout(self):
        workspace_dir = params.workspace_src
        org_re = self.github_org.replace(".", r"\.")
        url_rewrites = [
            f"s|https://github.com/{org_re}|ssh://git@git.{self.domain}/{org_re}|g",
            f"s|git@github.com:{org_re}|ssh://git@git.{self.domain}/{org_re}|g",
            f"s|ssh://git@github.com/{org_re}|ssh://git@git.{self.domain}/{org_re}|g",
            f"s|git+ssh://git@github.com/{org_re}|ssh://git@git.{self.domain}/{org_re}|g",
        ]
        materialize(self.clone_url, workspace_dir, repo_type=self.type,
                    branch=self.checkout_branch, url_rewrites=url_rewrites,
                    prefer_version=(self.checkout_branch
                                    if self.type == REPO_TYPE_WORKSPACE
                                    else None),
                    label="checkout")
        self.repo_dir = workspace_dir

    def _unshallow(self, repo_dir):
        """Fetch full history if the local clone is shallow.
        Idempotent: no-op when the repo already has full history.
        """
        if not os.path.isdir(os.path.join(repo_dir, ".git")):
            log(f"_unshallow: {repo_dir} is not a git repo, skipping")
            return
        if not os.path.exists(os.path.join(repo_dir, ".git", "shallow")):
            log(f"_unshallow: {repo_dir} already full history")
            return
        result = Git(repo_dir).fetch(remote="origin", unshallow=True,
                                      tags=True, check=False)
        if result.returncode != 0:
            log(f"_unshallow: warning: {result.stderr.strip()[:200]}")

    def _ensure_remote_ref(self, repo_dir, ref_name, pr_number=None):
        """Ensure refs/remotes/origin/{ref_name} exists locally.
        For PR head refs, falls back to fetch origin pull/{n}/head:pr-head.
        Returns True if the ref is available after the call.
        """
        if not ref_name:
            return False
        safe = re.sub(r"[^A-Za-z0-9_./-]", "-", ref_name)
        if not safe or safe.startswith("-") or ".." in safe:
            log(f"_ensure_remote_ref: refusing unsafe ref {ref_name!r}")
            return False
        g = Git(repo_dir)
        result = g.fetch(remote="origin", ref=ref_name,
                         local_ref=f"refs/remotes/origin/{safe}",
                         check=False)
        if result.returncode == 0:
            return True
        if pr_number is not None:
            log(f"_ensure_remote_ref: trying pull/{pr_number}/head as fallback")
            result = g.fetch(remote="origin",
                             ref=f"pull/{pr_number}/head",
                             local_ref=f"refs/remotes/origin/pr-{pr_number}",
                             check=False)
            return result.returncode == 0
        return False

    def _write_pr_diff(self, repo_dir, base_ref, head_ref, diff_path,
                       pr_repo=None, pr_number=None):
        """Write the PR's diff to ``diff_path``; return ``(size, source)``.

        The git objects are the source of truth. ``source`` names the spec
        that produced the diff (``git-diff:<spec>``), or ``gitea-api`` when
        the clone was too shallow to hold the refs and the Gitea-rendered
        ``.diff`` was used instead. An empty result still creates an empty
        file at ``diff_path`` so the slash command has a target to inspect.

        The candidate specs, in order:
            origin/{base}...{head}
            origin/{base}...HEAD
            HEAD~1...HEAD
        """
        candidates = []
        if base_ref and head_ref:
            candidates.append(f"origin/{base_ref}...{head_ref}")
        if base_ref:
            candidates.append(f"origin/{base_ref}...HEAD")
        candidates.append("HEAD~1...HEAD")
        g = Git(repo_dir)
        for spec in candidates:
            result = g.diff(spec, "--binary", "--no-color", check=False)
            if result.returncode == 0 and result.stdout.strip():
                with open(diff_path, "w", encoding="utf-8") as f:
                    f.write(result.stdout)
                log(f"_write_pr_diff: wrote {len(result.stdout)} bytes via {spec}")
                return len(result.stdout), f"git-diff:{spec}"
        if pr_repo and pr_number:
            gitea_diff = self.gitea.get_pr_diff_text(pr_repo, pr_number)
            if gitea_diff:
                with open(diff_path, "w", encoding="utf-8") as f:
                    f.write(gitea_diff)
                log(f"_write_pr_diff: wrote {len(gitea_diff)} bytes via the "
                    f"Gitea-rendered .diff of {pr_repo}#{pr_number}")
                return len(gitea_diff), "gitea-api"
        open(diff_path, "w").close()
        log("_write_pr_diff: diff is empty, wrote empty file")
        return 0, ""

    def _apply_pr_to_worktree(self, repo_dir, base_ref, head_ref,
                              review_repo_dir, pr_number):
        """Create a worktree at base_ref and apply the PR diff as uncommitted
        changes. Returns (worktree_path, diff_source) where diff_source is
        the ``git-diff:<spec>`` / ``gitea-api`` spelling ``_write_pr_diff``
        reports, or "" (empty) when no diff was available.

        The worktree is at /tmp/shoggoth-review-<n>-<rand>; cleanup is the
        caller's responsibility (use _remove_review_worktree).

        For ccws sub-repos, worktrees are created from the sub-repo's own
        .git (not the ccws repo) so the resulting tree matches the sub-repo
        layout the agent will review.
        """
        wt_path = (f"/tmp/shoggoth-review-{pr_number}-"
                   f"{uuid.uuid4().hex[:8]}")

        worktree_source = repo_dir
        if (review_repo_dir and review_repo_dir != repo_dir
                and os.path.isdir(os.path.join(review_repo_dir, ".git"))):
            worktree_source = review_repo_dir
            log(f"_apply_pr_to_worktree: using sub-repo {review_repo_dir} "
                f"as worktree source")

        base_sha = None
        source_git = Git(worktree_source)
        for candidate in ([f"origin/{base_ref}", base_ref]
                          if base_ref else []):
            resolved = source_git.rev_parse_verify(candidate, check=False)
            if resolved.returncode == 0 and resolved.stdout.strip():
                base_sha = resolved.stdout.strip()
                break

        if base_sha is None:
            log(f"_apply_pr_to_worktree: cannot resolve base ref "
                f"{base_ref!r} from {worktree_source}")
            return None, ""

        add_wt = source_git.worktree_add(wt_path, base_sha, detach=True,
                                          check=False)
        if add_wt.returncode != 0:
            log(f"_apply_pr_to_worktree: worktree add failed: "
                f"{add_wt.stderr.strip()[:200]}")
            return None, ""

        diff_path = f"{wt_path}.diff"
        diff_size, diff_source = self._write_pr_diff(
            worktree_source, base_ref, head_ref, diff_path,
            self.working_repo, pr_number)
        if not diff_size:
            log("_apply_pr_to_worktree: no diff available")
            self._remove_review_worktree(wt_path)
            if os.path.exists(diff_path):
                os.remove(diff_path)
            return None, ""
        with open(diff_path, encoding="utf-8") as f:
            diff_text = f.read()
        log(f"_apply_pr_to_worktree: got diff ({diff_size} bytes) "
            f"via {diff_source} (from {worktree_source})")
        os.remove(diff_path)

        # Only a PR against the workspace itself carries
        # workspace-relative paths (``<sub-repo>/...``) that need the
        # sub-repo prefix stripped before the patch applies at
        # ``review_repo_dir``; a PR against a sub-repository is
        # already relative to it.
        if (review_repo_dir != repo_dir
                and self.working_repo == self.project_repo):
            log(f"_apply_pr_to_worktree: rewriting patch paths "
                f"(review_repo_dir={review_repo_dir})")
            diff_text = self._rewrite_patch_paths(
                diff_text, review_repo_dir)

        wt_git = Git(wt_path)
        apply = wt_git.apply_stdin(diff_text, whitespace_fix=True,
                                    recount=True, check=False)
        if apply.returncode != 0:
            log(f"_apply_pr_to_worktree: git apply failed "
                f"(will retry with -3): {apply.stderr.strip()[:300]}")
            apply3 = wt_git.apply_stdin(diff_text, three_way=True,
                                         whitespace_fix=True, check=False)
            if apply3.returncode != 0:
                log(f"_apply_pr_to_worktree: git apply --3way also "
                    f"failed: {apply3.stderr.strip()[:300]}")
                self._remove_review_worktree(wt_path)
                return None, ""

        status = wt_git.status_porcelain(check=False)
        log(f"_apply_pr_to_worktree: worktree {wt_path} ready; "
            f"diff_source={diff_source}; "
            f"changed_files={len([l for l in status.stdout.splitlines() if l.strip()])}")
        return wt_path, diff_source

    @staticmethod
    def _rewrite_patch_paths(patch_text, review_repo_dir=None):
        """Rewrite `diff --git a/<path> b/<path>` headers so the patch can be
        applied at a sub-repo path instead of the ccws repo root.
        Strips the longest common top-level directory prefix.
        ``review_repo_dir`` is the sub-repo path the patch is being
        applied at; currently unused beyond keeping the call-site
        signature stable, but reserved for future per-sub-repo
        rewrite rules.
        """
        a_paths = []
        for line in patch_text.splitlines():
            if line.startswith("--- a/"):
                a_paths.append(line[len("--- a/"):])
        if not a_paths:
            return patch_text
        prefixes = {p.split("/", 1)[0] for p in a_paths if "/" in p}
        if len(prefixes) != 1:
            return patch_text
        top = next(iter(prefixes))
        top_slash = f"{top}/"
        stripped = []
        for line in patch_text.splitlines():
            if line.startswith("diff --git "):
                rest = line[len("diff --git "):]
                if rest.startswith("a/") and " b/" in rest:
                    a_path, b_path_with_marker = rest[2:].split(" b/", 1)
                    b_path = b_path_with_marker
                    if a_path.startswith(top_slash):
                        a_path = a_path[len(top_slash):]
                    if b_path.startswith(top_slash):
                        b_path = b_path[len(top_slash):]
                    line = f"diff --git a/{a_path} b/{b_path}"
            elif line.startswith(f"--- a/{top_slash}"):
                line = f"--- a/{line[len('--- a/' + top_slash):]}"
            elif line.startswith(f"+++ b/{top_slash}"):
                line = f"+++ b/{line[len('+++ b/' + top_slash):]}"
            stripped.append(line)
        rewritten = "\n".join(stripped)
        if patch_text.endswith("\n"):
            rewritten += "\n"
        return rewritten

    @staticmethod
    def _remove_review_worktree(wt_path):
        """Remove a worktree and prune the worktree list."""
        if not wt_path or not os.path.isdir(wt_path):
            return
        repo_dir = None
        try:
            with open(os.path.join(wt_path, ".git"), "r") as f:
                content = f.read().strip()
            if content.startswith("gitdir:"):
                gitdir = content[len("gitdir:"):].strip()
                worktrees_dir = os.path.dirname(gitdir)
                repo_git_dir = os.path.dirname(worktrees_dir)
                repo_dir = os.path.dirname(repo_git_dir)
        except (OSError, ValueError):
            pass
        if repo_dir is None:
            log(f"_remove_review_worktree: cannot infer repo_dir from "
                f"{wt_path}; falling back to force remove")
            shutil.rmtree(wt_path, ignore_errors=True)
            return
        g = Git(repo_dir)
        g.worktree_remove(wt_path, force=True, check=False)
        g.worktree_prune(check=False)
        if os.path.isdir(wt_path):
            shutil.rmtree(wt_path, ignore_errors=True)

    def _workspace_repo_dir(self, repo_full):
        if repo_full == self.project_repo:
            return self.repo_dir
        key = WsHandler(self.repo_dir).repo_key_for_url(repo_full)
        if not key:
            die(f"repository {repo_full} is not listed in the workspace "
                "repository list")
        root = os.path.realpath(self.repo_dir)
        path = os.path.realpath(os.path.join(root, key))
        if os.path.commonpath([root, path]) != root:
            die(f"repository {repo_full} resolves outside the workspace: {key}")
        return path

    def _resolve_review_repo_dir(self, pr_repo, pr_number):
        """If ccws and the PR is scoped to exactly one sub-repo with its
        own .git, return that sub-repo's absolute path. Otherwise return
        self.repo_dir.

        A PR against the workspace itself is scoped by its file paths:
        they name the one sub-repo the PR touches. A PR against a
        sub-repository of the workspace is scoped to that
        sub-repository: its file paths are relative to the
        sub-repository's own root, so they name no workspace sub-repo,
        and the PR's own repository is the one to review.
        """
        if self.type != "ccws":
            return self.repo_dir
        if pr_repo and pr_repo != self.project_repo:
            # The PR is against a sub-repository of the workspace:
            # the PR's repository is the sub-repo to review.
            path = self._workspace_repo_dir(pr_repo)
            if os.path.isdir(os.path.join(path, ".git")):
                log(f"_resolve_review_repo_dir: PR is against "
                    f"sub-repo {pr_repo}")
                return path
            die(f"repository {pr_repo} is not materialized in the "
                f"workspace at {path}")
        files = self.gitea.get_pr_files(pr_repo, pr_number) or []
        prefixes = {f["path"].split("/", 1)[0]
                    for f in files if "/" in f.get("path", "")}
        if len(prefixes) == 1:
            subrepo = next(iter(prefixes))
            path = os.path.join(self.repo_dir, subrepo)
            if os.path.isdir(os.path.join(path, ".git")):
                log(f"_resolve_review_repo_dir: scoped to {subrepo}")
                return path
        if len(prefixes) > 1:
            log(f"_resolve_review_repo_dir: PR touches {len(prefixes)} "
                f"sub-repos, reviewing at the ccws level")
        return self.repo_dir

    def _resolve_working_repo_dir(self, pr_repo):
        """The repository that holds the PR's working branch.

        A ccws task branch is created and pushed only in the
        modified sub-repositories -- ``wshandler branch new`` and
        ``wshandler push`` walk the repositories the workspace's
        list names and never touch the workspace root -- and the PR
        is opened against the sub-repository that carries it. A PR
        against the workspace itself carries its branch in the
        workspace root. The branch-holding repository is where a
        slash command (``/squash`` / ``/rebase`` / ``/drop``) must
        rewrite history and push: the root clone does not carry the
        branch at all.

        Unlike ``_resolve_review_repo_dir`` this does not fall back
        to scoping by the PR's file paths: a PR against the
        workspace itself whose files sit in one sub-repo still has
        its branch -- and its commits -- in the workspace root.

        A missing sub-repository is an error: falling back to the
        workspace root would make callers operate on a tree that does
        not contain the PR's working branch.
        """
        if self.type != "ccws":
            return self.repo_dir
        if pr_repo and pr_repo != self.project_repo:
            # The PR is against a sub-repository of the workspace:
            # the PR's repository is the one holding the branch.
            path = self._workspace_repo_dir(pr_repo)
            if not os.path.isdir(os.path.join(path, ".git")):
                die(f"repository {pr_repo} is not materialized in the "
                    f"workspace at {path}")
            log(f"_resolve_working_repo_dir: branch lives in "
                f"sub-repo {pr_repo}")
            return path
        return self.repo_dir
