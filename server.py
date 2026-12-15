"""Production-ready static + feedback persistence server for Kinsta and local use."""

from __future__ import annotations

import base64
import csv
import hmac
import html
import io
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone, tzinfo
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

BASE_DIR = Path(__file__).resolve().parent
FILE_LOCK = threading.Lock()


def get_toronto_tz() -> tzinfo:
    """Return America/Toronto ZoneInfo, falling back to fixed EST (-05:00) if tzdata is absent."""
    try:
        return ZoneInfo("America/Toronto")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=-5), name="EST")


TORONTO_TZ = get_toronto_tz()


def resolve_data_file() -> Path:
    """Resolve feedback JSON path, preferring explicit env vars or Kinsta /data mount."""
    explicit_file = os.environ.get("FEEDBACK_FILE", "").strip()
    if explicit_file:
        return Path(explicit_file)

    data_dir = os.environ.get("DATA_DIR", "").strip()
    if data_dir:
        return Path(data_dir) / "feedback-data.json"

    kinsta_mount = Path("/data")
    if kinsta_mount.is_dir():
        return kinsta_mount / "feedback-data.json"

    return BASE_DIR / "feedback-data.json"


DATA_FILE = resolve_data_file()


def compute_summary(submissions: list[dict]) -> dict:
    """Compute aggregate NPS vote counts and submission totals."""
    thumbs_up = sum(1 for item in submissions if item.get("vote") == "up")
    thumbs_down = sum(1 for item in submissions if item.get("vote") == "down")
    completed = sum(1 for item in submissions if item.get("status") == "completed")
    return {
        "thumbsUp": thumbs_up,
        "thumbsDown": thumbs_down,
        "netNpsSignal": thumbs_up - thumbs_down,
        "totalSubmissions": len(submissions),
        "completedSubmissions": completed,
    }


def load_data() -> dict:
    """Load feedback data from JSON file, initializing structure if missing."""
    if not DATA_FILE.exists():
        return {"summary": compute_summary([]), "submissions": [], "lastDigestAt": None}
    try:
        with DATA_FILE.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and isinstance(data.get("submissions"), list):
            data.setdefault("lastDigestAt", None)
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"summary": compute_summary([]), "submissions": [], "lastDigestAt": None}


def write_data_atomic(data: dict) -> None:
    """Write feedback JSON atomically."""
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = DATA_FILE.with_suffix(".json.tmp")
    with tmp_file.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    tmp_file.replace(DATA_FILE)


ALLOWED_STATIC_FILES = {"/index.html", "/feedback.html", "/challenger.html"}
ALLOWED_VOTES = {"up", "down"}
ALLOWED_STATUSES = {"vote_only", "completed"}
ALLOWED_RECOMMEND = {"yes", "maybe", "no"}
ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,80}$")


