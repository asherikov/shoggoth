"""Part of the shoggoth workflow package; see the package __init__ for the module map."""

# The deployment runs a single Basic Memory project and every workflow
# prompt must anchor the basic_memory MCP calls to it: Basic Memory
# treats the project argument as a directory under its project root,
# so an unanchored name silently creates a new project per task or
# pull request.
MEMORY_PROJECT = "main"

TASK_NOTE_DIRECTORY = "tasks"
PROJECT_NOTE_DIRECTORY = "projects"


def _memory_call_convention():
    return (
        f'Use the basic_memory MCP tools with project="{MEMORY_PROJECT}" '
        f"— the deployment's single Basic Memory project. Never pass "
        f"another project name and never create a new project."
    )


def _note_guidance(project, subject, write):
    if subject:
        title = f"Task: {subject}"
        directory = TASK_NOTE_DIRECTORY
        query = title
    else:
        title = f"Project: {project}"
        directory = PROJECT_NOTE_DIRECTORY
        query = f"Redmine project {project}"
    guidance = (
        f'Search basic_memory-bm_search(project="{MEMORY_PROJECT}", '
        f'query="{query}") for the note titled "{title}"'
    )
    if write:
        guidance += (
            f" and update it with basic_memory-bm_edit; create it with "
            f'basic_memory-bm_write(title="{title}", '
            f'directory="{directory}") only when no such note exists'
        )
    else:
        guidance += " and read it with basic_memory-bm_read"
    return guidance


def memory_update_prompt(project, subject=None, kind="task"):
    if subject:
        target = f"Redmine project {project} and the {kind} \"{subject}\""
    else:
        target = f"Redmine project {project}"
    return (
        f"Update basic memory with any new information learned about "
        f"{target}. {_memory_call_convention()} "
        f"{_note_guidance(project, subject, write=True)}. File everything "
        f"about this run in that single note — never one note per run."
    )


def memory_load_prompt(project, subject=None):
    if subject:
        target = f'the task "{subject}"'
    else:
        target = f"Redmine project {project}"
    return (
        f"Load prior memories for {target} from basic memory. "
        f"{_memory_call_convention()} "
        f"{_note_guidance(project, subject, write=False)}. Missing "
        f"memories are not a failure. When done, stop and wait for "
        f"further instructions."
    )


def memory_consolidate_prompt(project, subject, task_id=None, pr_url=None):
    task_ref = f"Redmine task #{task_id}" if task_id else "the task"
    pr_ref = f" for the merged pull request {pr_url}" if pr_url else ""
    return (
        f"Consolidate the memory of {task_ref} \"{subject}\"{pr_ref} "
        f"into the project memory, following the memory-reflect skill. "
        f"{_memory_call_convention()} "
        f"Read both notes: {_note_guidance(project, subject, write=False)}; "
        f"read the project note — titled \"Project: {project}\" in "
        f"directory \"{PROJECT_NOTE_DIRECTORY}\" — the same way. Missing "
        f"memories are not a failure. "
        f"Update the project note with basic_memory-bm_edit so it "
        f"carries the decisions, lessons, and conventions from the "
        f"task note that outlive the task, and create it with "
        f'basic_memory-bm_write(title="Project: {project}", '
        f'directory="{PROJECT_NOTE_DIRECTORY}") only when it does not '
        f"exist yet. The task note stays as the per-task record. "
        f"Do not modify the working tree and do not create commits, "
        f"pushes, or pull requests — this run only touches basic "
        f"memory."
    )
