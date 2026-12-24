"""Part of the shoggoth workflow package; see the package __init__ for the module map."""
import hashlib
import os
import stat

from ..git import Git
from ..state import params
from ..util import die, log
from .base import CommandBase


CI_RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {
            "type": "string",
            "enum": ["fixed", "out_of_scope"],
        },
        "summary": {"type": "string"},
    },
    "required": ["status", "summary"],
    "additionalProperties": False,
}


class CiFailureCommand(CommandBase):
    def __init__(self, shoggoth, gitea, redmine, agent):
        super().__init__(gitea, redmine, agent, shoggoth=shoggoth)

    def execute(self):
        conclusion = self.gitea.get_ci_conclusion()
        log(f"ci-failure: conclusion={conclusion}")
        if conclusion != "failure":
            print(f"Ignoring workflow_run conclusion: {conclusion}")
            return

        ci_repo = self.shoggoth.working_repo
        ci_sha = self.gitea.get_ci_sha()
        ci_branch = self.shoggoth.working_branch
        ci_run_url = self.gitea.get_ci_run_url()
        ci_workflow = self.gitea.get_ci_workflow_name()
        ci_run_id = self.gitea.get_ci_run_id()
        log(f"ci-failure: repo={ci_repo} sha={ci_sha} branch={ci_branch} workflow={ci_workflow} run_id={ci_run_id}")
        print(f"=== CI FAILURE FIX: repo={ci_repo} workflow={ci_workflow} "
              f"branch={ci_branch} sha={ci_sha} ===", flush=True)

        repo_dir = self._working_repo_dir()
        repair_branch = f"ci-failure/{ci_branch}"
        if self._repair_branch_exists(repo_dir, repair_branch):
            print(f"Ignoring CI failure: repair branch {repair_branch} "
                  "already exists")
            return

        ci_logs = self.gitea.get_ci_logs(ci_repo, ci_run_id)

        self.agent.start_session("ci-failure")
        before = self._repository_states()
        prompt = (
            f"CI workflow '{ci_workflow}' failed on repository {ci_repo} "
            f"at commit {ci_sha} (branch {ci_branch}).\n"
            f"Run URL: {ci_run_url}\n\n"
            f"CI logs:\n{ci_logs}\n\n"
            f"The only repository you may modify is {ci_repo}, checked out "
            f"at {repo_dir}. Do not modify any other part of the workspace. "
            f"{self._source_tree_guidance(repo_dir, allow_sibling_reads=True)}\n"
            f"Use the codebase-memory skill to understand the code related "
            f"to the failure. If the fix requires changes outside {ci_repo}, "
            f"revert any partial changes and return status `out_of_scope` "
            f"with a concise explanation. Otherwise fix the code, leave all "
            f"changes uncommitted in the working tree, and return status "
            f"`fixed` with a concise summary. The workflow script commits "
            f"the fix on a new branch, pushes it, and opens a merge request "
            f"targeting `{ci_branch}`."
        )

        rc = self.agent.prompt_with_retry(
            prompt, json_schema=CI_RESULT_SCHEMA)
        if rc != 0:
            die(f"qwen agent exited with code {rc}")

        self.agent.stop_session()
        result = self.agent.otlp.structured_result
        if (not isinstance(result, dict)
                or result.get("status") not in ("fixed", "out_of_scope")
                or not isinstance(result.get("summary"), str)):
            die("ci-failure: agent returned invalid structured output")

        outside_repos = self._out_of_scope_repositories(before, repo_dir)
        if result["status"] == "out_of_scope" or outside_repos:
            self._post_scope_comment(
                ci_repo, ci_sha, ci_branch, ci_workflow, ci_run_url,
                result["summary"], outside_repos)
            return

        commit_subject = f"Fix CI failure in {ci_workflow}"
        commit_msg = (
            f"{commit_subject}\n\n"
            f"Resolves CI failure on {ci_repo}@{ci_sha[:12]} "
            f"(branch {ci_branch}).\n"
            f"Run URL: {ci_run_url}"
        )
        checkout = Git(repo_dir).raw(
            "checkout", "-b", repair_branch, check=False)
        if checkout.returncode != 0:
            die(f"failed to create repair branch {repair_branch}: "
                f"{checkout.stderr}")

        committed = self._commit_only_standalone(repo_dir, commit_msg)
        if not committed:
            die("ci-failure: agent reported fixed but no source changes "
                "were committed")

        log(f"ci-failure: committed fix on branch {repair_branch}")
        self._push_repair_branch(repo_dir, repair_branch)
        pr_url = self._create_repair_pr(
            ci_repo, ci_branch, repair_branch, ci_sha, ci_workflow,
            ci_run_url, result["summary"])
        if pr_url:
            log(f"ci-failure: merge request: {pr_url}")

    @staticmethod
    def _repair_branch_exists(repo_dir, branch):
        g = Git(repo_dir)
        local_ref = f"refs/heads/{branch}"
        local = g.rev_parse_verify_quiet(local_ref, check=False)
        if local.returncode == 0:
            return True
        if local.returncode != 1:
            die(f"failed to inspect local branch {branch}: {local.stderr}")

        remote = g.ls_remote("origin", local_ref, check=False)
        if remote.returncode != 0:
            die(f"failed to inspect remote branch {branch}: {remote.stderr}")
        return bool(remote.stdout.strip())

    @staticmethod
    def _push_repair_branch(repo_dir, branch):
        push = Git(repo_dir).push("origin", branch, check=False)
        if push.returncode != 0:
            die(f"failed to push repair branch {branch}: {push.stderr}")

    def _create_repair_pr(self, ci_repo, ci_branch, repair_branch, ci_sha,
                          ci_workflow, ci_run_url, summary):
        open_prs = self.gitea.get_open_pull_requests(ci_repo) or []
        matches = []
        for pr in open_prs:
            if not isinstance(pr, dict):
                continue
            head = pr.get("head") or {}
            base = pr.get("base") or {}
            head_repo = head.get("repo") or {}
            base_repo = base.get("repo") or {}
            if (head.get("ref") == repair_branch
                    and base.get("ref") == ci_branch
                    and head_repo.get("full_name") == ci_repo
                    and base_repo.get("full_name") == ci_repo):
                matches.append(pr)
        numbers = {pr.get("number") for pr in matches
                   if pr.get("number") is not None}
        if len(numbers) > 1:
            die(f"ci-failure: multiple open repair merge requests found for "
                f"{ci_repo} branch {repair_branch}")
        if numbers:
            pr = next(pr for pr in matches if pr.get("number") in numbers)
            log(f"ci-failure: reusing merge request #{pr['number']}")
            return pr.get("html_url")

        self.gitea.ensure_pull_requests_enabled(ci_repo)
        title = f"Fix CI failure in {ci_workflow}"
        body = (
            f"Automated repair for CI workflow `{ci_workflow}`.\n\n"
            f"Failed commit: `{ci_sha}` on branch `{ci_branch}`.\n"
            f"CI run: {ci_run_url}\n\n"
            f"{summary}"
        )
        result = self.gitea.post(f"repos/{ci_repo}/pulls", {
            "base": ci_branch,
            "head": repair_branch,
            "title": title,
            "body": body,
            "assignees": [params.shoggoth_slave_user],
            "reviewers": [params.shoggoth_review_user],
        })
        if result is None:
            die(f"ci-failure: failed to create merge request for "
                f"{ci_repo} branch {repair_branch}")
        return result.get("html_url")

    def _working_repo_dir(self):
        repo_dir = self.shoggoth.repo_dir
        if self.shoggoth.type == "ccws":
            repo_dir = self.shoggoth._resolve_working_repo_dir(
                self.shoggoth.working_repo)
        if not os.path.isdir(os.path.join(repo_dir, ".git")):
            die(f"ci-failure: no git repository at {repo_dir}")
        return repo_dir

    @staticmethod
    def _git_output(repo_dir, *args):
        result = Git(repo_dir).raw(*args, check=False)
        if result.returncode != 0:
            die(f"ci-failure: git {' '.join(args)} failed in {repo_dir}: "
                f"{result.stderr}")
        return result.stdout

    @staticmethod
    def _path_state(path):
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return ("missing",)
        except OSError as error:
            die(f"ci-failure: cannot stat {path}: {error}")

        if stat.S_ISLNK(info.st_mode):
            content = os.readlink(path).encode(errors="surrogateescape")
        elif stat.S_ISREG(info.st_mode):
            digest = hashlib.sha256()
            try:
                with open(path, "rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
            except OSError as error:
                die(f"ci-failure: cannot read {path}: {error}")
            content = digest.digest()
        else:
            content = b""
        return (info.st_mode, content)

    @classmethod
    def _repository_state(cls, repo_dir):
        head = Git(repo_dir).raw(
            "rev-parse", "--verify", "-q", "HEAD", check=False)
        if head.returncode not in (0, 1):
            die(f"ci-failure: git rev-parse HEAD failed in {repo_dir}: "
                f"{head.stderr}")

        diff_args = (
            "diff", "--raw", "-z", "--no-abbrev", "--no-ext-diff",
            "--no-textconv", "--no-color", "--ignore-submodules=none",
        )
        unstaged = cls._git_output(repo_dir, *diff_args)
        staged = cls._git_output(repo_dir, *diff_args, "--cached")
        unstaged_paths = cls._git_output(
            repo_dir, "diff", "--name-only", "-z", "--no-ext-diff",
            "--no-color", "--ignore-submodules=none")
        working_states = tuple(
            (path, cls._path_state(os.path.join(repo_dir, path)))
            for path in sorted(filter(None, unstaged_paths.split("\0")))
        )
        untracked = cls._git_output(
            repo_dir, "ls-files", "--others", "--exclude-standard", "-z")
        untracked_states = tuple(
            (path, cls._path_state(os.path.join(repo_dir, path)))
            for path in sorted(filter(None, untracked.split("\0")))
        )
        return (head.stdout, unstaged, staged, working_states,
                untracked_states)

    def _repository_states(self):
        root = os.path.realpath(self.shoggoth.repo_dir)
        states = {}
        for current, dirs, files in os.walk(root):
            if ".git" in dirs or ".git" in files:
                states[current] = self._repository_state(current)
                if ".git" in dirs:
                    dirs.remove(".git")
        return states

    def _out_of_scope_repositories(self, before, repo_dir):
        after = self._repository_states()
        target = os.path.realpath(repo_dir)
        root = os.path.realpath(self.shoggoth.repo_dir)
        changed = []
        for path, status in after.items():
            if os.path.realpath(path) == target:
                continue
            if before.get(path) != status:
                changed.append(os.path.relpath(path, root))
        for path in before:
            if path not in after and os.path.realpath(path) != target:
                changed.append(os.path.relpath(path, root))
        return sorted(set(changed))

    @staticmethod
    def _select_pr(candidates, ci_sha, ci_branch):
        if not ci_branch:
            return None
        open_prs = [pr for pr in candidates
                    if isinstance(pr, dict)
                    and pr.get("state", "open") == "open"
                    and pr.get("number") is not None]

        def matches(pr, field, value):
            head = pr.get("head") or {}
            return head.get(field) == value

        exact = [pr for pr in open_prs
                 if matches(pr, "ref", ci_branch)
                 and matches(pr, "sha", ci_sha)]
        branch = [pr for pr in open_prs if matches(pr, "ref", ci_branch)]
        for candidates in (exact, branch):
            numbers = {pr["number"] for pr in candidates}
            if len(numbers) == 1:
                return numbers.pop()
        return None

    def _find_pr(self, ci_repo, ci_sha, ci_branch):
        return self._select_pr(
            self.gitea.get_open_pull_requests(ci_repo) or [],
            ci_sha, ci_branch)

    def _post_scope_comment(self, ci_repo, ci_sha, ci_branch, ci_workflow,
                            ci_run_url, summary, outside_repos):
        pr_number = self._find_pr(ci_repo, ci_sha, ci_branch)
        if pr_number is None:
            die(f"ci-failure: could not identify a unique open PR for "
                f"{ci_repo}@{ci_sha} on branch {ci_branch}")

        lines = [
            f"CI repair for `{ci_workflow}` requires changes outside "
            f"`{ci_repo}`.",
            "",
            f"Failed commit: `{ci_sha}` on branch `{ci_branch}`.",
            f"CI run: {ci_run_url}",
            "",
            summary,
        ]
        if outside_repos:
            lines += [
                "",
                "Changes were detected in other repositories: "
                + ", ".join(f"`{repo}`" for repo in outside_repos),
            ]
        lines += ["", "The workflow did not commit or push any changes."]
        result = self.gitea.post_pr_comment(
            ci_repo, pr_number, "\n".join(lines))
        if result is None:
            die(f"ci-failure: failed to post scope comment on "
                f"{ci_repo}#{pr_number}")