def sanitize_csv_cell(value: object) -> str:
    """Neutralize spreadsheet formula injection in CSV exports."""
    text = str(value if value is not None else "")
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def validate_submission_payload(payload: dict) -> tuple[dict | None, str | None]:
    """Validate and normalize /api/feedback payload while preserving Power Automate contract."""
    if not isinstance(payload, dict):
        return None, "Expected JSON object"

    raw_id = payload.get("id")
    sub_id = str(raw_id).strip() if raw_id is not None else ""
    if sub_id and not ID_PATTERN.match(sub_id):
        return None, "Invalid submission id"

    vote = payload.get("vote")
    if vote is not None:
        if not isinstance(vote, str) or vote not in ALLOWED_VOTES:
            return None, "Invalid vote value"

    status = payload.get("status")
    if status is None:
        status = "completed"
    elif not isinstance(status, str) or status not in ALLOWED_STATUSES:
        return None, "Invalid status value"

    usefulness = payload.get("usefulness")
    if usefulness is not None:
        if isinstance(usefulness, bool) or not isinstance(usefulness, (int, float)) or int(usefulness) != usefulness or not (1 <= int(usefulness) <= 5):
            return None, "Usefulness must be an integer between 1 and 5"
        usefulness = int(usefulness)

    recommend = payload.get("recommendToMuseums")
    if recommend is not None:
        if not isinstance(recommend, str) or recommend not in ALLOWED_RECOMMEND:
            return None, "Invalid recommendToMuseums value"

    raw_tags = payload.get("tags")
    tags: list[str] = []
    if raw_tags is not None:
        if not isinstance(raw_tags, list) or len(raw_tags) > 20:
            return None, "Invalid tags list"
        for item in raw_tags:
            if not isinstance(item, str):
                return None, "Invalid tag entry"
            cleaned_tag = item.strip()[:64]
            if cleaned_tag:
                tags.append(cleaned_tag)

    raw_comment = payload.get("comment")
    comment = ""
    if raw_comment is not None:
        if not isinstance(raw_comment, str):
            return None, "Invalid comment"
        comment = raw_comment.strip()[:4000]

    raw_page = payload.get("page")
    page = None
    if raw_page is not None:
        if not isinstance(raw_page, str):
            return None, "Invalid page"
        page = raw_page.strip()[:120] or None

    nps_signal = 1 if vote == "up" else (-1 if vote == "down" else 0)

    cleaned: dict = {
        "status": status,
        "vote": vote,
        "npsSignal": nps_signal,
        "usefulness": usefulness,
        "recommendToMuseums": recommend,
        "tags": tags,
        "comment": comment,
    }
    if sub_id:
        cleaned["id"] = sub_id
    if page is not None:
        cleaned["page"] = page
    return cleaned, None


def save_submission(payload: dict) -> dict:
    """Upsert a validated feedback submission by id and persist to DATA_FILE."""
    with FILE_LOCK:
        data = load_data()
        submissions = data["submissions"]
        sub_id = str(payload.get("id") or "").strip()
        now = datetime.now(timezone.utc).isoformat()

        existing_idx = next(
            (i for i, item in enumerate(submissions) if sub_id and item.get("id") == sub_id),
            -1,
        )

        if existing_idx >= 0:
            merged = dict(submissions[existing_idx])
            for key, value in payload.items():
                if key == "createdAt":
                    continue
                if value is not None or key in ("vote", "usefulness", "recommendToMuseums"):
                    merged[key] = value
            merged["updatedAt"] = now
            submissions[existing_idx] = merged
            saved = merged
        else:
            record = dict(payload)
            if not sub_id:
                record["id"] = f"fb_{int(datetime.now(timezone.utc).timestamp() * 1000)}"
            record["createdAt"] = now
            record["updatedAt"] = now
            submissions.append(record)
            saved = record

        data["summary"] = compute_summary(submissions)
        write_data_atomic(data)
        summary_snapshot = dict(data["summary"])

    sync_to_spreadsheet_async(saved, summary_snapshot)
    sync_to_excel_email_async(saved)
    return {"ok": True, "submission": saved, "summary": summary_snapshot}


def _build_flat_row(submission: dict) -> dict:
    """Build flat 10-column row dict matching FeedbackTable in Excel."""
    tags = submission.get("tags")
    return {
        "id": str(submission.get("id") or ""),
        "createdAt": str(submission.get("createdAt") or ""),
        "updatedAt": str(submission.get("updatedAt") or ""),
        "status": str(submission.get("status") or ""),
        "vote": str(submission.get("vote") or ""),
        "npsSignal": int(submission.get("npsSignal") or 0),
        "usefulness": str(submission.get("usefulness")) if submission.get("usefulness") is not None else "",
        "recommendToMuseums": str(submission.get("recommendToMuseums") or ""),
        "tags": ";".join(tags) if isinstance(tags, list) else str(tags or ""),
        "comment": str(submission.get("comment") or ""),
    }


