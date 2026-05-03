import base64
import json
import traceback
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel
from typing import List, Optional

from services.thread_manager import (
    get_or_create_thread,
    add_email_to_thread,
    list_all_threads,
    build_thread_context,
    delete_thread,
)
from services.followup_engine import process_thread
from services.connector_store import (
    create_connector,
    list_connectors,
    delete_connector,
    get_connector,
    update_connector_auth,
    update_connector_filters,
    update_connector_followup,
    email_matches_any_connector,
    mark_fetched_ids,
)
from services.ai_engine import chat_about_thread
from services import gmail_service

router = APIRouter()


# ── Request / Response schemas ────────────────────────────────────────────────

class IncomingEmailRequest(BaseModel):
    thread_id: str
    sender: str
    recipients: List[str]
    subject: str
    body: str


class AnalyzeThreadRequest(BaseModel):
    thread_id: str


class ConnectorRequest(BaseModel):
    name: str
    provider: str          # gmail | outlook | custom
    email: str
    filters: dict = {"domains": [], "keywords": []}


class ChatRequest(BaseModel):
    message: str
    thread_id: Optional[str] = None       # kept for backwards compatibility
    thread_ids: Optional[List[str]] = None  # preferred: multiple contexts


# ── Email Incoming ─────────────────────────────────────────────────────────────

@router.post("/email/incoming")
def incoming_email(payload: IncomingEmailRequest):
    """
    Receive a new email, attach it to a thread, and run the full AI pipeline.
    Auto-detects matching connector if any.
    """
    # Check if this email matches a configured connector
    matched_connector = email_matches_any_connector(payload.sender, payload.recipients, payload.subject)

    thread = add_email_to_thread(payload.thread_id, payload.model_dump())
    if matched_connector:
        thread.source_connector_id = matched_connector.get("id")
    result = process_thread(thread)

    return {
        "thread_id": payload.thread_id,
        "status": thread.status,
        "decision": result.get("decision", {}).get("action", "WAIT"),
        "suggested_followup": result.get("suggested_followup"),
        "matched_connector": matched_connector["name"] if matched_connector else None,
    }


# ── Thread Analyze ─────────────────────────────────────────────────────────────

@router.post("/thread/analyze")
def analyze_thread(payload: AnalyzeThreadRequest):
    """Run the AI pipeline on an existing thread and return the full analysis."""
    thread = get_or_create_thread(payload.thread_id)
    if not thread.messages:
        raise HTTPException(status_code=404, detail="Thread not found or has no messages")

    result = process_thread(thread)

    return {
        "thread_id": payload.thread_id,
        "status": thread.status,
        "classification": result.get("classification"),
        "decision": result.get("decision"),
        "suggested_followup": result.get("suggested_followup"),
    }


# ── Thread Get ─────────────────────────────────────────────────────────────────

@router.get("/thread/{thread_id}")
def get_thread(thread_id: str):
    """Return the full thread data: all messages plus metadata."""
    thread = get_or_create_thread(thread_id)
    if not thread.messages:
        raise HTTPException(status_code=404, detail="Thread not found")
    return thread.to_dict()


# ── Threads List ───────────────────────────────────────────────────────────────

@router.get("/threads")
def list_threads_route(include_archived: bool = False):
    """Return a summary list of tracked threads. Archived threads excluded by default."""
    threads = list_all_threads()
    return [
        {
            "thread_id":           t.thread_id,
            "status":              t.status,
            "order_id":            t.order_id,
            "delivery_date":       t.delivery_date,
            "message_count":       len(t.messages),
            "participants":        t.get_participants(),
            "last_update":         t.last_update.isoformat(),
            "suggested_reply":     t.suggested_reply,
            "source_connector_id": t.source_connector_id,
            "subject":             t.messages[-1].subject if t.messages else "",
            "archived":            t.archived,
            "label":               t.label,
        }
        for t in threads
        if t.messages and (include_archived or not t.archived)
    ]


