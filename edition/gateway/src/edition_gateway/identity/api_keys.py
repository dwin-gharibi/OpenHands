from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import ApiKey, User, new_id
from ..security.tokens import format_api_key, hash_token, new_token, parse_api_key, tokens_equal
from . import clock


class ApiKeyService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def create(
        self,
        user: User,
        name: str,
        org_id: str | None = None,
        expires_at: datetime | None = None,
    ) -> tuple[ApiKey, str]:
        # parse_api_key splits on the first "_" after the prefix; uuid4 has none.
        key_id = new_id()
        secret = new_token()
        key = ApiKey(
            id=key_id,
            user_id=user.id,
            org_id=org_id,
            name=name,
            secret_hash=hash_token(secret),
            expires_at=expires_at,
        )
        self.db.add(key)
        await self.db.flush()
        return key, format_api_key(key_id, secret)

    async def authenticate(self, raw: str, *, allow_suspended_user: bool = False) -> ApiKey | None:
        """Valid key or None. Touches last_used_at.

        A suspended owner's key is None, unless ``allow_suspended_user``: then it is returned
        untouched so the caller can refuse it with its own error.
        """
        parsed = parse_api_key(raw)
        if parsed is None:
            return None
        key_id, secret = parsed
        key = await self.db.get(ApiKey, key_id)
        if key is None or not tokens_equal(key.secret_hash, hash_token(secret)):
            return None
        now = clock.utcnow()
        if key.revoked_at is not None:
            return None
        if key.expires_at is not None and clock.as_utc(key.expires_at) <= now:
            return None
        owner = await self.db.get(User, key.user_id)
        if owner is None:
            return None
        if owner.status != "active":
            return key if allow_suspended_user else None
        key.last_used_at = now
        await self.db.flush()
        return key

    async def list_for_user(self, user: User) -> list[ApiKey]:
        result = await self.db.execute(
            select(ApiKey).where(ApiKey.user_id == user.id).order_by(ApiKey.created_at)
        )
        return list(result.scalars())

    async def revoke(self, key: ApiKey) -> None:
        if key.revoked_at is None:
            key.revoked_at = clock.utcnow()
            await self.db.flush()
