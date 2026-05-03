"""
Gmail OAuth 2.0 service.

Flow:
  1. GET /connectors/auth/gmail?name=...     → redirect to Google consent
  2. GET /connectors/auth/gmail/callback     → exchange code → store token → create connector
  3. POST /connectors/{id}/fetch             → pull latest emails via Gmail API and ingest them
"""

import base64
import json
import urllib.parse
import requests as http_requests
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

# ── Config ────────────────────────────────────────────────────────────────────

CREDENTIALS_FILE = Path(__file__).parent.parent / "config" / "gmail_credentials.json"

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/userinfo.email",
    "openid",
]

REDIRECT_URI = "http://127.0.0.1:8001/connectors/auth/gmail/callback"


def _creds_config() -> dict:
    return json.loads(CREDENTIALS_FILE.read_text())["web"]


# ── OAuth helpers (manual — no PKCE) ─────────────────────────────────────────

def get_auth_url(connector_name: str = "") -> tuple[str, str]:
    """
    Build a Google OAuth consent URL without PKCE.
    Returns (auth_url, state).
    """
    cfg = _creds_config()
    params = {
        "client_id":              cfg["client_id"],
        "redirect_uri":           REDIRECT_URI,
        "response_type":          "code",
        "scope":                  " ".join(SCOPES),
        "access_type":            "offline",
        "prompt":                 "consent",
        "include_granted_scopes": "true",
        "state":                  connector_name,
    }
    query = urllib.parse.urlencode(params)
    return f"{cfg['auth_uri']}?{query}", connector_name


def exchange_code(code: str, state: str) -> dict:
    """
    Exchange the authorization code for tokens via a plain POST (no PKCE).
    Returns a token dict suitable for storing in the connector.
    """
    cfg = _creds_config()
    resp = http_requests.post(
        cfg["token_uri"],
        data={
            "code":          code,
            "client_id":     cfg["client_id"],
            "client_secret": cfg["client_secret"],
            "redirect_uri":  REDIRECT_URI,
            "grant_type":    "authorization_code",
        },
        timeout=15,
    )
    resp.raise_for_status()
    tok = resp.json()

    token_data = {
        "token":         tok["access_token"],
        "refresh_token": tok.get("refresh_token"),
        "token_uri":     cfg["token_uri"],
        "client_id":     cfg["client_id"],
        "client_secret": cfg["client_secret"],
        "scopes":        SCOPES,
    }

    # Resolve authenticated email via Google userinfo
    creds = _creds_from_token(token_data)
    service = build("oauth2", "v2", credentials=creds)
    user_info = service.userinfo().get().execute()
    email_address = user_info.get("email", "")

    return {"token": token_data, "email": email_address}


# ── Gmail API ─────────────────────────────────────────────────────────────────

def _creds_from_token(token_data: dict) -> Credentials:
    """Build a Credentials object and auto-refresh if expired."""
    creds = Credentials(
        token=token_data.get("token"),
        refresh_token=token_data.get("refresh_token"),
        token_uri=token_data.get("token_uri", "https://oauth2.googleapis.com/token"),
        client_id=token_data["client_id"],
        client_secret=token_data["client_secret"],
        scopes=token_data.get("scopes"),
    )
    # Refresh if expired or missing token
    if not creds.valid:
        creds.refresh(GoogleRequest())
        # Update stored token_data in-place so caller can persist it
        token_data["token"] = creds.token
    return creds


def fetch_recent_emails(
    token_data: dict,
    max_results: int = 20,
    subject_triggers: list[str] = None,
    domains: list[str] = None,
    keywords: list[str] = None,
    address_triggers: list[str] = None,
) -> list[dict]:
    """
    Fetch emails from Gmail matching connector filters.
    If NO filters are set, nothing is fetched (avoids ingesting unrelated mail).
    """
    creds = _creds_from_token(token_data)
    service = build("gmail", "v1", credentials=creds)

    # Build Gmail search query — each filter group is OR'd inside, groups are AND'd together
    # When NO filters exist, return empty list rather than pulling all mail
    has_filters = any([subject_triggers, domains, keywords, address_triggers])
    if not has_filters:
        return []

    query_parts = []

    # Subject triggers — match subject line
    if subject_triggers:
        subject_q = " OR ".join(f'subject:"{t}"' for t in subject_triggers)
        query_parts.append(f"({subject_q})")

    # Domain filters — match sender domain
    if domains:
        domain_q = " OR ".join(f"from:@{d.lstrip('@')}" for d in domains)
        query_parts.append(f"({domain_q})")

    # Address triggers — specific email addresses in from/to/cc
    if address_triggers:
        addr_q = " OR ".join(
            f"(from:{a} OR to:{a} OR cc:{a})" for a in address_triggers
        )
        query_parts.append(f"({addr_q})")

    # Keywords — match anywhere in the email (body, subject, sender)
    if keywords:
        keyword_q = " OR ".join(f'"{k}"' for k in keywords)
        query_parts.append(f"({keyword_q})")

    # Combine groups with AND so all configured filter groups are respected.
    query = " ".join(query_parts)

    result = service.users().messages().list(
        userId="me",
        maxResults=max_results,
        q=query,
    ).execute()

    messages = result.get("messages", [])
    parsed = []
    for msg_ref in messages:
        try:
            msg = service.users().messages().get(
                userId="me",
                id=msg_ref["id"],
                format="full",
            ).execute()
            parsed_msg = _parse_message(msg)
            if _matches_all_configured_filters(
                parsed_msg,
                subject_triggers=subject_triggers or [],
                domains=domains or [],
                keywords=keywords or [],
                address_triggers=address_triggers or [],
            ):
                parsed.append(parsed_msg)
        except Exception:
            continue

    return parsed


