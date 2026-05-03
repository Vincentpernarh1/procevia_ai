import asyncio
from datetime import datetime

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from api.routes import router

_ALLOWED_ORIGINS = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]

app = FastAPI(
    title="Procevia AI Engine",
    description="AI-powered email operations backend for Procevia logistics platform",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)


# ── Global error handler (ensures CORS headers survive exceptions) ─────────────

@app.exception_handler(Exception)
async def _global_exc_handler(request: Request, exc: Exception):
    origin = request.headers.get("origin", "")
    headers = {}
    if origin in _ALLOWED_ORIGINS:
        headers["Access-Control-Allow-Origin"] = origin
        headers["Access-Control-Allow-Credentials"] = "true"
    return JSONResponse(status_code=500, content={"detail": str(exc)}, headers=headers)


# ── Background Gmail polling ───────────────────────────────────────────────────

async def _poll_gmail_connectors():
    """Poll all authenticated Gmail connectors every 60 s and ingest new emails."""
    from services.connector_store import list_connectors, mark_fetched_ids
    from services.thread_manager import add_email_to_thread, list_all_threads
    from services import gmail_service
    from services.followup_engine import process_thread

    await asyncio.sleep(15)   # short warmup before first poll
    while True:
        try:
            for connector in list_connectors():
                if connector.get("provider") != "gmail" or not connector.get("auth"):
                    continue
                filters = connector.get("filters", {})
                known_ids: set = set(connector.setdefault("fetched_ids", []))
                try:
                    emails = gmail_service.fetch_recent_emails(
                        token_data=connector["auth"],
                        max_results=20,
                        subject_triggers=filters.get("subject_triggers", []),
                        domains=filters.get("domains", []),
                        keywords=filters.get("keywords", []),
                        address_triggers=filters.get("address_triggers", []),
                    )
                    new_gmail_ids = []
                    for msg in emails:
                        if msg["gmail_id"] in known_ids:
                            continue
                        new_gmail_ids.append(msg["gmail_id"])
                        thread = add_email_to_thread(msg["thread_id"], {
                            "thread_id":  msg["thread_id"],
                            "sender":     msg["sender"],
                            "recipients": msg["recipients"],
                            "subject":    msg["subject"],
                            "body":       msg["body"],
                        })
                        thread.source_connector_id = connector["id"]
                        process_thread(thread)
                    if new_gmail_ids:
                        mark_fetched_ids(connector["id"], new_gmail_ids)
                except Exception:
                    pass

                # ── Auto follow-up: send AI reply after configured hours ──────────
                followup_hours = connector.get("followup_hours")
                auto_reply = connector.get("auto_reply", False)
                if auto_reply and followup_hours and connector.get("auth", {}).get("token"):
                    now = datetime.utcnow()
                    try:
                        for thread in list_all_threads():
                            if thread.source_connector_id != connector["id"]:
                                continue
                            if not thread.suggested_reply:
                                continue
                            if thread.last_followup_sent:
                                continue  # already sent a follow-up for this thread
                            age_hours = (now - thread.last_update).total_seconds() / 3600
                            if age_hours < followup_hours:
                                continue
                            participants = thread.get_participants()
                            to_addr = next(
                                (p for p in participants if p != connector.get("email", "")),
                                participants[0] if participants else None,
                            )
                            if not to_addr:
                                continue
                            subject = thread.messages[-1].subject if thread.messages else ""
                            try:
                                gmail_service.send_reply(
                                    token_data=connector["auth"],
                                    gmail_thread_id=thread.thread_id,
                                    to=to_addr,
                                    subject=subject,
                                    body=thread.suggested_reply,
                                )
                                thread.last_followup_sent = now
                            except Exception:
                                pass
                    except Exception:
                        pass

        except Exception:
            pass
        await asyncio.sleep(60)


@app.on_event("startup")
async def _startup():
    asyncio.create_task(_poll_gmail_connectors())


@app.get("/health")
def health_check():
    return {"status": "ok", "service": "Procevia AI Engine"}
