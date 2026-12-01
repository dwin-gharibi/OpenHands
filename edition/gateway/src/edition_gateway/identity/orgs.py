import re

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import DEFAULT_ORG_SETTINGS, Org, OrgMember, User

ROLES = ("owner", "admin", "member")
MEMBER_STATUSES = ("active", "suspended")


class LastOwnerError(Exception):
    """The change would leave the org without an active owner."""


class AlreadyMemberError(Exception):
    """The user is already a member; use set_role / set_member_status to change them."""


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "org"


class OrgService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def _unique_slug(self, name: str) -> str:
        base = slugify(name)
        slug, n = base, 1
        while (await self.db.execute(select(Org.id).where(Org.slug == slug))).first():
            n += 1
            slug = f"{base}-{n}"
        return slug

    async def create(self, name: str, owner: User) -> Org:
        org = Org(name=name.strip(), slug=await self._unique_slug(name), status="active")
        org.settings = dict(DEFAULT_ORG_SETTINGS)
        self.db.add(org)
        await self.db.flush()
        await self.add_member(org, owner, "owner")
        return org

    async def get(self, org_id: str) -> Org | None:
        return await self.db.get(Org, org_id)

    async def list_for_user(self, user: User) -> list[Org]:
        result = await self.db.execute(
            select(Org)
            .join(OrgMember, OrgMember.org_id == Org.id)
            .where(OrgMember.user_id == user.id)
            .order_by(Org.created_at, Org.slug)
        )
        return list(result.scalars())

    async def membership(self, org_id: str, user_id: str) -> OrgMember | None:
        return await self.db.get(OrgMember, (org_id, user_id))

    async def add_member(
        self, org: Org, user: User, role: str, managed_by_sso: bool = False
    ) -> OrgMember:
        _check_role(role)
        if await self.membership(org.id, user.id) is not None:
            raise AlreadyMemberError(user.id)
        member = OrgMember(
            org_id=org.id,
            user_id=user.id,
            role=role,
            status="active",
            managed_by_sso=managed_by_sso,
        )
        self.db.add(member)
        await self.db.flush()
        return member

    async def count_active_owners(self, org_id: str) -> int:
        result = await self.db.execute(
            select(func.count())
            .select_from(OrgMember)
            .where(
                OrgMember.org_id == org_id,
                OrgMember.role == "owner",
                OrgMember.status == "active",
            )
        )
        return result.scalar_one()

    async def _require_member(self, org: Org, user: User) -> OrgMember:
        member = await self.membership(org.id, user.id)
        if member is None:
            raise LookupError("not a member of this org")
        return member

    async def _guard_last_owner(self, org: Org, member: OrgMember) -> None:
        if (
            member.role == "owner"
            and member.status == "active"
            and await self.count_active_owners(org.id) <= 1
        ):
            raise LastOwnerError("the org must keep at least one active owner")

    async def set_role(self, org: Org, user: User, role: str) -> OrgMember:
        _check_role(role)
        member = await self._require_member(org, user)
        if role != "owner":
            await self._guard_last_owner(org, member)
        member.role = role
        await self.db.flush()
        return member

    async def remove_member(self, org: Org, user: User) -> None:
        member = await self._require_member(org, user)
        await self._guard_last_owner(org, member)
        await self.db.delete(member)
        await self.db.flush()

    async def set_member_status(self, org: Org, user: User, status: str) -> OrgMember:
        if status not in MEMBER_STATUSES:
            raise ValueError(f"invalid status: {status}")
        member = await self._require_member(org, user)
        if status != "active":
            await self._guard_last_owner(org, member)
        member.status = status
        await self.db.flush()
        return member

    async def update_settings(self, org: Org, **policy: bool) -> Org:
        unknown = set(policy) - set(DEFAULT_ORG_SETTINGS)
        if unknown:
            raise ValueError(f"unknown org settings: {sorted(unknown)}")
        # Reassign (not mutate) so the JSON column change is detected.
        org.settings = {**DEFAULT_ORG_SETTINGS, **(org.settings or {}), **policy}
        await self.db.flush()
        return org


def _check_role(role: str) -> None:
    if role not in ROLES:
        raise ValueError(f"invalid role: {role}")
