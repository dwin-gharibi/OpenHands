from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import AuditEvent, User
from . import clock


class AuditLog:
    @staticmethod
    async def record(
        db: AsyncSession,
        *,
        actor: User | None,
        org_id: str | None,
        action: str,
        target_type: str | None,
        target_id: str | None,
        details: dict[str, Any] | None = None,
        ip: str | None = None,
    ) -> AuditEvent:
        event = AuditEvent(
            at=clock.utcnow(),
            actor_user_id=actor.id if actor else None,
            org_id=org_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            details=details,
            ip=ip,
        )
        db.add(event)
        await db.flush()
        return event
