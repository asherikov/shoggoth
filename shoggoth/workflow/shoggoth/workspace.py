"""Workspace materialization.

A ccws SOURCE SPACE is the directory that holds a project's
repositories (``WORKSPACE_SRC``, default ``/ccws/workspace/src``). Its
shape decides where a clone lands:

  * a PLAIN repository -- a standalone project repo, one repository and
    nothing else -- is cloned into a SUBDIRECTORY of the source space,
    which leaves the source space root free to carry a workspace list;
  * a WORKSPACE -- a repository carrying a repository list (``.repos``)
    -- takes the source space over: its own clone becomes the source
    space root, which is what makes the directory a wshandler source
    space (``wshandler is_source_space`` looks for the list there), and
    ``wshandler update`` fills the listed sub-repositories into
    subdirectories of it.
"""
import json
import os
import re
import shutil
import sys
import time
from urllib.parse import urlparse

from .git import Git, WsHandler
from .util import die, log, run

SOURCE_SPACE_DEFAULT = "/ccws/workspace/src"
REPO_TYPE_PLAIN = "standalone"
REPO_TYPE_WORKSPACE = "ccws"


def source_space():
    """The ccws source space directory."""
    return os.environ.get("WORKSPACE_SRC") or SOURCE_SPACE_DEFAULT


def repo_dir_name(repo):
    """The directory name a plain repository gets in the source space.

    ``owner/name`` and a clone URL both reduce to ``name``.
    """
    name = repo.rstrip("/").rsplit("/", 1)[-1]
    if name.endswith(".git"):
        name = name[:-4]
    name = re.sub(r"[^A-Za-z0-9._-]", "-", name)
    return name or "repo"


def repo_key_for_url(content, repo_full):
    if not content:
        return None
    entries = []
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        data = None
    if isinstance(data, dict):
        repos = data.get("repos", data)
        if isinstance(repos, dict):
            for key, value in repos.items():
                url = value.get("url") if isinstance(value, dict) else value
                if isinstance(url, str):
                    entries.append((str(key), url))
    else:
        repo_indent = None
        current_key = None
        current_url = None
        in_repos = False
        for raw in content.splitlines():
            stripped = raw.strip()
            if not stripped or stripped.startswith("#"):
                continue
            indent = len(raw) - len(raw.lstrip(" "))
            if not in_repos:
                if stripped.split("#", 1)[0].strip() == "repos:":
                    in_repos = True
                continue
            if repo_indent is None:
                repo_indent = indent
            if indent < repo_indent:
                break
            if indent == repo_indent:
                if current_key is not None:
                    entries.append((current_key, current_url))
                key, separator, value = stripped.partition(":")
                if not separator:
                    current_key = None
                    current_url = None
                    continue
                current_key = key.strip().strip("'\"")
                current_url = None
                if current_key == "url":
                    current_url = value.split("#", 1)[0].strip().strip("'\"")
            elif current_key is not None:
                key, separator, value = stripped.partition(":")
                if separator and key.strip().strip("'\"") == "url":
                    current_url = value.split("#", 1)[0].strip().strip("'\"")
        if current_key is not None:
            entries.append((current_key, current_url))

    for key, url in entries:
        if not isinstance(url, str):
            continue
        value = url.strip().strip("'\"")
        if "://" in value:
            path = urlparse(value).path
        else:
            match = re.match(r"(?:[^@/]+@)?[^:/]+:(.+)$", value)
            path = match.group(1) if match else value
        path = path.strip("/")
        if path.endswith(".git"):
            path = path[:-4]
        if path == repo_full or path.endswith("/" + repo_full):
            normalized_key = os.path.normpath(key)
            if (os.path.isabs(key)
                    or normalized_key in ("", ".", os.pardir)
                    or normalized_key.startswith(os.pardir + os.sep)
                    or "\0" in key):
                continue
            return key
    return None


def clear_dir(path):
    """Empty a directory, keeping the directory itself.

    The directory itself is kept: it is the source space root, and
    the ccws tooling looks for the repository list there.
    """
    if not os.path.isdir(path):
        os.makedirs(path, exist_ok=True)
        return
    for entry in os.listdir(path):
        target = os.path.join(path, entry)
        if os.path.isdir(target) and not os.path.islink(target):
            shutil.rmtree(target, ignore_errors=True)
        else:
            try:
                os.unlink(target)
            except OSError:
                pass


