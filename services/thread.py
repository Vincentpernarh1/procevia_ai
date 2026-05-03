from datetime import datetime

class Thread:
    def __init__(self, thread_id):
        self.thread_id = thread_id
        self.messages = []
        self.status = "WAITING"
        self.created_at = datetime.utcnow()
        self.last_update = datetime.utcnow()

        # extracted info
        self.order_id = None
        self.delivery_date = None

    def add_message(self, message):
        self.messages.append(message)
        self.last_update = datetime.utcnow()

    def get_last_message(self):
        return self.messages[-1] if self.messages else None

    def get_participants(self):
        participants = set()
        for msg in self.messages:
            participants.add(msg.sender)
            participants.update(msg.recipients)
        return list(participants)