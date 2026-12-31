"""Part of the shoggoth workflow package; see the package __init__ for the module map."""
from datetime import datetime, timezone
import base64
import json
import re
import subprocess
import sys
import threading


CI_FAILURE_BRANCH_PREFIX = "shoggoth/ci-failure/"


class TimestampedStream:
    def __init__(self, stream):
        self._stream = stream
        self._pending = ""
        self._lock = threading.Lock()

    def write(self, text):
        with self._lock:
            self._pending += text
            while "\n" in self._pending:
                line, self._pending = self._pending.split("\n", 1)
                self._write_line(line)
        return len(text)

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def flush(self):
        with self._lock:
            if self._pending:
                self._write_line(self._pending)
                self._pending = ""
            self._stream.flush()

    def close(self):
        self.flush()
        self._stream.close()

    def _write_line(self, line):
        timestamp = datetime.now(timezone.utc).isoformat(
            timespec="milliseconds").replace("+00:00", "Z")
        self._stream.write(f"[{timestamp}] {line}\n")

    def __getattr__(self, name):
        return getattr(self._stream, name)


def install_timestamped_logs():
    if not isinstance(sys.stdout, TimestampedStream):
        sys.stdout = TimestampedStream(sys.stdout)
    if not isinstance(sys.stderr, TimestampedStream):
        sys.stderr = TimestampedStream(sys.stderr)


def log(msg, file=None):
    """Print ``msg`` with one ``[shoggoth]`` prefix per line.

    The default for ``file`` resolves to ``sys.stderr`` at call
    time, not at function-definition time: a ``file=sys.stderr``
    default argument is evaluated once at import, so it holds the
    file object installed at import and later replacements of
    ``sys.stderr`` are bypassed. Resolving at call time costs one
    ``getattr`` per call.
    """
    if file is None:
        file = sys.stderr
    for line in msg.splitlines() or [""]:
        print(f"[shoggoth] {line}", file=file, flush=True)
def die(msg):
    print(f"ERROR: {msg}", file=sys.stderr, flush=True)
    sys.exit(1)

def decode_payload(value):
    return json.loads(base64.b64decode(value, validate=True).decode())

def _redact_argv_for_log(cmd):
    """Return a copy of ``cmd`` with secret-bearing tokens masked.

    Used only for log output — never for execution. ``run()`` calls
    this on its raw argv so the execution path remains untouched and
    the redactor can be tightened without affecting behavior.
    """
    out = []
    redact_eq = {"--from-literal", "--from-file", "--header",
                 "--user", "--password", "--token", "-u", "-p"}
    redact_eq_prefixes = ("--from-literal=", "--header=", "--token=")
    redact_colon_prefixes = ("Authorization:", "X-Vault-Token:",
                             "X-Redmine-API-Key:")
    for arg in cmd:
        a = str(arg)
        if any(a.startswith(p) for p in redact_eq_prefixes):
            out.append(a.split("=", 1)[0] + "=***")
        elif any(a.startswith(p) for p in redact_colon_prefixes):
            out.append(a.split(":", 1)[0] + ": ***")
        elif a in redact_eq:
            out.append(a)
        elif len(out) and out[-1] in redact_eq:
            out.append("***")
        else:
            out.append(a)
    return out
def run(cmd, **kwargs):
    """Run ``cmd`` via ``subprocess.run`` with capture_output/text on,
    and unconditionally emit one log row per channel. The argv is
    passed verbatim to ``subprocess.run`` (and therefore to the
    process); the log row, however, uses a redacted copy via
    ``_redact_argv_for_log`` so secret-bearing tokens
    (``--from-literal=KEY=VALUE``, ``Authorization: token X``, ``-p
    password``) never land in the workflow log.
    """
    kwargs.setdefault("check", True)
    kwargs.setdefault("capture_output", True)
    kwargs.setdefault("text", True)
    log(f"run: {' '.join(_redact_argv_for_log(cmd))}")
    try:
        result = subprocess.run(cmd, **kwargs)
    except FileNotFoundError as e:
        # The first element of ``cmd`` (the executable) is missing
        # from PATH. Returning a synthetic non-zero CompletedProcess
        # lets callers treat this the same as a normal failure.
        log(f"run: executable not found: {cmd[0] if cmd else '?'} ({e})")
        return subprocess.CompletedProcess(cmd, returncode=127,
                                             stdout="",
                                             stderr=f"{cmd[0] if cmd else '?'}: not found")
    except subprocess.TimeoutExpired as e:
        log(f"run: TIMEOUT after {e.timeout}s: {' '.join(_redact_argv_for_log(cmd))}")
        stderr = e.stderr
        if isinstance(stderr, bytes):
            stderr = stderr.decode(errors="replace") if stderr else ""
        if stderr:
            log(f"run: timeout stderr: {stderr[:500]}")
        return subprocess.CompletedProcess(cmd, returncode=124,
                                             stdout=e.stdout or "",
                                             stderr=e.stderr or "")
    log(f"run: rc={result.returncode}")
    if result.stdout:
        log(f"run: stdout: {result.stdout.strip()[:500]}")
    if result.stderr:
        log(f"run: stderr: {result.stderr.strip()[:500]}")
    return result
def normalize_for_branch(text):
    text = text.lower()
    text = re.sub(r"[^a-z0-9]", "-", text)
    text = re.sub(r"-+", "-", text)
    return text.strip("-")

def ci_source_branch(branch):
    if branch and branch.startswith(CI_FAILURE_BRANCH_PREFIX):
        return branch[len(CI_FAILURE_BRANCH_PREFIX):]
    return branch
