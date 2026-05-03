from models.thread import Thread
from models.message import Message
from services.email_ingestion import clean_email

# In-memory store — replace with a database in production
THREAD_STORE: dict[str, Thread] = {}


def get_or_create_thread(thread_id: str) -> Thread:
    """Retrieve an existing thread or create a new one."""
    if thread_id not in THREAD_STORE:
        THREAD_STORE[thread_id] = Thread(thread_id)
    return THREAD_STORE[thread_id]


def add_email_to_thread(thread_id: str, email_data: dict) -> Thread:
    """Clean and attach a new email to the given thread, skipping duplicates."""
    thread = get_or_create_thread(thread_id)
    cleaned_body = clean_email(email_data.get("body", ""))

    # Content-based dedup: if a message with the same sender + subject + body
    # (first 300 chars) already exists in this thread, skip it.
    sig = f"{email_data.get('sender', '')}|{email_data.get('subject', '')}|{cleaned_body[:300]}"
    if any(
        f"{m.sender}|{m.subject}|{m.body[:300]}" == sig
        for m in thread.messages
    ):
        return thread

    message = Message(
        sender=email_data["sender"],
        recipients=email_data.get("recipients", []),
        subject=email_data.get("subject", ""),
        body=cleaned_body,
    )
    thread.add_message(message)
    return thread


def build_thread_context(thread: Thread) -> str:
    """Return the full conversation as a formatted string for the AI."""
    return thread.full_context()


def list_all_threads() -> list[Thread]:
    """Return all threads currently in memory."""
    return list(THREAD_STORE.values())


def delete_thread(thread_id: str) -> bool:
    """Permanently remove a thread from memory. Returns True if it existed."""
    if thread_id in THREAD_STORE:
        del THREAD_STORE[thread_id]
        return True
    return False


def update_thread_from_classification(thread: Thread, classification: dict) -> None:
    """Update thread metadata (order_id, delivery_date, status) from AI output."""
    if classification.get("order_id"):
        thread.order_id = classification["order_id"]
    if classification.get("delivery_date"):
        thread.delivery_date = classification["delivery_date"]

    status_map = {
        "CONFIRMED": "CONFIRMED",
        "PENDING": "WAITING",
        "DELAYED": "DELAYED",
        "REJECTED": "REJECTED",
        "NEEDS_ATTENTION": "NEEDS_ATTENTION",
        "UNKNOWN": "WAITING",
    }
    category = classification.get("category", "UNKNOWN")
    thread.status = status_map.get(category, "WAITING")