# ── Thread Archive / Delete ────────────────────────────────────────────────────

@router.patch("/threads/{thread_id}/archive")
def toggle_thread_archive(thread_id: str):
    """Toggle the archived flag on a thread (soft close / reopen)."""
    thread = get_or_create_thread(thread_id)
    if not thread.messages:
        raise HTTPException(status_code=404, detail="Thread not found")
    thread.archived = not thread.archived
    return {"thread_id": thread_id, "archived": thread.archived}


@router.delete("/threads/{thread_id}")
def delete_thread_route(thread_id: str):
    """Permanently remove a thread from tracking."""
    ok = delete_thread(thread_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Thread not found")
    return {"status": "deleted", "thread_id": thread_id}


# ── Connectors ─────────────────────────────────────────────────────────────────

@router.get("/connectors")
def get_connectors():
    """List all configured email connectors."""
    return list_connectors()


@router.post("/connectors")
def add_connector(payload: ConnectorRequest):
    """Register a new email connector."""
    connector = create_connector(payload.model_dump())
    return connector


@router.delete("/connectors/{connector_id}")
def remove_connector(connector_id: str):
    """Remove a connector by ID."""
    ok = delete_connector(connector_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Connector not found")
    return {"status": "deleted", "id": connector_id}


@router.patch("/connectors/{connector_id}/filters")
def patch_connector_filters(connector_id: str, payload: dict):
    """
    Update filters on an existing connector without re-authenticating.
    Resets fetched_ids so next fetch re-evaluates all mail with new filters.
    """
    connector = update_connector_filters(connector_id, payload)
    if not connector:
        raise HTTPException(status_code=404, detail="Connector not found")
    return connector


class FollowupSettingsRequest(BaseModel):
    hours: Optional[float] = None   # None = disabled; positive float = hours before auto follow-up
    auto_reply: bool = False


@router.patch("/connectors/{connector_id}/followup")
def patch_connector_followup(connector_id: str, payload: FollowupSettingsRequest):
    """Set auto follow-up hours and enable/disable auto-reply for a connector."""
    connector = update_connector_followup(connector_id, payload.hours, payload.auto_reply)
    if not connector:
        raise HTTPException(status_code=404, detail="Connector not found")
    return connector


# ── Chat ────────────────────────────────────────────────────────────────────────────────────

@router.post("/chat")
def chat(payload: ChatRequest):
    """AI chat — grounded in selected threads, or all threads if none selected."""
    ids = payload.thread_ids or ([payload.thread_id] if payload.thread_id else [])

    # If no IDs specified, use ALL tracked threads as context (up to 20)
    if not ids:
        ids = [t.thread_id for t in list_all_threads() if t.messages][:20]

    contexts = []
    for tid in ids:
        thread = get_or_create_thread(tid)
        if thread.messages:
            contexts.append(f"=== Thread: {tid} ===\n{build_thread_context(thread)}")
    context = "\n\n".join(contexts) if contexts else ""
    reply = chat_about_thread(context, payload.message)
    return {"reply": reply, "thread_ids": ids}


# ── Insights ──────────────────────────────────────────────────────────────────

@router.get("/insights")
def get_insights():
    """Return a structured AI briefing + attention thread list."""
    all_threads = [t for t in list_all_threads() if t.messages and not t.archived]
    if not all_threads:
        return {
            "briefing": None,
            "attention": [],
            "total": 0,
            "stats": {"needs_attention": 0, "waiting": 0, "delayed": 0, "escalate": 0, "confirmed": 0},
        }

    # Compute quick stats
    status_counts: dict[str, int] = {}
    for t in all_threads:
        status_counts[t.status] = status_counts.get(t.status, 0) + 1

    stats = {
        "needs_attention": status_counts.get("NEEDS_ATTENTION", 0),
        "waiting":         status_counts.get("WAITING", 0),
        "delayed":         status_counts.get("DELAYED", 0),
        "escalate":        status_counts.get("ESCALATE", 0),
        "confirmed":       status_counts.get("CONFIRMED", 0),
    }

    # Build compact per-thread summary for AI — subject/sender only, no IDs
    lines = []
    for t in all_threads[:25]:
        last = t.get_last_message()
        subject = last.subject if last else "(no subject)"
        sender  = last.sender  if last else "unknown"
        line = f"[{t.status}] \"{subject}\" from {sender}"
        if t.order_id:
            line += f" | Order #{t.order_id}"
        if t.delivery_date:
            line += f" | Delivery: {t.delivery_date}"
        if t.suggested_reply:
            line += " | reply drafted"
        lines.append(line)

    context = "\n".join(lines)
    briefing = chat_about_thread(
        context,
        "You are an operations inbox assistant. Give a SHORT 2-3 sentence summary of the current inbox situation. "
        "Mention total threads, the most urgent issue, and one clear recommended action. "
        "Be direct and specific — no bullet lists, no headers, just 2-3 sentences. "
        "Use the email subject to refer to threads — never use IDs.",
    )

    def _next_action(t) -> str:
        if t.suggested_reply:
            return "Send AI-drafted reply"
        s = t.status
        if s == "ESCALATE":        return "Escalate to manager"
        if s == "NEEDS_ATTENTION": return "Review and respond"
        if s == "DELAYED":         return "Update customer on delay"
        if s == "WAITING":         return "Follow up if no reply today"
        return "Review thread"

    def _priority(t) -> int:
        order = {"ESCALATE": 0, "NEEDS_ATTENTION": 1, "DELAYED": 2, "WAITING": 3}
        return order.get(t.status, 9)

    # Attention list — only actionable threads, sorted by urgency
    actionable = [
        t for t in all_threads
        if t.status in ("ESCALATE", "NEEDS_ATTENTION", "WAITING", "DELAYED") or t.suggested_reply
    ]
    actionable.sort(key=_priority)

    attention = []
    for t in actionable[:15]:
        last = t.get_last_message()
        attention.append({
            "thread_id":           t.thread_id,
            "status":              t.status,
            "order_id":            t.order_id,
            "delivery_date":       t.delivery_date,
            "message_count":       len(t.messages),
            "participants":        t.get_participants(),
            "sender":              last.sender  if last else "",
            "last_update":         t.last_update.isoformat(),
            "suggested_reply":     t.suggested_reply,
            "source_connector_id": t.source_connector_id,
            "subject":             last.subject if last else "",
            "next_action":         _next_action(t),
        })

    return {"briefing": briefing, "attention": attention, "total": len(all_threads), "stats": stats}


# ── Gmail OAuth ────────────────────────────────────────────────────────────

@router.get("/connectors/auth/gmail")
def gmail_auth_start(
    name: str = "",
    domains: str = "",
    keywords: str = "",
    subject_triggers: str = "",
):
    """
    Start Gmail OAuth flow.
    Accepts optional filter params that are encoded into the OAuth state
    so the callback can create the connector with full config.
    """
    try:
        meta = {
            "name":             name,
            "domains":          [d.strip() for d in domains.split(",") if d.strip()],
            "keywords":         [k.strip() for k in keywords.split(",") if k.strip()],
            "subject_triggers": [t.strip() for t in subject_triggers.split(",") if t.strip()],
        }
        state = base64.urlsafe_b64encode(json.dumps(meta).encode()).decode().rstrip("=")
        auth_url, _ = gmail_service.get_auth_url(connector_name=state)
        return RedirectResponse(auth_url)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/connectors/auth/gmail/callback")
def gmail_auth_callback(request: Request, code: str = None, state: str = "", error: str = None):
    """Handle Google's redirect after user authorizes access."""
    if error:
        return HTMLResponse(_popup_html("error", f"Google denied access: {error}"))
    if not code:
        return HTMLResponse(_popup_html("error", "No authorization code received."))
    try:
        # Decode metadata from state (base64 JSON encoded by gmail_auth_start)
        try:
            padded = state + "==" * ((4 - len(state) % 4) % 4)
            meta = json.loads(base64.urlsafe_b64decode(padded).decode())
        except Exception:
            meta = {"name": state, "domains": [], "keywords": [], "subject_triggers": []}

        result = gmail_service.exchange_code(code=code, state=state)
        token_data   = result["token"]
        email_address = result["email"]

        connector = create_connector({
            "name":     meta.get("name") or email_address,
            "provider": "gmail",
            "email":    email_address,
            "filters": {
                "domains":          meta.get("domains", []),
                "keywords":         meta.get("keywords", []),
                "subject_triggers": meta.get("subject_triggers", []),
            },
            "auth": token_data,
        })

        return HTMLResponse(_popup_html("success", f"Connected {email_address} successfully!", connector["id"]))
    except Exception as e:
        return HTMLResponse(_popup_html("error", str(e)))


def _popup_html(status: str, message: str, connector_id: str = "") -> str:
    """Returns an HTML page that notifies the opener and closes the popup."""
    color = "#10b981" if status == "success" else "#ef4444"
    script = f"""
        if (window.opener) {{
            window.opener.postMessage(
                {{ type: 'gmail_oauth', status: '{status}', connectorId: '{connector_id}', message: {json.dumps(message)} }},
                'http://localhost:5173'
            );
        }}
        setTimeout(() => window.close(), 1800);
    """
    return f"""<!DOCTYPE html><html><head><style>
        body {{ font-family: Inter, sans-serif; display: flex; align-items: center; justify-content: center;
               height: 100vh; margin: 0; background: #f8fafc; }}
        .box {{ text-align: center; padding: 40px; background: white; border-radius: 16px;
                box-shadow: 0 8px 32px rgba(0,0,0,.08); max-width: 380px; }}
        h2 {{ color: {color}; margin-bottom: 12px; }}
        p  {{ color: #475569; font-size: 14px; }}
    </style></head><body>
    <div class='box'>
        <h2>{'&#10003; Success' if status == 'success' else '&#10007; Error'}</h2>
        <p>{message}</p>
        <p style='opacity:.5;font-size:12px;margin-top:16px'>Closing automatically…</p>
    </div>
    <script>{script}</script>
    </body></html>"""


# ── Connector — fetch emails ──────────────────────────────────────────────────

@router.post("/connectors/{connector_id}/fetch")
def fetch_connector_emails(connector_id: str):
    """
    Pull latest emails from a Gmail connector and ingest new ones into the AI pipeline.
    Already-seen emails (tracked by gmail_id) are skipped.
    """
    try:
        connector = get_connector(connector_id)
        if not connector:
            raise HTTPException(status_code=404, detail="Connector not found")
        if connector["provider"] != "gmail":
            raise HTTPException(status_code=400, detail="Only Gmail connectors support fetch.")
        if not connector.get("auth"):
            raise HTTPException(status_code=400, detail="Connector not authenticated. Connect via OAuth first.")

        filters   = connector.get("filters", {})
        known_ids = set(connector.setdefault("fetched_ids", []))

        emails = gmail_service.fetch_recent_emails(
            token_data=connector["auth"],
            max_results=30,
            subject_triggers=filters.get("subject_triggers", []),
            domains=filters.get("domains", []),
            keywords=filters.get("keywords", []),
            address_triggers=filters.get("address_triggers", []),
        )

        new_emails  = [msg for msg in emails if msg["gmail_id"] not in known_ids]
        new_gmail_ids = [msg["gmail_id"] for msg in new_emails]

        # Mark IDs as seen immediately — before processing — so a concurrent
        # fetch request cannot ingest the same messages a second time.
        if new_gmail_ids:
            mark_fetched_ids(connector_id, new_gmail_ids)

        processed = []
        for msg in new_emails:
            thread = add_email_to_thread(msg["thread_id"], {
                "thread_id":  msg["thread_id"],
                "sender":     msg["sender"],
                "recipients": msg["recipients"],
                "subject":    msg["subject"],
                "body":       msg["body"],
            })
            thread.source_connector_id = connector["id"]
            result = process_thread(thread)
            processed.append({
                "thread_id": msg["thread_id"],
                "subject":   msg["subject"],
                "status":    thread.status,
                "decision":  result.get("decision", {}).get("action", "WAIT"),
            })

        return {"fetched": len(processed), "emails": processed}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}\n{traceback.format_exc()}")


# ── Send reply via Gmail ───────────────────────────────────────────────────────

class SendReplyRequest(BaseModel):
    connector_id: str
    gmail_thread_id: str   # Gmail's actual threadId (from fetched emails)
    to: str
    subject: str
    body: str
    force: bool = False


@router.post("/threads/{thread_id}/reply")
def send_thread_reply(thread_id: str, payload: SendReplyRequest):
    """Send a reply email via the connector's authenticated Gmail account."""
    try:
        thread = get_or_create_thread(thread_id)
        if not thread.messages:
            raise HTTPException(status_code=404, detail="Thread not found")
        if thread.last_followup_sent and not payload.force:
            raise HTTPException(status_code=409, detail="Reply already sent for this thread. Use Force Send to override.")

        connector = get_connector(payload.connector_id)
        if not connector:
            raise HTTPException(status_code=404, detail="Connector not found")
        if not connector.get("auth"):
            raise HTTPException(status_code=400, detail="Connector not authenticated")

        result = gmail_service.send_reply(
            token_data=connector["auth"],
            gmail_thread_id=payload.gmail_thread_id,
            to=payload.to,
            subject=payload.subject,
            body=payload.body,
        )
        thread.last_followup_sent = datetime.utcnow()
        return {"status": "sent", "sent_at": thread.last_followup_sent.isoformat(), **result}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


class ForceSendGeneratedRequest(BaseModel):
    connector_id: Optional[str] = None
    to: Optional[str] = None
    subject: Optional[str] = None
    body: Optional[str] = None
    force_reanalyze: bool = False


@router.post("/threads/{thread_id}/force-send-generated")
def force_send_generated_reply(thread_id: str, payload: ForceSendGeneratedRequest):
    """Force-send the AI generated draft now, bypassing follow-up schedule delays."""
    try:
        thread = get_or_create_thread(thread_id)
        if not thread.messages:
            raise HTTPException(status_code=404, detail="Thread not found")

        # If requested, or if no draft exists yet, run AI to generate a fresh draft.
        if payload.force_reanalyze or not thread.suggested_reply:
            process_thread(thread, force=payload.force_reanalyze)

        if not thread.suggested_reply and not payload.body:
            raise HTTPException(status_code=400, detail="No AI generated draft available for this thread.")

        connector = None
        if payload.connector_id:
            connector = get_connector(payload.connector_id)
        elif thread.source_connector_id:
            connector = get_connector(thread.source_connector_id)
        if not connector:
            connector = next(
                (c for c in list_connectors() if c.get("provider") == "gmail" and c.get("auth", {}).get("token")),
                None,
            )

        if not connector:
            raise HTTPException(status_code=400, detail="No authenticated Gmail connector available to send from.")

        participants = thread.get_participants()
        to_addr = payload.to or next(
            (p for p in participants if p != connector.get("email", "")),
            participants[0] if participants else None,
        )
        if not to_addr:
            raise HTTPException(status_code=400, detail="Could not determine recipient address for this thread.")

        subject = payload.subject or (thread.messages[-1].subject if thread.messages else "")
        body = payload.body or thread.suggested_reply

        result = gmail_service.send_reply(
            token_data=connector["auth"],
            gmail_thread_id=thread.thread_id,
            to=to_addr,
            subject=subject,
            body=body,
        )
        thread.last_followup_sent = datetime.utcnow()
        return {
            "status": "sent",
            "thread_id": thread_id,
            "connector_id": connector["id"],
            "to": to_addr,
            "sent_at": thread.last_followup_sent.isoformat(),
            **result,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")
