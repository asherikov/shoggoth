#!/usr/bin/env python3
"""sandbox — Python entrypoints for the sandbox containers: readiness
gating, workspace materialization, and the terminal servers.

Subcommands
-----------
  wait-bootstrap   wait for the K8s externalsecrets the git-cred
                   sidecar reads (gitea-slave-token-pull,
                   ssh-slave-private-key) to reach the Ready
                   condition.
  init-perms       chown+chmod the git-cred emptyDir before the
                   sidecar starts.
  sandbox          wait for the git-cred sidecar's ready flag,
                   materialize the project's ccws workspace (a plain
                   repository goes into a subdirectory of the source
                   space, a ccws workspace takes the source space
                   over), check out the PR's head ref, then run the
                   SSH server and the web terminal side by side and
                   supervise them.
  cleanup          watch the sandbox container's state, kubectl
                   delete pod once it is dead.

One container, not two
----------------------
The main container runs the SSH server and the web terminal in one
process tree, both as the unprivileged ``ccws`` user on unprivileged
ports; the container itself runs as ``ccws`` too, so neither server
needs a root process.

One container, one process tree, one sequence: materialize, then
serve. There is no handshake and no shared state volume, and nothing
to go out of Ready but the container itself. Two containers would
have to agree on when the workspace was ready, which needs a shared
volume and a pair of flag files; and a dead container takes the
surviving one out of reach too -- a healthy sshd serving sessions
that nobody could reach, and a web terminal that looked fine while
the sandbox was dead.
"""
import argparse
import json
import os
import pwd
import re
import shlex
import signal
import socket
import subprocess
import sys
import time
from datetime import datetime

# External-secrets the git-cred sidecar reads.
WAIT_BOOTSTRAP_SECRETS = ("gitea-slave-token-pull", "ssh-slave-private-key-pull")
WAIT_BOOTSTRAP_TIMEOUT_S = 600
WAIT_BOOTSTRAP_POLL_S = 10

# Path the git-cred sidecar touch()es after both ssh-agent and
# git-credential-cache--daemon are bound and have accepted their
# first identity / store request (with a 3 s grace). The
# sandbox container polls this single file rather than each
# daemon's socket (matches the workflow _wait_for_git_cred helper).
SANDBOX_CRED_SOCK = "/shoggoth/git-cred/git_credential_sock"
SANDBOX_READY_FLAG = "/shoggoth/git-cred/ready"

SANDBOX_CRED_READY_TIMEOUT_S = 90


def _env_int(name, default):
    """An int from the environment, or ``default`` if it is unset
    or not a number."""
    try:
        return int(os.environ[name])
    except (KeyError, ValueError):
        return default


# The budget for the sandbox to become Ready. The sandbox's own
# lifetimes are derived from it, so the two sides cannot drift
# apart: the cleanup sidecar's not-ready watchdog has to outlast
# the wait, or the sandbox is torn down while the caller is still
# waiting for it -- and the post-mortem then finds no pod left to
# describe.
DISPATCHER_READY_TIMEOUT_S = _env_int("SHOGGOTH_READY_TIMEOUT_S", 900)
# How much longer the sandbox may live than the ready wait: enough
# for the caller to run its post-wait probes against a pod that is
# still there.
SANDBOX_LIFETIME_MARGIN_S = 300

# The account the user's sessions run as: the workspace, the web
# terminal and the SSH server (and every session it opens) all
# belong to it.
SANDBOX_USER = "ccws"
SANDBOX_HOME = "/home/ccws"

# The name of the container that runs the servers, passed to the
# cleanup sidecar through the environment (``SANDBOX_CONTAINER``),
# so the sidecar watches the right one.
SANDBOX_CONTAINER = os.environ.get("SANDBOX_CONTAINER", "sandbox")

# The web terminal's port inside the container. Deliberately
# unprivileged: the terminal runs as the unprivileged ``ccws``
# user, and a root -> non-root uid transition clears the
# capability set, so a process that has dropped to ``ccws``
# cannot bind a port below 1024 at all -- not even with
# CAP_NET_BIND_SERVICE, which is cleared with the rest of the set.
# The user still reaches the terminal on the user-facing port 80.
SANDBOX_TTYD_PORT = _env_int("SANDBOX_TTYD_PORT", 8080)

# The SSH server's port inside the container. Unprivileged for the
# same reason as the web terminal's (see SANDBOX_TTYD_PORT): the
# daemon runs as the unprivileged ``ccws`` user, so it has no
# capabilities left and cannot bind a port below 1024. The user's
# ``ssh ccws@<sandbox-host>`` keeps working against the user-facing
# port 22.
SANDBOX_SSHD_PORT = _env_int("SANDBOX_SSHD_PORT", 2222)

# The SSH server's configuration and its host key. The config is
# the image's; the host key is generated per sandbox, in the
# account's own directory, because an unprivileged daemon cannot
# read a root-owned host key and two sandboxes must not share one.
#
# The pid file joins the host key in the account's own directory: an
# unprivileged daemon cannot write into /run.
SANDBOX_SSHD_CONFIG = "/etc/ssh/sshd_config"
SANDBOX_SSHD_HOST_KEY = "/home/ccws/.ssh/ssh_host_ed25519_key"
SANDBOX_SSHD_PID_FILE = "/home/ccws/.ssh/sshd.pid"

# The per-sandbox config the launcher generates (see
# ``_write_sshd_session_config``): the port, the host key and pid
# file paths above, plus the environment the sessions get. The
# image's config is included last and stays the source of truth
# for the authentication policy.
SANDBOX_SSHD_SESSION_CONFIG = os.path.join(
    SANDBOX_HOME, ".ssh", "sshd_sandbox.conf")

