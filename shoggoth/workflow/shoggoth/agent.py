"""Part of the shoggoth workflow package; see the package __init__ for the module map."""
import ctypes
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from .otlp import OtlpLogger
from .util import die, log, run
from .state import params


def _normalise_diff_path(path):
    """Strip prefixes the agent may prepend to a repo-relative path.

    The ``git diff`` ``+++ b/<path>`` header and Gitea's
    ``comments[].path`` both use the repo-root-relative
    form (no leading ``./``, no leading ``/``). The agent,
    however, sometimes reports paths with a leading ``./``
    (``./README.md`` from a relative-path read) or a
    leading ``/`` (``/README.md`` from an absolute read).
    Strip those so the inline-anchor ``path`` sent to
    Gitea in the review payload keys against the same form
    the diff (and Gitea's own comment records) use.
    """
    if not path:
        return path
    p = path
    while p.startswith("./"):
        p = p[2:]
    if p.startswith("/"):
        p = p[1:]
    return p


class Agent:
    # Default per-invocation wall-clock cap for ``prompt()`` / the
    # ``pr-comment`` per-comment retries. Read from the environment
    # through ``params`` (``SHOGGOTH_AGENT_TIMEOUT``), so the default
    # applies wherever the env var is unset (tests, one-off local
    # runs). It is the per-prompt ceiling so a single hung agent
    # doesn't burn the whole run's budget.
    AGENT_TIMEOUT = params.shoggoth_agent_timeout

    # Forbidden bash glob patterns the agent must NEVER invoke — git
    # commits/pushes/tags, wsh and wshandler wrappers — encoded as
    # the Qwen Code permission-deny syntax. Pulled out of the module
    # top level because every consumer is inside this class.
    QWEN_DENY_PATTERNS = [
        "Bash(git commit*)",
        "Bash(git commit)",
        "Bash(git push*)",
        "Bash(git push)",
        "Bash(git tag*)",
        "Bash(git tag)",
        "Bash(git -C * commit*)",
        "Bash(git -C * push*)",
        "Bash(git -C * tag*)",
        "Bash(wsh *commit*)",
        "Bash(wsh *push*)",
        "Bash(wsh *tag*)",
        "Bash(wshandler commit*)",
        "Bash(wshandler push*)",
        "Bash(wshandler tag*)",
        "Bash(wshandler tag)",
    ]

    # Allowed tool sets per session kind. ``full`` is unrestricted;
    # ``pr-review`` / ``pr-comment`` exclude mutating tools because
    # those sessions are read-only reviews.
    TOOL_PROFILES = {
        "full": [],
        "pr-review": [
            "edit",
            "write_file",
            "notebook_edit",
        ],
        "pr-comment": [],
    }

    # Map Qwen session kind (``start_session(event_type=...)``) to
    # the corresponding ``TOOL_PROFILES`` key. ``support`` is the
    # support-question flow of the ``task`` command: the agent only
    # answers the issue's question (no branch, commit or PR comes out
    # of the run), but it still gets the unrestricted profile because
    # answering may need to read and run anything in the prepared
    # tree — the prompt forbids modifying it.
    TOOL_PROFILE_BY_SESSION = {
        "task": "full",
        "support": "full",
        "ci-failure": "full",
        "pr-review": "pr-review",
        "pr-comment": "pr-comment",
        "pr-merged": "full",
    }

    # Env-var names whose values must NEVER leak to the qwen subprocess:
    # stripping these from the inherited env before Popen() keeps
    # injected secrets (default AI token) out of the model context. The
    # Gitea / Redmine / LDAP tokens are read from K8s directly. Git
    # authentication can also be inherited through SSH_AUTH_SOCK,
    # askpass helpers, or GIT_CONFIG_*; none may reach the agent.
    # SHOGGOTH_VAULT_TOKEN is filtered as a defensive measure: this
    # module does not read it, but it must not leak to the agent either.
    SECRET_ENV_KEYS = frozenset([
        "SHOGGOTH_VAULT_TOKEN",
        "SHOGGOTH_AI_DEFAULT_TOKEN",
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "GITEA_TOKEN",
        "GITEA_SERVER_TOKEN",
        "GITEA_SLAVE_TOKEN",
        "GIT_ASKPASS",
        "GIT_SSH",
        "GIT_SSH_COMMAND",
        "GIT_SSH_VARIANT",
        "SSH_AGENT_PID",
        "SSH_ASKPASS",
        "SSH_ASKPASS_REQUIRE",
        "SSH_AUTH_SOCK",
        "SSH_ID_RSA",
    ])
    SECRET_ENV_PREFIXES = ("GIT_CONFIG_",)

    ANTI_LEAK_DIRECTIVE = (
        "Do not emit thinking markup (e.g., <thinking>, <thought>, or any "
        "XML/HTML tags that resemble reasoning traces). Output only the final "
        "answer.\n\n"
    )

    @staticmethod
    def _filter_qwen_env():
        return {k: v for k, v in os.environ.items()
                if k not in Agent.SECRET_ENV_KEYS
                and not k.startswith(Agent.SECRET_ENV_PREFIXES)}

    @staticmethod
    def _extract_review_json(text):
        """Find and parse a JSON review object from agent assistant text.

        Looks for the first ```json ... ``` fenced block (or a bare JSON
        object ending at the END_OF_REVIEW marker), validates it has the
        expected shape, and returns the parsed dict. Returns None if
        nothing usable is found.
        """
        return Agent._extract_agent_json(text, "END_OF_REVIEW",
                                          ("verdict", "findings", "summary"))

    @staticmethod
    def _extract_agent_json(text, end_marker, required_keys=()):
        """Extract the most complete JSON object from agent output."""
        def usable(data):
            return (isinstance(data, dict)
                    and (not required_keys
                         or any(key in data for key in required_keys)))

        def scan(candidates):
            best = None
            best_score = 0
            best_span = 0
            decoder = json.JSONDecoder()
            for candidate in candidates:
                if not isinstance(candidate, str):
                    continue
                for i, ch in enumerate(candidate):
                    if ch != "{":
                        continue
                    try:
                        data, end = decoder.raw_decode(candidate, i)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(data, dict):
                        continue
                    score = sum(key in data for key in required_keys)
                    if required_keys and score == 0:
                        continue
                    span = end - i
                    if (score > best_score
                            or (score == best_score and span > best_span)):
                        best = data
                        best_score = score
                        best_span = span
            return best

        if isinstance(text, dict):
            if usable(text):
                return text
            text = text.get("structured_result") or text.get("result") or ""
        if not isinstance(text, str) or not text.strip():
            return None

        if end_marker:
            text = text.partition(end_marker)[0]
            if not text.strip():
                return None

        primary = [text]
        stripped = text.strip()
        try:
            decoded = json.loads(stripped)
        except (json.JSONDecodeError, ValueError):
            decoded = None
        if isinstance(decoded, dict):
            if usable(decoded):
                return decoded
            for key in ("structured_result", "result"):
                value = decoded.get(key)
                if usable(value):
                    return value
                if isinstance(value, str):
                    primary.append(value)
        elif isinstance(decoded, str):
            primary.append(decoded)

        data = scan(primary)
        if data is not None:
            return data

        fallback = []
        if '\\"' in text:
            fallback.append(text.replace('\\"', '"'))
        if "\\n" in text:
            fallback.append(text.replace("\\n", "\n"))
        return scan(fallback)

    @staticmethod
    def _format_review_json(review_data, pr_title, pr_url,
                             diff_text=None):
        """Render a qwen review run --json result as a Markdown review body
        suitable for posting as a single Gitea PR review.

        When ``diff_text`` is provided, also returns a list of
        inline comments (``{path, body, new_position}``) for
        the findings that have a resolvable path/line.
        Returns the tuple ``(markdown_body, inline_comments)``
        in that case; returns just the markdown string when
        ``diff_text`` is ``None``.

        ``new_position`` is a FILE LINE NUMBER, not a
        unified-diff position. Gitea uses the value to cut the
        diff context around that line and stores it as the
        comment's line number. The field name is misleading;
        treating it as a diff position is a common source of
        off-by-N bugs in review bots
        (the symptom: a comment at "file:493" lands at
        line 12 because the diff position 12 was sent
        instead of the line number 493).

        A finding becomes an inline comment when:
          - ``path`` and ``line`` are present
          - ``line`` is a positive integer

        Gitea generates the diff context for unchanged lines
        too, so there's no need to validate that the line falls
        in a changed hunk. If the line is invalid (e.g. past
        EOF), Gitea rejects the whole review and the review
        falls back to body-only via ``post_pr_review_chunked``.

        Inline comment body always carries the full finding
        text plus the ``path:line`` location, so reviewers
        see the context at the anchor without cross-
        referencing the rolled-up list. The review body
        shows only the ``path:line`` location for findings
        that were posted inline — duplicating the full text
        in the body would be noisy. Findings without a
        resolvable path/line keep their full text in the
        body so reviewers still see them.
        """
        if not isinstance(review_data, dict):
            return ("", []) if diff_text is not None else ""
        findings = review_data.get("findings") or []
        verdict = review_data.get("verdict") or ""
        summary = (review_data.get("summary")
                   or review_data.get("summary_md")
                   or review_data.get("body") or "")
        parts = [f"## Code review: {pr_title}", f"PR: {pr_url}", ""]
        if verdict:
            parts.append(f"**Verdict:** {verdict}")
            parts.append("")
        if summary and not findings:
            parts.append(summary.strip())
            parts.append("")
        inline_comments = []
        if findings:
            parts.append("### Findings")
            parts.append("")
            for f in findings:
                sev = (f.get("severity") or "info").upper()
                path = f.get("path") or "?"
                raw_line = f.get("line") or f.get("start_line")
                # The agent sometimes reports ``line`` as a
                # string ("260") and Gitea's API expects
                # an int. Normalise to int before
                # sending.
                line = None
                if raw_line is not None:
                    try:
                        line = int(raw_line)
                    except (TypeError, ValueError):
                        line = None
                loc = f"{path}:{line}" if line is not None else path
                body = (f.get("body") or f.get("message") or "").strip()
                # ``new_position`` is a file line number
                # — see the Gitea API contract noted in
                # the docstring above. Send the line
                # directly; no diff-position lookup.
                if (diff_text is not None and path != "?"
                    and line is not None and line > 0):
                    norm_path = _normalise_diff_path(path)
                    # Body shows only the location; the
                    # full text lives in the inline
                    # comment.
                    parts.append(f"- **[{sev}]** `{path}:{line}`")
                    parts.append("")
                    comment_body = (
                        f"**[{sev}]** at `{path}:{line}`\n\n{body}"
                        if body else
                        f"**[{sev}]** at `{path}:{line}`"
                    )
                    inline_comments.append({
                        "path": norm_path,
                        "body": comment_body,
                        "new_position": line,
                    })
                else:
                    # No inline comment (no path/line, or
                    # non-positive line): include the full
                    # text in the body so reviewers still
                    # see it.
                    parts.append(f"- **[{sev}]** `{loc}`")
                    if body:
                        for bl in body.splitlines():
                            parts.append(f"  {bl}")
                    parts.append("")
        elif not summary:
            parts.append("_No issues found._")
        if diff_text is not None:
            return "\n".join(parts), inline_comments
        return "\n".join(parts)

    def __init__(self, shoggoth):
        self.shoggoth = shoggoth
        self.otlp = OtlpLogger(params.otel_endpoint)
        self.tool_profile = "full"
        self._qwen_settings_path = None
        self._context_prompts = set()
        self._plugin_installed = False

    def start_session(self, event_type, index_repo_dir=None):
        self.tool_profile = Agent.TOOL_PROFILE_BY_SESSION.get(event_type, "full")
        self._context_prompts = set()
        log(f"start_session: event_type={event_type} "
            f"tool_profile={self.tool_profile}")
        self.otlp.start_session(event_type)

        # System settings for the qwen subprocess: permission denials plus
        # the litellm MCP gateway. The gateway cannot come from the agent
        # plugin — qwen's Agent Plugins v1 loader rejects the plugin's
        # streamable-http entry because a non-loopback http:// URL must be
        # HTTPS, and skips it with only a debug-log warning. The settings
        # path applies no protocol rule; an `httpUrl` key selects the
        # streamable-http transport.
        system_settings = {}
        deny_rules = Agent.QWEN_DENY_PATTERNS
        if deny_rules:
            system_settings["permissions"] = {"deny": deny_rules}
        mcp_url = params.mcp_litellm_url
        if not mcp_url.endswith("/"):
            mcp_url += "/"
        system_settings["mcpServers"] = {"shoggoth": {"httpUrl": mcp_url}}

        settings_path = f"/tmp/qwen-settings-{self.otlp.session_id}.json"
        try:
            with open(settings_path, "w") as f:
                json.dump(system_settings, f)
            self._qwen_settings_path = settings_path
            log(f"start_session: wrote qwen system settings to {settings_path} "
                f"({len(deny_rules)} deny rules, mcp gateway {mcp_url})")
        except OSError as e:
            print(f"WARNING: failed to write qwen system settings file "
                  f"{settings_path}: {e}", file=sys.stderr)
            self._qwen_settings_path = None

        if not self._plugin_installed:
            plugin_url = f"http://{self.shoggoth.domain}/plugin.tar.gz"
            plugin_archive = run(
                ["curl", "-sfS", "--max-time", "30", "-o",
                 "/tmp/plugin.tar.gz", plugin_url],
                check=False, capture_output=True, text=True, timeout=60)
            if plugin_archive.returncode != 0:
                die(f"failed to download plugin from {plugin_url}: "
                    f"{plugin_archive.stderr.strip()}")

            plugin_install = run(
                ["qwen", "extensions", "install", "/tmp/plugin.tar.gz",
                 "--scope", "user", "--consent"],
                check=False, capture_output=True, text=True, timeout=60)
            if plugin_install.returncode != 0:
                err = (plugin_install.stderr or plugin_install.stdout or "").strip()
                die(f"failed to install plugin from {plugin_url}: {err}")
            self._plugin_installed = True

        index_path = index_repo_dir or self.shoggoth.repo_dir
        index_result = run(
            ["codebase-memory-mcp", "cli", "index_repository",
             json.dumps({"repo_path": index_path})],
            check=False, capture_output=True, text=True, timeout=120,
        )
        if index_result.returncode != 0:
            print(f"WARNING: codebase-memory-mcp indexing failed: "
                  f"{index_result.stderr.strip()}", file=sys.stderr)

    @staticmethod
    def _enable_child_subreaper():
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            prctl = libc.prctl
        except (OSError, AttributeError):
            return None
        previous = ctypes.c_int()
        if prctl(37, ctypes.byref(previous), 0, 0, 0) != 0 or previous.value:
            return None
        if prctl(36, 1, 0, 0, 0) != 0:
            return None
        return libc

    @staticmethod
    def _direct_children():
        path = f"/proc/{os.getpid()}/task/{os.getpid()}/children"
        try:
            with open(path, encoding="utf-8") as stream:
                return {int(pid) for pid in stream.read().split()}
        except (OSError, ValueError):
            return set()

    @staticmethod
    def _kill_orphaned_children(previous_children):
        pending = set()
        deadline = time.monotonic() + 5
        while True:
            pending.update(Agent._direct_children() - previous_children)
            if not pending:
                return
            for pid in pending:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            for pid in tuple(pending):
                try:
                    waited, _ = os.waitpid(pid, os.WNOHANG)
                except ChildProcessError:
                    pending.remove(pid)
                else:
                    if waited == pid:
                        pending.remove(pid)
            if time.monotonic() >= deadline:
                die(f"agent child processes {sorted(pending)} did not terminate")
            time.sleep(0.01)

    def prompt(self, text, resume=False, timeout=None, cwd=None,
               json_schema=None, env=None, context_repo_dir=None):
        effective_timeout = self.shoggoth.agent_timeout()
        timeout = (effective_timeout if timeout is None
                   else min(timeout, effective_timeout))
        if cwd is None:
            if self.shoggoth.type == "ccws":
                cwd = "/ccws"
            else:
                cwd = self.shoggoth.repo_dir
        context = self.shoggoth.agent_context(context_repo_dir)
        if context and context not in self._context_prompts:
            text = f"{context}\n{text}"
            self._context_prompts.add(context)
        os.chdir(cwd)
        log(f"prompt: cwd={cwd}")

        cmd = ["qwen", "--yolo", "--output-format", "stream-json"]
        if json_schema is not None:
            schema = (json.dumps(json_schema)
                      if isinstance(json_schema, dict) else json_schema)
            cmd.extend(["--json-schema", schema])
        for excluded in Agent.TOOL_PROFILES.get(self.tool_profile, []):
            cmd.extend(["--exclude-tools", excluded])
        if resume:
            cmd.extend(["--resume", self.otlp.session_id])
        else:
            cmd.extend(["--session-id", self.otlp.session_id])
        cmd.extend(["--prompt", "Process the input from stdin."])

        log(f"prompt: resume={resume} session={self.otlp.session_id} "
            f"timeout={timeout} tool_profile={self.tool_profile}")
        log(f"prompt: cmd={' '.join(cmd[:4])}... (prompt length={len(text)})")
        log(f"prompt: text:\n{Agent.ANTI_LEAK_DIRECTIVE}{text}")
        log("prompt: starting qwen subprocess")

        def _pump(stream, label):
            try:
                for line in iter(stream.readline, b""):
                    decoded = line.decode(errors="replace")
                    if label == "stdout":
                        sys.stdout.write(decoded)
                        sys.stdout.flush()
                        stripped = decoded.rstrip("\n")
                        self.otlp._push_line(stripped)
                        self.otlp._capture_stream_json(stripped)
                    else:
                        sys.stderr.write(decoded)
                        sys.stderr.flush()
            except Exception as e:
                print(f"WARNING: stream pump {label} crashed: {e}", file=sys.stderr)
            finally:
                stream.close()

        qwen_env = self._filter_qwen_env()
        if env:
            qwen_env.update(env)
        if self._qwen_settings_path:
            qwen_env["QWEN_CODE_SYSTEM_SETTINGS_PATH"] = self._qwen_settings_path

        self.otlp.reset()
        previous_children = Agent._direct_children()
        subreaper = Agent._enable_child_subreaper()
        try:
            with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as prompt_input:
                prompt_input.write(Agent.ANTI_LEAK_DIRECTIVE + text)
                prompt_input.seek(0)
                qwen = subprocess.Popen(
                    cmd,
                    stdin=prompt_input,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=qwen_env,
                    start_new_session=True,
                )

                def _kill_process_group():
                    try:
                        os.killpg(qwen.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    Agent._kill_orphaned_children(previous_children)

                stdout_thread = threading.Thread(
                    target=_pump, args=(qwen.stdout, "stdout"), daemon=True)
                stderr_thread = threading.Thread(
                    target=_pump, args=(qwen.stderr, "stderr"), daemon=True)
                stdout_thread.start()
                stderr_thread.start()
                timed_out = False
                try:
                    qwen.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    log(f"prompt: TIMEOUT after {timeout}s, killing qwen")
                    qwen.kill()
                    qwen.wait()
                    timed_out = True
                _kill_process_group()
                stdout_thread.join(timeout=10)
                stderr_thread.join(timeout=10)
                if timed_out:
                    log("prompt: qwen killed due to timeout")
                    return 124
                log(f"prompt: qwen exited with code {qwen.returncode}")
                if self.otlp.last_error:
                    log(f"prompt: agent reported an error: {str(self.otlp.last_error)[:200]}")
                    return 125
                return qwen.returncode
        finally:
            try:
                Agent._kill_orphaned_children(previous_children)
            finally:
                if subreaper is not None:
                    subreaper.prctl(36, 0, 0, 0, 0)

    def prompt_with_retry(self, text, resume=False, timeout=None, cwd=None,
                          max_retries=3, retry_label=None, json_schema=None,
                          env=None, context_repo_dir=None):
        """Wrap prompt() with retry on leaked-thinking-tag errors.

        The bundled qwen-code parser throws
        InvalidStreamError("Model response leaked thinking tags.",
        "PROTOCOL_TAG_LEAK") when the model emits content that resembles an
        unclosed thinking tag. After the bundled protocolTagLeakMaxRetries=2
        the error surfaces as
        [API Error: Model response leaked thinking tags.] in the stream-json
        result event; qwen then exits non-zero and OtlpLogger.last_error is
        set. This wrapper catches that, rotates to a fresh qwen session-id
        so the model has no carryover from the failed run (LLM output is
        non-deterministic — subsequent attempts usually succeed), and retries.
        """
        label = retry_label or "prompt"
        for attempt in range(max_retries + 1):
            if attempt > 0:
                delay = 2 * attempt
                self.otlp._push_line(
                    f"{label}: leaked-thinking-tag error "
                    f"attempt={attempt}/{max_retries} "
                    f"delay={delay}s; rotating session and retrying")
                time.sleep(delay)
                self.otlp.reset()
                self.otlp.session_id = str(uuid.uuid4())
                self._context_prompts.clear()
                resume = False
            rc = self.prompt(text, resume=resume, timeout=timeout, cwd=cwd,
                             json_schema=json_schema, env=env,
                             context_repo_dir=context_repo_dir)
            if rc == 0:
                return rc
            err = str(self.otlp.last_error or "")
            if "leaked thinking tags" not in err:
                return rc
            if attempt >= max_retries:
                break
        self.otlp._push_line(
            f"{label}: gave up after {max_retries + 1} attempts "
            f"last_error={(str(self.otlp.last_error or ''))[:200]!r}")
        return rc


    def stop_session(self):
        log("stop_session")
        self.otlp.stop_session()
        if self._qwen_settings_path:
            try:
                os.unlink(self._qwen_settings_path)
                log(f"stop_session: removed qwen system settings file "
                    f"{self._qwen_settings_path}")
            except FileNotFoundError:
                pass
            except OSError as e:
                print(f"WARNING: failed to remove qwen system settings file "
                      f"{self._qwen_settings_path}: {e}", file=sys.stderr)
            self._qwen_settings_path = None
