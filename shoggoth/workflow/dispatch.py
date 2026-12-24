#!/usr/bin/env python3
"""Dispatch CLI utility — command-handler control plane.

Validate an inbound webhook event and emit the dispatcher
decision.

Decoupled from ``shoggoth.py`` because the dispatcher's
dependency surface is different: no agent, no git-cred sidecar,
no ``Shoggoth().checkout()``. It instantiates just ``Gitea`` and
``Redmine`` clients (for the validation API calls) and reuses
the ``DispatchCommand`` class from ``shoggoth.commands.dispatch``
for the per-command validation / output-emission logic.
"""
import argparse
import os
import sys

# The shoggoth package lives alongside this shim, so the sys.path
# insert makes ``from shoggoth.commands.dispatch import
# DispatchCommand`` resolve to that package.
SCRIPTS_DIR = os.path.abspath(os.path.dirname(__file__))
sys.path.insert(0, SCRIPTS_DIR)

from shoggoth.commands.dispatch import DispatchCommand  # noqa: E402
from shoggoth.gitea import Gitea  # noqa: E402
from shoggoth.redmine import Redmine  # noqa: E402


def main():
    from shoggoth.util import install_timestamped_logs

    install_timestamped_logs()
    # Both dispatcher inputs are positionals, so each arrives as one
    # argv element (see the invocation contract in the module
    # docstring). The ``command`` attribute is set to the
    # literal ``"dispatch"`` so any logging / debugging
    # helper that prints ``args.command`` shows the actual
    # subcommand.
    parser = argparse.ArgumentParser(
        prog="dispatch.py",
        description="Shoggoth dispatcher: validate an inbound webhook "
                    "event and decide whether the command-handler worker "
                    "step should run.")
    parser.add_argument("original_command",
                        help="The webhook's original command (`pr-update` / "
                             "`task` / `ci-failure` / `sandbox` / "
                             "`shoggoth-sandbox` / `pr-merged`)")
    parser.add_argument("task_id", nargs="?", default=None,
                        help="Redmine task ID (used by the `task` command)")
    parsed = parser.parse_args()

    args = argparse.Namespace(
        command="dispatch",
        original_command=parsed.original_command,
        task_id=parsed.task_id,
    )

    # ``read_tokens=False`` skips the Gitea/Redmine ``kubectl
    # get secret`` round-trips the constructors otherwise
    # perform. The api-proxy injects the bearer token for the
    # API calls made here, so the skipped reads don't break
    # anything.
    gitea = Gitea(read_tokens=False)
    redmine = Redmine(read_tokens=False)

    cmd = DispatchCommand(args, gitea, redmine)
    cmd.execute()


if __name__ == "__main__":
    sys.exit(main())