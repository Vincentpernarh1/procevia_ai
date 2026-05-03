import json
import os
import uuid
from datetime import datetime

# In-memory connector store — swap for a database in production
CONNECTOR_STORE: dict[str, dict] = {}

# ── Fetched-IDs persistence ───────────────────────────────────────────────────
# Keyed by connector email so the cache survives connector re-creation after OAuth.

_FETCHED_IDS_PATH = os.path.join(os.path.dirname(__file__), "..", "fetched_ids_cache.json")


def _load_ids_cache() -> dict:
    """Return {email: [gmail_id, ...]} from disk, or {} on any error."""
    try:
        if os.path.exists(_FETCHED_IDS_PATH):
            with open(_FETCHED_IDS_PATH) as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def _save_ids_cache() -> None:
    """Persist current fetched_ids for every connector (keyed by email) to disk."""
    try:
        data = {
            c["email"]: c.get("fetched_ids", [])
            for c in CONNECTOR_STORE.values()
            if c.get("email")
        }
        with open(_FETCHED_IDS_PATH, "w") as f:
            json.dump(data, f)
    except Exception:
        pass


def mark_fetched_ids(connector_id: str, gmail_ids: list) -> None:
    """
    Add a batch of Gmail message IDs as already-seen for a connector,
    then persist to disk. Only saves if there are actually new IDs.
    """
    connector = CONNECTOR_STORE.get(connector_id)
    if connector is None:
        return
    existing = set(connector.setdefault("fetched_ids", []))
    new_ids = [gid for gid in gmail_ids if gid not in existing]
    if new_ids:
        connector["fetched_ids"].extend(new_ids)
        _save_ids_cache()


def create_connector(data: dict) -> dict:
    conn_id = str(uuid.uuid4())[:8]
    filters = data.get("filters", {})
    connector = {
        "id": conn_id,
        "name": data.get("name", ""),
        "provider": data.get("provider", "custom"),   # gmail | outlook | custom
        "email": data.get("email", ""),
        "filters": {
            "domains":          filters.get("domains", []),
            "keywords":         filters.get("keywords", []),
            "subject_triggers": filters.get("subject_triggers", []),
            "address_triggers": filters.get("address_triggers", []),
        },
        "auth": data.get("auth", {}),
        "status": "active",
        "created_at": datetime.utcnow().isoformat(),
        "followup_hours": data.get("followup_hours", None),
        "auto_reply": data.get("auto_reply", False),
    }
    # Restore any previously seen gmail IDs for this email address
    email = connector["email"]
    ids_cache = _load_ids_cache()
    connector["fetched_ids"] = ids_cache.get(email, [])
    CONNECTOR_STORE[conn_id] = connector
    return connector


def list_connectors() -> list[dict]:
    return list(CONNECTOR_STORE.values())


def delete_connector(connector_id: str) -> bool:
    if connector_id in CONNECTOR_STORE:
        del CONNECTOR_STORE[connector_id]
        return True
    return False


def get_connector(connector_id: str) -> dict | None:
    return CONNECTOR_STORE.get(connector_id)


def update_connector_auth(connector_id: str, token_data: dict, email: str) -> dict | None:
    """Store OAuth token data on an existing connector after successful auth."""
    connector = CONNECTOR_STORE.get(connector_id)
    if connector:
        connector["auth"] = token_data
        if email:
            connector["email"] = email
        connector["status"] = "active"
    return connector


def update_connector_filters(connector_id: str, filters: dict) -> dict | None:
    """Patch just the filters on an existing connector (no re-auth needed)."""
    connector = CONNECTOR_STORE.get(connector_id)
    if connector:
        connector["filters"]["domains"]          = filters.get("domains", connector["filters"].get("domains", []))
        connector["filters"]["keywords"]         = filters.get("keywords", connector["filters"].get("keywords", []))
        connector["filters"]["subject_triggers"] = filters.get("subject_triggers", connector["filters"].get("subject_triggers", []))
        connector["filters"]["address_triggers"] = filters.get("address_triggers", connector["filters"].get("address_triggers", []))
        # Also reset fetched_ids so next fetch re-evaluates everything with new filters
        connector["fetched_ids"] = []
    return connector


def update_connector_followup(connector_id: str, hours: float | None, auto_reply: bool) -> dict | None:
    """Update auto follow-up settings on a connector."""
    connector = CONNECTOR_STORE.get(connector_id)
    if connector:
        connector["followup_hours"] = hours
        connector["auto_reply"] = auto_reply
    return connector


def email_matches_any_connector(sender: str, recipients: list[str], subject: str = "") -> dict | None:
    """
    Check if an incoming email matches any active connector's domain/keyword/subject_trigger filters.
    Returns the first matching connector dict, or None.
    """
    all_addresses = [sender] + recipients
    for connector in CONNECTOR_STORE.values():
        if connector["status"] != "active":
            continue
        domains           = connector["filters"].get("domains", [])
        keywords          = connector["filters"].get("keywords", [])
        subject_triggers  = connector["filters"].get("subject_triggers", [])
        address_triggers  = connector["filters"].get("address_triggers", [])
        for addr in all_addresses:
            addr_lower = addr.lower()
            if any(addr_lower.endswith(f"@{d.lower().lstrip('@')}") for d in domains if d):
                return connector
            if any(kw.lower() in addr_lower for kw in keywords if kw):
                return connector
            if any(at.lower() in addr_lower for at in address_triggers if at):
                return connector
        if subject and subject_triggers:
            subject_lower = subject.lower()
            if any(t.lower() in subject_lower for t in subject_triggers if t):
                return connector
    return None
