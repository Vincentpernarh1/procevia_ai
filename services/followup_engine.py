import hashlib

from models.thread import Thread
from services.ai_engine import classify_email, decide_next_action, generate_followup
from services.thread_manager import build_thread_context, update_thread_from_classification


def _message_signature(thread: Thread) -> str:
    """Stable signature for the latest message to avoid duplicate AI processing."""
    last_message = thread.get_last_message()
    if not last_message:
        return ""
    raw = "|".join([
        last_message.sender or "",
        last_message.subject or "",
        (last_message.body or "").strip(),
    ])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def process_thread(thread: Thread, force: bool = False) -> dict:
    """
    Full AI pipeline for a thread.
    Skips re-processing if no new messages have arrived since last run.
    """
    last_message = thread.get_last_message()
    if not last_message:
        return {"type": "WAIT", "reason": "Thread has no messages", "classification": None, "decision": None, "suggested_followup": None}

    # Skip if already processed all current messages
    if not force and len(thread.messages) <= thread.processed_message_count:
        return {
            "type": thread.status,
            "classification": None,
            "decision": {"action": thread.status},
            "suggested_followup": thread.suggested_reply,
            "skipped": True,
        }

    last_sig = _message_signature(thread)
    # Skip duplicate message content even if it was appended again by ingestion.
    if not force and thread.last_processed_signature and thread.last_processed_signature == last_sig:
        thread.processed_message_count = len(thread.messages)
        return {
            "type": thread.status,
            "classification": None,
            "decision": {"action": thread.status},
            "suggested_followup": thread.suggested_reply,
            "skipped": True,
        }

    # Step 1 — classify the most recent email
    classification = classify_email(last_message.body)

    # Step 2 — persist extracted metadata onto the thread
    update_thread_from_classification(thread, classification)

    # Step 3 — decide next action based on full conversation context
    context = build_thread_context(thread)
    decision = decide_next_action(context)

    action = decision.get("action", "WAIT")
    result = {
        "type": action,
        "classification": classification,
        "decision": decision,
        "suggested_followup": None,
    }

    # Step 4 — generate a follow-up message when needed
    if action in ("FOLLOW_UP", "REPLY"):
        result["suggested_followup"] = generate_followup(context)
        thread.suggested_reply = result["suggested_followup"]

    # Step 5 — auto-archive threads the AI considers resolved / complete
    # so they stop cluttering the active view. They stay accessible to AI and users.
    if action == "MARK_COMPLETE" or thread.status == "CONFIRMED":
        thread.archived = True

    # Mark how many messages have been processed
    thread.processed_message_count = len(thread.messages)
    thread.last_processed_signature = last_sig

    return result