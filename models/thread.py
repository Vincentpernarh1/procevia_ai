from datetime import datetime
from models.message import Message


class Thread:
    def __init__(self, thread_id: str):
        self.thread_id = thread_id
        self.messages: list[Message] = []
        self.status = "WAITING"
        self.created_at = datetime.utcnow()
        self.last_update = datetime.utcnow()

        # Metadata extracted by AI classification
        self.order_id: str | None = None
        self.delivery_date: str | None = None
        # Track how many messages were present when AI last processed this thread
        self.processed_message_count: int = 0
        # Signature of the last message analyzed by AI (dedup guard)
        self.last_processed_signature: str | None = None
        # AI-generated suggested reply (latest)
        self.suggested_reply: str | None = None
        # Which connector ingested this thread (for auto follow-up)
        self.source_connector_id: str | None = None
        # When the auto follow-up was last sent (prevents duplicate sends)
        self.last_followup_sent: datetime | None = None
        # Soft-delete: archived threads are hidden from default views but kept for AI context
        self.archived: bool = False
        # Optional user-supplied label for the thread
        self.label: str | None = None

    def add_message(self, message: Message) -> None:
        self.messages.append(message)
        self.last_update = datetime.utcnow()

    def get_last_message(self) -> Message | None:
        return self.messages[-1] if self.messages else None

    def get_participants(self) -> list[str]:
        participants: set[str] = set()
        for msg in self.messages:
            participants.add(msg.sender)
            participants.update(msg.recipients)
        return list(participants)

    def full_context(self) -> str:
        """Build a formatted multi-message context string for the AI."""
        lines = []
        for i, msg in enumerate(self.messages, 1):
            lines.append(f"--- Message {i} ---")
            lines.append(f"From: {msg.sender}")
            lines.append(f"To: {', '.join(msg.recipients)}")
            lines.append(f"Subject: {msg.subject}")
            lines.append(f"Body:\n{msg.body}")
            lines.append("")
        return "\n".join(lines)

    def to_dict(self) -> dict:
        return {
            "thread_id": self.thread_id,
            "status": self.status,
            "messages": [m.to_dict() for m in self.messages],
            "order_id": self.order_id,
            "delivery_date": self.delivery_date,
            "participants": self.get_participants(),
            "created_at": self.created_at.isoformat(),
            "last_update": self.last_update.isoformat(),
            "processed_message_count": self.processed_message_count,
            "last_processed_signature": self.last_processed_signature,
            "suggested_reply": self.suggested_reply,
            "source_connector_id": self.source_connector_id,
            "last_followup_sent": self.last_followup_sent.isoformat() if self.last_followup_sent else None,
            "archived": self.archived,
            "label": self.label,
        }