def sync_to_excel_email_async(submission: dict) -> None:
    """Send pure-JSON email to EXCEL_SYNC_EMAIL for Standard Power Automate -> Excel."""
    to_raw = os.environ.get("EXCEL_SYNC_EMAIL", "").strip()
    from_email = os.environ.get("DIGEST_FROM_EMAIL", "").strip()
    resend_key = os.environ.get("RESEND_API_KEY", "").strip()
    sendgrid_key = os.environ.get("SENDGRID_API_KEY", "").strip()
    if not to_raw or not from_email or (not resend_key and not sendgrid_key):
        return

    sync_mode = os.environ.get("SPREADSHEET_SYNC_MODE", "all").strip().lower()
    if sync_mode == "completed" and submission.get("status") != "completed":
        return

    to_emails = [addr.strip() for addr in to_raw.split(",") if addr.strip()]
    row = _build_flat_row(submission)
    json_text = json.dumps(row, ensure_ascii=False)
    subject = f"[LH-FEEDBACK-ROW] {row['id']}"

    def _send() -> None:
        try:
            if resend_key:
                send_via_resend(resend_key, from_email, to_emails, subject, json_text, None, [])
            else:
                send_via_sendgrid(sendgrid_key, from_email, to_emails, subject, json_text, None, [])
        except Exception as exc:
            print(f"[excel-email-sync] error: {exc}", file=sys.stderr, flush=True)

    threading.Thread(target=_send, name="excel-email-sync", daemon=True).start()