def materialize(url, dest, repo_type=REPO_TYPE_PLAIN, branch=None,
                url_rewrites=None, prefer_version=None, install_deps=True,
                label="checkout"):
    """Clone ``url`` into ``dest`` and materialize what belongs there.

    For a workspace the clone is the source space root and
    ``wshandler update`` fills the listed sub-repositories into
    subdirectories of it; the workspace's dependencies are then
    installed.

    ``url_rewrites`` are the ``wshandler -s`` rules that rewrite the
    repository list's URLs, e.g. to the in-cluster SSH or HTTP remote.

    ``prefer_version`` is the version ``wshandler update`` prefers over
    the one the repository list pins.

    Returns the path of the cloned repository.
    """
    parent = os.path.dirname(dest.rstrip("/"))
    if parent:
        os.makedirs(parent, exist_ok=True)
    if not os.path.isdir(dest):
        os.makedirs(dest, exist_ok=True)
    log(f"{label}: type={repo_type} url={url} dest={dest} branch={branch}")

    g = Git()
    if branch:
        result = g.clone(url, dest, branch=branch, check=False)
        if result.returncode != 0 and repo_type == REPO_TYPE_WORKSPACE:
            log(f"{label}: branch {branch!r} not found, "
                "cloning the default branch")
            result = g.clone(url, dest, check=False)
    else:
        result = g.clone(url, dest, check=False)
    if result.returncode != 0:
        die(f"git clone failed for {url}: {result.stderr}")

    if repo_type == REPO_TYPE_WORKSPACE:
        update_workspace(dest, url_rewrites=url_rewrites,
                         prefer_version=prefer_version,
                         install_deps=install_deps, label=label)
    return dest


def update_workspace(root, url_rewrites=None, prefer_version=None,
                     install_deps=True, label="checkout"):
    """Fill a workspace with its listed sub-repositories and dependencies.

    ``wshandler update`` clones the repositories the workspace's list
    names into subdirectories of ``root``. The workspace's own
    dependencies are then installed.
    """
    args = []
    for rewrite in (url_rewrites or []):
        args += ["-s", rewrite]
    args += ["-p", "shallow"]
    if prefer_version:
        args += ["-P", prefer_version]
    args.append("update")
    started = time.time()
    WsHandler(root).run(args)
    log(f"{label}: wshandler update took {int(time.time() - started)}s")

    log(f"{label}: post-update repository list:")
    WsHandler(root).status(quiet=True)

    if not install_deps:
        return

    apt_update = run(["sudo", "-S", "apt", "update"], check=False,
                     input="ccws\n")
    if apt_update.stdout:
        print(apt_update.stdout, file=sys.stderr, flush=True)
    if apt_update.stderr:
        print(apt_update.stderr, file=sys.stderr, flush=True)
    if apt_update.returncode != 0:
        die(f"apt update failed with exit code {apt_update.returncode}: "
            f"{(apt_update.stderr or '').strip()[-500:]}")

    dep_install = run(["make", "dep_install"], cwd="/ccws",
                      input="ccws\n", check=False)
    if dep_install.stdout:
        print(dep_install.stdout, file=sys.stderr, flush=True)
    if dep_install.stderr:
        print(dep_install.stderr, file=sys.stderr, flush=True)
    if dep_install.returncode != 0:
        die(f"make dep_install failed with exit code "
            f"{dep_install.returncode}: "
            f"{(dep_install.stderr or '').strip()[-500:]}")


def apply_pr_ref(repo_dir, ref, pr_number=None, label="checkout"):
    """Check the PR's head ref out in ``repo_dir``.

    The head is fetched from the repository's own origin into
    ``refs/remotes/origin/<branch>`` -- where an ordinary fetch of
    that branch would put it -- and checked out under the branch's
    own name, so commits and pushes speak the PR's actual branch
    name: a synthetic ``pr-<n>`` branch would make ``git push``
    create a ``pr-<n>`` branch on the remote instead of updating the
    PR's branch.

    The platform's ``pull/<n>/head`` ref is preferred when the PR
    number is known: it is the PR's head by definition, and for a
    fork PR it is the only way the base repository can reach the
    head at all. It also disambiguates a fork PR whose head branch
    shares a name with a branch the base repository carries -- a
    fork's ``main`` PR must not resolve to the base's ``main``. The
    branch name itself is the fallback, for remotes that do not
    serve pull refs.
    """
    safe = re.sub(r"[^A-Za-z0-9_./-]", "-", ref or "")
    if not safe or safe.startswith("-") or ".." in safe:
        die(f"{label}: refusing unsafe ref {ref!r}")
    local_ref = f"refs/remotes/origin/{safe}"
    g = Git(repo_dir)
    if pr_number:
        result = g.fetch(remote="origin", ref=f"pull/{pr_number}/head",
                         local_ref=local_ref, check=False)
        if result.returncode != 0:
            log(f"{label}: pull/{pr_number}/head not found, "
                f"trying origin/{ref}")
            result = g.fetch(remote="origin", ref=ref, local_ref=local_ref,
                             check=False)
    else:
        result = g.fetch(remote="origin", ref=ref, local_ref=local_ref,
                         check=False)
    if result.returncode != 0:
        die(f"{label}: cannot fetch the PR's head ref {ref!r}: "
            f"{result.stderr}")

    branch = safe
    checkout = g.raw(
        "-c", "advice.detachedHead=false", "checkout",
        "-B", branch, local_ref, check=False)
    if checkout.returncode != 0:
        die(f"{label}: cannot check out {local_ref}: {checkout.stderr}")
    log(f"{label}: checked out {branch} at {local_ref}")
    return branch
