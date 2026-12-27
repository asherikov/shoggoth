"""Part of the shoggoth workflow package; see the package __init__ for the module map."""


import sys

from ..memory import memory_consolidate_prompt
from ..util import die, log
from .base import CommandBase

class PrMergedCommand(CommandBase):
    def __init__(self, shoggoth, gitea, redmine, agent):
        super().__init__(gitea, redmine, agent, shoggoth=shoggoth)

    def execute(self):
        """Close the merged PR's task, confirm on the PR, consolidate memory.

        Runs in the worker step after the dispatcher's
        ``_handle_pr_merged`` has validated the merge and resolved
        the task. The dispatch step never alters a task or a pull
        request, so this handler owns every write: the Redmine
        transition to ``Closed``, the confirmation comment, and the
        basic-memory consolidation. Both merge checks are repeated
        here as defence in depth because state can change between
        the dispatch decision and the worker start.

        Write order is deliberate: the Redmine PUT is load-bearing
        and runs first, the comment confirms it, and the
        consolidation runs last. A consolidation failure then leaves
        the task correctly Closed with a Failed workflow, instead of
        an unclosed task.

        Exit paths:
          * not a merged close (defence-in-depth re-check failed) --
            log + return, not actionable.
          * branch names no task -- log + return, not actionable: no
            task to close or consolidate.
          * Redmine failure -- ``die()`` so the workflow is marked
            Failed rather than reporting a misleading success.
          * comment failure -- best-effort WARNING: the status
            change already landed and must not be masked.
          * consolidation done -- the agent run is the last step; a
            non-zero exit ``die()``s for the same reason.
        """
        action = self.gitea.get_pr_action()
        merged = (self.gitea._payload.get("pull_request") or {}).get("merged")
        repo_full_name = self.gitea.get_repo_full_name()
        pr_number = self.gitea.get_pr_number()
        pr_branch = self.gitea.get_pr_branch()
        pr_url = self.gitea.get_pr_url()
        log(f"pr-merged: action={action} merged={merged} "
            f"repo={repo_full_name} pr={pr_number} branch={pr_branch}")
        if action != "closed" or not merged:
            log("pr-merged: payload is not a merged close; "
                "exiting 0 (not actionable)")
            return
        task = self.redmine.find_task_for_branch(pr_branch, repo_full_name)
        if task is None:
            log(f"pr-merged: no redmine task matches branch "
                f"{pr_branch!r}; exiting 0 (not actionable)")
            return
        task_id = task.get("id")
        task_subject = self.shoggoth.task_subject
        print(f"=== PR MERGED: task #{task_id} subject={task_subject} ===",
              flush=True)

        try:
            self.redmine.update_issue(
                task_id,
                "--status", "Closed",
                "--note", f"Pull request merged: {pr_url}",
            )
        except Exception as e:
            die(f"pr-merged: failed to set task #{task_id} to "
                f"Closed: {e}")
        log(f"pr-merged: task_id={task_id} set to 'Closed'")

        result = self.gitea.post_pr_comment_attributed(
            repo_full_name, pr_number,
            f"Task #{task_id} set to Closed.")
        if result is None:
            log("pr-merged: WARNING failed to post PR "
                "comment confirming the task resolution",
                file=sys.stderr)

        self._consolidate_memory(task_id, task_subject, pr_url, pr_branch)

    def _consolidate_memory(self, task_id, task_subject, pr_url, pr_branch):
        log(f"pr-merged: consolidating memory for task_id={task_id} "
            f"subject={task_subject!r}")
        print(f"=== PR MERGED MEMORY CONSOLIDATION: task #{task_id} "
              f"subject={task_subject} ===", flush=True)

        self.agent.start_session("pr-merged")

        prompt = (
            f"Pull request {pr_url} (branch {pr_branch}) was merged and "
            f"Redmine task #{task_id} is Closed.\n\n"
            f"{memory_consolidate_prompt(self.shoggoth.project, task_subject, task_id=task_id, pr_url=pr_url)}"
        )

        rc = self.agent.prompt_with_retry(prompt,
                                          retry_label="pr-merged-consolidate",
                                          timeout=self._agent_timeout())
        if rc != 0:
            die(f"pr-merged: qwen agent exited with code {rc}")

        self.agent.stop_session()
        log(f"pr-merged: memory consolidation done for task #{task_id}")