def _parse_message(msg: dict) -> dict:
    """Extract useful fields from a raw Gmail API message."""
    headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
    body = _extract_body(msg.get("payload", {}))
    # Combine To + CC into recipients so connector matching sees all participants
    to_addrs = [r.strip() for r in headers.get("to", "").split(",") if r.strip()]
    cc_addrs = [r.strip() for r in headers.get("cc", "").split(",") if r.strip()]
    return {
        "gmail_id":   msg.get("id"),
        "thread_id":  msg.get("threadId"),
        "subject":    headers.get("subject", "(no subject)"),
        "sender":     headers.get("from", ""),
        "recipients": to_addrs + cc_addrs,
        "cc":         cc_addrs,
        "date":       headers.get("date", ""),
        "body":       body,
    }


def _extract_body(payload: dict) -> str:
    """Recursively extract plain-text body from a Gmail message payload."""
    mime = payload.get("mimeType", "")
    if mime == "text/plain":
        data = payload.get("body", {}).get("data", "")
        if data:
            return base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="replace")
    if "parts" in payload:
        for part in payload["parts"]:
            text = _extract_body(part)
            if text:
                return text
    return ""


def _extract_email_address(value: str) -> str:
    """Extracts email from headers like 'Name <user@domain.com>'."""
    if not value:
        return ""
    v = value.strip().lower()
    if "<" in v and ">" in v:
        return v.split("<", 1)[1].split(">", 1)[0].strip()
    return v


def _matches_all_configured_filters(
    msg: dict,
    subject_triggers: list[str],
    domains: list[str],
    keywords: list[str],
    address_triggers: list[str],
) -> bool:
    """
    Enforce connector filters locally (defensive against Gmail search quirks).
    All non-empty filter groups must match.
    """
    sender = _extract_email_address(msg.get("sender", ""))
    recipients = [_extract_email_address(r) for r in msg.get("recipients", [])]
    all_addresses = [a for a in [sender, *recipients] if a]
    subject = (msg.get("subject") or "").lower()
    body = (msg.get("body") or "").lower()

    if subject_triggers:
        lowered = [t.strip().lower() for t in subject_triggers if t and t.strip()]
        if lowered and not any(t in subject for t in lowered):
            return False

    if domains:
        normalized = [d.strip().lower().lstrip("@") for d in domains if d and d.strip()]
        if normalized and not any(any(addr.endswith(f"@{d}") for addr in all_addresses) for d in normalized):
            return False

    if address_triggers:
        normalized = [a.strip().lower() for a in address_triggers if a and a.strip()]
        if normalized and not any(a in all_addresses for a in normalized):
            return False

    if keywords:
        lowered = [k.strip().lower() for k in keywords if k and k.strip()]
        haystack = " ".join([subject, body, sender, " ".join(all_addresses)])
        if lowered and not any(k in haystack for k in lowered):
            return False

    return True


def send_reply(token_data: dict, gmail_thread_id: str, to: str, subject: str, body: str) -> dict:
    """
    Send a reply to a Gmail thread.
    Returns the sent message metadata.
    """
    import email.message

    creds = _creds_from_token(token_data)
    service = build("gmail", "v1", credentials=creds)

    # Build RFC-2822 message
    mime_msg = email.message.EmailMessage()
    mime_msg["To"]      = to
    mime_msg["Subject"] = subject if subject.startswith("Re:") else f"Re: {subject}"
    mime_msg.set_content(body)

    raw = base64.urlsafe_b64encode(mime_msg.as_bytes()).decode()

    sent = service.users().messages().send(
        userId="me",
        body={"raw": raw, "threadId": gmail_thread_id},
    ).execute()

    return {"gmail_id": sent.get("id"), "thread_id": sent.get("threadId")}
