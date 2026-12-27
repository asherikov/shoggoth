"""Part of the shoggoth workflow package; see the package __init__ for the module map."""
import os
import shutil
import tempfile

from ..git import Git, WsHandler
from ..state import params
from ..util import die, log
from .base import CommandBase


CI_RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {
            "type": "string",
            "enum": ["fixed", "out_of_scope", "failed"],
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
        if not self._feature_enabled("ci_failures"):
            log("ci-failure: disabled by shoggoth.json")
            return
        conclusion = self.gitea.get_ci_conclusion()
        log(f"ci-failure: conclusion={conclusion}")
        if conclusion != "failure":
            print(f"Ignoring workflow_run conclusion: {conclusion}")
            return

        ci_branch = self.shoggoth.working_branch
        if ci_branch.startswith("ci-failure/"):
            log(f"ci-failure: ignoring repair branch {ci_branch}")
            return

        ci_repo = self.shoggoth.working_repo
        ci_sha = self.gitea.get_ci_sha()
        ci_run_url = self.gitea.get_ci_run_url()
        ci_workflow = self.gitea.get_ci_workflow_name()
        ci_run_id = self.gitea.get_ci_run_id()
        ci_run_attempt = self.gitea.get_ci_run_attempt()
        log(f"ci-failure: repo={ci_repo} sha={ci_sha} branch={ci_branch} workflow={ci_workflow} run_id={ci_run_id} attempt={ci_run_attempt}")
        print(f"=== CI FAILURE FIX: repo={ci_repo} workflow={ci_workflow} "
              f"branch={ci_branch} sha={ci_sha} ===", flush=True)

        jobs = self.gitea.get_ci_jobs(
            ci_repo, ci_run_id, ci_run_attempt)
        failed_jobs = [
            job for job in jobs
            if isinstance(job, dict) and job.get("conclusion") == "failure"
        ]
        if not failed_jobs:
            die(f"ci-failure: failure webhook selected no failed jobs "
                f"for {ci_repo} run {ci_run_id} attempt {ci_run_attempt}")

        repo_dir = self._working_repo_dir()
        repair_branch = f"ci-failure/{ci_branch}"
        if self._repair_branch_exists(repo_dir, repair_branch):
            print(f"Ignoring CI failure: repair branch {repair_branch} "
                  "already exists")
            return

        if not self._repair_all(
                repo_dir, ci_repo, ci_sha, ci_branch, ci_run_url,
                ci_workflow, repair_branch, failed_jobs):
            die("ci-failure: no repair changes were produced")

    @staticmethod
    def _failed_steps(job):
        steps = [
            step for step in (job.get("steps") or [])
            if isinstance(step, dict) and step.get("conclusion") == "failure"
        ]
        return steps or [{"name": "job", "number": 0}]

    def _create_isolated_worktree(self, repo_dir, ci_sha, temp_dir):
        if self.shoggoth.type == "ccws":
            source_space = os.path.realpath(self.shoggoth.repo_dir)
            relative = os.path.relpath(repo_dir, source_space)
            if relative == os.pardir or relative.startswith(os.pardir + os.sep):
                die(f"ci-failure: target repository {repo_dir} is outside "
                    f"the source space {source_space}")
            isolated_source = os.path.join(temp_dir, "src")
            if relative == os.curdir:
                worktree_dir = isolated_source
            else:
                target_parts = relative.split(os.sep)

                def copy_siblings(source_dir, target_dir, parts):
                    if not parts:
                        return
                    os.makedirs(target_dir, exist_ok=True)
                    for entry in os.listdir(source_dir):
                        if entry == ".git":
                            continue
                        source_entry = os.path.join(source_dir, entry)
                        target_entry = os.path.join(target_dir, entry)
                        if entry == parts[0]:
                            copy_siblings(source_entry, target_entry,
                                          parts[1:])
                            continue
                        if os.path.isdir(source_entry):
                            shutil.copytree(
                                source_entry, target_entry, symlinks=False)
                            self._refresh_git_index(target_entry)
                        else:
                            shutil.copy2(source_entry, target_entry)

                copy_siblings(source_space, isolated_source, target_parts)
                worktree_dir = os.path.join(isolated_source, relative)
            env = {
                "WORKSPACE_SRC": isolated_source,
                "CCWS_SOURCE_DIR": isolated_source,
            }
        else:
            isolated_source = temp_dir
            worktree_dir = os.path.join(temp_dir, "repo")
            env = None

        git = Git(repo_dir)
        available = git.raw("cat-file", "-e", f"{ci_sha}^{{commit}}",
                            check=False)
        if available.returncode != 0:
            fetched = git.raw("fetch", "--no-tags", "origin", "--", ci_sha,
                              check=False)
            if fetched.returncode != 0:
                die(f"failed to fetch CI commit {ci_sha}: {fetched.stderr}")
            available = git.raw("cat-file", "-e", f"{ci_sha}^{{commit}}",
                                check=False)
            if available.returncode != 0:
                die(f"CI commit {ci_sha} is unavailable: {available.stderr}")
        added = git.worktree_add(
            worktree_dir, ci_sha, detach=True, check=False)
        if added.returncode != 0:
            die(f"failed to create isolated worktree for {ci_sha}: "
                f"{added.stderr}")
        if self.shoggoth.type == "ccws" and relative == os.curdir:
            for entry in os.listdir(source_space):
                source_entry = os.path.join(source_space, entry)
                if entry == ".git" or not os.path.isdir(source_entry):
                    continue
                target = os.path.join(worktree_dir, entry)
                if not os.path.lexists(target):
                    shutil.copytree(source_entry, target, symlinks=False)
                    self._refresh_git_index(target)
        return worktree_dir, isolated_source, env

    @staticmethod
    def _refresh_git_index(repo_dir):
        if os.path.lexists(os.path.join(repo_dir, ".git")):
            refreshed = Git(repo_dir).raw(
                "update-index", "--refresh", check=False)
            if refreshed.returncode not in (0, 1):
                die(f"failed to refresh git index in {repo_dir}: "
                    f"{refreshed.stderr}")

    def _repair_all(self, repo_dir, ci_repo, ci_sha, ci_branch, ci_run_url,
                    ci_workflow, repair_branch, failed_jobs):
        with tempfile.TemporaryDirectory(
                prefix="shoggoth-ci-failure-") as temp_dir:
            (worktree_dir, isolated_source, env) = (
                self._create_isolated_worktree(repo_dir, ci_sha, temp_dir))
            original_status = (
                self._repository_status(repo_dir)
                if self.shoggoth.type != "ccws" else None)
            try:
                fixed = []
                unresolved = []
                resume = False
                self.agent.start_session(
                    "ci-failure",
                    index_repo_dir=(isolated_source
                                    if self.shoggoth.type == "ccws"
                                    else worktree_dir))
                try:
                    for job in failed_jobs:
                        job_name = job.get("name") or "job"
                        job_id = job.get("id")
                        steps = self._failed_steps(job)
                        ci_log = self.gitea.get_ci_job_log(ci_repo, job_id)
                        if ci_log is None:
                            for step in steps:
                                unresolved.append({
                                    "status": "unresolved",
                                    "job": job_name,
                                    "number": int(step.get("number") or 0),
                                    "step": step.get("name") or "step",
                                    "summary": (
                                        "CI logs unavailable for job "
                                        f"{job_name} (job ID {job_id})"),
                                })
                            continue
                        for step in steps:
                            result = self._repair_step(
                                worktree_dir, isolated_source, env, ci_repo,
                                ci_sha, ci_branch, ci_run_url, ci_workflow,
                                job_name, step, ci_log, resume,
                                original_status)
                            resume = True
                            if result["status"] == "fixed":
                                fixed.append(result)
                            else:
                                unresolved.append(result)
                finally:
                    self.agent.stop_session()

                if not fixed:
                    self._post_unresolved_comment(
                        ci_repo, ci_sha, ci_branch, ci_workflow,
                        ci_run_url, unresolved)
                    return False
                self._finalize_repair(
                    worktree_dir, ci_repo, ci_sha, ci_branch, ci_run_url,
                    ci_workflow, repair_branch, fixed, unresolved)
                return True
            finally:
                if os.path.lexists(os.path.join(worktree_dir, ".git")):
                    removed = Git(repo_dir).worktree_remove(
                        worktree_dir, force=True, check=False)
                    if removed.returncode != 0:
                        Git(repo_dir).worktree_prune(check=False)
                else:
                    Git(repo_dir).worktree_prune(check=False)

    def _repair_step(self, worktree_dir, isolated_source, env, ci_repo,
                     ci_sha, ci_branch, ci_run_url, ci_workflow,
                     job_name, step, ci_log, resume=False,
                     original_status=None):
        step_number = int(step.get("number") or 0)
        step_name = step.get("name") or "step"
        entry = {
            "status": "unresolved",
            "job": job_name,
            "number": step_number,
            "step": step_name,
        }
        git = Git(worktree_dir)
        head = git.rev_parse("HEAD", check=False)
        if head.returncode != 0:
            die(f"ci-failure: git rev-parse HEAD failed in {worktree_dir}: "
                f"{head.stderr}")
        step_head = head.stdout.strip()

        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8",
                prefix="shoggoth-ci-failure-",
                suffix=".log") as ci_log_file:
            ci_log_file.write(ci_log)
            ci_log_file.flush()
            ci_log_path = ci_log_file.name
            if self.shoggoth.type == "ccws":
                source_guidance = (
                    f"The isolated ccws source space is {isolated_source}. "
                    f"The target source tree is {worktree_dir}. "
                    f"Use absolute paths under {worktree_dir} for all "
                    f"source edits. You may read other repositories under "
                    f"{isolated_source} for context. Do not modify them. "
                    f"Run ccws commands from /ccws."
                )
                agent_cwd = "/ccws"
            else:
                source_guidance = (
                    f"The isolated target checkout is {worktree_dir}. "
                    f"Use absolute paths under {worktree_dir} for all "
                    f"source reads and edits. Do not clone, create, or "
                    f"modify any checkout outside {worktree_dir}."
                )
                agent_cwd = worktree_dir

            prompt = (
                f"CI workflow '{ci_workflow}' failed on repository "
                f"{ci_repo} at commit {ci_sha} (branch {ci_branch}).\n"
                f"Run URL: {ci_run_url}\n\n"
                f"Failed job: {job_name}\n"
                f"Failed step: {step_number} {step_name}\n\n"
                f"CI logs for this job are saved at {ci_log_path}. Read "
                f"that file before fixing the failure.\n\n"
                f"The only repository you may modify is {ci_repo}, "
                f"checked out at {worktree_dir}. Do not modify any other "
                f"part of the workspace. {source_guidance}\n"
                f"Use the codebase-memory skill to understand the code "
                f"related to the failure. Earlier successful fixes are "
                f"already committed in this worktree; preserve them. "
                f"Repair only the failed step named above. If the fix "
                f"requires changes outside {ci_repo}, revert any partial "
                f"changes and return status `out_of_scope` with a concise "
                f"explanation. If you cannot repair it safely, revert any "
                f"partial changes and return status `failed` with a concise "
                f"explanation. Otherwise fix the code, leave all changes "
                f"uncommitted in the working tree, do not create commits "
                f"or change branches, and return status `fixed` with a "
                f"concise summary. The workflow script checkpoints each "
                f"successful fix and creates one combined commit and "
                + ("merge request" if self._feature_enabled("pull_requests")
                   else "repair branch")
                + f" targeting `{ci_branch}`."
            )

            context_root = self._context_repo_dir(worktree_dir)
            previous_cwd = os.getcwd()
            try:
                rc = self.agent.prompt_with_retry(
                    prompt, resume=resume, json_schema=CI_RESULT_SCHEMA,
                    cwd=agent_cwd, env=env, context_repo_dir=context_root,
                    timeout=self._agent_timeout())
            finally:
                os.chdir(previous_cwd)

        self._check_scope(isolated_source, worktree_dir, original_status)
        if rc == 124:
            die("ci-failure: agent timed out; aborting repair")
        if rc != 0:
            if self._has_target_changes(worktree_dir):
                die(f"ci-failure: agent exited with status {rc} and left "
                    "uncommitted changes; aborting repair")
            return dict(
                entry,
                summary=(f"Agent exited with status {rc}; no commit was "
                         "created for this step."))

        result = self.agent.otlp.structured_result
        if (not isinstance(result, dict)
                or result.get("status") not in (
                    "fixed", "out_of_scope", "failed")
                or not isinstance(result.get("summary"), str)):
            if self._has_target_changes(worktree_dir):
                die("ci-failure: agent returned no valid repair result and "
                    "left uncommitted changes; aborting repair")
            return dict(
                entry,
                summary=("Agent returned no valid repair result; no commit "
                         "was created for this step."))

        if result["status"] != "fixed":
            if self._has_target_changes(worktree_dir):
                die(f"ci-failure: agent returned status {result['status']} "
                    "and left uncommitted changes; aborting repair")
            return dict(
                entry,
                summary=(result["summary"] + " No commit was created for "
                         "this step."))

        current_head = git.rev_parse("HEAD", check=False)
        symbolic_head = git.raw(
            "symbolic-ref", "-q", "HEAD", check=False)
        if (current_head.returncode != 0
                or current_head.stdout.strip() != step_head
                or symbolic_head.returncode != 1):
            die("ci-failure: agent changed the worktree HEAD; aborting repair")

        commit_msg = (
            f"Fix CI failure in {ci_workflow}: {job_name}\n\n"
            f"Failed step: {step_number} {step_name}\n"
            f"Resolves CI failure on {ci_repo}@{ci_sha[:12]} "
            f"(branch {ci_branch}).\n"
            f"Run URL: {ci_run_url}"
        )
        committed = self._commit_checkpoint(worktree_dir, commit_msg)
        current = git.rev_parse("HEAD", check=False)
        if current.returncode != 0:
            die(f"ci-failure: git rev-parse HEAD failed in {worktree_dir}: "
                f"{current.stderr}")
        if not committed and current.stdout.strip() == step_head:
            return dict(
                entry,
                summary=("Agent reported a fix but left no changes. No "
                         "commit was created for this step."))
        self._detach_head(worktree_dir)
        return dict(entry, status="fixed", summary=result["summary"])

    def _finalize_repair(self, worktree_dir, ci_repo, ci_sha, ci_branch,
                         ci_run_url, ci_workflow, repair_branch, fixed,
                         unresolved):
        git = Git(worktree_dir)
        staged = git.diff_cached_name_only(check=False)
        if staged.returncode != 0:
            die(f"git diff --cached failed in {worktree_dir}: {staged.stderr}")
        if staged.stdout.strip():
            die("ci-failure: unresolved staged changes remain; aborting repair")
        detached = git.raw("checkout", "--detach", "HEAD", check=False)
        if detached.returncode != 0:
            die(f"failed to detach repair worktree: {detached.stderr}")
        checkout = git.raw("checkout", "-b", repair_branch, check=False)
        if checkout.returncode != 0:
            die(f"failed to create repair branch {repair_branch}: "
                f"{checkout.stderr}")
        reset = git.reset_soft(ci_sha, check=False)
        if reset.returncode != 0:
            die(f"failed to combine repair commits: {reset.stderr}")

        commit_msg = (
            f"Fix CI failure in {ci_workflow}\n\n"
            f"Resolves CI failure on {ci_repo}@{ci_sha[:12]} "
            f"(branch {ci_branch}).\n"
            f"Run URL: {ci_run_url}\n\n"
            f"Fixed steps:\n{self._format_failures(fixed)}\n\n"
            f"Unresolved steps:\n{self._format_failures(unresolved)}"
        )
        staged = git.diff_cached_name_only(check=False)
        if staged.returncode != 0:
            die(f"git diff --cached failed in {worktree_dir}: {staged.stderr}")
        if not staged.stdout.strip():
            die("ci-failure: no changes to commit for repair branch "
                f"{repair_branch}")
        committed = git.commit(commit_msg, check=False)
        if committed.returncode != 0:
            die(f"git commit failed in {worktree_dir}: {committed.stderr}")

        log(f"ci-failure: committed fixes on branch {repair_branch}")
        self._push_repair_branch(worktree_dir, repair_branch)
        pr_url = self._create_repair_pr(
            ci_repo, ci_branch, repair_branch, ci_sha, ci_workflow,
            ci_run_url, fixed, unresolved)
        if pr_url:
            log(f"ci-failure: merge request: {pr_url}")

    @staticmethod
    def _format_failures(failures):
        if not failures:
            return "- None."
        return "\n".join(
            f"- `{failure['job']}` / `{failure['number']} "
            f"{failure['step']}`: {failure['summary']}"
            for failure in failures
        )

    @staticmethod
    def _commit_checkpoint(repo_dir, commit_msg):
        git = Git(repo_dir)
        tracked = git.add_tracked(check=False)
        if tracked.returncode != 0:
            die(f"failed to stage tracked changes in {repo_dir}: "
                f"{tracked.stderr}")
        new_paths = CiFailureCommand._source_untracked_paths(repo_dir)
        if new_paths:
            added = git.raw("add", "--", *new_paths, check=False)
            if added.returncode != 0:
                die(f"failed to stage new files in {repo_dir}: "
                    f"{added.stderr}")
        staged = git.diff_cached_name_only(check=False)
        if staged.returncode != 0:
            die(f"git diff --cached failed in {repo_dir}: {staged.stderr}")
        if not staged.stdout.strip():
            return False
        committed = git.commit(commit_msg, check=False)
        if committed.returncode != 0:
            die(f"git commit failed in {repo_dir}: {committed.stderr}")
        return True

    @classmethod
    def _source_untracked_paths(cls, repo_dir):
        output = Git(repo_dir).raw(
            "ls-files", "--others", "--exclude-standard", "-z", check=False)
        if output.returncode != 0:
            die(f"ci-failure: git ls-files failed in {repo_dir}: "
                f"{output.stderr}")
        paths = []
        for path in filter(None, output.stdout.split("\0")):
            if ("__pycache__" in path.split(os.sep)
                    or path.endswith(".pyc")):
                continue
            current = repo_dir
            for part in path.split(os.sep):
                current = os.path.join(current, part)
                if os.path.lexists(os.path.join(current, ".git")):
                    break
            else:
                paths.append(path)
        return paths

    @classmethod
    def _has_target_changes(cls, repo_dir):
        changed = Git(repo_dir).raw(
            "diff", "--quiet", "HEAD", "--", check=False)
        if changed.returncode not in (0, 1):
            die(f"ci-failure: git diff failed in {repo_dir}: "
                f"{changed.stderr}")
        return changed.returncode == 1 or bool(cls._source_untracked_paths(repo_dir))

    @staticmethod
    def _detach_head(repo_dir):
        detached = Git(repo_dir).raw(
            "checkout", "--detach", "HEAD", check=False)
        if detached.returncode != 0:
            die(f"failed to detach repair worktree {repo_dir}: "
                f"{detached.stderr}")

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
                          ci_workflow, ci_run_url, fixed, unresolved):
        if not self._feature_enabled("pull_requests"):
            log("ci-failure: merge request creation disabled by shoggoth.json")
            return None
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
            f"Fixed failures:\n{self._format_failures(fixed)}\n\n"
            f"Unresolved failures:\n{self._format_failures(unresolved)}"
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
    def _repository_status(repo_dir):
        status = Git(repo_dir).status_porcelain(check=False)
        if status.returncode != 0:
            die(f"ci-failure: git status failed in {repo_dir}: {status.stderr}")
        return status.stdout

    def _check_scope(self, isolated_source, worktree_dir, original_status):
        if self.shoggoth.type == "ccws":
            ws_handler = WsHandler(isolated_source)
            status = ws_handler.status(quiet=True)
            modified_repos = ws_handler.parse_modified_repos(status.stdout)
            target_path = os.path.realpath(worktree_dir)
            outside_repos = [
                repo for repo in modified_repos
                if os.path.realpath(os.path.join(isolated_source, repo))
                != target_path
            ]
            if outside_repos:
                die("ci-failure: changes detected outside the target "
                    "repository: " + ", ".join(outside_repos))
            return

        if (original_status is not None
                and self._repository_status(self.shoggoth.repo_dir)
                != original_status):
            die("ci-failure: changes detected outside the target repository "
                f"{self.shoggoth.repo_dir}")
        if not os.path.isdir(isolated_source):
            die(f"ci-failure: isolated source directory is missing: "
                f"{isolated_source}")
        unexpected = sorted(
            entry for entry in os.listdir(isolated_source) if entry != "repo")
        if unexpected:
            die("ci-failure: unexpected paths outside the target repository: "
                + ", ".join(unexpected))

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

    def _post_unresolved_comment(self, ci_repo, ci_sha, ci_branch,
                                 ci_workflow, ci_run_url, unresolved):
        report = "\n".join([
            f"CI repair for `{ci_workflow}` did not produce changes.",
            "",
            f"Failed commit: `{ci_sha}` on branch `{ci_branch}`.",
            f"CI run: {ci_run_url}",
            "",
            "Unresolved failures:",
            self._format_failures(unresolved),
            "",
            "The workflow did not commit or push any changes.",
        ])
        pr_number = self._find_pr(ci_repo, ci_sha, ci_branch)
        if pr_number is None:
            die(f"ci-failure: could not identify a unique open PR for "
                f"{ci_repo}@{ci_sha} on branch {ci_branch}\n{report}")
        result = self.gitea.post_pr_comment(
            ci_repo, pr_number, report)
        if result is None:
            die(f"ci-failure: failed to post unresolved comment on "
                f"{ci_repo}#{pr_number}\n{report}")