# The environment an SSH session may see (see
# ``_ssh_session_setenv_pairs``). sshd does not pass its own
# environment to a session, so this is the only way the
# container-defined variables reach the user's shell.
#
# This list decides which of those variables a session may see, and
# a variable that is not on it stays out of it whatever else the
# container happens to carry. That is the point: a session is a
# user-facing surface, so a credential that ever lands in the
# environment must not reach it by default. Gaining a variable
# therefore means deciding here, deliberately.
#
# Three groups are deliberately absent. The login machinery's own
# variables -- PATH, HOME, USER, LOGNAME, SHELL, MAIL, TERM, LANG
# and the LC_* family, the SSH_* set, and bash's
# PWD/OLDPWD/SHLVL/_ -- are set by sshd, PAM, the client or the
# login shell, and a SetEnv for any of them is either overridden
# or fights the shell that owns it; PATH in particular, because
# bash runs the session as a login shell and /etc/profile assigns
# PATH unconditionally (restoring the image's PATH in sessions is
# a profile.d job, not a SetEnv one). SSH_AUTH_SOCK is the
# git-cred sidecar's agent: it carries the workflow's SSH
# identity, and the user's own git access goes through the
# credential cache instead.
SANDBOX_SSH_SESSION_ENV_ALLOW = frozenset({
    # build environment
    "APT_INSTALL", "PIPX_INSTALL", "DEBIAN_FRONTEND",
    "PIP_CACHE_DIR", "PIP_INDEX_URL", "PIP_TRUSTED_HOST",
    "npm_config_cache", "PYTHONDONTWRITEBYTECODE",
    "CCWS_CACHE", "WORKSPACE_DIR", "CLI_VERSION",
    "CCACHE_REMOTE_STORAGE", "CCACHE_REMOTE_ONLY",
    "BUILDCACHE_REMOTE",
    # telemetry
    "OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_PROTOCOL",
    "OTEL_EXPORTER_OTLP_TIMEOUT", "OTEL_SERVICE_NAME",
    "QWEN_TELEMETRY_OTLP_PROTOCOL",
    # the agent stack the sandbox exists to run. OPENAI_API_KEY is
    # the image's litellm placeholder, not a credential: a real key
    # must never be wired into the environment for a session to
    # pick up.
    "OPENAI_BASE_URL", "OPENAI_MODEL", "OPENAI_API_KEY",
    "BM_MCP_URL",
    # git behaviour
    "GIT_TERMINAL_PROMPT",
    # cluster context
    "SANDBOX", "SHOGGOTH_DOMAIN", "SHOGGOTH_NAMESPACE",
    "SHOGGOTH_GITHUB_ORG", "SHOGGOTH_SLAVE_USER", "SHOGGOTH_DNS_IP",
    "GITEA_SSH_HOST", "GITEA_SERVER_URL", "REDMINE_SERVER",
    "SANDBOX_TTYD_PORT", "SANDBOX_SSHD_PORT",
})

# How long the supervisor waits for the second server to stop
# after the first one exited, before it kills it.
SANDBOX_STOP_GRACE_S = 10

# The shell's startup file marker. The snippet below is appended
# to the ccws user's ~/.bashrc, so every interactive shell -- the
# web terminal's and the SSH session's alike -- starts in the
# selected directory instead of the account's home directory.
SANDBOX_BASHRC_MARKER = "# ccws sandbox: start in the selected directory"

# Note: the slave image's sshd_config locks the server to the
# ``ccws`` user and deliberately carries no Port directive: the
# port belongs to the launcher, which binds it itself in the
# one-shot accept loop in ``_start_sshd`` -- and the one-shot
# server (``sshd -i``) ignores any Port directive anyway, so a
# second one in the generated config could not double-bind even in
# principle. These literals are kept in sync by hand -- no
# parametrization.

# Cleanup budgets (see ``cleanup`` below):
#   MAX_LIFETIME  hard cap so a script bug in the detection logic
#                 cannot run the job past its deadline.
#   GRACE         hold the container alive after the first termination
#                 signal long enough for the post-Ready
#                 diagnostics (`kubectl wait` + `kubectl describe`
#                 + per-container `kubectl logs` chain, typically a
#                 few seconds; the snapshot is refreshed every
#                 30 s, so the grace only has to cover the gap
#                 between two snapshots).
#   NOT_READY     sustained not-ready threshold for a sandbox
#                 container that accepted the TCP connection but
#                 never responded to the HTTP probe (the
#                 livenessProbe budget is 30 s once the web
#                 terminal is up, but the container is not ready at
#                 all while it materializes the workspace --
#                 minutes, not seconds -- so the threshold has to
#                 cover that too). It has to outlast the ready
#                 wait (DISPATCHER_READY_TIMEOUT_S above),
#                 otherwise the cleanup reaps a merely-slow
#                 sandbox while something is still waiting for it
#                 -- and the post-mortem then finds no container to
#                 describe.
CLEANUP_MAX_LIFETIME_S = 14400
CLEANUP_GRACE_S = 180
CLEANUP_NOT_READY_BUDGET_S = (DISPATCHER_READY_TIMEOUT_S
                              + SANDBOX_LIFETIME_MARGIN_S)
CLEANUP_POLL_S = 10


def log(msg):
    """stderr log; this is the user-visible diagnostic channel."""
    print(f"sandbox: {msg}", file=sys.stderr, flush=True)


def die(msg):
    log(msg)
    sys.exit(1)


def run(args, **kwargs):
    """subprocess.run with check=True; the child's output is carried
    along with the failure.

    The failure text is what ends up in the user-visible failure
    report: a bare "Command '[...]' returned non-zero exit status 1"
    says nothing about what the command actually printed, and the
    printed text is the part that says what went wrong. So
    stdout/stderr are captured and attached to the exception, and
    stderr is echoed to this container's stderr so the container log
    keeps it too.
    """
    kwargs.pop("capture_output", None)
    kwargs.pop("text", None)
    proc = subprocess.run(args, capture_output=True, text=True, **kwargs)
    if proc.stderr:
        print(proc.stderr, file=sys.stderr, end="", flush=True)
    if proc.returncode != 0:
        raise subprocess.CalledProcessError(
            proc.returncode, args, output=proc.stdout, stderr=proc.stderr)
    return proc


