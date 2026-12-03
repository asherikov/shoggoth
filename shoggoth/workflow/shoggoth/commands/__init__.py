"""Maintenance and workflow command implementations.

Each command class lives in its own module in this package, and this
``__init__`` re-exports the classes so callers can import them by
class name.

Adding a new command:
  1. Create ``commands/<name>.py`` with the class.
  2. Add the import here.
  3. Add the command to ``MAINTENANCE_COMMANDS`` (or
     ``WORKFLOW_COMMANDS``) in ``state.py``.
  4. Add the dispatch branch in ``cli.py``.
"""


from .argo_webhooks import (
    SetupArgoWebhooks,
    SetupRedmineArgoWebhooks,
    SetupRedmineWebhooks,
)
from .base import CommandBase, GiteaCommand
from .ci_failure import CiFailureCommand
from .dispatch import DispatchCommand
from .gitea_ldap_sync import GiteaLdapSync
from .mirror_sync import GithubMirrorSync
from .pr_merged import PrMergedCommand
from .pr_update import PrUpdateCommand
from .push_secret_check import PushSecretCheck
from .redmine_ldap_sync import RedmineLdapSync
from .runner_token import RunnerToken
from .slave_access import SlaveAccess
from .slave_test import SlaveTest
from .slave_token import SlaveToken
from .ssh_key import SshKey
from .task import TaskCommand
