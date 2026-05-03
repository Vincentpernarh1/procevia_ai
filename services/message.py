from datetime import datetime

class Message:
    def __init__(self, sender, recipients, subject, body, timestamp=None):
        self.sender = sender
        self.recipients = recipients
        self.subject = subject
        self.body = body
        self.timestamp = timestamp or datetime.utcnow()