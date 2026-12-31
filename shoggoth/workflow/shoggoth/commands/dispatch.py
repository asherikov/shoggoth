# -*- coding: utf-8 -*-
"""Part of the shoggoth workflow package; see the package __init__ for the module map."""
import hashlib
import json
import os
import secrets as _secrets
import sys
import time

from ..util import CI_FAILURE_BRANCH_PREFIX, decode_payload, die, log, run
from .base import CommandBase
from ..project import ProjectResolver
from ..state import params
from ..workspace import REPO_TYPE_WORKSPACE
from . import slash_commands


# ----- sandbox runtime -----------------------------------------------
# The four sandbox-pod lifecycle scripts (init: wait-bootstrap +
# init-git-cred-perms; main: sandbox; sidecar: cleanup) are a single
# Python module at ``shoggoth/workflow/sandbox.py``
# (subcommands: ``wait-bootstrap``, ``init-perms``, ``sandbox``,
# ``cleanup``), mounted into the sandbox pod at
# ``/shoggoth/workflow-scripts/`` via a hostPath volume (the
# host-state step rsyncs the repo's ``workflow/`` tree to the
# cluster node). Each container invokes python3 with the
# subcommand and (for the sandbox subcommand) the user-controlled
# ``--repo`` and ``--branch`` values as separate argv items
# -- so the shell-injection RCE (the branch name
# interpolated into a shell argument, reachable from any Gitea
# user with write access on the base repo) is closed by
# construction: the containers invoke python3 directly and no
# shell is involved. Neither image carries the workflow scripts
# (data/dockerfiles/slave and data/dockerfiles/tools have no COPY/ADD
# for them), so the hostPath mount is the only way any
# container -- init, main, or sidecar -- reaches this module.
SANDBOX_PATH = "/shoggoth/workflow-scripts/sandbox.py"


class _SandboxPodNotReadyError(Exception):
    """Raised when the sandbox pod never became Ready.

    Surfaced as a regular ``Exception`` (not via ``die()`` /
    ``SystemExit``) so the surrounding ``except Exception``
    clause in ``_handle_sandbox`` runs and the diagnostic
    reaches the dispatcher's stdout (Argo captures it in
    the workflow log) before the load-bearing ``die()`` runs.
    ``die()`` raises ``SystemExit``, which inherits from
    ``BaseException`` (NOT ``Exception``), so a ``die()``
    inside ``_wait_sandbox_ready`` propagates straight
    through the except block and the diagnostic is never
    written anywhere -- the user has to dig through the
    Argo logs to find out the sandbox failed, and even
    then the post-mortem races the cleanup sidecar's
    deletion.

    The exception carries the diagnostic blob (describe
    output + per-container logs + pre-wait snapshot
    fallback) so the dispatcher has something concrete to
    log on the failure path. The PR comment is a short
    plain pointer -- the user is sent to the Argo
    workflow log for the actual diagnostic.
    """

    def __init__(self, sandbox_id, diagnostic):
        self.sandbox_id = sandbox_id
        self.diagnostic = diagnostic
        super().__init__(
            f"sandbox pod {sandbox_id} did not become Ready "
            f"within the dispatcher's wait budget")