def sync_to_spreadsheet_async(submission: dict, summary: dict) -> None:
    """Push a flat submission row to SPREADSHEET_WEBHOOK_URL in a background thread."""
    webhook_url = os.environ.get("SPREADSHEET_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return

    sync_mode = os.environ.get("SPREADSHEET_SYNC_MODE", "all").strip().lower()
    if sync_mode == "completed" and submission.get("status") != "completed":
        return

    row_payload = _build_flat_row(submission)
    row_payload["summary"] = summary

    def _post() -> None:
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "living-heritage-feedback/1.0",
        }
        secret = os.environ.get("SPREADSHEET_WEBHOOK_SECRET", "").strip()
        if secret:
            headers["X-Webhook-Secret"] = secret

        req = urllib.request.Request(
            webhook_url,
            data=json.dumps(row_payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                if resp.status >= 300:
                    print(f"[spreadsheet-sync] HTTP {resp.status}", file=sys.stderr, flush=True)
        except Exception as exc:
            print(f"[spreadsheet-sync] error: {exc}", file=sys.stderr, flush=True)

    threading.Thread(target=_post, name="spreadsheet-sync", daemon=True).start()


def submissions_to_csv(submissions: list[dict]) -> bytes:
    """Serialize feedback submissions to UTF-8 CSV bytes."""
    buf = io.StringIO()
    fieldnames = [
        "id",
        "createdAt",
        "updatedAt",
        "status",
        "vote",
        "npsSignal",
        "usefulness",
        "recommendToMuseums",
        "tags",
        "comment",
    ]
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for item in submissions:
        tags = item.get("tags")
        row = {
            "id": sanitize_csv_cell(item.get("id", "")),
            "createdAt": sanitize_csv_cell(item.get("createdAt", "")),
            "updatedAt": sanitize_csv_cell(item.get("updatedAt", "")),
            "status": sanitize_csv_cell(item.get("status", "")),
            "vote": sanitize_csv_cell(item.get("vote", "")),
            "npsSignal": sanitize_csv_cell(item.get("npsSignal", "")),
            "usefulness": sanitize_csv_cell(item.get("usefulness", "")),
            "recommendToMuseums": sanitize_csv_cell(item.get("recommendToMuseums", "")),
            "tags": sanitize_csv_cell(";".join(tags) if isinstance(tags, list) else (tags or "")),
            "comment": sanitize_csv_cell(item.get("comment", "")),
        }
        writer.writerow(row)
    return buf.getvalue().encode("utf-8")


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def filter_since(submissions: list[dict], since_iso: str | None) -> list[dict]:
    """Return submissions created or updated after since_iso (or all if since_iso is None)."""
    since_dt = _parse_iso(since_iso)
    if not since_dt:
        return list(submissions)
    result = []
    for item in submissions:
        item_dt = _parse_iso(item.get("updatedAt")) or _parse_iso(item.get("createdAt"))
        if item_dt and item_dt > since_dt:
            result.append(item)
    return result


def build_digest_content(new_items: list[dict], cumulative_summary: dict, report_date: str) -> tuple[str, str, str]:
    """Build email subject, plain-text body, and HTML body for the daily feedback digest."""
    daily = compute_summary(new_items)
    usefulness_vals = [int(i["usefulness"]) for i in new_items if isinstance(i.get("usefulness"), (int, float))]
    avg_usefulness = f"{sum(usefulness_vals) / len(usefulness_vals):.2f} / 5" if usefulness_vals else "N/A"

    rec_counts = Counter(i.get("recommendToMuseums") for i in new_items if i.get("recommendToMuseums"))
    tag_counts = Counter()
    for item in new_items:
        for tag in item.get("tags") or []:
            tag_counts[tag] += 1

    comments = [
        (item.get("vote", "-"), item.get("comment", "").strip())
        for item in new_items
        if isinstance(item.get("comment"), str) and item.get("comment").strip()
    ]

    subject = (
        f"Living Heritage: Engage — Daily Feedback ({report_date}) "
        f"[{daily['thumbsUp']} up / {daily['thumbsDown']} down]"
    )

    text_lines = [
        f"Living Heritage: Engage — Daily Feedback Report ({report_date})",
        "",
        "TODAY'S ACTIVITY (since last digest)",
        f"- Total responses: {daily['totalSubmissions']} ({daily['completedSubmissions']} completed survey)",
        f"- Thumbs up: {daily['thumbsUp']}",
        f"- Thumbs down: {daily['thumbsDown']}",
        f"- Net NPS signal: {daily['netNpsSignal']:+d}",
        f"- Average usefulness: {avg_usefulness}",
        f"- Recommend to other museums: Yes={rec_counts.get('yes', 0)}, Maybe={rec_counts.get('maybe', 0)}, No={rec_counts.get('no', 0)}",
        "",
        "TOP SELECTED TAGS",
    ]
    if tag_counts:
        for tag, count in tag_counts.most_common():
            text_lines.append(f"- {tag}: {count}")
    else:
        text_lines.append("- None selected")

    text_lines.extend(["", "VISITOR COMMENTS"])
    if comments:
        for vote, comment in comments:
            text_lines.append(f"- [{vote}] {comment}")
    else:
        text_lines.append("- No written comments")

    text_lines.extend([
        "",
        "CUMULATIVE TOTALS (ALL TIME)",
        f"- Total responses: {cumulative_summary.get('totalSubmissions', 0)}",
        f"- Thumbs up: {cumulative_summary.get('thumbsUp', 0)}",
        f"- Thumbs down: {cumulative_summary.get('thumbsDown', 0)}",
        f"- Net NPS signal: {cumulative_summary.get('netNpsSignal', 0):+d}",
        "",
        "Attached: CSV and JSON files for today's feedback.",
    ])
    text_body = "\n".join(text_lines)

    def esc(val: object) -> str:
        return (
            str(val)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )

    tags_html = (
        "".join(f"<li><code>{esc(tag)}</code>: {count}</li>" for tag, count in tag_counts.most_common())
        or "<li>None selected</li>"
    )
    comments_html = (
        "".join(f"<li><strong>[{esc(vote)}]</strong> {esc(c)}</li>" for vote, c in comments)
        or "<li>No written comments</li>"
    )

    html_body = f"""
    <div style="font-family:Arial,sans-serif;color:#10151B;max-width:640px;line-height:1.5;">
      <h2 style="margin:0 0 8px;">Living Heritage: Engage — Daily Feedback ({esc(report_date)})</h2>
      <p style="color:#5B6776;margin:0 0 18px;">New feedback since the previous daily digest.</p>
      <table style="border-collapse:collapse;width:100%;margin-bottom:18px;">
        <tr><td style="padding:6px 10px;border:1px solid #E1E7ED;"><strong>Responses today</strong></td><td style="padding:6px 10px;border:1px solid #E1E7ED;">{daily['totalSubmissions']} ({daily['completedSubmissions']} completed)</td></tr>
        <tr><td style="padding:6px 10px;border:1px solid #E1E7ED;"><strong>Thumbs up / down</strong></td><td style="padding:6px 10px;border:1px solid #E1E7ED;">{daily['thumbsUp']} up / {daily['thumbsDown']} down (Net {daily['netNpsSignal']:+d})</td></tr>
        <tr><td style="padding:6px 10px;border:1px solid #E1E7ED;"><strong>Avg usefulness</strong></td><td style="padding:6px 10px;border:1px solid #E1E7ED;">{esc(avg_usefulness)}</td></tr>
        <tr><td style="padding:6px 10px;border:1px solid #E1E7ED;"><strong>Recommend to museums</strong></td><td style="padding:6px 10px;border:1px solid #E1E7ED;">Yes: {rec_counts.get('yes', 0)} · Maybe: {rec_counts.get('maybe', 0)} · No: {rec_counts.get('no', 0)}</td></tr>
        <tr><td style="padding:6px 10px;border:1px solid #E1E7ED;"><strong>Cumulative NPS total</strong></td><td style="padding:6px 10px;border:1px solid #E1E7ED;">{cumulative_summary.get('thumbsUp', 0)} up / {cumulative_summary.get('thumbsDown', 0)} down (Net {cumulative_summary.get('netNpsSignal', 0):+d})</td></tr>
      </table>
      <h3 style="margin:0 0 6px;">Top Selected Tags</h3>
      <ul style="margin:0 0 16px;padding-left:20px;">{tags_html}</ul>
      <h3 style="margin:0 0 6px;">Visitor Comments</h3>
      <ul style="margin:0 0 16px;padding-left:20px;">{comments_html}</ul>
      <p style="color:#5B6776;font-size:13px;">CSV and JSON attachments for {esc(report_date)} are included with this email.</p>
    </div>
    """.strip()

    return subject, text_body, html_body


def send_via_resend(
    api_key: str,
    from_email: str,
    to_emails: list[str],
    subject: str,
    text_body: str,
    html_body: str | None,
    attachments: list[tuple[str, bytes, str]],
) -> None:
    """Send email with attachments via Resend HTTPS API."""
    payload = {
        "from": from_email,
        "to": to_emails,
        "subject": subject,
        "text": text_body,
        "attachments": [
            {
                "filename": name,
                "content": base64.b64encode(raw).decode("ascii"),
            }
            for name, raw, _mime in attachments
        ],
    }
    if html_body is not None:
        payload["html"] = html_body
    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "living-heritage-feedback/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"Resend returned HTTP {resp.status}")


def send_via_sendgrid(
    api_key: str,
    from_email: str,
    to_emails: list[str],
    subject: str,
    text_body: str,
    html_body: str | None,
    attachments: list[tuple[str, bytes, str]],
) -> None:
    """Send email with attachments via SendGrid v3 HTTPS API."""
    content = [{"type": "text/plain", "value": text_body}]
    if html_body is not None:
        content.append({"type": "text/html", "value": html_body})
    payload = {
        "personalizations": [{"to": [{"email": addr} for addr in to_emails]}],
        "from": {"email": from_email},
        "subject": subject,
        "content": content,
        "attachments": [
            {
                "content": base64.b64encode(raw).decode("ascii"),
                "type": mime,
                "filename": name,
                "disposition": "attachment",
            }
            for name, raw, mime in attachments
        ],
    }
    req = urllib.request.Request(
        "https://api.sendgrid.com/v3/mail/send",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "living-heritage-feedback/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"SendGrid returned HTTP {resp.status}")


def run_daily_digest(force: bool = False) -> dict:
    """Compile feedback since last digest and email CSV + JSON attachments."""
    now_utc = datetime.now(timezone.utc)
    now_local = now_utc.astimezone(TORONTO_TZ)
    report_date = (now_local - timedelta(minutes=1)).strftime("%Y-%m-%d")

    with FILE_LOCK:
        data = load_data()
        submissions = data["submissions"]
        cumulative_summary = compute_summary(submissions)
        last_digest_at = data.get("lastDigestAt")
        new_items = filter_since(submissions, last_digest_at)

    send_if_empty = os.environ.get("DIGEST_SEND_IF_EMPTY", "false").lower() == "true"
    if not new_items and not force and not send_if_empty:
        return {"ok": True, "sent": False, "reason": "no_new_feedback", "count": 0}

    to_raw = os.environ.get("DIGEST_TO_EMAIL", "").strip()
    from_email = os.environ.get("DIGEST_FROM_EMAIL", "").strip()
    resend_key = os.environ.get("RESEND_API_KEY", "").strip()
    sendgrid_key = os.environ.get("SENDGRID_API_KEY", "").strip()

    to_emails = [addr.strip() for addr in to_raw.split(",") if addr.strip()]
    if not to_emails or not from_email or (not resend_key and not sendgrid_key):
        return {
            "ok": False,
            "sent": False,
            "reason": "missing_email_config",
            "count": len(new_items),
        }

    subject, text_body, html_body = build_digest_content(new_items, cumulative_summary, report_date)
    csv_bytes = submissions_to_csv(new_items)
    json_bytes = json.dumps(
        {
            "reportDate": report_date,
            "timezone": "America/Toronto",
            "dailySummary": compute_summary(new_items),
            "cumulativeSummary": cumulative_summary,
            "submissions": new_items,
        },
        indent=2,
        ensure_ascii=False,
    ).encode("utf-8")

    attachments = [
        (f"living-heritage-feedback-{report_date}.csv", csv_bytes, "text/csv"),
        (f"living-heritage-feedback-{report_date}.json", json_bytes, "application/json"),
    ]

    if resend_key:
        send_via_resend(resend_key, from_email, to_emails, subject, text_body, html_body, attachments)
        provider = "resend"
    else:
        send_via_sendgrid(sendgrid_key, from_email, to_emails, subject, text_body, html_body, attachments)
        provider = "sendgrid"

    with FILE_LOCK:
        latest = load_data()
        latest["lastDigestAt"] = now_utc.isoformat()
        latest["summary"] = compute_summary(latest["submissions"])
        write_data_atomic(latest)

    return {
        "ok": True,
        "sent": True,
        "provider": provider,
        "reportDate": report_date,
        "count": len(new_items),
        "lastDigestAt": now_utc.isoformat(),
    }


def seconds_until_next_toronto_midnight(now_utc: datetime | None = None) -> float:
    """Compute seconds until the next 00:00:05 America/Toronto."""
    now = (now_utc or datetime.now(timezone.utc)).astimezone(TORONTO_TZ)
    next_midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=5, microsecond=0)
    return max(1.0, (next_midnight - now).total_seconds())


def start_midnight_scheduler(stop_event: threading.Event) -> threading.Thread:
    """Start daemon thread that triggers the daily digest at midnight America/Toronto."""

    def _loop() -> None:
        while not stop_event.is_set():
            wait_seconds = seconds_until_next_toronto_midnight()
            if stop_event.wait(wait_seconds):
                break
            try:
                result = run_daily_digest(force=False)
                print(f"[daily-digest] {json.dumps(result)}", flush=True)
            except Exception as exc:
                print(f"[daily-digest] error: {exc}", file=sys.stderr, flush=True)

    thread = threading.Thread(target=_loop, name="midnight-digest-scheduler", daemon=True)
    thread.start()
    return thread


class LivingHeritageHandler(SimpleHTTPRequestHandler):
    """Serve static assets and handle /api/feedback, /api/daily-digest, and /healthz."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(BASE_DIR), **kwargs)

    def _send_json(self, status: int, body: dict) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _is_admin_authorized(self, parsed_url) -> bool:
        expected = os.environ.get("ADMIN_TOKEN", "").strip()
        if not expected:
            return True
        auth_header = self.headers.get("Authorization", "")
        if hmac.compare_digest(auth_header, f"Bearer {expected}"):
            return True
        query_token = parse_qs(parsed_url.query).get("token", [""])[0]
        return hmac.compare_digest(query_token, expected)

    def _is_allowed_static_route(self, route: str) -> bool:
        if route in ("/", "") or route in ALLOWED_STATIC_FILES:
            return True
        if route.startswith("/assets/") and ".." not in route.split("/"):
            return True
        return False

    def do_HEAD(self) -> None:
        parsed = urlparse(self.path)
        route = parsed.path
        if route == "/healthz":
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if not self._is_allowed_static_route(route):
            self.send_error(HTTPStatus.NOT_FOUND, "Not found")
            return
        super().do_HEAD()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        route = parsed.path

        if route == "/healthz":
            self._send_json(HTTPStatus.OK, {"ok": True})
            return

        if route == "/api/feedback":
            if not self._is_admin_authorized(parsed):
                self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "Unauthorized"})
                return
            with FILE_LOCK:
                data = load_data()
                data["summary"] = compute_summary(data["submissions"])
            self._send_json(HTTPStatus.OK, data)
            return

        if route == "/api/feedback.csv":
            if not self._is_admin_authorized(parsed):
                self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "Unauthorized"})
                return
            with FILE_LOCK:
                data = load_data()
            csv_bytes = submissions_to_csv(data["submissions"])
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="feedback-data.csv"')
            self.send_header("Content-Length", str(len(csv_bytes)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(csv_bytes)
            return

        if not self._is_allowed_static_route(route):
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})
            return

        super().do_GET()

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        route = parsed.path

        if route == "/api/daily-digest":
            if not self._is_admin_authorized(parsed):
                self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "Unauthorized"})
                return
            force = parse_qs(parsed.query).get("force", ["false"])[0].lower() == "true"
            try:
                result = run_daily_digest(force=force)
                status = HTTPStatus.OK if result.get("ok") else HTTPStatus.BAD_REQUEST
                self._send_json(status, result)
            except urllib.error.HTTPError as exc:
                self._send_json(HTTPStatus.BAD_GATEWAY, {"ok": False, "error": f"Email API HTTP {exc.code}"})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
            return

        if route != "/api/feedback":
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid Content-Length"})
            return

        if length <= 0 or length > 65536:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid payload size"})
            return

        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON"})
            return

        cleaned, err = validate_submission_payload(payload)
        if err or cleaned is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": err or "Invalid payload"})
            return

        result = save_submission(cleaned)
        self._send_json(HTTPStatus.OK, result)


def main() -> None:
    if "--send-digest" in sys.argv:
        result = run_daily_digest(force=True)
        print(json.dumps(result, indent=2))
        return

    port = int(os.environ.get("PORT", "8080"))
    host = os.environ.get("HOST", "0.0.0.0")
    stop_event = threading.Event()
    start_midnight_scheduler(stop_event)
    server = ThreadingHTTPServer((host, port), LivingHeritageHandler)
    print(f"Serving Living Heritage Solutions on http://{host}:{port} (data: {DATA_FILE})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        stop_event.set()
        server.server_close()


if __name__ == "__main__":
    sys.exit(main())
