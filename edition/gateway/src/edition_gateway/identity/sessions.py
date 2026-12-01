from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Session, User
from ..security.tokens import hash_token, new_token, tokens_equal
from . import clock


class SessionService:
    def __init__(self, db: AsyncSession, ttl_s: int, idle_s: int) -> None:
        self.db = db
        self.ttl = timedelta(seconds=ttl_s)
        self.idle = timedelta(seconds=idle_s)

    async def create(
        self, user: User, active_org_id: str | None, user_agent: str | None
    ) -> tuple[Session, str]:
        raw = new_token()
        now = clock.utcnow()
        session = Session(
            user_id=user.id,
            token_hash=hash_token(raw),
            active_org_id=active_org_id,
            expires_at=now + self.ttl,
            last_seen_at=now,
            user_agent=(user_agent or None) and user_agent[:512],
        )
        self.db.add(session)
        await self.db.flush()
        return session, raw

    async def authenticate(self, raw: str, *, allow_suspended_user: bool = False) -> Session | None:
        """Valid session (sliding idle window, absolute cap) or None. Touches last_seen_at.

        A suspended user's session is None, unless ``allow_suspended_user``: then it is
        returned untouched so the caller can refuse it with its own error.
        """
        token_hash = hash_token(raw)
        result = await self.db.execute(select(Session).where(Session.token_hash == token_hash))
        session = result.scalar_one_or_none()
        if session is None or not tokens_equal(session.token_hash, token_hash):
            return None
        now = clock.utcnow()
        if session.revoked_at is not None:
            return None
        if clock.as_utc(session.expires_at) <= now:
            return None
        if clock.as_utc(session.last_seen_at) + self.idle <= now:
            return None
        user = await self.db.get(User, session.user_id)
        if user is None:
            return None
        if user.status != "active":
            return session if allow_suspended_user else None
        session.last_seen_at = now
        await self.db.flush()
        return session

    async def set_active_org(self, session: Session, org_id: str | None) -> None:
        session.active_org_id = org_id
        await self.db.flush()

    async def revoke(self, session: Session) -> None:
        if session.revoked_at is None:
            session.revoked_at = clock.utcnow()
            await self.db.flush()