class DispatchCommand(CommandBase):
    """Validates the inbound webhook event and decides whether the
    worker step -- a separate pod that does the heavy lifting (git
    clone, agent run, git push) -- is actually needed.

    Actionable worker commands pass through here. The worker
    repeats its own checks as defence in depth in case state changes
    between dispatch and worker start.

    The dispatcher also writes two argo workflow outputs read by
    the DAG's `worker` step:

      * ``command`` -- the original command string (`pr-update`,
        `task`, `ci-failure`, `pr-merged`). Echoed back to the worker
        so the worker's argv carries the command name.
      * ``should_run_worker`` -- the string `"true"` or `"false"`.
        The worker step is gated on this via the DAG `when:`
        condition. The dispatcher-owned handlers (`sandbox`, `help`)
        set it to `"false"` because their whole lifecycle runs in
        the dispatch step: the dispatcher kubectl-applies a sandbox
        pod, posts its URL, waits for terminal, cleans up
        (`sandbox`); posts the slash-command catalog (`help`).
        `pr-merged` sets it to `"true"` once the merge is validated
        and a task is resolved: the dispatch step never alters a
        task or a pull request, so the worker's ``PrMergedCommand``
        owns the Redmine transition, the confirmation comment, and
        the basic-memory consolidation. The not-actionable paths
        still emit `"false"`.

    Failure mode (exit 1, NOT exit 0): the ``sandbox`` handler
    ``die()``s on any kubectl / payload / post_pr_comment
    failure so the Argo workflow is marked Failed. This is
    deliberate -- a silent exit 0 with no sandbox running is
    exactly the misleading-success failure mode the user
    reported (``dispatcher logs an error ... but succeeds``),
    so every sandbox bringup error path terminates with a
    load-bearing ``die()``. The other handlers (``task`` /
    ``ci-failure`` / ``pr-update`` / ``pr-merged``) exit 0 on the
    legitimate "not actionable" path; only true errors (``missing task
    ID``, ``unknown command``) ``die()``.

    Output emission: the dispatcher writes each output value to a
    file at the path declared by the dispatch template's
    `outputs.parameters[*].valueFrom.path`. The paths are static
    (one per declared output) so they can be referenced from the
    workflow template; ``_emit_output`` writes to the matching
    ``OUTPUT_PATHS[name]``.
    """

    # Dispatcher's workflow outputs. Keyed by the argo
    # ``outputs.parameters[*].name`` in the
    # `command-handler` DAG.
    OUTPUTS = ("command", "should_run_worker", "result")

    # File paths the dispatcher writes each output to.
    OUTPUT_PATHS = {
        "command": "/tmp/dispatch-cmd",
        "should_run_worker": "/tmp/dispatch-should-run-worker",
        "result": "/tmp/dispatch-result",
    }

    def __init__(self, args, gitea, redmine):
        self.args = args
        self.gitea = gitea
        self.redmine = redmine
        # The original command (pr-update, task, ci-failure,
        # sandbox, pr-merged) arrives as dispatch.py's first positional
        # argument. An empty value is an input error rather than
        # a no-op: the template always supplies it, so an empty
        # one means the binding misconfigured the ``command``
        # parameter, and silently falling through to the
        # ``unknown command`` branch below would report a
        # misleading ``original_command=''``.
        self.original_command = args.original_command
        if not self.original_command:
            die("dispatch: original command is required (the dispatch "
                 "template's `dispatch` task passes it as argv[1])")
        # The Gitea payload is needed for every command except
        # ``task`` (which reads the Redmine task ID via CLI
        # instead -- see ``cli.py`` -- and never inspects the
        # Gitea webhook body). ``ci-failure`` reads
        # ``workflow_run.conclusion``; ``pr-update`` reads the
        # comment action / body / sender; ``sandbox`` reads
        # ``repository.full_name`` / ``pull_request.number`` /
        # ``pull_request.head.ref`` to populate the per-sandbox
        # pod manifest and Service URL; ``help`` reads the
        # same to determine the PR to post the catalog comment
        # to; ``pr-merged`` reads ``action`` /
        # ``pull_request.merged`` / ``pull_request.head.ref`` /
        # ``pull_request.html_url`` to validate the merge and
        # resolve the task behind the branch. ``sandbox`` belongs in
        # the load list: its handler
        # dereferences ``repository.full_name`` /
        # ``pull_request.number`` / ``pull_request.head.ref``
        # through ``Gitea.get_repo_full_name``, which raises
        # ``AttributeError: 'NoneType' object has no attribute
        # 'get'`` on an unloaded payload. ``Gitea._payload``
        # defaults to ``{}`` as defence-in-depth, but the
        # payload has to be loaded to populate the actual
        # fields -- loading an empty / Redmine-only payload is
        # a no-op cost).
        if self.original_command in ("ci-failure", "pr-update",
                                      "sandbox", "help",
                                      "pr-merged"):
            self.gitea.load_payload()

    def execute(self):
        log(f"dispatch: original_command={self.original_command}")
        self._emit_output("command", self.original_command)
        self._emit_output("result", "")

        # The single Gitea binding (gitea-pr-update-binding.yaml)
        # always passes ``original_command == "pr-update"``; slash-
        # command body-shape routing for ``/sandbox`` and ``/help``
        # happens inside ``_handle_pr_update`` so the body is
        # inspected only once and not in the binding's expr-lang
        # selector. ``task``, ``ci-failure`` and ``pr-merged``
        # arrive as distinct ``original_command`` values from their
        # own bindings (redmine-task-processor, gitea-ci-failure
        # and gitea-pr-merged respectively).
        if self.original_command == "task":
            self._handle_task()
            return
        if self.original_command == "ci-failure":
            self._handle_ci_failure()
            return
        if self.original_command == "pr-update":
            self._handle_pr_update()
            return
        if self.original_command == "pr-merged":
            self._handle_pr_merged()
            return
        if self.original_command == "shoggoth-sandbox":
            self._handle_shoggoth_sandbox()
            return
        die(f"dispatch: unknown command {self.original_command!r} "
            f"(add a branch in DispatchCommand.execute)")

    # ----- per-command validation -------------------------------------

    def _handle_task(self):
        """Validate the Redmine task before booting the worker.

        Mirrors the worker's ``Shoggoth._check_task_actionable``:
        status must be ``In Progress`` AND the assignee must be
        the slave. The worker keeps its own copy of the check
        (defence-in-depth). The check here is fast-fail -- a
        non-actionable task exits 0 from the dispatcher, the
        worker is never started, and the argo workflow is marked
        Succeeded (not Failed).
        """
        task_id = self.args.task_id
        if task_id is None or not str(task_id).isdigit():
            die("dispatch: task command requires a numeric task ID")
        log(f"dispatch: task: validating task_id={task_id}")
        task = self.redmine.get_issue(task_id)
        if task is None:
            log(f"dispatch: task: redmine.get_issue returned None "
                f"for task_id={task_id}; exiting 0 (not actionable)")
            self._emit_output("should_run_worker", "false")
            sys.exit(0)
        status_name = (task.get("status") or {}).get("name")
        slave_user_login = params.shoggoth_slave_user
        assigned_to = task.get("assigned_to") or {}
        assigned_to_id = assigned_to.get("id")
        assigned_to_login = assigned_to.get("login")
        if assigned_to_login is None and assigned_to_id is not None:
            assigned_to_login = self.redmine.get_user_login(
                assigned_to_id)
        if status_name != "In Progress":
            log(f"dispatch: task: task_id={task_id} status={status_name!r} "
                f"(expected 'In Progress'); exiting 0 (not actionable)")
            self._emit_output("should_run_worker", "false")
            sys.exit(0)
        if assigned_to_login != slave_user_login:
            log(f"dispatch: task: task_id={task_id} "
                f"assignee_login={assigned_to_login!r} "
                f"(expected {slave_user_login!r}); exiting 0 "
                f"(not actionable)")
            self._emit_output("should_run_worker", "false")
            sys.exit(0)
        log(f"dispatch: task: task_id={task_id} is actionable")
        self._emit_output("should_run_worker", "true")

    def _handle_ci_failure(self):
        """Validate the CI workflow_run payload before booting
        the worker.

        Mirrors the worker's ``CiFailureCommand.execute`` gates:
        failed runs repair CI; successful runs merge a repair branch.
        The worker keeps its own copy (defence-in-depth).
        """
        branch = self.gitea.get_ci_branch()
        conclusion = self.gitea.get_ci_conclusion()
        log(f"dispatch: ci-failure: conclusion={conclusion!r}")
        if conclusion == "success":
            if not branch.startswith(CI_FAILURE_BRANCH_PREFIX):
                log("dispatch: ci-failure: successful run is not for a "
                    "repair branch; exiting 0 (not actionable)")
                self._emit_output("should_run_worker", "false")
                sys.exit(0)
        elif conclusion != "failure":
            log("dispatch: ci-failure: conclusion is neither 'failure' nor "
                "'success'; exiting 0 (not actionable)")
            self._emit_output("should_run_worker", "false")
            sys.exit(0)
        resolver = ProjectResolver(self.gitea, self.redmine,
                                   params.shoggoth_domain)
        manifest = resolver.manifest_for_ci_branch(
            branch, self.gitea.get_repo_full_name())
        if not manifest.get("features", {}).get("ci_failures", True):
            log("dispatch: ci-failure: disabled by shoggoth.json; "
                "exiting 0 (not actionable)")
            self._emit_output("should_run_worker", "false")
            return
        self._emit_output("should_run_worker", "true")

    def _handle_pr_update(self):
        """Route a pr-update event by comment body shape.

        The ``gitea-pr-update`` binding subscribes to review,
        review_request and comment events. Created comment bodies are
        parsed as complete slash-command sequences:

          * Every command in a dispatcher-owned sequence (``/sandbox``,
            ``/help``) runs in body order; the worker is skipped.
          * Every command in a worker-owned sequence (``/do``, ``/review``,
            ``/squash``, ``/rebase`` or ``/drop``) -> pass-through.
          * Mixed dispatcher/worker sequences and unsupported commands
            are ignored without starting either side.
          * ``review_requested`` -> pass-through for the automatic
            review flow.
          * ``submitted`` or ``reviewed`` with a review -> pass-through
            for ``/do`` commands in the submitted review's comments.
          * Everything else -> ignored without starting the worker.

        The manifest's ``pull_requests`` feature gate applies before
        either owner runs.
        """
        # Only created comments can carry slash commands. This gate
        # must precede dispatcher-owned handlers so edited or deleted
        # ``/help`` and ``/sandbox`` comments remain inert.
        payload = self.gitea._payload
        if self.gitea.is_event_by_slave_user():
            log("dispatch: pr-update: ignoring slave-authored event")
            self._emit_output("should_run_worker", "false")
            return
        comment = payload.get("comment") or None
        if comment is not None and payload.get("action") != "created":
            log("dispatch: pr-update: ignoring comment action "
                f"{payload.get('action')!r}")
            self._emit_output("should_run_worker", "false")
            return

        sequence = self._slash_command_sequence_from_body()
        dispatcher_sequence = False
        if comment is None:
            if payload.get("action") == "review_requested":
                pass
            elif (payload.get("action") in ("submitted", "reviewed")
                  and payload.get("review")):
                pass
            else:
                log("dispatch: pr-update: ignoring non-comment event")
                self._emit_output("should_run_worker", "false")
                return
        elif sequence is None:
            log("dispatch: pr-update: ignoring non-command comment")
            self._emit_output("should_run_worker", "false")
            return
        else:
            handlers = {cmd.name: cmd.handler
                        for cmd in slash_commands.SUPPORTED_COMMANDS}
            owners = {handlers[name] for name, _ in sequence}
            if owners == {"dispatcher"}:
                dispatcher_sequence = True
            elif owners != {"worker"}:
                log("dispatch: pr-update: ignoring mixed dispatcher/worker "
                    "command sequence")
                self._emit_output("should_run_worker", "false")
                return

        repo_full_name = self.gitea.get_repo_full_name()
        resolver = ProjectResolver(self.gitea, self.redmine,
                                   params.shoggoth_domain)
        manifest = resolver.manifest_for_branch(
            self.gitea.get_pr_branch(), repo_full_name)
        if not manifest.get("features", {}).get("pull_requests", True):
            log("dispatch: pr-update: disabled by shoggoth.json; "
                "exiting 0 (not actionable)")
            self._emit_output("should_run_worker", "false")
            return

        if dispatcher_sequence:
            for name, body in sequence:
                if name == "sandbox":
                    self._handle_sandbox(body)
                else:
                    self._handle_help()
            return

        log("dispatch: pr-update: pass-through")
        self._emit_output("should_run_worker", "true")

    def _handle_pr_merged(self):
        """Validate a merged PR and hand it to the worker.

        Triggered by the ``gitea-pr-merged`` binding: Gitea's
        ``pull_request`` event with ``action == "closed"`` and
        ``pull_request.merged == true``. The binding's selector is
        the cheap pre-filter (every other ``pull_request``
        transition is dropped before any pod is created); this
        handler re-validates both fields as defence in depth, then
        resolves the task the PR's branch names -- the same
        branch-to-task match the pr-update worker performs through
        ``Redmine.find_task_for_branch``.

        Read-only handler: the dispatch step never alters a task or
        a pull request. Everything that writes -- the Redmine
        transition to ``Closed``, the confirmation comment, and the
        basic-memory consolidation -- runs in the worker's
        ``PrMergedCommand``. This handler only decides
        actionability and emits ``should_run_worker=true`` so the
        worker runs; the worker repeats both checks as defence in
        depth.

        Exit paths:
          * not a merged close (defence-in-depth re-check failed) --
            log + exit 0, not actionable.
          * branch names no task (no project match, no subject
            match, unreachable issue list) -- log + exit 0, not
            actionable. A PR that is not a task branch is a normal
            occurrence (manual PRs, forks, mirror syncs), so it is
            not an error.
          * task resolved -- the worker owns the transition and the
            consolidation; a failure there ``die()``s so the
            workflow is marked Failed rather than reporting a
            misleading success.
        """
        action = self.gitea.get_pr_action()
        merged = (self.gitea._payload.get("pull_request") or {}).get("merged")
        repo_full_name = self.gitea.get_repo_full_name()
        pr_number = self.gitea.get_pr_number()
        pr_branch = self.gitea.get_pr_branch()
        log(f"dispatch: pr-merged: action={action} merged={merged} "
            f"repo={repo_full_name} pr={pr_number} branch={pr_branch}")
        if action != "closed" or not merged:
            log("dispatch: pr-merged: payload is not a merged close; "
                "exiting 0 (not actionable)")
            self._emit_output("should_run_worker", "false")
            sys.exit(0)
        task = self.redmine.find_task_for_branch(pr_branch, repo_full_name)
        if task is None:
            log(f"dispatch: pr-merged: no redmine task matches branch "
                f"{pr_branch!r}; exiting 0 (not actionable)")
            self._emit_output("should_run_worker", "false")
            sys.exit(0)
        task_id = task.get("id")
        log(f"dispatch: pr-merged: task_id={task_id} "
            f"status={(task.get('status') or {}).get('name')!r}; "
            f"handing to worker (read-only dispatch)")
        self._emit_output("should_run_worker", "true")

    def _slash_command_sequence_from_body(self):
        comment = self.gitea._payload.get("comment") or {}
        body = (comment.get("body") or "").strip()
        bodies = slash_commands.slash_command_bodies(body)
        if bodies is None:
            return None
        handlers = {cmd.name: cmd.handler
                    for cmd in slash_commands.SUPPORTED_COMMANDS}
        sequence = []
        for command_body in bodies:
            name = command_body.split(None, 1)[0][1:]
            if name not in handlers:
                return None
            sequence.append((name, command_body))
        return sequence

    def _detect_slash_command_from_body(self):
        """Return ``"sandbox"`` / ``"help"`` / ``None``.

        Reads ``payload.comment.body`` and matches the
        dispatcher's slash-command surface:

          * ``"/sandbox"`` or ``"/sandbox <distro>"`` ->
            ``"sandbox"``.
          * ``"/help"`` -> ``"help"`` (exact match; same
            contract).
          * Anything else (other comments, reviews,
            review_requests) -> ``None``.

        Body is trimmed before parsing so leading / trailing
        whitespace doesn't silently break command detection —
        a user who types ``"/help "`` (with a trailing space)
        still triggers the help post. Multi-line sequences return
        ``None``; ``_handle_pr_update`` routes those separately.
        """
        sequence = self._slash_command_sequence_from_body()
        if sequence and len(sequence) == 1 and sequence[0][0] in (
                "sandbox", "help"):
            return sequence[0][0]
        return None

    def _handle_help(self):
        """Post the slash-command catalog as a PR comment.

        Triggered by a ``/help`` PR comment. The dispatcher
        is the SOLE owner of the catalog (see
        ``shoggoth/workflow/shoggoth/commands/slash_commands.py``
        -- ``SUPPORTED_COMMANDS`` and ``format_help_text()``).

        Like ``_handle_sandbox``, this is a dispatcher-only
        handler: the worker step is skipped via
        ``should_run_worker=false``. A static catalog post does
        not justify the worker's image pull + agent init cost.

        Trust gate: mirrors the pr-update worker's
        ``_handle_slash_command`` exactly. Posting the
        catalog is read-only, but the catalog itself names
        the surface (e.g. ``/drop <sha> [<sha> ...]`` syntax,
        the ``/sandbox`` sshd endpoint) -- a non-trusted
        user with PR-write access who could otherwise trigger
        ``/help`` would gain a probe channel to enumerate
        what the trusted humans can do, and the worker
        code's own comment cited exactly that
        ("posting a PR-visible 'not authorized' message
        would leak the existence of the command names and
        give unauthenticated users a probe channel") --
        so the rejection is silent, just like the worker.
        The check is a duplication of the worker's because
        the dispatcher route bypasses the worker entirely;
        the only alternative is a binding-level filter,
        but the binding's expr-lang cannot read
        ``params.shoggoth_trusted_users`` (a runtime
        config value), so the check has to live here.
        """
        # Trust gate (mirrors pr_update.PrUpdateCommand.
        # _handle_slash_command's gate; the dispatcher
        # route bypasses the worker, so the check has to
        # be duplicated here).
        comment = self.gitea._payload.get("comment") or {}
        author = (comment.get("user") or {}).get("login") or ""
        trusted_users = set(
            (params.shoggoth_trusted_users or "").split(","))
        trusted_users.discard("")
        if not author or author not in trusted_users:
            log(f"dispatch: help: rejecting /help from "
                f"non-trusted user {author!r} "
                f"(allowed={sorted(trusted_users)})",
                file=sys.stderr)
            return

        repo_full_name = self.gitea.get_repo_full_name()
        pr_number = self.gitea.get_pr_number()
        body = slash_commands.format_help_text()
        result = self.gitea.post_pr_comment_attributed(
            repo_full_name, pr_number, body)
        if result is None:
            # Same fail-loud contract as ``_handle_sandbox``:
            # the dispatcher is the entire lifecycle of the
            # ``/help`` command, and a silent success on a
            # failed post would leave the user with no
            # discoverability surface -- the very thing
            # ``/help`` is supposed to fix. ``die()``
            # surfaces the failure in the Argo log and
            # marks the workflow Failed so the operator
            # can investigate (Gitea API auth / quota /
            # repo-permission issues all land here).
            log("dispatch: help: WARNING failed to post PR "
                "comment with the help catalog",
                file=sys.stderr)
            die("help: pod is Ready but PR comment with the "
                "catalog was not posted -- user has no way "
                "to discover the supported slash commands")
        # Worker step is unnecessary for a static catalog
        # post; skipping it avoids the 60-90 s
        # ``slave:noble`` image pull on a cold cache.
        self._emit_output("should_run_worker", "false")

    def _handle_sandbox(self, command_body=None):
        """Launch a per-request sandbox pod + Service and post its URL.

        Triggered by a ``/sandbox [distro]`` PR comment. The dispatcher
        creates a unique ``sandbox-<id>`` Pod (git-cred sidecar +
        sandbox container, which materializes the project's ccws
        workspace, checks the PR's head ref out in it and then runs
        the web terminal and the SSH server in it) and a
        matching ``sandbox-<id>`` Service. The URL
        is posted as a PR comment so the requesting user can
        open the sandbox in a browser.

        Lifecycle:

          * User opens URL -> browser resolves
            ``sandbox-<id>.${SHOGGOTH_DOMAIN}`` against
            the host's DNS (an external CoreDNS rewrite maps the
            user-facing suffix to the in-cluster Service) -> kube-proxy
            DNATs the Service's port 80 to the container's
            unprivileged ttyd port -> ttyd WebSocket
            on the pod. No nginx hop.
          * User closes the browser -> ttyd ``--once`` exits.
          * Main container exits 0; pod's ``restartPolicy:
            Never`` keeps it from restarting.
          * The ``cleanup`` sidecar (the ``cleanup`` subcommand
            of ``shoggoth/workflow/sandbox.py``,
            invoked via ``SANDBOX_PATH``) sees the
            pod's ``status.phase`` transition to a terminal
            state and runs ``kubectl delete pod
            --grace-period=0``, removing the pod from the
            API server. The sandbox pod uses the sidecar's
            delete rather than
            ``spec.ttlSecondsAfterFinished`` (rejected by
            older API servers as "unknown field"), so the
            cleanup contract holds on every cluster version
            shoggoth supports.
          * Service's ``ownerReferences`` point at the pod, so
            K8s GC deletes the Service when the pod goes.

        No parallel or lifetime limits: each ``/sandbox [distro]``
        comment creates a fresh pod+service; nothing prunes pods that
        are still Running.

        The handler exits 0 with ``should_run_worker=false`` --
        the dispatcher is the entire sandbox lifecycle.
        """
        # The ``worker`` step of the command-handler DAG is gated on
        # this output parameter, so the file has to exist on EVERY
        # exit path -- including the failure paths, which end in
        # ``die()`` (SystemExit, which the ``except Exception``
        # clause inside does not catch). Without it the Argo
        # executor logs "cannot save parameter, does not exist" for
        # /tmp/dispatch-should-run-worker, and the workflow's
        # parameter resolution fails even though the dispatcher did
        # its job (and reported the failure).
        try:
            self._handle_sandbox_inner(command_body)
        finally:
            self._emit_output("should_run_worker", "false")

    def _handle_sandbox_inner(self, command_body=None):
        log("dispatch: sandbox: launching per-request sandbox pod")
        try:
            distro = self._sandbox_distro_from_body(command_body)
            sandbox_id = self._sandbox_id()
            sandbox_url = self._sandbox_url_for(sandbox_id)
            # PR-comment repo (base) -- this is where the
            # /sandbox URL is posted and where the comment
            # is visible. Stays as the base repo on every
            # PR (Gitea posts PR comments under the base
            # repo, not the head).
            repo_full_name = self.gitea.get_repo_full_name()
            pr_number = self.gitea.get_pr_number()
            pr_branch = self.gitea.get_pr_branch()
            # The project repository -- the one that carries the
            # workspace layout -- is resolved the way the PR-comment
            # and the Redmine-task worker resolve it, so the sandbox
            # materializes the same workspace they do. The project's
            # repository, not the PR's head repository: the project
            # carries the layout, and the PR's head ref is checked
            # out on top of it (the head repository of a fork PR is
            # the contributor's fork and carries no workspace at
            # all).
            resolver = ProjectResolver(self.gitea, self.redmine,
                                       params.shoggoth_domain)
            project_repo, _ = resolver.repo_for_branch(
                pr_branch, repo_full_name)
            if not project_repo:
                # No Redmine project matched the branch: fall back to
                # the PR's own repository, which is what the sandbox
                # clones.
                project_repo = repo_full_name
            repo_type = resolver.repo_type(project_repo)
            # The PR's head ref is checked out in the repository it
            # belongs to: the project itself for a plain repository,
            # the sub-repository it touches for a workspace.
            sub_repo = self._sandbox_sub_repo(repo_full_name, pr_number,
                                              repo_type, project_repo)
            log(f"dispatch: sandbox: id={sandbox_id} "
                f"repo={repo_full_name} "
                f"project_repo={project_repo} "
                f"type={repo_type} "
                f"pr={pr_number} branch={pr_branch} "
                f"sub_repo={sub_repo or '-'}")

            # No per-sandbox credential is generated: the
            # slave image (shoggoth/data/dockerfiles/slave) sets
            # the ccws account's password, and the PR comment
            # does not carry it -- a PR comment is no place for
            # a credential. The sandbox's SSH daemon runs
            # unprivileged, so it cannot read /etc/shadow
            # itself -- PAM verifies the password through the
            # setuid-root unix_chkpwd helper -- and it accepts a
            # password and nothing else (no public key
            # authentication).
            #
            # Anyone who can reach the per-sandbox Service
            # (cluster + the external DNS rewrite) and knows
            # the password can log in -- the same
            # blast-radius as the existing ttyd web terminal,
            # which is also reachable by anyone with the PR
            # comment URL.
            self._run_sandbox(
                sandbox_id, project_repo, repo_type, pr_branch,
                pr_number, sub_repo, distro, pr_repo=repo_full_name)

            body = self._format_sandbox_pr_comment(
                sandbox_url, sandbox_id)
            result = self.gitea.post_pr_comment_attributed(
                repo_full_name, pr_number, body)
            if result is None:
                # The pod is up but the user has no way to
                # know the URL -- fail loud so the workflow is
                # marked Failed and the user sees the
                # /sandbox action as broken rather than
                # silently succeeding. We log the WARNING
                # first so the operator can see the
                # post_pr_comment return code in the Argo log;
                # ``die`` raises SystemExit which propagates
                # through the outer ``except Exception`` and
                # is NOT swallowed (SystemExit is a
                # BaseException, not an Exception).
                log("dispatch: sandbox: WARNING failed to post "
                    "PR comment with sandbox URL", file=sys.stderr)
                die("sandbox: pod is Ready but PR comment "
                    "with the URL was not posted -- user has "
                    "no way to access the sandbox")
        except _SandboxPodNotReadyError as e:
            # ``_wait_sandbox_ready`` raises this on
            # timeout (NOT die() -- ``die()`` would raise
            # SystemExit, which the ``except Exception``
            # block cannot catch because SystemExit
            # inherits from BaseException, not Exception).
            # The exception carries the diagnostic blob
            # the wait built (``kubectl describe pod`` +
            # per-container ``kubectl logs`` + the last live
            # snapshot fallback). Per the user's sandbox
            # error-feedback contract: the PR comment is a
            # short, plain pointer to the workflow log (no
            # diagnostic blob, no code block -- the user
            # follows the pointer in the argo UI); the full
            # diagnostic goes to the dispatcher's stdout
            # (Argo captures it in the workflow log) where
            # an operator or a future diagnostic tooling run
            # can read it without a 30k char PR-comment size
            # cap.
            log(f"dispatch: sandbox: pod {e.sandbox_id} did "
                f"not become Ready", file=sys.stderr)
            # Emit the FULL diagnostic to the dispatcher
            # pod's stdout (which Argo captures in the
            # workflow log). No cap -- the diagnostic is
            # already bounded by the upstream kubectl
            # call output sizes, and the only consumer
            # here is a human/operator reading the log.
            log("dispatch: sandbox: diagnostic:\n"
                f"{e.diagnostic}", file=sys.stderr)
            # One generic failure comment for both bring-up
            # failure modes (see ``_post_sandbox_failure``):
            # the diagnostic blob above is the detail, the
            # comment is the pointer.
            self._post_sandbox_failure()
            die(f"sandbox: pod {e.sandbox_id} did not become "
                f"Ready within the wait budget; diagnostic "
                f"emitted to dispatcher's stdout (argo log)")
        except Exception as e:
            log(f"dispatch: sandbox: ERROR bringup failed: {e}",
                file=sys.stderr)
            # Best-effort: post the generic failure comment
            # so the user has a pointer in the PR thread
            # (same message as the not-Ready path -- the
            # exception text stays in the log above).
            self._post_sandbox_failure()
            # Fail the workflow, not just the command. The PR
            # comment above gives the user a clean pointer to
            # the reason; die() surfaces it in the Argo log
            # (which Argo uses to mark the step Failed) and
            # stops the rest of the dispatch path from running
            # on a half-completed state. Silently continuing
            # here would mark the workflow Succeeded with no
            # sandbox running -- exactly the
            # misleading-success failure mode the user
            # reported ("dispatcher logs an error ... but
            # succeeds"). Exit 1 here is the load-bearing
            # signal that ``argo-server`` translates to a
            # Failed workflow status in the UI.
            die(f"sandbox: bringup failed: {e}")

    def _run_sandbox(self, sandbox_id, project_repo, repo_type,
                     pr_branch, pr_number, sub_repo, distro, pr_repo=""):
        self._apply_sandbox_pod(
            sandbox_id, project_repo, repo_type, pr_branch,
            pr_number, sub_repo, distro, pr_repo=pr_repo)
        self._apply_sandbox_service(sandbox_id)
        pre_wait_state = self._snapshot_sandbox_pod(sandbox_id)
        self._wait_sandbox_ready(
            sandbox_id, pre_wait_state=pre_wait_state)
        return self._sandbox_url_for(sandbox_id)

    def _handle_shoggoth_sandbox(self):
        try:
            self._handle_shoggoth_sandbox_inner()
        finally:
            self._emit_output("should_run_worker", "false")

    def _handle_shoggoth_sandbox_inner(self):
        event = decode_payload(os.environ["ZULIP_PAYLOAD"])
        message = event["message"]
        parts = message["content"].strip().split()
        if len(parts) != 2 or parts[0] != "/sandbox":
            raise ValueError("shoggoth: usage: /sandbox <distro>")
        distro = self._parse_sandbox_distro(parts)
        sandbox_id = self._sandbox_id(message["id"])
        log(f"dispatch: shoggoth-sandbox: launching sandbox id={sandbox_id} "
            f"distro={distro} without a repository checkout")
        try:
            sandbox_url = self._run_sandbox(
                sandbox_id, None, "", "", None, "", distro)
        except _SandboxPodNotReadyError as e:
            log(f"dispatch: shoggoth-sandbox: pod {e.sandbox_id} did "
                f"not become Ready", file=sys.stderr)
            log(f"dispatch: shoggoth-sandbox: diagnostic:\n"
                f"{e.diagnostic}", file=sys.stderr)
            die(f"shoggoth-sandbox: pod {e.sandbox_id} did not become "
                f"Ready within the wait budget")
        self._emit_output(
            "result",
            self._format_sandbox_pr_comment(sandbox_url, sandbox_id))

    def _post_sandbox_failure(self):
        """Post the one generic ``/sandbox`` failure comment.

        Both bring-up failure modes (the pod never becoming
        Ready, an exception during bring-up) report the same
        way: one plain pointer to the workflow log, no
        diagnostic blob and no per-mode wording. The detail
        -- the ``kubectl describe`` / container-logs
        diagnostic for the not-Ready case, the exception
        text for the bring-up case -- stays in the
        dispatcher's stdout, which Argo captures in the
        workflow log and which is where an operator reads
        it. The PR comment carries the failure category and
        nothing else, so a failed ``/sandbox`` leaves
        exactly one message in the thread.

        The post is best-effort: a dead Gitea at this point
        must NOT mask the caller's load-bearing ``die()``
        (the user wants the workflow Failed, not a silent
        success).
        """
        try:
            self.gitea.post_pr_comment_attributed(
                self.gitea.get_repo_full_name(),
                self.gitea.get_pr_number(),
                "Sandbox creation failed. "
                "See the Argo workflow log for details.")
        except Exception:
            pass

    # ----- sandbox helpers -------------------------------------------

    # Sandbox ID format: 12 hex chars derived from the Gitea
    # comment id + a per-call random nonce. The comment id
    # gives within-Gitea uniqueness; the nonce prevents
    # collisions when two comments land in the same webhook
    # burst. 12 hex chars is enough entropy for a single
    # cluster -- K8s object names are limited to 63 chars and
    # we still need room for the ``sandbox-`` prefix.
    SANDBOX_ID_LEN = 12
    SANDBOX_NAME_PREFIX = "sandbox-"

    # The name of the pod's main container. It runs the whole
    # sandbox -- the workspace materialization, the SSH server and
    # the web terminal -- in one process tree, and the cleanup
    # sidecar watches it by name (the name is handed to the sidecar
    # through the environment, so the two cannot drift apart).
    SANDBOX_CONTAINER_NAME = "sandbox"

    # The web terminal's port inside the container. The terminal
    # runs as the unprivileged ccws user, and a process that dropped
    # to a non-root uid has no capabilities left, so it cannot bind
    # a port below 1024. The Service maps the user-facing port 80
    # onto this one, so the user still reaches the terminal on
    # port 80.
    SANDBOX_TTYD_PORT = 8080

    # The SSH server's port inside the container. Same reasoning as
    # the web terminal's: the daemon runs as the unprivileged ccws
    # user and therefore has no capabilities left, so it cannot
    # bind 22. The Service maps the user-facing port 22 onto this
    # one, so the user's ``ssh ccws@<sandbox-host>`` is unchanged.
    #
    # This must match the port the slave image's sshd_config binds
    # (shoggoth/data/dockerfiles/slave); sandbox.py passes it to the
    # daemon as ``-o Port=...``, so the image's value is only the
    # default.
    SANDBOX_SSHD_PORT = 2222

    # The dispatcher's budget for the sandbox pod to become Ready.
    #
    # It has to cover the whole cold-start chain: the image pull,
    # the init containers, the git-cred sidecar's bootstrap, and the
    # sandbox container's workspace materialization (the project
    # clone + the workspace's sub-repository clones).
    #
    # It also has to stay BELOW the sandbox pod's own lifetimes so
    # the pod is still alive when the wait gives up and the
    # post-wait probes can read its state.
    SANDBOX_READY_TIMEOUT_S = 900
    # How often the wait re-checks the pod and refreshes the
    # diagnostic snapshot.
    #
    # The snapshot is the dispatcher's only source of truth about a
    # pod that the cleanup sidecar deleted while the dispatcher was
    # still waiting for it. A snapshot taken only before the wait
    # starts describes the pod two seconds after it was created --
    # long before any of the failures that actually break the
    # sandbox (the materialization, the PR ref checkout, the
    # image pull) have happened -- so it explains nothing.
    SANDBOX_WAIT_POLL_S = 30

    def _sandbox_distro_from_body(self, command_body=None):
        if command_body is None:
            comment = (self.gitea._payload or {}).get("comment") or {}
            command_body = comment.get("body") or ""
        return self._parse_sandbox_distro(command_body.split())

    def _parse_sandbox_distro(self, parts):
        if len(parts) > 2:
            raise ValueError(
                "sandbox: usage: /sandbox [distro]; supported distros: "
                f"{', '.join(slash_commands.SANDBOX_DISTROS)}")
        distro = (parts[1] if len(parts) == 2
                  else slash_commands.SANDBOX_DEFAULT_DISTRO)
        if distro not in slash_commands.SANDBOX_DISTROS:
            raise ValueError(
                f"sandbox: unsupported Ubuntu distro {distro!r}; "
                f"supported distros: "
                f"{', '.join(slash_commands.SANDBOX_DISTROS)}")
        return distro

    def _sandbox_id(self, event_id=None):
        """Generate a unique sandbox identifier."""
        if event_id is None:
            comment = (self.gitea._payload or {}).get("comment") or {}
            event_id = comment.get("id") or ""
        nonce = _secrets.token_hex(8)
        digest = hashlib.sha256(
            f"{event_id}:{nonce}".encode()).hexdigest()
        return digest[:self.SANDBOX_ID_LEN]

    def _sandbox_name(self, sandbox_id):
        return f"{self.SANDBOX_NAME_PREFIX}{sandbox_id}"

    def _sandbox_url_for(self, sandbox_id):
        """Return the user-facing URL for ``sandbox_id``.

        Points directly at the ``sandbox-<id>`` Service's
        ClusterIP via the user-facing DNS form
        ``sandbox-<id>.${SHOGGOTH_DOMAIN}`` -- PR
        comments are rendered as Markdown and clicked
        from the user's browser, which resolves the
        hostname against the host network's DNS, NOT the
        cluster's. The in-cluster
        ``sandbox-<id>.${SHOGGOTH_NAMESPACE}`` form would
        only resolve from inside the cluster, so anyone
        reading the PR comment outside the k3s network
        (or on a workstation whose DNS isn't wired to the
        cluster) would see a broken link. The
        user-facing form ``sandbox-<id>.${SHOGGOTH_DOMAIN}``
        requires the host to have the external DNS
        suffix wired in (the same constraint the
        ``git.${SHOGGOTH_DOMAIN}`` URL relies on for
        clients on the k3s network). The reverse-proxy
        route in web-internal is intentionally absent
        (removed because direct Service access works for
        the k3s-network case) -- the URL is the
        Service's ClusterIP via the external DNS
        rewrite, the kube-proxy DNATs the Service's port 80
        to the container's ttyd port, and ttyd's WebSocket
        upgrade travels
        end-to-end without an nginx hop in the middle.
        """
        return (
            f"http://sandbox-{sandbox_id}."
            f"{params.shoggoth_domain}/"
        )

    def _format_sandbox_pr_comment(self, sandbox_url, sandbox_id):
        """Build the PR comment body for a successful sandbox.

        Includes the ttyd web URL and the SSH access
        details. The comment deliberately does NOT carry the
        account's password: a PR comment is no place for a
        credential, and the password is the image's (the slave
        image sets the ccws account's password), so it does not
        have to travel with every sandbox.

        The comment deliberately does NOT include the
        sandbox id's host key fingerprint (the user
        will see a "host key changed" warning on first
        connect -- acceptable for the per-sandbox
        host-key model).
        """
        host = f"sandbox-{sandbox_id}.{params.shoggoth_domain}"
        return (
            f"Sandbox ready.\n\n"
            f"**Web terminal (ttyd):** {sandbox_url}\n\n"
            f"**SSH:** `ssh -o "
            f"StrictHostKeyChecking=accept-new ccws@{host}`\n"
        )

    def _sandbox_sub_repo(self, pr_repo, pr_number, repo_type,
                          project_repo):
        """The workspace sub-repository the PR touches, if any.

        A PR against a ccws workspace targets one of the workspace's
        sub-repositories, and the PR's file paths name it. A PR
        against a sub-repository of the workspace targets that
        sub-repository itself: its file paths are relative to the
        sub-repository's own root, so the repository key is resolved
        from the workspace's repository list inside the sandbox.
        Mirrors the worker's ``_resolve_review_repo_dir``: a PR that
        touches exactly one sub-repository is scoped to it, a PR
        that touches several is scoped to the workspace itself.
        """
        if repo_type != REPO_TYPE_WORKSPACE:
            return ""
        if pr_repo and pr_repo != project_repo:
            log(f"dispatch: sandbox: PR is against sub-repo {pr_repo}; "
                "resolving repository key in sandbox")
            return ""
        files = self.gitea.get_pr_files(pr_repo, pr_number) or []
        prefixes = {f["path"].split("/", 1)[0]
                    for f in files if "/" in f.get("path", "")}
        if len(prefixes) == 1:
            return next(iter(prefixes))
        if len(prefixes) > 1:
            log(f"dispatch: sandbox: PR touches {len(prefixes)} "
                f"sub-repos, checking out at the workspace level")
        return ""

    def _apply_sandbox_pod(self, sandbox_id, project_repo=None, repo_type="",
                           pr_branch="", pr_number=None, sub_repo="",
                           distro=slash_commands.SANDBOX_DEFAULT_DISTRO,
                           pr_repo=""):
        """kubectl-apply the sandbox Pod manifest.

        Pod layout:

          * ``git-cred`` sidecar -- same shared sidecar as the
            worker and sandbox pods; populates
            ``/shoggoth/git-cred`` with ssh-keyscan,
            ssh-agent, and git-credential-cache.
          * ``sandbox`` container -- the sandbox itself: it
            materializes the project's ccws workspace (through
            the ``sandbox`` subcommand of
            ``shoggoth/workflow/sandbox.py``: a plain
            repository goes into a subdirectory of the source
            space, a ccws workspace takes the source space over
            and its listed sub-repositories land in
            subdirectories of it), checks the PR's head ref out
            in the repository it belongs to, and then runs the
            two servers side by side: ``sshd -i`` (one
            connection, as the unprivileged ``ccws`` user) and
            ``ttyd --once tmux new-session bash`` (as the
            unprivileged ``ccws`` user, on the unprivileged
            container port the Service maps the user-facing
            port 80 onto). It supervises them: the first one to
            exit ends the sandbox and the other is stopped with
            it. ttyd --once exits 0 when the browser disconnects,
            so the user's closing the tab ends the sandbox just
            as an SSH logout does; ``sshd -i`` exits when its
            one session ends, so an SSH logout ends it too. The
            pod's ``restartPolicy: Never`` means there is no
            CrashLoopBackOff to avoid in the first place.

        ``restartPolicy: Never`` + the ``cleanup`` sidecar is
        the cleanup contract (``spec.ttlSecondsAfterFinished``
        is rejected by clusters running K8s < 1.23, so the
        sidecar's own delete is the portable path).
        """
        namespace = params.shoggoth_namespace
        domain = params.shoggoth_domain
        pod_name = self._sandbox_name(sandbox_id)
        manifest = {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {
                "name": pod_name,
                "namespace": namespace,
                "labels": {
                    "app": "shoggoth-coding-agent-sandbox",
                    "kind": "sandbox",
                    "sandbox-id": sandbox_id,
                },
            },
            "spec": {
                "serviceAccountName":
                    "shoggoth-sandbox-spawner",
                "restartPolicy": "Never",
                # Use the same custom DNS as the slave
                # Deployments. The default
                # ``dnsPolicy: ClusterFirst`` would resolve
                # the in-cluster short form
                # ``git.${SHOGGOTH_NAMESPACE}`` via the
                # kubelet's auto-generated search path, but it doesn't carry the
                # CoreDNS rewrite rules that map the user-facing
                # ``git.${SHOGGOTH_DOMAIN}`` form to its in-cluster equivalent -- so
                # anyone who runs ``git clone`` from the
                # sandbox terminal against the user-facing
                # URL (the GITEA_SERVER_URL / GITEA_SSH_HOST
                # env vars) would hit the same
                # ``Could not resolve host`` failure the
                # original ``/sandbox`` error reported. Wired
                # only when ``shoggoth_dns_ip`` is set; on
                # test/dev runs where the Argo template
                # doesn't propagate the IP the pod falls
                # back to the default ClusterFirst policy
                # (the in-cluster clone URL still works
                # there).
                **(
                    {"dnsPolicy": "None",
                     "dnsConfig": {
                         "nameservers": [params.shoggoth_dns_ip],
                         "searches": [
                             f"{namespace}.svc.cluster.local",
                             "svc.cluster.local",
                             "cluster.local",
                         ],
                     }} if params.shoggoth_dns_ip else {}),
                # No ``spec.ttlSecondsAfterFinished`` -- the
                # shoggoth cluster's API server rejects it
                # with "unknown field
                # spec.ttlSecondsAfterFinished" on
                # ``kubectl apply``. The cleanup contract
                # (delete the pod shortly after ttyd exits)
                # is fulfilled by the ``cleanup`` sidecar
                # container below, which polls for
                # ``status.phase == Succeeded|Failed`` and
                # ``kubectl delete pod`` once it sees the
                # terminal phase. See
                # ``shoggoth/workflow/sandbox.py``
                # (the ``cleanup`` subcommand) for the script
                # body and the rationale for using a sidecar
                # instead of a CronJob / external watcher.
                "initContainers": [
                    {
                        "name": "wait-bootstrap",
                        "image": "asherikov/shoggoth_tools:host",
                        "imagePullPolicy": "IfNotPresent",
                        "env": [
                            {"name": "SHOGGOTH_NAMESPACE",
                             "value": namespace},
                        ],
                        "command": ["/usr/bin/python3"],
                        "args": [SANDBOX_PATH, "wait-bootstrap"],
                        "volumeMounts": [
                            {"name": "workflow-scripts",
                             "mountPath": "/shoggoth/workflow-scripts",
                             "readOnly": True},
                        ],
                        "resources": {
                            "requests": {"memory": "32Mi", "cpu": "50m"},
                            "limits": {"memory": "64Mi", "cpu": "200m"},
                        },
                    },
                    {
                        "name": "init-git-cred-perms",
                        "image": "asherikov/shoggoth_tools:host",
                        "imagePullPolicy": "IfNotPresent",
                        "command": ["/usr/bin/python3"],
                        "args": [SANDBOX_PATH, "init-perms"],
                        "volumeMounts": [
                            {"name": "git-cred",
                             "mountPath": "/shoggoth/git-cred"},
                            {"name": "workflow-scripts",
                             "mountPath": "/shoggoth/workflow-scripts",
                             "readOnly": True},
                        ],
                        "resources": {
                            "requests": {"memory": "16Mi", "cpu": "10m"},
                            "limits": {"memory": "32Mi", "cpu": "50m"},
                        },
                    },
                    # No ``git-clone`` init container here: it would
                    # wait on the ``git-cred`` sidecar's ready flag,
                    # but init containers run BEFORE all regular
                    # containers (including sidecars) -- so the
                    # sidecar couldn't start until the init
                    # container finished, and the init container
                    # couldn't finish until the sidecar's ready flag
                    # was set, which deadlocks until the ready
                    # timeout fires. The clone is inlined into the
                    # ``sandbox`` container's startup (the ``sandbox``
                    # subcommand of
                    # ``shoggoth/workflow/sandbox.py``), so
                    # it waits inline for the sidecar. That is where
                    # the workspace materialization happens too -- it
                    # needs the sidecar's credentials for the same
                    # reason the clone does.
                ],
                "containers": [
                    {
                        "name": "git-cred",
                        "image": "asherikov/shoggoth_tools:host",
                        "imagePullPolicy": "IfNotPresent",
                        "command": ["/bin/bash",
                                    "/git-cred/bootstrap.sh"],
                        "env": [
                            {"name": "SHOGGOTH_DOMAIN",
                             "value": domain},
                            {"name": "SHOGGOTH_NAMESPACE",
                             "value": namespace},
                            {"name": "SSH_ID_RSA",
                             "valueFrom": {
                                 "secretKeyRef": {
                                     "name": "ssh-slave-private-key",
                                     "key": "ssh-id-rsa",
                                     "optional": True}}},
                            {"name": "GITEA_SLAVE_TOKEN",
                             "valueFrom": {
                                 "secretKeyRef": {
                                     "name": "gitea-slave-token",
                                     "key": "token",
                                     "optional": True}}},
                        ],
                        "volumeMounts": [
                            {"name": "git-cred",
                             "mountPath": "/shoggoth/git-cred"},
                            {"name": "git-cred-bootstrap",
                             "mountPath": "/git-cred",
                             "readOnly": True},
                        ],
                        "resources": {
                            "requests": {"memory": "32Mi", "cpu": "20m"},
                            "limits": {"memory": "64Mi", "cpu": "100m"},
                        },
                        "terminationMessagePolicy":
                            "FallbackToLogsOnError",
                        "securityContext": {"runAsUser": 1000},
                        "restartPolicy": "Always",
                        "readinessProbe": {
                            "exec": {
                                "command": ["sh", "-c",
                                            "test -f "
                                            "/shoggoth/git-cred/ready"],
                            },
                            "initialDelaySeconds": 0,
                            "periodSeconds": 1,
                            "timeoutSeconds": 1,
                            "successThreshold": 1,
                            "failureThreshold": 60,
                        },
                    },
                    {
                        # The sandbox itself: one container running
                        # both servers.
                        #
                        # Splitting this into a ``ttyd`` container
                        # and an ``sshd`` container in the same pod
                        # would cost a shared volume and a pair of
                        # flag files to agree on when the workspace
                        # was ready, and -- because pod Ready is a
                        # conjunction over every container -- a dead
                        # container takes the pod out of Ready,
                        # which makes the *surviving* one
                        # unreachable too.
                        #
                        # One container runs the whole sequence
                        # (materialize, then serve), with no
                        # handshake at all.
                        #
                        # The container runs as the unprivileged
                        # ``ccws`` user, and so do the workspace,
                        # the web terminal and the SSH session:
                        # nothing in the sandbox needs root.
                        "name": self.SANDBOX_CONTAINER_NAME,
                        "image": f"registry.{domain}/slave:{distro}",
                        "imagePullPolicy": "IfNotPresent",
                        "env": [
                            {"name": "SHOGGOTH_DOMAIN",
                             "value": domain},
                            {"name": "SHOGGOTH_NAMESPACE",
                             "value": namespace},
                            {"name": "GITEA_SSH_HOST",
                             "value": f"git.{domain}"},
                            {"name": "GITEA_SERVER_URL",
                             "value": f"http://git.{domain}"},
                            {"name": "REDMINE_SERVER",
                             "value": f"http://redmine.{domain}"},
                            # A git clone that cannot authenticate
                            # must fail, not wait: without this
                            # git tries to prompt for a
                            # username/password, and a prompt
                            # nobody can answer burns the
                            # dispatcher's wait budget instead
                            # of reporting the credential
                            # failure.
                            {"name": "GIT_TERMINAL_PROMPT",
                             "value": "0"},
                            # Wired only when params.shoggoth_dns_ip
                            # is set (i.e. the pod's dnsConfig
                            # carries the custom CoreDNS at
                            # params.shoggoth_dns_ip that
                            # rewrites *.${SHOGGOTH_DOMAIN} ->
                            # *.${SHOGGOTH_NAMESPACE}.svc.cluster.local).
                            # sandbox.py's _clone_url
                            # switches from the in-cluster short
                            # form http://git.${SHOGGOTH_NAMESPACE} to
                            # the user-facing form
                            # http://git.${SHOGGOTH_DOMAIN}
                            # only when this is set -- the user-facing
                            # form matches the credential cache key the
                            # git-cred sidecar populates
                            # (`host=git.${SHOGGOTH_DOMAIN}`).
                            *([{"name": "SHOGGOTH_DNS_IP",
                                "value": params.shoggoth_dns_ip}]
                              if params.shoggoth_dns_ip else []),
                            # The workspace's repository list names
                            # GitHub URLs; the git-cred sidecar's
                            # credential cache is keyed on the
                            # in-cluster HTTP host, so the list's
                            # URLs are rewritten to that host.
                            {"name": "SHOGGOTH_GITHUB_ORG",
                             "value": params.shoggoth_github_org},
                            # The web terminal's port inside the
                            # container. The terminal runs as the
                            # unprivileged ccws user, and a process
                            # that dropped to a non-root uid has no
                            # capabilities left, so it cannot bind
                            # a port below 1024: the Service maps the
                            # user-facing port 80 onto this one.
                            {"name": "SANDBOX_TTYD_PORT",
                             "value": str(self.SANDBOX_TTYD_PORT)},
                            # The SSH server's port inside the
                            # container, for the same reason: the
                            # daemon runs as the unprivileged ccws
                            # user, so it cannot bind 22. The
                            # Service maps the user-facing port 22
                            # onto this one.
                            {"name": "SANDBOX_SSHD_PORT",
                             "value": str(self.SANDBOX_SSHD_PORT)},
                            # The account the sandbox's processes
                            # run as. The image's own default, but
                            # stated here so the pod spec does not
                            # depend on it.
                            {"name": "HOME",
                             "value": "/home/ccws"},
                            {"name": "USER",
                             "value": "ccws"},
                            {"name": "LOGNAME",
                             "value": "ccws"},
                        ],
                        "command": ["/usr/bin/python3"],
                        "args": [
                            SANDBOX_PATH, "sandbox",
                        ] + ([
                            "--repo", project_repo,
                            "--type", repo_type,
                            "--branch", pr_branch,
                            "--pr", str(pr_number or ""),
                        ] if project_repo else []) + ([
                            "--pr-repo", pr_repo,
                        ] if pr_repo else []) + ([
                            "--subrepo", sub_repo,
                        ] if sub_repo else []),
                        "ports": [
                            {"containerPort": self.SANDBOX_TTYD_PORT,
                             "name": "http"},
                            {"containerPort": self.SANDBOX_SSHD_PORT,
                             "name": "ssh",
                             "protocol": "TCP"},
                        ],
                        "resources": {
                            "requests": {"memory": "320Mi",
                                         "cpu": "250m"},
                            "limits": {"memory": "1Gi", "cpu": "1"},
                        },
                        "readinessProbe": {
                            "httpGet": {"path": "/",
                                        "port": self.SANDBOX_TTYD_PORT},
                            "initialDelaySeconds": 5,
                            "periodSeconds": 5,
                            "failureThreshold": 12,
                        },
                        # ``initialDelaySeconds: 900`` covers the
                        # worst-case startup: 90 s for the
                        # git-cred ready flag + the clone and
                        # the workspace materialization (a ccws
                        # workspace clones its listed
                        # sub-repositories, which is minutes, not
                        # seconds) + a few seconds for ttyd to
                        # bind its port. A tighter value (30 s)
                        # is not enough: on a slow clone the
                        # kubelet's liveness probe starts failing
                        # before ttyd is even up, the
                        # failureThreshold elapses, and the
                        # kubelet kills the container before the
                        # user can connect. Once ttyd is up, the
                        # ``periodSeconds: 10`` /
                        # ``failureThreshold: 3`` (30 s of
                        # sustained failures) is the kill
                        # path for a hung ttyd -- faster
                        # than a 90 s budget so the
                        # cleanup sidecar (which has its own
                        # not-ready watchdog) sees the
                        # termination signal sooner.
                        #
                        # The value tracks the dispatcher's
                        # SANDBOX_READY_TIMEOUT_S (900 s): the
                        # kubelet must not kill a ttyd that is
                        # still materializing while the
                        # dispatcher is still waiting for the
                        # pod to become Ready.
                        "livenessProbe": {
                            "httpGet": {"path": "/",
                                        "port": self.SANDBOX_TTYD_PORT},
                            "initialDelaySeconds": 900,
                            "periodSeconds": 10,
                            "failureThreshold": 3,
                        },
                        "securityContext": {
                            # The container runs as the unprivileged
                            # ccws user and needs almost no
                            # capability: the SSH server is unprivileged
                            # too, so it binds an unprivileged port
                            # (SANDBOX_SSHD_PORT) and has no
                            # privileges to switch to another
                            # account -- which is what limits the
                            # sandbox to the ccws account. The web
                            # terminal runs as the same unprivileged
                            # user for the same reason.
                            #
                            # Nothing in the sandbox needs a
                            # privilege of its own: the workspace is
                            # materialized as ccws (git refuses to
                            # work on a repository owned by somebody
                            # else), the SSH host key and pid file
                            # live in the account's own directory.
                            #
                            # ``allowPrivilegeEscalation: true`` is
                            # the first exception, and it is PAM's:
                            # the daemon runs as ccws and cannot read
                            # /etc/shadow itself, so the password is
                            # verified through the setuid-root
                            # ``unix_chkpwd`` helper. ``false`` puts
                            # the container into no_new_privs, and
                            # no_new_privs makes the kernel ignore
                            # the helper's setuid bit -- the helper
                            # then runs as ccws, cannot read
                            # /etc/shadow, and EVERY password is
                            # refused ("Permission denied, please try
                            # again").
                            #
                            # The escalation stays inside the
                            # container: a setuid binary reaches uid 0
                            # with exactly the capabilities below
                            # and nothing else, and the only mounts
                            # are the read-only workflow scripts, the
                            # git-cred emptyDir and the read-write
                            # /cache PVC.
                            #
                            # ``readOnlyRootFilesystem: false``: the
                            # container writes the shell's startup
                            # file into the account's home
                            # (/home/ccws/.bashrc), the SSH host key
                            # and the daemon's pid file next to it,
                            # and the materialized workspace into
                            # /ccws/workspace -- all of which live
                            # in the image's own filesystem, so
                            # there is nothing to mount.
                            "runAsUser": 1000,
                            "allowPrivilegeEscalation": True,
                            "readOnlyRootFilesystem": False,
                            "capabilities": {
                                # The capabilities the root sshd
                                # needed (NET_BIND_SERVICE,
                                # DAC_OVERRIDE, SYS_CHROOT, SETUID,
                                # SETGID, CHOWN, AUDIT_WRITE) were all
                                # there for the root daemon: binding
                                # 22, reading /etc/shadow, OpenSSH's
                                # privilege separation (chroot into
                                # /run/sshd, then setuid to ccws), and
                                # the PTY's chown and audit writes.
                                # An unprivileged daemon has none of
                                # that work to do, and ``drop: [ALL]``
                                # keeps the rest out.
                                #
                                # SETUID and SETGID come back for
                                # sudo -- the second exception to
                                # ``allowPrivilegeEscalation``. The
                                # image grants ccws NOPASSWD
                                # (``/etc/sudoers.d/ccws``), but the
                                # sudoers plugin switches its real uid
                                # to the sudoers uid while it opens
                                # /etc/sudoers (setresuid) and sets
                                # the runas user's group vector
                                # (setgroups); with an empty bounding
                                # set the first of those fails and
                                # sudo dies with "unable to open
                                # /etc/sudoers: Operation not
                                # permitted" before it ever reads the
                                # grant.
                                #
                                # CHOWN, FOWNER and DAC_OVERRIDE are
                                # for apt, which does not tolerate a
                                # root that holds only the sudo pair.
                                # apt chowns
                                # /var/lib/apt/lists/{partial,auxfiles}
                                # and /var/cache/apt/archives/partial
                                # to the _apt sandbox user and chmods
                                # them (CHOWN, FOWNER); the download
                                # methods then drop to _apt (SETUID,
                                # SETGID) and write into the partial
                                # directories, which apt keeps 0700
                                # and _apt-owned; and the root process
                                # renames and unlinks the finished
                                # files out of them (DAC_OVERRIDE).
                                # Without CHOWN every run logs "chown
                                # to _apt:root of directory ...
                                # failed" and falls back to
                                # downloading unsandboxed as root;
                                # without FOWNER the chmod fails as
                                # well; and without DAC_OVERRIDE the
                                # root process cannot move the files
                                # out of the 0700 directories, so
                                # ``apt-get update`` fails with
                                # "Problem unlinking ..." and
                                # ``apt-get install`` with "rename
                                # failed, Permission denied
                                # (.../partial/x.deb ->
                                # .../archives/x.deb)", both rc=100.
                                # Verified against the image's own
                                # apt: the capabilities below leave an
                                # update, a download and a full
                                # install (fetch, rename, dpkg
                                # unpack, triggers) clean.
                                #
                                # The zero-capability alternative is
                                # ``APT::Sandbox::User "root"`` in
                                # apt.conf.d, which keeps the
                                # privilege drop out entirely -- but
                                # it downloads unsandboxed as root on
                                # every update and needs an image
                                # change to be automatic, so the
                                # capabilities are the cheaper fix.
                                #
                                # The price: the
                                # elevated process is unconstrained
                                # root *inside the container* --
                                # CHOWN+FOWNER+DAC_OVERRIDE is the
                                # classic set that reads, writes and
                                # chowns any file in the image's
                                # filesystem and in the writable
                                # mounts. It does not escape the
                                # container: still no SYS_ADMIN, no
                                # NET_ADMIN, seccomp RuntimeDefault,
                                # runAsUser 1000. sudo also warns
                                # "unable to send audit message" on
                                # every invocation, because the
                                # kernel audit needs CAP_AUDIT_WRITE;
                                # the warning is cosmetic -- the
                                # command runs.
                                "add": ["SETUID", "SETGID",
                                        "CHOWN", "FOWNER",
                                        "DAC_OVERRIDE"],
                                "drop": ["ALL"],
                            },
                            "seccompProfile":
                                {"type": "RuntimeDefault"},
                        },
                        # No source-space volume: PR workspaces are
                        # materialized into the image's own
                        # /ccws/workspace/src, exactly like the
                        # worker pod does; repository-less Zulip
                        # sandboxes stay in /ccws. The volume only
                        # existed because the ttyd container
                        # materialized the workspace and the sshd
                        # container served the user's session out of
                        # it -- two containers, one filesystem. With
                        # both servers in this container there is
                        # nothing to share, and the image's
                        # /ccws/workspace is already owned by ccws,
                        # so the unprivileged materialization can
                        # create src/ in it.
                        "volumeMounts": [
                            {"name": "git-cred",
                             "mountPath": "/shoggoth/git-cred"},
                            {"name": "workflow-scripts",
                             "mountPath": "/shoggoth/workflow-scripts",
                             "readOnly": True},
                            # The shared build cache, at the same path
                            # every other consumer mounts it: the
                            # image's CCWS_CACHE=/cache/ccws/ and
                            # PIP_CACHE_DIR=/cache/ccws/pip point
                            # inside it, and /cache exists at runtime
                            # only through this mount (it is a
                            # BuildKit cache mount at build time). A
                            # sandbox therefore shares the warm
                            # pip/ccws/apt caches with CI instead of
                            # re-downloading everything.
                            {"name": "ci-cache",
                             "mountPath": "/cache"},
                        ],
                    },
                    {
                        # Cleanup sidecar. Polls for
                        # ``status.phase`` to reach Succeeded
                        # or Failed (which happens after the
                        # sandbox container exits -- the user
                        # closed the browser, or one of the
                        # servers died -- because the pod's
                        # ``restartPolicy: Never`` stops the
                        # pod) and ``kubectl delete pod`` with
                        # ``--grace-period=0`` to remove the
                        # pod promptly. The ``cleanup``
                        # container itself runs inside the pod
                        # it's deleting, so ``--grace-period=0``
                        # is critical -- without it the API
                        # server would wait for the cleanup
                        # container's own SIGTERM to fire
                        # before finalising the deletion,
                        # deadlocking the kubelet.
                        #
                        # The Downward API env vars
                        # (``metadata.name`` /
                        # ``metadata.namespace``) come from the
                        # pod spec's ``metadata`` block, so the
                        # script doesn't need to take them as
                        # argv.
                        "name": "cleanup",
                        "image":
                            "asherikov/shoggoth_tools:host",
                        "imagePullPolicy": "IfNotPresent",
                        "command": ["/usr/bin/python3"],
                        "args": [SANDBOX_PATH, "cleanup"],
                        "env": [
                            {"name": "SHOGGOTH_NAMESPACE",
                             "valueFrom": {
                                 "fieldRef": {
                                     "fieldPath":
                                         "metadata.namespace"}}},
                            {"name": "SHOGGOTH_POD_NAME",
                             "valueFrom": {
                                 "fieldRef": {
                                     "fieldPath":
                                         "metadata.name"}}},
                            # The name of the container the sidecar
                            # watches. Passed in rather than
                            # hard-coded in the script, so the two
                            # cannot drift apart.
                            {"name": "SANDBOX_CONTAINER",
                             "value": self.SANDBOX_CONTAINER_NAME},
                            # The dispatcher's pod-ready budget.
                            # The cleanup sidecar derives its
                            # not-ready watchdog from it, so a
                            # merely-slow sandbox is not reaped
                            # while the dispatcher is still
                            # waiting for it.
                            {"name": "SHOGGOTH_READY_TIMEOUT_S",
                             "value": str(self.SANDBOX_READY_TIMEOUT_S)},
                        ],
                        "volumeMounts": [
                            {"name": "workflow-scripts",
                             "mountPath": "/shoggoth/workflow-scripts",
                             "readOnly": True},
                        ],
                        "resources": {
                            "requests": {"memory": "16Mi",
                                         "cpu": "10m"},
                            "limits": {"memory": "32Mi",
                                       "cpu": "50m"},
                        },
                    },
                ],
                "volumes": [
                    {"name": "git-cred", "emptyDir": {}},
                    {"name": "git-cred-bootstrap",
                     "configMap": {
                         "name": "git-cred-bootstrap",
                         "defaultMode": 493,
                     }},
                    # HostPath of the cluster-node's workflow-
                    # scripts directory. The host-state step
                    # rsyncs the repo's `workflow/` to
                    # `/var/lib/rancher/k3s/storage/${INSTANCE}/workflow-scripts/`
                    # on the cluster node, so the same absolute
                    # path is visible to every container in the
                    # pod.
                    # Neither image bakes the workflow scripts
                    # in (data/dockerfiles/slave and
                    # data/dockerfiles/tools carry no COPY/ADD for
                    # them), so this mount is the only way any
                    # container -- init, main, or sidecar --
                    # reaches SANDBOX_PATH.
                    {"name": "workflow-scripts",
                     "hostPath": {
                         "path": f"/var/lib/rancher/k3s/storage/"
                                 f"{namespace}/workflow-scripts/",
                     }},
                    # The shared build cache: the same PVC the CI
                    # pods (the command-handler worker step and
                    # slave-test), sandbox pods and slave-dind mount at
                    # /cache, so every environment that runs the
                    # ccws tooling shares one pip/ccws/apt cache.
                    # ReadWriteOnce like every other consumer's --
                    # the sandbox carries the same scheduling
                    # exposure the worker pods already do, and the
                    # volume is local-path's mode 0777, so the
                    # unprivileged container can create
                    # CCWS_CACHE's /cache/ccws inside it.
                    {"name": "ci-cache",
                     "persistentVolumeClaim": {
                         "claimName": "shoggoth-shared-cache"}},
                ],
            },
        }
        result = run(["kubectl", "apply", "-f", "-"],
                      input=json.dumps(manifest), check=False)
        if result.returncode != 0:
            die(f"sandbox: kubectl apply pod failed: "
                f"{result.stderr.strip()}")

    def _apply_sandbox_service(self, sandbox_id):
        """kubectl-apply the per-sandbox Service.

        The Service selects the unique sandbox pod via the
        ``sandbox-id`` label. ``ownerReferences`` point at the
        pod so K8s GC deletes the Service when the pod is
        deleted by the sandbox pod's ``cleanup`` sidecar.
        """
        namespace = params.shoggoth_namespace
        service_name = self._sandbox_name(sandbox_id)
        manifest = {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {
                "name": service_name,
                "namespace": namespace,
                "labels": {
                    "app": "shoggoth-coding-agent-sandbox",
                    "kind": "sandbox",
                    "sandbox-id": sandbox_id,
                },
                # Pod UID is unknown at apply time -- the
                # dispatcher patches it in via a second
                # ``kubectl patch`` after the pod exists.
                "ownerReferences": [],
            },
            "spec": {
                "selector": {"sandbox-id": sandbox_id},
                "ports": [
                    # The web terminal listens on an unprivileged
                    # port inside the container (it runs as the
                    # unprivileged ccws user, and a process that
                    # dropped to a non-root uid has no capabilities
                    # left, so it cannot bind a port below 1024).
                    # The user still reaches it on port 80 -- this
                    # is the port the Service publishes.
                    {"name": "http", "port": 80,
                     "targetPort": self.SANDBOX_TTYD_PORT},
                    # sshd is exposed on the same Service
                    # (and therefore the same user-facing
                    # hostname ``sandbox-<id>.${SHOGGOTH_DOMAIN}``)
                    # so the user only needs the single
                    # PR-comment URL + the single ``ssh
                    # ccws@...`` command. The
                    # ``ssh`` port name matches the
                    # container's named port in
                    # ``_apply_sandbox_pod`` so kube-proxy
                    # DNATs correctly. The Service publishes
                    # the standard SSH port 22 and points it
                    # at the port the daemon binds inside the
                    # container (SANDBOX_SSHD_PORT): the daemon
                    # runs as the unprivileged ccws user, so it
                    # has no capabilities left and cannot bind
                    # 22 itself. The user-facing ``ssh``
                    # command omits ``-p`` because the Service
                    # publishes 22.
                    {"name": "ssh", "port": 22,
                     "targetPort": self.SANDBOX_SSHD_PORT,
                     "protocol": "TCP"},
                ],
                "type": "ClusterIP",
            },
        }
        result = run(["kubectl", "apply", "-f", "-"],
                      input=json.dumps(manifest), check=False)
        if result.returncode != 0:
            die(f"sandbox: kubectl apply service failed: "
                f"{result.stderr.strip()}")

        # Patch the ownerReference onto the Service now that
        # the Pod exists.
        pod_name = service_name
        result = run(
            ["kubectl", "get", "pod", "-n", namespace,
             pod_name, "-o", "jsonpath={.metadata.uid}"],
            check=False)
        if result.returncode != 0 or not result.stdout.strip():
            # Pod-UID lookup failure is fatal -- without the
            # UID we can't set the ownerReference, and the
            # Service would leak past the pod's lifetime
            # (K8s GC only cascades-delete child services
            # with an ownerReference pointing at the
            # deleted pod). Logging a WARNING and
            # continuing leaves the Service silently
            # lingering in the cluster. Fail loud so
            # the workflow is marked Failed and the user
            # can retry.
            die(f"sandbox: could not look up pod UID for "
                f"ownerReference patch (rc={result.returncode}, "
                f"err={result.stderr.strip()!r}); refusing to "
                f"leave a Service without ownerReference behind")
        pod_uid = result.stdout.strip()
        patch = [{
            "op": "add",
            "path": "/metadata/ownerReferences",
            "value": [{
                "apiVersion": "v1",
                "kind": "Pod",
                "name": pod_name,
                "uid": pod_uid,
                "blockOwnerDeletion": False,
            }],
        }]
        result = run(
            ["kubectl", "patch", "-n", namespace, "service",
             service_name, "--type=json",
             "-p", json.dumps(patch)],
            check=False)
        if result.returncode != 0:
            # Same reasoning as the UID-lookup die() above:
            # a Service without the ownerReference leaks
            # when the pod is TTL'd. Logging a WARNING and
            # continuing leaves a ghost Service in the
            # cluster for every /sandbox invocation that
            # hits a transient patch failure (auth hiccup,
            # RBAC mismatch, etc.). Fail loud so the
            # workflow is marked Failed and the user
            # retries.
            die(f"sandbox: kubectl patch ownerReference "
                f"failed: {result.stderr.strip()!r}; refusing "
                f"to leave a Service without ownerReference "
                f"behind (it would linger past the pod's "
                f"lifetime)")

    def _wait_sandbox_ready(self, sandbox_id, pre_wait_state=None):
        """Block until the sandbox pod is Ready (or fail loud).

        Budget ``SANDBOX_READY_TIMEOUT_S`` (900 s): covers the
        slowest observed path (image pull + git-cred bootstrap + the
        workspace materialization -- a ccws workspace clones its
        listed sub-repositories).

        The wait runs in ``SANDBOX_WAIT_POLL_S`` (30 s) slices and
        refreshes the diagnostic snapshot after every slice, instead
        of blocking in a single ``kubectl wait``. That matters
        because the sandbox pod's own ``cleanup`` sidecar deletes
        the pod as soon as it decides the sandbox is dead -- and a
        pod deleted mid-wait leaves the dispatcher with nothing left
        to describe. A single snapshot taken a moment after
        ``kubectl apply`` plus one probe after the wait expires
        produces, for a pod deleted in between, a diagnostic
        describing the pod's second of life: the init container's
        "all K8s Secrets Ready" and nothing else. The live snapshot
        chain keeps the pod's state as of its last moments.

        ``pre_wait_state`` is an optional ``(describe,
        per_container_logs)`` tuple captured by the caller
        BEFORE the wait starts (see ``_handle_sandbox``). It seeds
        the snapshot chain, and it is what the diagnostic falls
        back to when every live probe comes back empty.

        Diagnostic output on timeout:

        Three probes are chained in order of diagnostic value,
        because a single ``kubectl logs --all-containers`` bails
        when the pod is gone (the cleanup sidecar sometimes
        deletes the pod before the dispatcher's wait returns,
        leaving ``NotFound`` and an empty tail):

          1. ``kubectl describe pod`` -- the single best
             source of container exit codes / messages,
             init-container states, and the ``Events:``
             section (which captures image-pull failures,
             ``BackOff`` rate-limits, and
             ``Failed``/``Killing`` kubelet messages that
             never make it to container stdout/stderr).
          2. ``kubectl logs`` per individual container
             (``initContainers`` first, then
             ``containers``). Per-container logs are
             fetched in the order the kubelet would have
             surfaced them, and the dispatcher surfaces
             whichever it can -- a partially-deleted pod
             may still have ``git-cred`` logs reachable
             after the sandbox container is gone, and
             ``describe`` is
             guaranteed reachable for any pod that exists
             or existed during the wait.
          3. The best ``kubectl logs --all-containers``
             tail -- contributed only when the per-container
             probes come back empty, so it never duplicates
             (2).

        If every probe fails (the cleanup sidecar deleted
        the pod during the wait window), the dispatcher
        surfaces the last live snapshot (if available) or a
        "pod was deleted" message so the user has
        *something* concrete to debug against.
        """
        namespace = params.shoggoth_namespace
        pod_name = self._sandbox_name(sandbox_id)
        deadline = time.time() + self.SANDBOX_READY_TIMEOUT_S
        # The freshest snapshot of the pod the dispatcher has.
        # Seeded with the pre-wait snapshot and refreshed after
        # every poll slice.
        snapshot = pre_wait_state
        gone = False
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            slice_s = int(min(self.SANDBOX_WAIT_POLL_S, remaining))
            slice_started = time.time()
            result = run(
                ["kubectl", "wait", "--for=condition=Ready",
                 f"pod/{pod_name}", "-n", namespace,
                 f"--timeout={slice_s}s"],
                check=False)
            if result.returncode == 0:
                return
            stderr = (result.stderr or "").strip()
            # Refresh the snapshot while the pod is still around:
            # the cleanup sidecar can delete it at any moment, and
            # the snapshot is the only record of what the pod
            # looked like when it died.
            fresh = self._snapshot_sandbox_pod(sandbox_id, settle_s=0)
            if fresh and (fresh[0] or fresh[1]):
                snapshot = fresh
            if "not found" in stderr.lower():
                # The pod is gone. Waiting longer cannot help --
                # the cleanup sidecar deleted it.
                gone = True
                break
            log(f"sandbox: pod not Ready yet "
                f"({int(deadline - time.time())}s of the budget "
                f"left): {stderr}", file=sys.stderr)
            # ``kubectl wait`` blocks for the whole slice unless the
            # pod reaches the condition (or disappears) first. A
            # call that returns early -- an API error, say -- must
            # not turn this loop into a hot spin against the API
            # server, so the remainder of the slice is slept off.
            spent = time.time() - slice_started
            if spent < slice_s - 1:
                time.sleep(slice_s - spent - 1)
        log(f"sandbox: pod did not become Ready: "
            f"{'pod was deleted during the wait window' if gone else 'wait budget exhausted'}",
            file=sys.stderr)
        # 1. ``kubectl describe pod`` -- best single
        #    source of truth for why a pod failed to
        #    become Ready. Includes container exit
        #    reasons, Events (image-pull failures,
        #    BackOff), and init-container status.
        describe_result = run(
            ["kubectl", "describe", "pod", pod_name,
             "-n", namespace],
            check=False)
        describe_tail = (
            describe_result.stdout[-3000:]
            if describe_result.returncode == 0
            and describe_result.stdout else "")
        # 2. ``kubectl logs`` per individual container
        #    -- surfaces stdout/stderr even if the pod
        #    is being deleted (one container might
        #    still be reachable while another isn't).
        log_chunks = []
        containers_to_log = (
            self._pod_containers_to_log(
                describe_result.stdout))
        for container_name in containers_to_log:
            c_log = run(
                ["kubectl", "logs", "-n", namespace,
                 pod_name, "-c", container_name,
                 "--tail=50"],
                check=False)
            if c_log.returncode == 0 and c_log.stdout:
                log_chunks.append(
                    f"=== {container_name} ===\n"
                    + c_log.stdout.rstrip())
        # 3. ``kubectl logs --all-containers`` -- the
        #    last-resort probe, contributed only when the
        #    per-container probes above came back empty
        #    (gated below, so it never duplicates #2).
        #    It reaches containers the parsed name list
        #    missed -- e.g. one that terminated between
        #    the ``describe`` and the log fetch.
        all_log_result = run(
            ["kubectl", "logs", "-n", namespace, pod_name,
             "--tail=50", "--all-containers"],
            check=False)
        all_log_tail = (
            all_log_result.stdout[-2000:]
            if all_log_result.returncode == 0
            and all_log_result.stdout else "")
        # Compose the diagnostic blob the user will
        # see in the PR failure comment and in the
        # Argo log.
        diag_parts = []
        if describe_tail:
            diag_parts.append(
                "=== kubectl describe pod (post-wait) ===\n"
                + describe_tail)
        if log_chunks:
            diag_parts.append(
                "=== per-container logs (post-wait) ===\n"
                + "\n\n".join(log_chunks))
        if all_log_tail and not log_chunks:
            # Only show the combined tail when the
            # per-container probes came back empty (no
            # duplication with #2 above).
            diag_parts.append(
                "=== kubectl logs --all-containers (post-wait) ===\n"
                + all_log_tail)
        # If the post-wait probes are empty (the
        # cleanup sidecar beat the dispatcher to the
        # post-mortem), fall back to the last live
        # snapshot. That snapshot is taken at most
        # SANDBOX_WAIT_POLL_S (30 s) before the pod
        # disappeared, so it carries the failure that
        # killed it -- the materialization error, the
        # PR-ref checkout error, the image-pull error.
        # The pre-wait snapshot (taken two seconds
        # after `kubectl apply`) is the seed of that
        # chain and is only reached if no live snapshot
        # ever produced anything.
        if not diag_parts and snapshot is not None:
            snap_describe, snap_logs = snapshot
            diag_parts.append(
                "Pod was deleted during the wait window "
                "(cleanup sidecar beat the dispatcher's "
                "post-wait diagnostic). Falling back to "
                "the last live snapshot, taken while the "
                "pod was still there.")
            if snap_describe:
                diag_parts.append(
                    "=== kubectl describe pod (last live snapshot) ===\n"
                    + snap_describe[-3000:])
            if snap_logs:
                diag_parts.append(
                    "=== per-container logs (last live snapshot) ===\n"
                    + "\n\n".join(snap_logs))
        if not diag_parts:
            # Last resort -- neither the post-wait nor
            # the live probes yielded anything. The
            # user knows to look at the Argo logs for
            # the dispatcher's own kubectl
            # invocations.
            diag_parts.append(
                "pod was deleted before logs could be "
                "fetched (cleanup sidecar beat the "
                "dispatcher; check the Argo log for "
                "the ``kubectl describe pod`` output "
                "above for the failure reason)")
        diag = "\n\n".join(diag_parts)
        # Raise the exception (NOT die() -- see
        # ``_SandboxPodNotReadyError`` docstring). The
        # outer ``except Exception`` in
        # ``_handle_sandbox`` catches this, emits the
        # full diagnostic to the dispatcher's stdout
        # (Argo captures it in the workflow log), posts
        # a short plain pointer as a PR comment, and
        # re-dies. A ``die()`` here raises
        # SystemExit, which is a BaseException (not
        # Exception) and propagates straight through
        # the except block -- the diagnostic is
        # never written anywhere and the user never
        # sees the failure on the PR.
        raise _SandboxPodNotReadyError(sandbox_id, diag)

    def _snapshot_sandbox_pod(self, sandbox_id, settle_s=2):
        """Capture pod state for the diagnostic fallback chain.

        Called by ``_handle_sandbox`` after ``kubectl apply
        pod`` and before ``_wait_sandbox_ready`` so that even
        if the cleanup sidecar deletes the pod during the wait
        window, the dispatcher has a snapshot of the pod's
        early lifecycle -- the point where the most common
        failure modes (init-container errors, image-pull
        failures, ssh-keyscan timeouts) actually surface.

        It is called again after every poll slice of
        ``_wait_sandbox_ready`` (with ``settle_s=0``), so the
        dispatcher keeps a fresh view of a pod that the cleanup
        sidecar may delete at any moment.

        The snapshot is just ``(describe_stdout,
        per_container_logs)`` -- the same shape
        ``_wait_sandbox_ready`` produces from its post-wait
        probes. ``_wait_sandbox_ready`` substitutes the
        snapshot into its diagnostic chain when the post-wait
        probes come back empty.

        Returns ``(None, None)`` if the snapshot can't be
        captured (e.g., the pod doesn't exist when we look --
        it shouldn't, but we'd rather the dispatcher continue
        than crash here).
        """
        namespace = params.shoggoth_namespace
        pod_name = self._sandbox_name(sandbox_id)
        # ``kubectl apply`` is asynchronous; the API server
        # has the pod immediately but the kubelet takes a
        # moment to populate ``status.containerStatuses``.
        # Wait briefly so the snapshot has meaningful data
        # rather than an empty ``status:`` block. The
        # in-wait snapshots pass ``settle_s=0``: the pod has
        # been running for minutes by then, and the sleep
        # would only widen the window in which the cleanup
        # sidecar can delete the pod.
        if settle_s:
            time.sleep(settle_s)
        describe_result = run(
            ["kubectl", "describe", "pod", pod_name,
             "-n", namespace],
            check=False)
        describe = (describe_result.stdout
                    if describe_result.returncode == 0 else "")
        per_container = []
        for container_name in self._pod_containers_to_log(
                describe):
            c_log = run(
                ["kubectl", "logs", "-n", namespace,
                 pod_name, "-c", container_name,
                 "--tail=50"],
                check=False)
            if c_log.returncode == 0 and c_log.stdout:
                per_container.append(
                    f"=== {container_name} ===\n"
                    + c_log.stdout.rstrip())
        return describe, per_container

    def _pod_containers_to_log(self, describe_stdout):
        """Best-effort list of container names to fetch logs from.

        Parses the ``Containers:`` and ``Init Containers:``
        sections of ``kubectl describe pod`` output and
        returns them in the order the dispatcher should try
        to fetch logs from. initContainers come first because
        their failures (externalsecret-not-Ready,
        ssh-keyscan-failed, etc.) are the most common
        reason the pod never becomes Ready -- fetching their
        logs first surfaces the root cause even when the
        pod is in the process of being deleted and some
        containers' logs are no longer reachable.
        """
        if not describe_stdout:
            return ()
        # ``kubectl describe pod`` uses two-space indent
        # for container names (``  git-cred:``) and
        # zero-space indent for top-level section
        # headers (``Containers:``, ``Conditions:``,
        # ``Volumes:``, ``Limits:``, ``Requests:``,
        # ``Environment:``, ``Mounts:``,
        # ``Node-Selectors:``, ``Tolerations:``,
        # ...). Accepting any ``<word>:`` line without
        # leaving the ``Containers:`` section captures
        # ``Limits:``, ``Requests:``,
        # ``Environment:``, ``Mounts:``,
        # ``Conditions:``, and ``Volumes:`` as
        # "container names" and the per-container log
        # probes turn into a wall of
        # ``container Limits is not valid for pod ...``
        # errors that bury the actual failure
        # (init-container error, image-pull
        # failure, etc.). The state machine below
        # enforces: (a) two leading spaces for
        # container names, (b) ``Init Containers:``
        # transitions us into the init section, (c)
        # ``Containers:`` transitions us out of init
        # and into the main section, and (d) any
        # column-0 line after the main section ends
        # closes it permanently (no re-entry).
        names = []
        in_init = False
        in_containers = False
        for line in describe_stdout.splitlines():
            stripped = line.lstrip()
            if not (in_init or in_containers):
                # Pre-init sections (Name:, Namespace:,
                # Labels:, Annotations:, Status:, ...) or
                # post-containers sections (Limits:,
                # Conditions:, Volumes:, ...). The only
                # markers we care about are the two
                # section headers we want to enter.
                if stripped.startswith("Init Containers:"):
                    in_init = True
                elif stripped.startswith("Containers:"):
                    in_containers = True
                continue
            # ``Init Containers:`` -> ``Containers:``
            # transition. While inside the init
            # section the only column-0 marker that
            # can appear is the opening of the main
            # section; recognise it and switch.
            if in_init and stripped.startswith("Containers:"):
                in_init = False
                in_containers = True
                continue
            # Inside the main ``Containers:``
            # section, a column-0 line opens a new
            # top-level section (``Conditions:``,
            # ``Volumes:``, ``Limits:``,
            # ``Requests:``, ``Environment:``,
            # ``Mounts:``, ``Node-Selectors:``,
            # ``Tolerations:``, ...). Close the
            # section; no re-entry.
            if in_containers and line \
                    and not line.startswith(" "):
                in_containers = False
                continue
            # Container header line: exactly two
            # leading spaces (not zero, not
            # three-plus) so we reject the column-0
            # section headers above and the
            # four-space property lines
            # (``    Image: ...``, ``    State: ...``)
            # below. First char must be a letter or
            # digit so we don't capture
            # ``kubectl describe pod`` noise like
            # ``  - foo`` if it ever appears.
            if line.startswith("  ") \
                    and not line.startswith("   ") \
                    and stripped.endswith(":") \
                    and stripped[:-1] \
                    and stripped[0].isalnum():
                names.append(stripped[:-1])
        return tuple(names)

    # ----- output emission -------------------------------------------

    def _emit_output(self, name, value):
        """Write ``name``'s output to the path registered for it."""
        if name not in self.OUTPUTS:
            die(f"dispatch: _emit_output called with unknown "
                f"output {name!r} (not in DispatchCommand.OUTPUTS)")
        path = self.OUTPUT_PATHS[name]
        try:
            with open(path, "w") as f:
                f.write(str(value))
        except OSError as e:
            die(f"dispatch: failed to write output "
                f"{name}={value!r} to {path}: {e}")
