"""ORM models. Ids are UUID strings; every table has ``created_at`` (UTC)."""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

DEFAULT_ORG_SETTINGS: dict[str, bool] = {
    "allow_sharing": True,
    "allow_public_links": False,
    "allow_personal_llm_keys": True,
    "allow_sudo": True,
}


def new_id() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(UTC)


def _dt(**kw: Any):
    return mapped_column(DateTime(timezone=True), **kw)


def _created() -> Mapped[datetime]:
    return _dt(default=utcnow, nullable=False)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(255))
    password_hash: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False)
    is_instance_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_login_at: Mapped[datetime | None] = _dt(nullable=True)
    created_at: Mapped[datetime] = _created()


class Org(Base):
    __tablename__ = "orgs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False)
    settings: Mapped[dict] = mapped_column(
        JSON, default=lambda: dict(DEFAULT_ORG_SETTINGS), nullable=False
    )
    created_at: Mapped[datetime] = _created()


class OrgMember(Base):
    __tablename__ = "org_members"

    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False)
    managed_by_sso: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = _created()


class Invitation(Base):
    __tablename__ = "invitations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"), nullable=False)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    invited_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    expires_at: Mapped[datetime] = _dt(nullable=False)
    accepted_at: Mapped[datetime | None] = _dt(nullable=True)
    revoked_at: Mapped[datetime | None] = _dt(nullable=True)
    created_at: Mapped[datetime] = _created()


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    org_id: Mapped[str | None] = mapped_column(ForeignKey("orgs.id"))
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    secret_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime | None] = _dt(nullable=True)
    last_used_at: Mapped[datetime | None] = _dt(nullable=True)
    revoked_at: Mapped[datetime | None] = _dt(nullable=True)
    created_at: Mapped[datetime] = _created()


class Session(Base):
    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    active_org_id: Mapped[str | None] = mapped_column(ForeignKey("orgs.id"))
    expires_at: Mapped[datetime] = _dt(nullable=False)
    last_seen_at: Mapped[datetime] = _dt(nullable=False)
    revoked_at: Mapped[datetime | None] = _dt(nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(512))
    created_at: Mapped[datetime] = _created()


class Workspace(Base):
    __tablename__ = "workspaces"
    __table_args__ = (UniqueConstraint("user_id", "org_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="stopped", nullable=False)
    status_changed_at: Mapped[datetime | None] = _dt(nullable=True)
    container_ref: Mapped[str | None] = mapped_column(String(255))
    network_ref: Mapped[str | None] = mapped_column(String(255))
    session_key_enc: Mapped[str | None] = mapped_column(Text)
    llm_key_enc: Mapped[str | None] = mapped_column(Text)
    llm_key_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    webhook_token_enc: Mapped[str | None] = mapped_column(Text)
    webhook_token_hash: Mapped[str | None] = mapped_column(String(64))
    last_active_at: Mapped[datetime | None] = _dt(nullable=True)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        Index("ix_conversations_user_id_org_id", "user_id", "org_id"),
    )

    workspace_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"), nullable=False)
    title: Mapped[str | None] = mapped_column(String(512))
    updated_at: Mapped[datetime | None] = _dt(nullable=True)
    created_at: Mapped[datetime] = _created()


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    at: Mapped[datetime] = _dt(default=utcnow, nullable=False, index=True)
    actor_user_id: Mapped[str | None] = mapped_column(String(36))
    org_id: Mapped[str | None] = mapped_column(String(36), index=True)
    action: Mapped[str] = mapped_column(String(128), nullable=False)
    target_type: Mapped[str | None] = mapped_column(String(64))
    target_id: Mapped[str | None] = mapped_column(String(128))
    details: Mapped[dict | None] = mapped_column(JSON)
    ip: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created()


class OrgLlmSettings(Base):
    __tablename__ = "org_llm_settings"

    org_id: Mapped[str] = mapped_column(ForeignKey("orgs.id"), primary_key=True)
    provider: Mapped[str | None] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(255))
    base_url: Mapped[str | None] = mapped_column(String(512))
    api_key_enc: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime | None] = _dt(nullable=True)
    created_at: Mapped[datetime] = _created()
