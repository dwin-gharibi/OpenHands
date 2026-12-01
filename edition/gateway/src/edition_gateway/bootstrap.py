"""First-run setup: the first instance admin, the default org and its default LLM settings."""

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .db.models import Org, OrgLlmSettings, User
from .identity import clock
from .identity.invitations import InvitationService
from .identity.orgs import OrgService
from .identity.users import DuplicateEmailError, UserService
from .rbac.identity import first_active_membership
from .security.crypto import Crypto
from .settings import EditionSettings


async def bootstrap(
    db: AsyncSession,
    settings: EditionSettings,
    log: logging.Logger,
    crypto: Crypto | None = None,
) -> None:
    """Create the first admin when the instance has none and ``bootstrap_admin_email`` is set.

    Idempotent: does nothing once an instance admin exists. Without a configured password the
    admin has none, and the setup link (an owner invitation for the same email) is logged once;
    accepting it lets them set the password. The caller commits.
    """
    email = (settings.bootstrap_admin_email or "").strip()
    if not email:
        return
    users = UserService(db)
    if await users.count_instance_admins() > 0:
        await _recover_setup_links(db, settings, log, email.lower())
        return
    password = settings.bootstrap_admin_password
    try:
        admin = await users.create(
            email,
            password=password.get_secret_value() if password else None,
            is_instance_admin=True,
        )
    except DuplicateEmailError:
        admin = await users.get_by_email(email)
        if admin is None:
            return
        admin.is_instance_admin = True
        await db.flush()
    org = await OrgService(db).create(settings.bootstrap_org_name, admin)
    if settings.default_llm_model:
        key = settings.default_llm_api_key
        crypto = crypto or Crypto(settings.secret_key_bytes())
        db.add(
            OrgLlmSettings(
                org_id=org.id,
                provider=settings.default_llm_provider,
                model=settings.default_llm_model,
                base_url=settings.default_llm_base_url,
                api_key_enc=crypto.encrypt(key.get_secret_value()) if key else None,
                updated_at=clock.utcnow(),
            )
        )
        await db.flush()
    if not admin.password_hash:
        await _issue_setup_link(db, settings, log, org, admin)


async def _issue_setup_link(
    db: AsyncSession, settings: EditionSettings, log: logging.Logger, org: Org, admin: User
) -> None:
    _, raw = await InvitationService(db).create(org, admin.email, "owner", None)
    base = str(settings.public_url).rstrip("/")
    # The one deliberate secret in the logs: the operator needs it to finish setup.
    log.warning("Edition setup link: %s/invite/%s", base, raw)


async def _recover_setup_links(
    db: AsyncSession, settings: EditionSettings, log: logging.Logger, email: str
) -> None:
    """Re-issue the setup link for an admin who never finished setup and has no open one.

    Only for the configured bootstrap email, and only when no valid setup invitation exists,
    so restarts do not pile up links.
    """
    result = await db.execute(
        select(User).where(
            User.is_instance_admin.is_(True),
            User.email == email,
            User.password_hash.is_(None),
            User.last_login_at.is_(None),
        )
    )
    for admin in result.scalars().all():
        found = await first_active_membership(db, admin.id)
        if found is None:
            continue
        org = found[0]
        open_setup = [
            i
            for i in await InvitationService(db).list_open(org.id)
            if i.email == admin.email and i.invited_by is None
        ]
        if not open_setup:
            await _issue_setup_link(db, settings, log, org, admin)
