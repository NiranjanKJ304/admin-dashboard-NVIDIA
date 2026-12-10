from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.models import AuditLog, User


def record_audit(
    db: Session,
    *,
    action: str,
    target_type: str,
    target_id: str | uuid.UUID,
    target_label: str | None = None,
    actor: User | None = None,
    actor_username: str | None = None,
    details: dict[str, Any] | None = None,
) -> AuditLog:
    entry = AuditLog(
        actor_id=actor.id if actor else None,
        actor_username=actor.username if actor else (actor_username or "system"),
        action=action,
        target_type=target_type,
        target_id=str(target_id),
        target_label=target_label,
        details=details or {},
    )
    db.add(entry)
    return entry
