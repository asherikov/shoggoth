"""Part of the shoggoth workflow package; see the package __init__ for the module map."""
import os
import re
import shutil
import tempfile
import time

from ..git import Git
from ..util import die

class GithubMirrorSync:
    def __init__(self, gitea, github):
        self.gitea = gitea
        self.github = github
        self.gitea_host = f"git.{self.gitea.domain}"
        self.tmpdir = None
        self.errors = 0
        self.failures = []
        self.conflicts = []
        self.repos_total = 0
        self.repos_succeeded = 0
        self.repos_skipped = 0
        self.repos_failed = 0

    def execute(self, github_orgs):
        for org in github_orgs:
            self._sync_org(org)
        self._print_summary()
        if self.failures:
            die(self._failure_summary())
        elif self.conflicts:
            die(self._conflict_summary())

    def _sync_org(self, github_org):
        print(f"=== Synchronizing GitHub and Gitea org '{github_org}' ===")

        account = self.github.get(f"users/{github_org}")
        if account is None:
            msg = "GitHub account lookup failed (not found or rate limited)"
            print(f"ERROR: {msg}")
            self._record_failure(github_org, msg)
            return
        account_type = "orgs" if account.get("type") == "Organization" else "users"

        print(f"GitHub account type: {account_type}")

        repos = self.github.list_repos(github_org, account_type)
        if not repos:
            print(f"WARNING: No repos found for GitHub {account_type} '{github_org}' "
                  f"(or the repo listing failed)")
            return

        self.tmpdir = tempfile.mkdtemp()
        try:
            for idx, repo in enumerate(repos):
                if idx:
                    time.sleep(self.github.api_delay)
                self._sync_repo(github_org, repo)
        finally:
            shutil.rmtree(self.tmpdir, ignore_errors=True)

        print(f"=== Sync complete for '{github_org}' ===")

    _NAME_RE = re.compile(r"^[a-zA-Z0-9._-]+$")

    def _sync_repo(self, github_org, repo_info):
        repo_name = repo_info.get("name", "")
        repo_desc = repo_info.get("description") or ""
        gitea_repo = f"{github_org}/{repo_name}"

        self.repos_total += 1

        if not self._NAME_RE.match(github_org) or not self._NAME_RE.match(repo_name):
            msg = "invalid org/repo name"
            print(f"ERROR: {msg}: {gitea_repo}")
            self._record_failure(gitea_repo, msg)
            return

        print(f"--- Processing {github_org}/{repo_name} ---")

        repo_data = self.gitea.get_repo(gitea_repo)

        if repo_data is None:
            if self._migrate_repo(github_org, repo_name, repo_desc):
                self.repos_succeeded += 1
            else:
                self.repos_failed += 1
        else:
            status = self._sync_existing_repo(github_org, repo_name, repo_data)
            if status == "ok":
                self.repos_succeeded += 1
            elif status == "skipped":
                self.repos_skipped += 1
            else:
                self.repos_failed += 1

    def _migrate_repo(self, github_org, repo_name, repo_desc):
        print(f"Repository {github_org}/{repo_name} does not exist in Gitea, creating...")

        if self.gitea.status(f"orgs/{github_org}") == 404:
            print(f"Creating Gitea organization: {github_org}")
            self.gitea.create_org(github_org, github_org)

        result = self.gitea.migrate_repo(
            f"https://github.com/{github_org}/{repo_name}",
            repo_name, github_org, repo_desc)
        if result is not None:
            print(f"Migrated {github_org}/{repo_name}")
            return True
        self._record_failure(f"{github_org}/{repo_name}", "migration to Gitea failed")
        return False

    def _github_refs(self, github_org, repo_name, credential_helper=None):
        """Branch and tag heads from GitHub via `git ls-remote`.

        One git request stands in for the per-repo branches/tags REST
        calls, which exhaust the GitHub API quota for orgs with more
        than ~30 repos.
        """
        ls_remote = Git().ls_remote(
            f"https://github.com/{github_org}/{repo_name}.git",
            credential_helper=credential_helper, check=False)
        if ls_remote.returncode != 0:
            return None
        branches, tags = {}, {}
        for line in ls_remote.stdout.splitlines():
            sha, _, ref = line.partition("\t")
            if ref.startswith("refs/heads/"):
                branches[ref[len("refs/heads/"):]] = sha
            elif ref.startswith("refs/tags/"):
                ref = ref[len("refs/tags/"):]
                if ref.endswith("^{}"):
                    tags[ref[:-len("^{}")]] = sha
                else:
                    tags.setdefault(ref, sha)
        return branches, tags

    def _sync_existing_repo(self, github_org, repo_name, repo_data):
        gitea_repo = f"{github_org}/{repo_name}"
        default_branch = repo_data.get("default_branch") or "main"
        github_url = f"https://github.com/{github_org}/{repo_name}.git"

        clones_dir = os.path.join(self.tmpdir, "clones")
        credentials_dir = os.path.join(self.tmpdir, "credentials")
        os.makedirs(clones_dir, exist_ok=True)
        os.makedirs(credentials_dir, exist_ok=True)

        github_cred_file = os.path.join(
            credentials_dir, f"github-{repo_name}")
        with open(github_cred_file, "w") as f:
            f.write(f"https://x-access-token:{self.github.token}@github.com\n")
        os.chmod(github_cred_file, 0o600)
        github_helper = f"store --file={github_cred_file}"

        github_refs = self._github_refs(github_org, repo_name, github_helper)
        if github_refs is None:
            self._record_failure(gitea_repo, "failed to list refs from GitHub (git ls-remote)")
            os.unlink(github_cred_file)
            return "failed"
        github_by_name, github_tag_sha = github_refs

        gitea_branches = self.gitea.list_branches(gitea_repo) or []

        if not github_by_name and not gitea_branches:
            self._record_failure(gitea_repo, "GitHub and Gitea repositories have no branches")
            os.unlink(github_cred_file)
            return "failed"

        gitea_tags = self.gitea.list_tags(gitea_repo) or []

        gitea_by_name = {b["name"]: b["commit"]["id"] for b in gitea_branches}
        gitea_tag_sha = {t["name"]: t["commit"]["sha"] for t in gitea_tags}

        branch_names = github_by_name.keys() | {default_branch}
        tag_names = github_tag_sha.keys() | gitea_tag_sha.keys()
        out_of_sync = [
            name for name in branch_names
            if github_by_name.get(name) != gitea_by_name.get(name)
        ]
        out_of_sync += [
            name for name in tag_names
            if github_tag_sha.get(name) != gitea_tag_sha.get(name)
        ]

        if not out_of_sync:
            print(f"Repository {github_org}/{repo_name} is up to date "
                  f"({len(github_by_name)} branch(es), {len(github_tag_sha)} tag(s) match), "
                  f"skipping")
            os.unlink(github_cred_file)
            return "skipped"

        print(f"Repository {github_org}/{repo_name}: {len(out_of_sync)} ref(s) differ "
              f"between GitHub and Gitea, syncing...")

        clone_url = f"http://{self.gitea_host}/{github_org}/{repo_name}.git"
        clone_dir = os.path.join(clones_dir, repo_name)

        cred_file = os.path.join(credentials_dir, f"gitea-{repo_name}")
        with open(cred_file, "w") as f:
            f.write(f"http://token:{self.gitea.token}@{self.gitea_host}\n")
        os.chmod(cred_file, 0o600)

        cred_helper = f"store --file={cred_file}"

        # --bare is not surfaced as a named ``clone`` flag because
        # no other call site wants a bare clone; reuse the helper
        # shape via ``raw``.
        clone = Git().raw("-c", f"credential.helper={cred_helper}",
                          "clone", "--quiet", "--bare",
                          clone_url, clone_dir, check=False)
        if clone.returncode != 0:
            self._record_failure(gitea_repo, "failed to clone from Gitea")
            os.unlink(cred_file)
            os.unlink(github_cred_file)
            return "failed"

        fetch = Git(clone_dir).fetch_url_refspecs(
            github_url,
            "+refs/heads/*:refs/remotes/github/heads/*",
            credential_helper=github_helper, quiet=True, check=False)
        if fetch.returncode != 0:
            self._record_failure(gitea_repo, "failed to fetch from GitHub")
            os.unlink(cred_file)
            os.unlink(github_cred_file)
            return "failed"
        fetch_tags = Git(clone_dir).fetch_url_refspecs(
            github_url,
            "+refs/tags/*:refs/remotes/github/tags/*",
            credential_helper=github_helper, quiet=True, check=False)
        if fetch_tags.returncode != 0:
            self._record_failure(gitea_repo, "failed to fetch tags from GitHub")
            os.unlink(cred_file)
            os.unlink(github_cred_file)
            return "failed"

        gitea_branches_to_push = []
        github_branches_to_push = []
        repo_had_conflicts = False
        clone_git = Git(clone_dir)
        for branch_name in sorted(branch_names):
            local_ref = f"refs/heads/{branch_name}"
            remote_ref = f"refs/remotes/github/heads/{branch_name}"
            local_sha = gitea_by_name.get(branch_name)
            remote_sha = github_by_name.get(branch_name)
            if local_sha == remote_sha:
                print(f"  Branch '{branch_name}' already up to date")
                continue
            if remote_sha is None:
                print(f"  Branch '{branch_name}': pushing Gitea branch to GitHub")
                github_branches_to_push.append(f"{local_ref}:{local_ref}")
                continue
            if local_sha is None:
                print(f"  Branch '{branch_name}': creating Gitea branch from GitHub")
                clone_git.branch(branch_name, remote_ref, check=False)
                gitea_branches_to_push.append(f"{local_ref}:{local_ref}")
                continue
            if clone_git.merge_base_is_ancestor(local_ref, remote_ref,
                                                 check=False).returncode == 0:
                print(f"  Branch '{branch_name}': fast-forwarding Gitea")
                clone_git.branch(branch_name, remote_ref, force=True, check=False)
                gitea_branches_to_push.append(f"{local_ref}:{local_ref}")
            elif clone_git.merge_base_is_ancestor(remote_ref, local_ref,
                                                   check=False).returncode == 0:
                if branch_name == default_branch:
                    print(f"  Branch '{branch_name}': fast-forwarding GitHub")
                    github_branches_to_push.append(f"{local_ref}:{local_ref}")
            else:
                print(f"  WARNING: Branch '{branch_name}' has diverged between GitHub and Gitea, skipping (manual reconciliation needed)")
                repo_had_conflicts = True

        status = "ok"
        if gitea_branches_to_push:
            print(f"  Pushing {len(gitea_branches_to_push)} changed branch(es) to Gitea")
            push = Git(clone_dir).push("origin", *gitea_branches_to_push,
                                        credential_helper=cred_helper,
                                        check=False)
            if push.returncode != 0:
                self._record_failure(gitea_repo, "failed to push branches to Gitea")
                status = "failed"
        else:
            print(f"  No changed branches to push to Gitea")

        if github_branches_to_push:
            print(f"  Pushing {len(github_branches_to_push)} changed branch(es) to GitHub")
            push = Git(clone_dir).push(github_url, *github_branches_to_push,
                                        credential_helper=github_helper,
                                        check=False)
            if push.returncode != 0:
                self._record_failure(gitea_repo, "failed to push branches to GitHub")
                status = "failed"
        else:
            print(f"  No changed branches to push to GitHub")

        gitea_tags_to_push = set(gitea_tag_sha) - set(github_tag_sha)
        github_tags_to_push = set(github_tag_sha) - set(gitea_tag_sha)
        if set(gitea_tag_sha) & set(github_tag_sha):
            for tag_name in sorted(set(gitea_tag_sha) & set(github_tag_sha)):
                if gitea_tag_sha[tag_name] != github_tag_sha[tag_name]:
                    print(f"  WARNING: Tag '{tag_name}' differs between GitHub and Gitea, skipping (manual reconciliation needed)")
                    repo_had_conflicts = True

        if gitea_tags_to_push:
            tag_push = Git(clone_dir).push(
                github_url,
                *(f"refs/tags/{name}:refs/tags/{name}"
                  for name in sorted(gitea_tags_to_push)),
                credential_helper=github_helper, check=False)
            if tag_push.returncode != 0:
                self._record_failure(gitea_repo, "failed to push tags to GitHub")
                status = "failed"

        if github_tags_to_push:
            tag_push = Git(clone_dir).push(
                "origin",
                *(f"refs/remotes/github/tags/{name}:refs/tags/{name}"
                  for name in sorted(github_tags_to_push)),
                credential_helper=cred_helper, check=False)
            if tag_push.returncode != 0:
                self._record_failure(gitea_repo, "failed to push tags to Gitea")
                status = "failed"

        os.unlink(cred_file)
        os.unlink(github_cred_file)
        if repo_had_conflicts:
            self.conflicts.append(gitea_repo)
        print(f"Synced {github_org}/{repo_name}")
        return status

    def _record_failure(self, repo, reason):
        self.errors += 1
        self.failures.append((repo, reason))
        print(f"WARNING: {repo}: {reason}")

    def _print_summary(self):
        print(f"=== Mirror sync summary ===")
        print(f"  Repos processed: {self.repos_total}")
        print(f"  Succeeded:       {self.repos_succeeded}")
        if self.repos_skipped:
            print(f"  Skipped (up to date): {self.repos_skipped}")
        if self.conflicts:
            print(f"  With conflicted refs: {len(self.conflicts)} (skipped, manual reconciliation needed)")
        if self.repos_failed:
            print(f"  Failed:          {self.repos_failed}")
        if self.conflicts:
            print(f"\nRepos with conflicted refs (no automatic fix possible):")
            for repo in self.conflicts:
                print(f"  - {repo}")

    def _failure_summary(self):
        lines = [f"github-mirror-sync completed with {self.errors} error(s):"]
        for repo, reason in self.failures:
            lines.append(f"  - {repo}: {reason}")
        if self.conflicts:
            lines.append("")
            lines.append(f"Additionally, {len(self.conflicts)} repo(s) have conflicted refs (manual reconciliation needed):")
            for repo in self.conflicts:
                lines.append(f"  - {repo}")
        return "\n".join(lines)

    def _conflict_summary(self):
        lines = [f"github-mirror-sync completed with {len(self.conflicts)} repo(s) containing conflicted refs (manual reconciliation needed):"]
        for repo in self.conflicts:
            lines.append(f"  - {repo}")
        return "\n".join(lines)
