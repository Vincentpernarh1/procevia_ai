from datetime import datetime


class Message:
    def __init__(self, sender: str, recipients: list, subject: str, body: str, timestamp=None):
        self.sender = sender
        self.recipients = recipients if isinstance(recipients, list) else [recipients]
        self.subject = subject
        self.body = body
        self.timestamp = timestamp or datetime.utcnow()

    def to_dict(self) -> dict:
        return {
            "sender": self.sender,
            "recipients": self.recipients,
            "subject": self.subject,
            "body": self.body,
            "timestamp": self.timestamp.isoformat(),
        }
