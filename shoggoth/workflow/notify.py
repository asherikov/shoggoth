import base64
import json
import os
import ssl
import sys
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def _one_line(value):
    return " ".join(str(value or "").split())


def _status_word(status):
    value = _one_line(status).lower()
    return {
        "succeeded": "SUCCESS",
        "success": "SUCCESS",
        "failed": "FAILURE",
        "failure": "FAILURE",
        "error": "ERROR",
    }.get(value, value.upper().replace("_", " ") or "UNKNOWN")


def _linked(text, url):
    if not url:
        return text
    escaped = text.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
    return f"[{escaped}]({url})"


def _argo_message(workflow_command, workflow_status, workflow_url):
    command = _one_line(workflow_command) or "workflow"
    return _linked(
        f"ARGO {_status_word(workflow_status)} {command} command",
        workflow_url,
    )


def _ci_message(payload):
    run = payload.get("workflow_run") or {}
    repository = payload.get("repository") or {}
    conclusion = run.get("conclusion") or run.get("status") or "unknown"
    name = run.get("name") or run.get("display_title") or "CI"
    project = repository.get("full_name") or repository.get("name") or "repository"
    return _linked(
        f"CI {_status_word(conclusion)} {_one_line(name)} for {_one_line(project)}",
        run.get("html_url"),
    )


def _redmine_message(payload, domain):
    data = payload.get("data") or {}
    issue = data.get("issue") or {}
    journal = data.get("journal") or {}
    user = journal.get("user") or {}
    status = issue.get("status") or {}
    task_id = issue.get("id", "?")
    subject = _one_line(issue.get("subject")) or f"task #{task_id}"
    status_name = _one_line(status.get("name")) or "UNKNOWN"
    actor = _one_line(user.get("name"))
    suffix = f" by {actor}" if actor else ""
    url = f"http://redmine.{domain}/issues/{task_id}" if domain else ""
    return _linked(
        f"REDMINE STATUS task #{task_id}: {subject} — {status_name}{suffix}",
        url,
    )


def _service_message(payload):
    title = (payload.get("title") or payload.get("summary")
             or payload.get("service") or payload.get("message")
             or "notification")
    source = payload.get("source") or "SERVICE"
    status = payload.get("status") or payload.get("level") or "INFO"
    url = payload.get("url") or payload.get("html_url")
    return _linked(
        f"{_one_line(source).upper()} {_status_word(status)} {_one_line(title)}",
        url,
    )


def format_message(source, payload_text, workflow_name, workflow_namespace,
                   workflow_status, workflow_url, workflow_command="",
                   domain=""):
    try:
        payload = json.loads(
            base64.b64decode(payload_text, validate=True).decode()
        ) if payload_text else {}
    except ValueError:
        payload = {"message": payload_text}
    if not isinstance(payload, dict):
        payload = {"message": str(payload)}
    if source == "ci":
        message = _ci_message(payload)
    elif source == "redmine":
        message = _redmine_message(payload, domain)
    elif source == "service":
        message = _service_message(payload)
    else:
        message = _argo_message(
            workflow_command,
            workflow_status,
            workflow_url,
        )
    return message[:12000]


def send(message):
    base_url = os.environ["ZULIP_URL"].rstrip("/")
    stream = os.environ["ZULIP_NOTIFICATIONS_STREAM"]
    topic = os.environ.get("ZULIP_NOTIFICATIONS_TOPIC", "notifications")
    query = urlencode({
        "api_key": os.environ["ZULIP_NOTIFICATIONS_BOT_API_KEY"],
        "stream": stream,
    })
    request = Request(
        f"{base_url}/api/v1/external/slack_incoming?{query}",
        data=json.dumps({"text": message, "channel": topic}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    context = ssl.create_default_context(cafile=os.environ.get("SSL_CERT_FILE") or None)
    strict = getattr(ssl, "VERIFY_X509_STRICT", 0)
    if strict:
        context.verify_flags &= ~strict
    with urlopen(request, context=context, timeout=30):
        pass


def main():
    workflow_namespace = os.environ.get("SHOGGOTH_WORKFLOW_NAMESPACE", "")
    workflow_name = os.environ.get("SHOGGOTH_WORKFLOW_NAME", "")
    domain = os.environ["SHOGGOTH_DOMAIN"]
    workflow_url = (
        f"http://argo.{domain}/workflows/{workflow_namespace}/{workflow_name}"
        if workflow_name else ""
    )
    message = format_message(
        os.environ.get("SHOGGOTH_NOTIFICATION_SOURCE", "argo"),
        os.environ.get("SHOGGOTH_NOTIFICATION_PAYLOAD", "e30="),
        workflow_name,
        workflow_namespace,
        os.environ.get("SHOGGOTH_WORKFLOW_STATUS", ""),
        workflow_url,
        os.environ.get("SHOGGOTH_NOTIFICATION_COMMAND", ""),
        domain,
    )
    try:
        send(message)
    except Exception as error:
        print(f"notify: delivery failed: {error}", file=sys.stderr)


if __name__ == "__main__":
    main()
