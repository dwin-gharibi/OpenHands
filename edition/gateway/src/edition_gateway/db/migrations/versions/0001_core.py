"""core schema

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def _dt(name: str, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _id(name: str = "id", length: int = 36) -> sa.Column:
    return sa.Column(name, sa.String(length), nullable=False)


def upgrade() -> None:
    op.create_table(
        "users",
        _id(),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("display_name", sa.String(255)),
        sa.Column("password_hash", sa.Text()),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("is_instance_admin", sa.Boolean(), nullable=False),
        _dt("last_login_at"),
        _dt("created_at", False),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("email", name="uq_users_email"),
    )
    op.create_table(
        "orgs",
        _id(),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("slug", sa.String(255), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        _dt("created_at", False),
        sa.PrimaryKeyConstraint("id", name="pk_orgs"),
        sa.UniqueConstraint("slug", name="uq_orgs_slug"),
    )
    op.create_table(
        "org_members",
        _id("org_id"),
        _id("user_id"),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("managed_by_sso", sa.Boolean(), nullable=False),
        _dt("created_at", False),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name="fk_org_members_org_id_orgs"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_org_members_user_id_users"),
        sa.PrimaryKeyConstraint("org_id", "user_id", name="pk_org_members"),
    )
    op.create_table(
        "invitations",
        _id(),
        _id("org_id"),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("invited_by", sa.String(36)),
        _dt("expires_at", False),
        _dt("accepted_at"),
        _dt("revoked_at"),
        _dt("created_at", False),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name="fk_invitations_org_id_orgs"),
        sa.ForeignKeyConstraint(
            ["invited_by"], ["users.id"], name="fk_invitations_invited_by_users"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_invitations"),
        sa.UniqueConstraint("token_hash", name="uq_invitations_token_hash"),
    )
    op.create_table(
        "api_keys",
        _id(),
        _id("user_id"),
        sa.Column("org_id", sa.String(36)),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("secret_hash", sa.String(64), nullable=False),
        _dt("expires_at"),
        _dt("last_used_at"),
        _dt("revoked_at"),
        _dt("created_at", False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_api_keys_user_id_users"),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name="fk_api_keys_org_id_orgs"),
        sa.PrimaryKeyConstraint("id", name="pk_api_keys"),
    )
    op.create_table(
        "sessions",
        _id(),
        _id("user_id"),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("active_org_id", sa.String(36)),
        _dt("expires_at", False),
        _dt("last_seen_at", False),
        _dt("revoked_at"),
        sa.Column("user_agent", sa.String(512)),
        _dt("created_at", False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_sessions_user_id_users"),
        sa.ForeignKeyConstraint(
            ["active_org_id"], ["orgs.id"], name="fk_sessions_active_org_id_orgs"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_sessions"),
        sa.UniqueConstraint("token_hash", name="uq_sessions_token_hash"),
    )
    op.create_table(
        "workspaces",
        _id(),
        _id("user_id"),
        _id("org_id"),
        sa.Column("status", sa.String(16), nullable=False),
        _dt("status_changed_at"),
        sa.Column("container_ref", sa.String(255)),
        sa.Column("network_ref", sa.String(255)),
        sa.Column("session_key_enc", sa.Text()),
        sa.Column("llm_key_enc", sa.Text()),
        sa.Column("llm_key_hash", sa.String(64)),
        sa.Column("webhook_token_enc", sa.Text()),
        sa.Column("webhook_token_hash", sa.String(64)),
        _dt("last_active_at"),
        sa.Column("error", sa.Text()),
        _dt("created_at", False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_workspaces_user_id_users"),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name="fk_workspaces_org_id_orgs"),
        sa.PrimaryKeyConstraint("id", name="pk_workspaces"),
        sa.UniqueConstraint("user_id", "org_id", name="uq_workspaces_user_id"),
    )
    op.create_index("ix_workspaces_llm_key_hash", "workspaces", ["llm_key_hash"])
    op.create_table(
        "conversations",
        _id("workspace_id"),
        _id("id", 64),
        _id("user_id"),
        _id("org_id"),
        sa.Column("title", sa.String(512)),
        _dt("updated_at"),
        _dt("created_at", False),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.id"], name="fk_conversations_workspace_id_workspaces"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_conversations_user_id_users"),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name="fk_conversations_org_id_orgs"),
        sa.PrimaryKeyConstraint("workspace_id", "id", name="pk_conversations"),
    )
    op.create_index("ix_conversations_user_id_org_id", "conversations", ["user_id", "org_id"])
    op.create_table(
        "audit_events",
        _id(),
        _dt("at", False),
        sa.Column("actor_user_id", sa.String(36)),
        sa.Column("org_id", sa.String(36)),
        sa.Column("action", sa.String(128), nullable=False),
        sa.Column("target_type", sa.String(64)),
        sa.Column("target_id", sa.String(128)),
        sa.Column("details", sa.JSON()),
        sa.Column("ip", sa.String(64)),
        _dt("created_at", False),
        sa.PrimaryKeyConstraint("id", name="pk_audit_events"),
    )
    op.create_index("ix_audit_events_at", "audit_events", ["at"])
    op.create_index("ix_audit_events_org_id", "audit_events", ["org_id"])
    op.create_table(
        "org_llm_settings",
        _id("org_id"),
        sa.Column("provider", sa.String(64)),
        sa.Column("model", sa.String(255)),
        sa.Column("base_url", sa.String(512)),
        sa.Column("api_key_enc", sa.Text()),
        _dt("updated_at"),
        _dt("created_at", False),
        sa.ForeignKeyConstraint(["org_id"], ["orgs.id"], name="fk_org_llm_settings_org_id_orgs"),
        sa.PrimaryKeyConstraint("org_id", name="pk_org_llm_settings"),
    )


def downgrade() -> None:
    for table in (
        "org_llm_settings",
        "audit_events",
        "conversations",
        "workspaces",
        "sessions",
        "api_keys",
        "invitations",
        "org_members",
        "orgs",
        "users",
    ):
        op.drop_table(table)