def wait_bootstrap():
    """Init container: poll for externalsecret Ready state.

    Reads the JSON directly rather than shelling out to
    `kubectl get ... -o json | jq -e '...'` in a bash for-loop, so there
    is no jq subprocess per poll.
    """
    namespace = os.environ["SHOGGOTH_NAMESPACE"]
    for secret_name in WAIT_BOOTSTRAP_SECRETS:
        log(f"wait-bootstrap: waiting for externalsecret/{secret_name} "
            f"Ready in namespace {namespace}...")
        for i in range(1,
                       (WAIT_BOOTSTRAP_TIMEOUT_S // WAIT_BOOTSTRAP_POLL_S) + 1):
            try:
                proc = run(
                    ["kubectl", "get", "externalsecret", secret_name,
                     "-n", namespace, "-o", "json"],
                    capture_output=True, text=True,
                )
                es = json.loads(proc.stdout)
                conditions = es.get("status", {}).get("conditions", [])
                if any(c.get("type") == "Ready" and c.get("status") == "True"
                       for c in conditions):
                    log(f"wait-bootstrap: externalsecret/{secret_name} "
                        f"Ready (after {i * WAIT_BOOTSTRAP_POLL_S}s)")
                    break
            except (subprocess.CalledProcessError, json.JSONDecodeError,
                    KeyError) as e:
                log(f"wait-bootstrap: get externalsecret/{secret_name} "
                    f"failed: {e}; retrying")
            time.sleep(WAIT_BOOTSTRAP_POLL_S)
        else:
            die(f"wait-bootstrap: externalsecret/{secret_name} not Ready "
                f"after {WAIT_BOOTSTRAP_TIMEOUT_S}s")
    log("wait-bootstrap: all K8s Secrets Ready")


def init_perms():
    """chown+chmod the git-cred emptyDir.

    The git-cred
    sidecar runs as uid 1000 and needs to chmod the mountpoint to
    0700 so git-credential-cache accepts the directory (it refuses
    any mode looser than 0700 with "permissions on your socket
    directory are too loose"). uid 1000 cannot chmod a root-owned
    directory, so this runs as root before the sidecar starts. The
    sidecar re-applies chmod 0700 defensively, which is then a no-op
    because the directory is now owned by uid 1000.
    """
    git_cred_dir = "/shoggoth/git-cred"
    os.chown(git_cred_dir, 1000, 1000)
    os.chmod(git_cred_dir, 0o700)
    log("init-perms: /shoggoth/git-cred chown 1000:1000 chmod 0700")


def _wait_for_git_cred():
    """Block until the git-cred sidecar's ready flag is set.

    Poll a single sentinel file the sidecar touch()es after
    ssh-agent and git-credential-cache--daemon are both bound.
    90 s budget covers the readiness probe failureThreshold plus
    headroom.
    """
    for i in range(SANDBOX_CRED_READY_TIMEOUT_S):
        if os.path.exists(SANDBOX_READY_FLAG):
            log(f"sandbox: git-cred ready after {i}s")
            return
        time.sleep(1)
    die(f"sandbox: git-cred not ready after "
        f"{SANDBOX_CRED_READY_TIMEOUT_S}s -- "
        f"check 'kubectl logs <pod> -c git-cred'")


def _clone_url(repo):
    """Build the HTTP clone URL for the PR's repo.

    The host is the user-facing ``git.${SHOGGOTH_DOMAIN}``: the git-cred
    sidecar's credential cache is keyed on exactly that host, so any other
    spelling resolves but never authenticates.
    """
    domain = os.environ.get("SHOGGOTH_DOMAIN", "")
    if not domain:
        die("sandbox: SHOGGOTH_DOMAIN is not set; cannot build clone URL")
    return f"http://git.{domain}/{repo}.git"


def _workspace_url_rewrites(repo):
    """The URL rewrites for the workspace's repository list.

    A ccws workspace's list names GitHub URLs; the sandbox's git-cred
    sidecar provides a credential cache keyed on the in-cluster HTTP
    host, so the list's URLs are rewritten to that host.

    The orgs come from the environment, and the owner of ``repo``
    is always included -- it is the org whose mirror the workspace
    root itself is cloned from.
    """
    domain = os.environ.get("SHOGGOTH_DOMAIN", "")
    orgs = os.environ.get("SHOGGOTH_GITHUB_ORG", "").split()
    if repo and "/" in repo:
        owner = repo.split("/", 1)[0]
        if owner not in orgs:
            orgs.append(owner)
    if not domain or not orgs:
        return []
    rules = []
    for org in orgs:
        org_re = re.escape(org)
        rules += [
            f"s|https://github.com/{org_re}/|http://git.{domain}/{org_re}/|g",
            f"s|git@github.com:{org_re}/|http://git.{domain}/{org_re}/|g",
            f"s|git+ssh://git@github.com/{org_re}/|http://git.{domain}/{org_re}/|g",
            f"s|ssh://git@github.com/{org_re}/|http://git.{domain}/{org_re}/|g",
        ]
    return rules


def _drop_privileges():
    """Become the unprivileged ``ccws`` user in this process.

    The process already runs as ``ccws``, so this is normally a
    no-op -- it is here for the case where it was started as root,
    and it also fixes the environment up, so the children see the
    account's home and name whichever way it was started.

    Everything the *user* touches must not be. The workspace has
    to belong to the user whose session opens it (git refuses to
    operate in a repository owned by somebody else -- the
    "dubious ownership" guard -- and the user has to be able to
    write in it), and the web terminal IS the user's shell.

    Dropping the uid clears the capability set: on a root ->
    non-root transition the kernel clears the effective set and
    reduces the permitted set to the intersection of the
    inheritable set and the bounding set, and the inheritable set is
    empty. The dropped process therefore ends up
    with no capabilities at all -- which is what the unprivileged
    work wants, and why the web terminal and the SSH server listen
    on unprivileged ports (see ``SANDBOX_TTYD_PORT`` and
    ``SANDBOX_SSHD_PORT``).
    """
    if os.getuid() == 0:
        entry = pwd.getpwnam(SANDBOX_USER)
        os.setgroups(os.getgrouplist(SANDBOX_USER, entry.pw_gid))
        os.setgid(entry.pw_gid)
        os.setuid(entry.pw_uid)
    os.environ["HOME"] = SANDBOX_HOME
    os.environ["USER"] = SANDBOX_USER
    os.environ["LOGNAME"] = SANDBOX_USER


def _bashrc_snippet(target):
    """The shell startup snippet that lands a session in ``target``."""
    quoted = shlex.quote(target)
    return f"""
{SANDBOX_BASHRC_MARKER}
# The target directory is selected before the web terminal and the
# SSH server are started, so the directory is known here and
# baked into the snippet -- both terminals land in the same
# place.
if [ -d {quoted} ]; then
    cd {quoted} || true
fi
"""


def _failure_reason(exc):
    """A failure reason that carries the failing command's output.

    ``CalledProcessError.__str__`` is just "Command '[...]'
    returned non-zero exit status 1" -- the text the command
    printed is the part that says what actually went wrong, and it
    is the part the user gets to read. ``run()`` attaches it to the
    exception, so it is picked up here.
    """
    reason = f"{type(exc).__name__}: {exc}"
    stderr = getattr(exc, "stderr", None)
    if isinstance(stderr, bytes):
        stderr = stderr.decode(errors="replace")
    if stderr and stderr.strip():
        reason += f" | stderr: {stderr.strip()}"
    return reason


def _install_workspace_shell(target):
    """Make the user's shells start in ``target``.

    The snippet is appended to the ccws user's ~/.bashrc, so every
    interactive shell -- the web terminal's and the SSH session's
    alike -- starts in the selected directory instead of the
    account's home directory.

    The snippet is written as the user, so the file stays the
    user's own.
    """
    bashrc = os.path.join(SANDBOX_HOME, ".bashrc")
    try:
        with open(bashrc) as fh:
            existing = fh.read()
    except OSError:
        existing = ""
    if SANDBOX_BASHRC_MARKER not in existing:
        with open(bashrc, "a") as fh:
            fh.write(_bashrc_snippet(target))
    log(f"sandbox: shell startup file {bashrc} -> {target}")


def _materialize_workspace(repo, repo_type, branch, pr_number, sub_repo,
                           pr_repo):
    """Materialize the workspace; return the directory to work in.

    The materialization runs in a forked child that drops to the
    unprivileged ``ccws`` user first (``_drop_privileges``), and the
    workspace has to belong to the user whose session opens it: git
    refuses to operate in a repository owned by somebody else (the
    "dubious ownership" guard), and the user has to be able to write
    in it. Running the clone as the user makes the files the user's
    by construction -- there is no chown pass over the tree
    afterwards.

    The child reports the outcome over a pipe: the target
    directory on success, the reason on failure.
    """
    read_fd, write_fd = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(read_fd)
        code = 0
        try:
            payload = _materialize_workspace_as_user(
                repo, repo_type, branch, pr_number, sub_repo, pr_repo)
        except BaseException as e:
            # ``BaseException`` because ``die()`` raises
            # ``SystemExit``; the reason is what the user gets to
            # read, so it has to carry the failing command's own
            # output.
            payload = {"ok": False, "reason": _failure_reason(e)}
            code = 1
        try:
            os.write(write_fd, json.dumps(payload).encode())
        except OSError:
            pass
        os.close(write_fd)
        os._exit(code)
    os.close(write_fd)
    with os.fdopen(read_fd, "rb") as fh:
        raw = fh.read()
    _, status = os.waitpid(pid, 0)
    try:
        payload = json.loads(raw.decode())
    except (ValueError, UnicodeDecodeError):
        payload = {"ok": False,
                   "reason": "the materialization child died "
                             f"(wait status {status})"}
    if not payload.get("ok"):
        die("sandbox: the workspace materialization failed: "
            f"{payload.get('reason', 'unknown reason')}")
    return payload["target"]


def _materialize_workspace_as_user(repo, repo_type, branch, pr_number,
                                   sub_repo, pr_repo):
    """The materialization itself, run as the unprivileged user.

    The workspace is materialized through ccws: a plain repository
    goes into a subdirectory of the source space, and a ccws
    workspace takes the source space over -- its own clone becomes
    the source space root (that is where the repository list lives)
    and ``checkout_src`` fills the listed sub-repositories into
    subdirectories of it. The PR's head ref is then checked out in
    the repository it belongs to, so the terminal opens on the PR's
    code inside a full ccws environment.

    The workspace's *dependencies* are not installed here: there is
    no ``/cache`` volume to install them into, and building the code
    is not this entrypoint's job.
    """
    # Imported here rather than at module scope: the shoggoth package
    # builds its parameter singleton at import time and dies without
    # SHOGGOTH_DOMAIN, which the cleanup and wait-bootstrap
    # entrypoints do not set.
    from shoggoth.workspace import (REPO_TYPE_WORKSPACE, apply_pr_ref,
                                    clear_dir, materialize, repo_dir_name,
                                    source_space)

    _drop_privileges()
    src = source_space()
    if repo_type == REPO_TYPE_WORKSPACE:
        # A workspace takes the source space over: its own clone is
        # the source space root, and the listed sub-repositories land
        # in subdirectories of it.
        clear_dir(src)
        dest = src
    else:
        # A plain repository is one project among the source space's
        # repositories: it goes into a subdirectory of its own.
        dest = os.path.join(src, repo_dir_name(repo))
    log(f"sandbox: materializing {repo} (type={repo_type}) in {dest}")
    started = time.time()
    # ``install_deps=False``: the workspace's dependencies are not
    # installed here.
    #
    # The installation is the workspace's own dependency install,
    # which resolves the dependency list with rosdep and installs it
    # with apt/pip. It needs the shared cache at /cache -- the
    # image's ``CCWS_CACHE=/cache/ccws/`` points there, and /cache
    # itself only exists in the image as a build-time BuildKit cache
    # mount, so it is not there at runtime without the volume.
    #
    # The resolution + install is minutes, and the wait for the
    # sandbox to come up is 900 s.
    if repo_type == REPO_TYPE_WORKSPACE:
        wshandler_args = " ".join(
            f"--sed {shlex.quote(rule)}"
            for rule in _workspace_url_rewrites(repo))
        run([
            "make", "-C", "/ccws", "checkout_src",
            f"SOURCE_SPACE_REPO={_clone_url(repo)}",
            "SOURCE_SPACE_VERSION=HEAD",
            f"WORKSPACE_SRC={src}",
            f"CCWS_SOURCE_DIR={src}",
            f"WSHANDLER_ARGS={wshandler_args}",
            "PKG_REPO=",
            "PKG_VERSION=",
        ])
    else:
        materialize(_clone_url(repo), dest, repo_type=repo_type,
                    url_rewrites=_workspace_url_rewrites(repo),
                    install_deps=False, label="sandbox")
    log(f"sandbox: workspace materialized in "
        f"{int(time.time() - started)}s")

    if (repo_type == REPO_TYPE_WORKSPACE and not sub_repo
            and pr_repo and pr_repo != repo):
        from shoggoth.git import WsHandler
        sub_repo = WsHandler(dest).repo_key_for_url(pr_repo)

    # The PR's head ref belongs to the repository the PR is against:
    # the project itself for a plain repository, the sub-repository
    # it touches for a workspace. A sub-repository cloned from its
    # upstream mirror must fetch and push the PR on the internal Gitea
    # remote instead.
    target = os.path.join(dest, sub_repo) if sub_repo else dest
    if (repo_type == REPO_TYPE_WORKSPACE and sub_repo
            and pr_repo and pr_repo != repo):
        run(["git", "-C", target, "remote", "set-url", "origin",
             _clone_url(pr_repo)])
    if branch:
        log(f"sandbox: checking out PR ref {branch!r} "
            f"(pr={pr_number or '-'}) in {target}")
        apply_pr_ref(target, branch, pr_number or None, label="sandbox")
    else:
        log(f"sandbox: no PR ref to check out; "
            f"staying on the default branch of {target}")
    # Mark the checked-out repository as safe so subsequent git
    # operations in the user's session don't refuse with the
    # "dubious ownership" guard.
    run(["git", "config", "--global", "--add", "safe.directory", target])
    # The shell's landing directory is installed before the servers
    # are started: the SSH session's shell reads the startup file,
    # and it has to be in place before anybody can log in.
    _install_workspace_shell(target)
    log(f"sandbox: workspace ready in {target}")
    return {"ok": True, "target": target}


def sandbox(repo="", repo_type="", branch="", pr_number="", sub_repo="",
            pr_repo=""):
    """Select the workspace directory, then serve it.

    The whole sandbox in one process tree:

      1. when ``repo`` is given, wait for the git-cred sidecar's
         ready flag -- the credential cache the clone authenticates
         against is keyed on the in-cluster host, so the clone cannot
         start before it is live;
      2. materialize the PR workspace as the unprivileged ``ccws``
         user and check the PR's head ref out in it, or select
         ``/ccws`` when no repository is given;
      3. start the SSH server and the web terminal, both as the
         unprivileged ``ccws`` user;
      4. supervise them: the first one to exit ends the sandbox
         and the other is stopped with it.

    Nothing in the sandbox needs root. The servers and every session
    they open run as ``ccws``: the SSH daemon has no privileges left
    to switch to another account, which is exactly why it only
    serves ``ccws``.

    ``repo`` is the PROJECT repository the PR belongs to, not the
    PR's head repository: the project carries the workspace layout,
    and the PR's head ref is checked out on top of it. Without a
    repository, both shells start in ``/ccws``.

    Note: ``repo``, ``branch`` and the rest are passed in by
    ``main()`` after the outer subparser has already consumed
    ``--repo`` and the other options from ``sys.argv``. Re-parsing
    ``sys.argv`` inside this function would re-see the literal
    subcommand token ``"sandbox"`` as a positional and fail with
    "unrecognized arguments: sandbox".
    """
    if repo:
        _wait_for_git_cred()
        target = _materialize_workspace(repo, repo_type, branch, pr_number,
                                        sub_repo, pr_repo)
    else:
        target = "/ccws"
        _drop_privileges()
        _install_workspace_shell(target)
    children = {
        "sshd": _start_sshd(),
        "ttyd": _start_ttyd(target),
    }
    _install_termination_handler(children)
    return _supervise(children)


def _sshd_config_value(value):
    """Quote a value for an sshd_config ``SetEnv`` token: double
    quotes around it, with the quotes and backslashes inside
    escaped. sshd_config strips the quotes when it parses the
    token, so the session gets the value verbatim."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _ssh_session_setenv_pairs():
    """The ``NAME=VALUE`` tokens of the sessions' ``SetEnv``
    directive.

    sshd builds a login session's environment from scratch -- the
    passwd entry, PAM, the client and its own SSH_* variables --
    and never passes its own environment on (verified: the
    daemon's environment is empty by the time it listens), so
    neither the image's ENV nor the container's reaches the user's
    shell. ``SetEnv`` is the server-side way back.

    The names come from ``SANDBOX_SSH_SESSION_ENV_ALLOW`` and the
    values from the environment, so a session sees the
    container-defined variables and nothing else that happens to be
    in the environment. A granted
    variable that is not set is skipped, and so is a value with a
    line break in it: sshd_config is line-based, and a line break
    cannot be quoted into one line. An empty value carries
    nothing, so it is skipped too.

    The tokens ride on one directive, space-separated: sshd keeps
    only the first ``SetEnv`` line of a config file and silently
    drops the rest.
    """
    pairs = []
    for name in sorted(SANDBOX_SSH_SESSION_ENV_ALLOW):
        value = os.environ.get(name, "")
        if not value or "\n" in value or "\r" in value:
            continue
        pairs.append(f"{name}={_sshd_config_value(value)}")
    return pairs


def _write_sshd_session_config():
    """Write the per-sandbox sshd config; return its path.

    The file carries what only this sandbox knows: where its host
    key and pid file live (an unprivileged server needs both in
    the account's own directory) and the environment its sessions
    get. The image's config is included last: sshd_config keeps
    the first value of each keyword, so these overrides win
    without copying the authentication policy into a generated
    file that would drift from the image's. Port is written but
    never acted on: the one-shot listener in ``_start_sshd`` binds
    the port itself and ``sshd -i`` ignores the directive
    (verified -- a config naming an unbindable port 22 still
    serves its session). It stays because the image deliberately
    omits it and the two are versioned separately, so the file
    remains a complete description of the server on its own.
    HostKey accumulates and PidFile repeats the image's own paths,
    which is harmless; the pid file is inert under the one-shot
    mode too (``sshd -i`` writes none), and nothing reads it -- the
    supervisor tracks the child's pid. Both are written out because
    an unprivileged server can use neither a root-owned host key
    nor a pid file under /run.

    The image's config has to exist: a missing ``Include`` target
    is not an error, and sshd would come up on its compiled-in
    defaults (password authentication on, no PAM) instead of the
    policy the image ships.

    A file rather than the command line: argv is world-readable
    through /proc, and the session environment does not belong
    there.
    """
    if not os.path.exists(SANDBOX_SSHD_CONFIG):
        die(f"sandbox: SSH config {SANDBOX_SSHD_CONFIG} is missing; "
            f"cannot generate {SANDBOX_SSHD_SESSION_CONFIG}")
    pairs = _ssh_session_setenv_pairs()
    lines = [
        "# Generated by sandbox.py; do not edit.",
        "#",
        "# Per-sandbox overrides for the SSH server. sshd_config keeps",
        "# the first value of each keyword, so everything above the",
        "# Include below wins over the image's config, which stays the",
        "# source of truth for the authentication policy.",
        f"Port {SANDBOX_SSHD_PORT}",
        f"HostKey {SANDBOX_SSHD_HOST_KEY}",
        f"PidFile {SANDBOX_SSHD_PID_FILE}",
    ]
    if pairs:
        lines.append("SetEnv " + " ".join(pairs))
    lines.append(f"Include {SANDBOX_SSHD_CONFIG}")
    try:
        os.makedirs(os.path.dirname(SANDBOX_SSHD_SESSION_CONFIG),
                    mode=0o700, exist_ok=True)
        with open(SANDBOX_SSHD_SESSION_CONFIG, "w") as fh:
            fh.write("\n".join(lines) + "\n")
    except OSError as e:
        die(f"sandbox: cannot write the SSH session config: {e}")
    log(f"sandbox: sshd session config {SANDBOX_SSHD_SESSION_CONFIG} "
        f"({len(pairs)} session variables)")
    return SANDBOX_SSHD_SESSION_CONFIG


def _ensure_sshd_host_key():
    """Make sure the sandbox has a host key of its own.

    The image ships a host key, but it is root-owned (an
    unprivileged daemon cannot read it) and shared by every sandbox
    (so one sandbox could impersonate another). A key generated here
    belongs to the account and to this sandbox alone.
    """
    if os.path.exists(SANDBOX_SSHD_HOST_KEY):
        return
    # The directory is created here rather than assumed: the launcher
    # cannot rely on the image having prepared the account's .ssh.
    os.makedirs(os.path.dirname(SANDBOX_SSHD_HOST_KEY), mode=0o700,
                exist_ok=True)
    result = subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "",
         "-f", SANDBOX_SSHD_HOST_KEY],
        capture_output=True, text=True)
    if result.returncode != 0:
        die(f"sandbox: cannot generate the SSH host key: "
            f"{(result.stderr or result.stdout).strip()}")


def _start_sshd():
    """Start the SSH server; return its pid.

    The server runs as the unprivileged ``ccws`` user -- the same
    user its sessions run as, which is the only user an
    unprivileged sshd can serve: it has no privileges left to
    switch to another account, so the kernel refuses the switch
    ("Failed to set uids to N") and the login is refused. Nothing
    in the sandbox needs a root process.

    Authentication is by password. PAM verifies it through the
    setuid-root ``unix_chkpwd`` helper, so the daemon never reads
    /etc/shadow itself; the account's password is the image's, and
    the PR comment carries it. Public key authentication is off: the
    account has no authorized_keys, and a key in the PR comment
    would be a credential in a place a credential does not belong.

    One connection, one sandbox. The server serves exactly one
    SSH connection and exits when that session ends -- the
    ``--once`` semantics the web terminal has, so an SSH logout
    ends the sandbox the same way closing the browser tab does,
    and the supervisor stops the other server with it (see
    ``_supervise``). The price is that every way a connection can
    end is now a way the sandbox can end: a dropped network, a
    laptop asleep through ClientAliveInterval*ClientAliveCountMax,
    or an authentication failure, which consumes the one
    connection because there is no second accept to retry on. The
    workspace is not persisted, so an uncommitted change dies with a
    dropped connection -- the same exposure the web terminal's
    ``--once`` already carries on a tab close.

    The port is unprivileged (see ``SANDBOX_SSHD_PORT``) and bound
    by the launcher's own accept loop below; the config's PidFile
    is inert under the one-shot mode (``sshd -i`` writes none) and
    nothing reads it -- the supervisor tracks the child's pid.

    The config is validated before the server is started, so a
    misformatted sshd_config is reported instead of leaving a
    half-broken server behind that refuses every connection.

    The daemon reads one config: the generated per-sandbox file
    (``_write_sshd_session_config``), which includes the image's
    own last. The generated file carries what this sandbox knows --
    the port, the host key and pid file paths, and the sessions'
    environment -- and lets the image stay the source of truth for
    the authentication policy. The host key is among them because
    an unprivileged daemon cannot read a root-owned path ("no
    hostkeys available -- exiting").
    """
    pid = os.fork()
    if pid == 0:
        _drop_privileges()
        try:
            _ensure_sshd_host_key()
            _write_sshd_session_config()
            # ``sshd -t`` parses the config and returns non-zero on a
            # parse error (or when the host key is missing). It runs
            # with the same config as the daemon below, so it tests
            # the configuration that is actually going to be used.
            test = subprocess.run(
                ["/usr/sbin/sshd", "-t", "-f",
                 SANDBOX_SSHD_SESSION_CONFIG],
                capture_output=True, text=True)
            if test.returncode != 0:
                die(f"sandbox: sshd -t failed: "
                    f"{(test.stderr or test.stdout).strip()}")
            # One connection, then the server is gone. sshd_config
            # cannot express it: there is no MaxConnections
            # directive (MaxSessions counts channels inside one
            # connection, MaxStartups unauthenticated ones), and a
            # daemon outlives every session it serves. ``sshd -i``
            # is the inetd mode: it serves exactly one connection
            # over stdin/stdout and exits when that session ends,
            # for any reason -- a logout, a dropped network, or a
            # peer that stops answering until ClientAlive gives up
            # on it. The accept loop stands in for the inetd this
            # container does not have: it binds the port, takes the
            # one connection, and hands the socket to sshd as fd
            # 0/1. The listener is closed before the exec so the
            # port stops answering while the session runs -- a
            # second connection attempt is refused immediately
            # instead of queueing behind a session that will never
            # read it -- and the socket is left open on fd 0/1 for
            # sshd to serve.
            listener = socket.socket(socket.AF_INET,
                                     socket.SOCK_STREAM)
            listener.setsockopt(socket.SOL_SOCKET,
                                socket.SO_REUSEADDR, 1)
            listener.bind(("", SANDBOX_SSHD_PORT))
            listener.listen(1)
            conn, _ = listener.accept()
            listener.close()
            os.dup2(conn.fileno(), 0)
            os.dup2(conn.fileno(), 1)
            # ``-i`` inetd mode (the connection is stdin/stdout);
            # ``-e`` routes the auth log to stderr (which the
            # container log and the termination message carry).
            # ``-D`` is gone with the daemon: there is no listener
            # loop to keep in the foreground, the session IS the
            # process.
            os.execv("/usr/sbin/sshd",
                     ["/usr/sbin/sshd", "-i", "-e",
                      "-f", SANDBOX_SSHD_SESSION_CONFIG])
        except OSError as e:
            log(f"sandbox: exec sshd failed: {e}")
            os._exit(1)
    return pid


def _start_ttyd(target):
    """Start the web terminal; return its pid.

    The terminal runs as the unprivileged ``ccws`` user: it IS the
    user's shell. It listens on an unprivileged port for the same
    reason (see ``SANDBOX_TTYD_PORT``).

    The web terminal's own shell is started in ``target``
    explicitly; the shell's startup file covers the SSH session
    and the tmux windows the user opens later.
    """
    pid = os.fork()
    if pid == 0:
        _drop_privileges()
        try:
            os.execvp("ttyd", [
                "ttyd", "--max-clients", "1",
                "--port", str(SANDBOX_TTYD_PORT),
                "--writable", "-t", "disableReconnect=true",
                "--once", "tmux", "-u", "new-session",
                "bash -lc 'cd " + shlex.quote(target) + " && exec bash'",
            ])
        except OSError as e:
            # ttyd missing, or the binary cannot be executed. That
            # is a real failure -- the web terminal is the
            # sandbox's front door -- so it is left to fail rather
            # than dressed up as a normal exit.
            log(f"sandbox: exec ttyd failed: {e}")
            os._exit(1)
    return pid


def _signal(pid, sig):
    """Signal a child process, ignoring an already-dead one."""
    try:
        os.kill(pid, sig)
    except ProcessLookupError:
        pass


def _supervise(children):
    """Wait for the servers; the first exit ends the sandbox.

    One container, two servers: the first one to exit ends the
    sandbox and the other is stopped with it. A user closing the
    browser tab ends the sandbox (ttyd --once exits); an SSH logout
    ends it the same way (sshd -i exits when its one session does).

    Returns the exit code of the first server to exit: that is
    the container's exit code. The one exception is the one-shot
    SSH server's normal ending, mapped to 0 below.
    """
    # ``children`` maps a server's name to its pid; ``alive`` is the
    # reverse, so a pid can be looked up when it exits.
    alive = {pid: name for name, pid in children.items()}
    first = None
    kill_deadline = None
    while alive:
        if kill_deadline is not None and time.time() > kill_deadline:
            for pid, name in list(alive.items()):
                log(f"sandbox: killing {name} (it ignored SIGTERM)")
                _signal(pid, signal.SIGKILL)
            kill_deadline = None
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            break
        if pid == 0:
            # No server exited yet. A short sleep keeps this from
            # spinning on the CPU while the sandbox is idle.
            time.sleep(0.5)
            continue
        name = alive.pop(pid, None)
        if name is None:
            continue
        code = os.waitstatus_to_exitcode(status)
        log(f"sandbox: {name} exited (exit_code={code})")
        if first is None:
            first = (name, code)
            for other_pid, other_name in list(alive.items()):
                log(f"sandbox: stopping {other_name} ({name} exited)")
                _signal(other_pid, signal.SIGTERM)
            kill_deadline = time.time() + SANDBOX_STOP_GRACE_S
    if first is None:
        return 0
    name, code = first
    if name == "sshd" and code == 255:
        # The one-shot SSH server's normal ending. sshd -i exits
        # 255 when the session ends with an SSH-level disconnect
        # (a logout) and 0 when the connection dies underneath it
        # (verified against the image's sshd, both cases), which is
        # backwards from what the numbers suggest but is what the
        # binary does. A logout is the sandbox ending the way it
        # was designed to, so the container reports success rather
        # than a failure nobody acted on; a genuine sshd fault is
        # still visible in the container log (-e) and does not end
        # with this code.
        return 0
    return code


def _install_termination_handler(children):
    """Forward a termination signal to the servers.

    A termination signal has to reach the servers, or they are
    killed by the runtime's SIGKILL a few seconds later, with the
    SSH session's pty left dangling.
    """
    def handler(signum, _frame):
        log(f"sandbox: signal {signum} -- stopping the servers")
        for pid, name in children.items():
            _signal(pid, signal.SIGTERM)
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)


def _container_state(pod_json, name):
    """Extract a container's state from the pod JSON.

    Returns a dict with keys: terminated (bool), waiting (bool),
    ready (bool), waiting_reason (str), exit_code (int).
    Returns None if the container is not yet visible in
    containerStatuses (polling may start before the other
    containers' status is populated).
    """
    pod = json.loads(pod_json)
    for cs in pod.get("status", {}).get("containerStatuses", []):
        if cs.get("name") != name:
            continue
        state = cs.get("state", {})
        waiting = state.get("waiting") or {}
        terminated = state.get("terminated") or {}
        return {
            "terminated": bool(terminated),
            "waiting": bool(waiting),
            "ready": bool(cs.get("ready")),
            "waiting_reason": waiting.get("reason", ""),
            "exit_code": terminated.get("exitCode"),
        }
    return None


def _pod_creation_timestamp(pod_json):
    pod = json.loads(pod_json)
    value = pod["metadata"]["creationTimestamp"]
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def cleanup():
    """Watch the sandbox container and delete the pod once it is
    gone.

    The main container runs both servers (the web terminal and the
    SSH server), so there is one container to watch: the pod is
    deleted when it terminates. The normal path is the user closing
    the browser, which ends ttyd and with it the sandbox.

    One `kubectl get -o json` subprocess per poll, with the state
    extraction done in-process.
    """
    namespace = os.environ["SHOGGOTH_NAMESPACE"]
    pod_name = os.environ["SHOGGOTH_POD_NAME"]
    created_at = None
    deadline = None
    # Track the first time each termination signal was observed.
    # The first signal starts the grace timer; once that timer
    # elapses, the pod is deleted.
    seen_terminated_at = 0.0
    seen_not_ready_at = 0.0
    # Why the pod is being deleted. Set by the branch that breaks
    # the loop, and logged right before the delete so the
    # diagnostic (and the container's own log) says which condition
    # ended the sandbox.
    delete_reason = "cleanup deadline reached"
    while created_at is None or time.time() < deadline:
        try:
            proc = run(["kubectl", "get", "pod", pod_name, "-n", namespace,
                        "-o", "json"], capture_output=True, text=True)
            pod_json = proc.stdout
        except subprocess.CalledProcessError as e:
            stderr = (e.stderr.decode() if isinstance(e.stderr, bytes)
                      else (e.stderr or ""))
            log(f"cleanup: kubectl get pod failed: {stderr.strip()}; "
                f"retrying")
            time.sleep(10)
            continue
        # Already deleted by something else -- exit rather than loop
        # forever.
        if not pod_json or pod_json.strip() in ("", "{}"):
            log("cleanup: pod gone, exiting")
            return
        if created_at is None:
            try:
                created_at = _pod_creation_timestamp(pod_json)
            except (KeyError, TypeError, ValueError, AttributeError) as e:
                log(f"cleanup: invalid pod creation timestamp: {e}; "
                    f"retrying")
                time.sleep(CLEANUP_POLL_S)
                continue
            deadline = created_at + CLEANUP_MAX_LIFETIME_S
            if time.time() >= deadline:
                break
        state = _container_state(pod_json, SANDBOX_CONTAINER)
        if state is None:
            # the container is not yet visible -- wait.
            time.sleep(CLEANUP_POLL_S)
            continue
        # 1) the container exited cleanly. Common path: the user
        # closed the browser, ttyd --once exited, the supervisor
        # stopped the SSH server with it and the container
        # terminated. Wait CLEANUP_GRACE_S so the post-Ready
        # diagnostics can read the container state.
        if state["terminated"]:
            if seen_terminated_at == 0:
                seen_terminated_at = time.time()
                log(f"cleanup: {SANDBOX_CONTAINER} terminated, waiting "
                    f"{CLEANUP_GRACE_S}s grace before delete")
            if (time.time() - seen_terminated_at) >= CLEANUP_GRACE_S:
                delete_reason = (f"{SANDBOX_CONTAINER} terminated "
                                 f"(exit_code={state['exit_code']})")
                break
            time.sleep(5)
            continue
        # 2) the container is waiting with a non-transient reason.
        # CrashLoopBackOff, ImagePullBackOff, ErrImagePull,
        # CreateContainerError all surface here -- any of them
        # means it is not running and never will be without
        # operator intervention.
        if state["waiting"]:
            if seen_terminated_at == 0:
                seen_terminated_at = time.time()
                log(f"cleanup: {SANDBOX_CONTAINER} waiting "
                    f"(reason={state['waiting_reason']}), "
                    f"waiting {CLEANUP_GRACE_S}s grace before delete")
            if (time.time() - seen_terminated_at) >= CLEANUP_GRACE_S:
                delete_reason = (f"{SANDBOX_CONTAINER} waiting "
                                 f"(reason={state['waiting_reason']})")
                break
            time.sleep(5)
            continue
        # 3) the container is alive but unresponsive. The
        # livenessProbe budget is 30 s (initialDelay 900 + period
        # 10 + failureThreshold 3); not-ready for longer than the
        # not-ready budget is well past that budget and indicates
        # the container is hung in a way it has not been restarted
        # out of yet (e.g. accepted the TCP connection but never
        # responded to the HTTP probe).
        if not state["ready"]:
            if seen_not_ready_at == 0:
                seen_not_ready_at = time.time()
            not_ready_elapsed = time.time() - seen_not_ready_at
            if not_ready_elapsed >= CLEANUP_NOT_READY_BUDGET_S:
                if seen_terminated_at == 0:
                    seen_terminated_at = time.time()
                    log(f"cleanup: {SANDBOX_CONTAINER} not-ready for "
                        f"{int(not_ready_elapsed)}s, waiting "
                        f"{CLEANUP_GRACE_S}s grace before delete")
                if (time.time() - seen_terminated_at) >= CLEANUP_GRACE_S:
                    delete_reason = (f"{SANDBOX_CONTAINER} not-ready for "
                                     f"{int(not_ready_elapsed)}s")
                    break
                time.sleep(5)
                continue
        else:
            seen_not_ready_at = 0
        time.sleep(CLEANUP_POLL_S)
    # --grace-period=0 skips the graceful-shutdown SIGTERM phase so
    # the delete completes promptly even though this kubectl runs
    # inside the pod being deleted (a graceful delete would stall
    # waiting for the container issuing it to terminate,
    # deadlocking the deletion).
    log(f"cleanup: deleting pod {pod_name} after "
        f"{int(time.time() - created_at)}s -- {delete_reason}")
    try:
        run(["kubectl", "delete", "pod", pod_name, "-n", namespace,
             "--grace-period=0", "--ignore-not-found"])
    except subprocess.CalledProcessError as e:
        # Already deleted (race with an external delete). Treat as
        # success.
        stderr = (e.stderr.decode() if isinstance(e.stderr, bytes)
                  else (e.stderr or ""))
        log(f"cleanup: kubectl delete pod returned non-zero "
            f"({stderr.strip()}); assuming already deleted")


def main():
    parser = argparse.ArgumentParser(prog="sandbox")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser(
        "wait-bootstrap",
        help="init container: wait for K8s externalsecrets to reach "
             "Ready",
    )
    sub.add_parser(
        "init-perms",
        help="init container: chown+chmod the git-cred emptyDir",
    )
    p_sandbox = sub.add_parser(
        "sandbox",
        help="main container: wait for git-cred, materialize the "
             "workspace, run the SSH server and the web terminal",
    )
    p_sandbox.add_argument("--repo", default="",
                           help="Project repository full name (owner/name)")
    p_sandbox.add_argument("--type", default="",
                           choices=["", "standalone", "ccws"],
                           help="Whether the project repository is a plain "
                                "repository or a ccws workspace")
    p_sandbox.add_argument("--branch", default="",
                           help="PR head branch to check out")
    p_sandbox.add_argument("--pr", default="",
                           help="PR number (the pull/<n>/head fallback)")
    p_sandbox.add_argument("--pr-repo", default="",
                           help="Base repository full name of the PR")
    p_sandbox.add_argument("--subrepo", default="",
                           help="Sub-repository of a workspace the PR "
                                "touches")
    sub.add_parser(
        "cleanup",
        help="sidecar: watch the sandbox container, delete the pod when "
             "it is dead",
    )
    args = parser.parse_args()
    code = {
        "wait-bootstrap": lambda: wait_bootstrap(),
        "init-perms": lambda: init_perms(),
        "sandbox": lambda: sandbox(args.repo, args.type, args.branch,
                                    args.pr, args.subrepo, args.pr_repo),
        "cleanup": lambda: cleanup(),
    }[args.cmd]()
    # The sandbox subcommand returns the exit code of the server
    # that ended the sandbox; the others return None (exit 0).
    sys.exit(code)


if __name__ == "__main__":
    main()
