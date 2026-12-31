"""Project resolution.

Which repository a job works on, where it is cloned from, and whether it
is a plain repository or a ccws workspace are answered in one place.
"""
import json
import math
import os
import re

from .util import ci_source_branch, die, log, normalize_for_branch
from .redmine import RedmineLookupUnavailable
from .workspace import REPO_TYPE_PLAIN, REPO_TYPE_WORKSPACE


PROJECT_REFERENCE_RE = re.compile(
    r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def workspace_repo(manifest):
    return manifest.get("context", {}).get("ros", {}).get("workspace")


class ProjectResolver:
    """Resolve a project's repository and clone URL.

    An explicit ``context.ros.workspace`` selects the checkout repository
    directly. Otherwise the project is the Redmine project the work belongs
    to; its repository is the project's homepage repository, or the Gitea
    repository that matches the project name.
    """

    def __init__(self, gitea, redmine, domain):
        self.gitea = gitea
        self.redmine = redmine
        self.domain = domain

    def _clone_url(self, repo):
        return f"ssh://git@git.{self.domain}/{repo}.git"

    def resolve_project_repo(self, project, repo_full=None,
                             fallback_to_working_repo=False,
                             repo_manifest=None):
        """Resolve the checkout repository and the manifest that governs it."""
        manifest = repo_manifest
        manifest_repo = repo_full if manifest is not None else None
        if manifest is None:
            manifest_repo = repo_full
            manifest = read_manifest(self.gitea, repo_full) if repo_full else {}

        workspace = workspace_repo(manifest)
        if workspace:
            return workspace, self._clone_url(workspace), manifest, manifest_repo

        project_repo, clone_url = self.repo_for_project(
            project, allow_unavailable=fallback_to_working_repo)
        if not project_repo:
            if fallback_to_working_repo and repo_full:
                project_repo = repo_full
                clone_url = self._clone_url(repo_full)
            else:
                return None, None, manifest, manifest_repo

        if project_repo != repo_full:
            manifest = read_manifest(self.gitea, project_repo)
            manifest_repo = project_repo
        workspace = workspace_repo(manifest)
        if workspace:
            return (workspace, self._clone_url(workspace), manifest,
                    manifest_repo)
        return project_repo, clone_url, manifest, manifest_repo

    def repo_for_branch(self, branch, repo_full):
        """The project repository behind a PR branch.

        The branch names the project (``<project>/<topic>``); a branch
        that names no known project falls back to the repository's own
        name.
        """
        repo_manifest = read_manifest(self.gitea, repo_full)
        project = None
        if not workspace_repo(repo_manifest):
            project = self.redmine.identify_project_from_branch(branch,
                                                                repo_full)
        project_repo, clone_url, _, _ = self.resolve_project_repo(
            project, repo_full, fallback_to_working_repo=True,
            repo_manifest=repo_manifest)
        return project_repo, clone_url

    def project_for_ci_branch(self, branch, repo_full):
        """Resolve a CI project from its branch or repository."""
        source_branch = ci_source_branch(branch)
        log(f"project_for_ci_branch: branch={branch!r} repo={repo_full!r} "
            f"source_branch={source_branch!r}")
        project = self.redmine.identify_project_from_branch(
            branch, repo_full, fallback_to_repo=False,
            allow_unavailable=True)
        if project:
            log(f"project_for_ci_branch: matched project={project!r} "
                "from source branch")
            return project
        log("project_for_ci_branch: no project matched source branch; "
            "falling back to repository name")
        project = self.redmine.identify_project_from_branch(
            branch, repo_full, allow_unavailable=True)
        log(f"project_for_ci_branch: resolved project={project!r}")
        return project

    def manifest_for_ci_branch(self, branch, repo_full):
        repo_manifest = read_manifest(self.gitea, repo_full)
        project = None
        if not workspace_repo(repo_manifest):
            project = self.project_for_ci_branch(branch, repo_full)
        _, _, manifest, _ = self.resolve_project_repo(
            project, repo_full, fallback_to_working_repo=True,
            repo_manifest=repo_manifest)
        return manifest

    def repo_for_project(self, project, allow_unavailable=False):
        """``(project_repo, clone_url)`` for a Redmine project name."""
        normalized = normalize_for_branch(project)
        log(f"project: normalized={normalized}")
        try:
            proj = self.redmine.match_project(
                normalized, allow_unavailable=allow_unavailable)
            if not proj:
                log(f"project: no Redmine project matched "
                    f"normalized={normalized!r} "
                    f"allow_unavailable={allow_unavailable}")
                return None, None
            project_id = proj.get("id")
            log(f"project: redmine project_id={project_id}")

            project_repo = self.redmine.get_project_repo(
                project_id, self.domain, allow_unavailable=allow_unavailable)
        except RedmineLookupUnavailable:
            if not allow_unavailable:
                raise
            log(f"project: Redmine lookup unavailable for "
                f"normalized={normalized!r}; treating as unmatched")
            return None, None
        if project_repo:
            clone_url = self._clone_url(project_repo)
            log(f"project: project_repo={project_repo} "
                f"clone_url={clone_url}")
            return project_repo, clone_url

        log("project: no homepage repo, searching gitea")
        clone_url, project_repo = self.gitea.find_repo(project)
        log(f"project: found repo={project_repo} clone_url={clone_url}")
        return project_repo, clone_url

    def repo_type(self, project_repo):
        """``standalone`` or ``ccws`` for a project repository.

        An explicit ``context.ros.workspace`` selects ``ccws``; otherwise a
        repository list (``.repos``) does.
        """
        return repo_type(self.gitea, project_repo)

    def manifest_for_branch(self, branch, repo_full):
        """Load the project manifest that governs a repository branch."""
        log(f"manifest_for_branch: branch={branch!r} repo={repo_full!r}")
        repo_manifest = read_manifest(self.gitea, repo_full)
        project = None
        if not workspace_repo(repo_manifest):
            project = self.redmine.identify_project_from_branch(branch,
                                                                repo_full)
        _, _, manifest, _ = self.resolve_project_repo(
            project, repo_full, fallback_to_working_repo=True,
            repo_manifest=repo_manifest)
        return manifest


def read_manifest(gitea, project_repo):
    """Read and validate an optional repository ``shoggoth.json``."""
    manifest = gitea.get_file(project_repo, "shoggoth.json")
    if manifest is None:
        return {}
    try:
        data = json.loads(manifest)
    except json.JSONDecodeError:
        die(f"invalid JSON in shoggoth.json for {project_repo}")
    if not isinstance(data, dict):
        die(f"shoggoth.json for {project_repo} must contain a JSON object")
    if "type" in data:
        die(f"shoggoth.json for {project_repo}: type is no longer supported; "
            "use context.ros.workspace")

    context = data.get("context", {})
    if not isinstance(context, dict):
        die(f"shoggoth.json for {project_repo}: context must be an object")
    ros = context.get("ros", {})
    if not isinstance(ros, dict):
        die(f"shoggoth.json for {project_repo}: context.ros must be an object")
    if "workspace" in ros:
        workspace = ros["workspace"]
        if (not isinstance(workspace, str)
                or PROJECT_REFERENCE_RE.fullmatch(workspace) is None
                or any(part in (".", "..") for part in workspace.split("/"))):
            die(f"shoggoth.json for {project_repo}: context.ros.workspace "
                "must be a project reference in <user/org>/<repo> form")

    features = data.get("features", {})
    if not isinstance(features, dict):
        die(f"shoggoth.json for {project_repo}: features must be an object")
    for name in ("ci_failures", "pull_requests"):
        if name in features and not isinstance(features[name], bool):
            die(f"shoggoth.json for {project_repo}: "
                f"features.{name} must be a boolean")

    agent = data.get("agent", {})
    if not isinstance(agent, dict):
        die(f"shoggoth.json for {project_repo}: agent must be an object")
    if "timeout" in agent:
        timeout = agent["timeout"]
        if (isinstance(timeout, bool)
                or not isinstance(timeout, (int, float))
                or (isinstance(timeout, float) and not math.isfinite(timeout))
                or timeout <= 0):
            die(f"shoggoth.json for {project_repo}: "
                "agent.timeout must be a positive number of seconds")
    if "context" in agent:
        context = agent["context"]
        if not isinstance(context, str) or not context.strip():
            die(f"shoggoth.json for {project_repo}: "
                "agent.context must be a repository-relative filename")
        normalized = os.path.normpath(context)
        if (os.path.isabs(context)
                or normalized in ("", ".", os.pardir)
                or normalized.startswith(os.pardir + os.sep)):
            die(f"shoggoth.json for {project_repo}: "
                "agent.context must stay inside the repository")
    return data


def feature_enabled(manifest, name):
    """Feature flags disable behavior only when explicitly set to false."""
    return manifest.get("features", {}).get(name, True)


def agent_timeout(manifest, global_timeout):
    """Cap the global agent timeout with the repository preference."""
    timeout = manifest.get("agent", {}).get("timeout")
    if timeout is None:
        return global_timeout
    return min(global_timeout, timeout)


def agent_context(manifest, repo_dir):
    """Load the repository context file configured for agent prompts."""
    relative = manifest.get("agent", {}).get("context")
    if not relative:
        return ""
    root = os.path.realpath(repo_dir)
    path = os.path.realpath(os.path.join(root, relative))
    if os.path.commonpath([root, path]) != root:
        die(f"agent.context path escapes repository: {relative}")
    try:
        with open(path, encoding="utf-8") as stream:
            content = stream.read()
    except OSError as error:
        die(f"failed to read agent.context file {relative}: {error}")
    return f"Repository context from `{relative}`:\n\n{content}\n"


def repo_type(gitea, project_repo):
    """``standalone`` or ``ccws`` for a project repository.

    An explicit ``context.ros.workspace`` selects ``ccws``; otherwise a
    repository list (``.repos``) does.
    """
    return repo_type_from_manifest(
        read_manifest(gitea, project_repo), gitea, project_repo)


def repo_type_from_manifest(manifest, gitea, project_repo):
    """Resolve checkout type from a loaded manifest and ``.repos``."""
    if workspace_repo(manifest):
        return REPO_TYPE_WORKSPACE

    if gitea.get_file(project_repo, ".repos") is not None:
        return REPO_TYPE_WORKSPACE
    return REPO_TYPE_PLAIN
