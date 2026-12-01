from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Invitation, Org, OrgMember, User
from ..security.tokens import hash_token, new_token
from . import clock
from .orgs import OrgService, _check_role
from .users import normalize_email

INVITATION_TTL = timedelta(days=7)


class InvitationError(Exception):
    """Invitation is invalid, expired, revoked, or addressed to someone else."""


class InvitationService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def create(
        self, org: Org, email: str, role: str, invited_by: User | None
    ) -> tuple[Invitation, str]:
        _check_role(role)
        raw = new_token()
        inv = Invitation(
            org_id=org.id,
            email=normalize_email(email),
            role=role,
            token_hash=hash_token(raw),
            invited_by=invited_by.id if invited_by else None,
            expires_at=clock.utcnow() + INVITATION_TTL,
        )
        self.db.add(inv)
        await self.db.flush()
        return inv, raw

    async def _by_raw(self, raw: str) -> Invitation | None:
        # token_hash is unique and indexed; the hash is of a 256-bit random value, so a
        # DB equality lookup leaks nothing useful.
        result = await self.db.execute(
            select(Invitation).where(Invitation.token_hash == hash_token(raw))
        )
        return result.scalar_one_or_none()

    def _is_expired(self, inv: Invitation) -> bool:
        return clock.as_utc(inv.expires_at) <= clock.utcnow()

    async def get_valid(self, raw: str) -> Invitation | None:
        """The invitation if pending: not accepted, revoked, or expired."""
        inv = await self._by_raw(raw)
        if inv is None or inv.accepted_at or inv.revoked_at or self._is_expired(inv):
            return None
        return inv

    async def accept(self, raw: str, user: User) -> OrgMember:
        inv = await self._by_raw(raw)
        if inv is None:
            raise InvitationError("invitation not found")
        if inv.revoked_at:
            raise InvitationError("invitation was revoked")
        if inv.email != normalize_email(user.email):
            raise InvitationError("invitation was issued to a different email")
        orgs = OrgService(self.db)
        if inv.accepted_at:
            member = await orgs.membership(inv.org_id, user.id)
            if member is not None:
                return member  # idempotent
            raise InvitationError("invitation already used")
        if self._is_expired(inv):
            raise InvitationError("invitation expired")
        org = await orgs.get(inv.org_id)
        member = await orgs.membership(inv.org_id, user.id)
        if member is None:
            member = await orgs.add_member(org, user, inv.role)
        inv.accepted_at = clock.utcnow()
        await self.db.flush()
        return member

    async def revoke(self, invitation: Invitation) -> None:
        invitation.revoked_at = clock.utcnow()
        await self.db.flush()

    async def list_open(self, org_id: str) -> list[Invitation]:
        result = await self.db.execute(
            select(Invitation)
            .where(
                Invitation.org_id == org_id,
                Invitation.accepted_at.is_(None),
                Invitation.revoked_at.is_(None),
            )
            .order_by(Invitation.created_at)
        )
        now = clock.utcnow()
        return [i for i in result.scalars() if clock.as_utc(i.expires_at) > now]
