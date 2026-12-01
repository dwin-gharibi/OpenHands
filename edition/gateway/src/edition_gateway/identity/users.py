from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import User
from ..security.passwords import hash_password, verify_password

USER_STATUSES = ("active", "suspended")


class DuplicateEmailError(Exception):
    pass


def normalize_email(email: str) -> str:
    return email.strip().lower()


class UserService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def create(
        self,
        email: str,
        *,
        display_name: str | None = None,
        password: str | None = None,
        is_instance_admin: bool = False,
    ) -> User:
        email = normalize_email(email)
        if await self.get_by_email(email) is not None:
            raise DuplicateEmailError(email)
        user = User(
            email=email,
            display_name=display_name,
            password_hash=hash_password(password) if password else None,
            is_instance_admin=is_instance_admin,
        )
        self.db.add(user)
        try:
            async with self.db.begin_nested():
                await self.db.flush()
        except IntegrityError as exc:
            raise DuplicateEmailError(email) from exc
        return user

    async def get(self, user_id: str) -> User | None:
        return await self.db.get(User, user_id)

    async def get_by_email(self, email: str) -> User | None:
        result = await self.db.execute(select(User).where(User.email == normalize_email(email)))
        return result.scalar_one_or_none()

    async def authenticate_password(self, email: str, password: str) -> User | None:
        user = await self.get_by_email(email)
        if user is None or user.status != "active" or not user.password_hash:
            return None
        return user if verify_password(password, user.password_hash) else None

    async def set_password(self, user: User, password: str) -> None:
        user.password_hash = hash_password(password)
        await self.db.flush()

    async def set_status(self, user: User, status: str) -> None:
        if status not in USER_STATUSES:
            raise ValueError(f"invalid status: {status}")
        user.status = status
        await self.db.flush()

    async def count_instance_admins(self) -> int:
        result = await self.db.execute(
            select(func.count()).select_from(User).where(User.is_instance_admin.is_(True))
        )
        return result.scalar_one()
