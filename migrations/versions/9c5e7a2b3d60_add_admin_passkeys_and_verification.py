"""add admin passkeys and verification request tables

Revision ID: 9c5e7a2b3d60
Revises: 8b4d6f1a2c50
Create Date: 2026-12-22 06:45:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9c5e7a2b3d60"
down_revision: str | Sequence[str] | None = "8b4d6f1a2c50"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add passkey credentials, admin verification requests, and auth policy columns."""
    with op.batch_alter_table("users") as batch_op:
        batch_op.alter_column("github_user_id", existing_type=sa.BigInteger(), nullable=True)
        batch_op.add_column(
            sa.Column(
                "account_status",
                sa.String(length=30),
                server_default=sa.text("'active'"),
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "auth_policy",
                sa.String(length=30),
                server_default=sa.text("'github_oauth'"),
                nullable=False,
            )
        )
        batch_op.create_index(op.f("ix_users_account_status"), ["account_status"], unique=False)
        batch_op.create_index(op.f("ix_users_auth_policy"), ["auth_policy"], unique=False)
        batch_op.create_check_constraint(
            "ck_users_account_status",
            "account_status IN ('pending_enrollment', 'active', 'suspended', 'recovery_required')",
        )
        batch_op.create_check_constraint(
            "ck_users_auth_policy",
            "auth_policy IN ('github_oauth', 'passkey_only')",
        )

    op.create_index(
        "uq_users_admin_email",
        "users",
        [sa.text("lower(email)")],
        unique=True,
        sqlite_where=sa.text("auth_policy = 'passkey_only' AND email IS NOT NULL"),
        postgresql_where=sa.text("auth_policy = 'passkey_only' AND email IS NOT NULL"),
    )

    with op.batch_alter_table("auth_sessions") as batch_op:
        batch_op.add_column(
            sa.Column(
                "auth_method",
                sa.String(length=30),
                server_default=sa.text("'github_oauth'"),
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column("authenticated_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "user_verified",
                sa.Boolean(),
                server_default=sa.false(),
                nullable=False,
            )
        )

    with op.batch_alter_table("audit_logs") as batch_op:
        batch_op.add_column(sa.Column("user_agent", sa.String(length=500), nullable=True))
        batch_op.add_column(sa.Column("status", sa.String(length=20), nullable=True))

    op.create_table(
        "passkey_credentials",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("credential_id", sa.String(length=512), nullable=False),
        sa.Column("public_key", sa.LargeBinary(), nullable=False),
        sa.Column("sign_count", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("credential_name", sa.String(length=120), nullable=False),
        sa.Column("transports", sa.JSON(), server_default=sa.text("'[]'"), nullable=False),
        sa.Column("aaguid", sa.String(length=64), nullable=True),
        sa.Column("backup_eligible", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("backup_state", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("device_type", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by_user_id", sa.Integer(), nullable=True),
        sa.Column("revocation_reason", sa.String(length=255), nullable=True),
        sa.CheckConstraint("sign_count >= 0", name="ck_passkey_credentials_sign_count_nonneg"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["revoked_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("credential_id"),
    )
    op.create_index(op.f("ix_passkey_credentials_user_id"), "passkey_credentials", ["user_id"], unique=False)
    op.create_index(
        op.f("ix_passkey_credentials_credential_id"),
        "passkey_credentials",
        ["credential_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_passkey_credentials_revoked_at"),
        "passkey_credentials",
        ["revoked_at"],
        unique=False,
    )
    op.create_index(
        "ix_passkey_credentials_user_active",
        "passkey_credentials",
        ["user_id"],
        unique=False,
        sqlite_where=sa.text("revoked_at IS NULL"),
        postgresql_where=sa.text("revoked_at IS NULL"),
    )

    op.create_table(
        "admin_verification_requests",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("target_user_id", sa.Integer(), nullable=False),
        sa.Column("requested_by_user_id", sa.Integer(), nullable=True),
        sa.Column("organization_id", sa.Integer(), nullable=True),
        sa.Column("request_type", sa.String(length=40), nullable=False),
        sa.Column("requested_role", sa.String(length=30), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("enrollment_session_binding", sa.String(length=64), nullable=False),
        sa.Column("replace_credential_id", sa.String(length=512), nullable=True),
        sa.Column("credential_name", sa.String(length=120), nullable=True),
        sa.Column(
            "status",
            sa.String(length=30),
            server_default=sa.text("'PENDING'"),
            nullable=False,
        ),
        sa.Column(
            "email_delivery_status",
            sa.String(length=20),
            server_default=sa.text("'queued'"),
            nullable=False,
        ),
        sa.Column("email_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("email_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("approver_ip", sa.String(length=64), nullable=True),
        sa.Column("approver_user_id", sa.Integer(), nullable=True),
        sa.Column("decision_note", sa.String(length=500), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("request_ip", sa.String(length=64), nullable=True),
        sa.CheckConstraint(
            "request_type IN ('CREATE_SUPER_ADMIN', 'CREATE_ORGANIZATION_ADMIN', "
            "'REGISTER_PASSKEY', 'REPLACE_PASSKEY', 'ACCOUNT_RECOVERY')",
            name="ck_avr_request_type",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'ENROLLMENT_IN_PROGRESS', "
            "'CONSUMED', 'REJECTED', 'EXPIRED', 'REVOKED')",
            name="ck_avr_status",
        ),
        sa.CheckConstraint(
            "email_delivery_status IN ('queued', 'sent', 'failed')",
            name="ck_avr_email_delivery_status",
        ),
        sa.CheckConstraint(
            "request_type != 'CREATE_ORGANIZATION_ADMIN' OR organization_id IS NOT NULL",
            name="ck_avr_org_required",
        ),
        sa.ForeignKeyConstraint(["target_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requested_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["approver_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index(
        op.f("ix_admin_verification_requests_target_user_id"),
        "admin_verification_requests",
        ["target_user_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_admin_verification_requests_organization_id"),
        "admin_verification_requests",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_admin_verification_requests_request_type"),
        "admin_verification_requests",
        ["request_type"],
        unique=False,
    )
    op.create_index(
        op.f("ix_admin_verification_requests_token_hash"),
        "admin_verification_requests",
        ["token_hash"],
        unique=True,
    )
    op.create_index(
        op.f("ix_admin_verification_requests_status"),
        "admin_verification_requests",
        ["status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_admin_verification_requests_expires_at"),
        "admin_verification_requests",
        ["expires_at"],
        unique=False,
    )
    op.create_index(
        "uq_avr_active_user_type",
        "admin_verification_requests",
        ["target_user_id", "request_type"],
        unique=True,
        sqlite_where=sa.text("status IN ('PENDING', 'APPROVED', 'ENROLLMENT_IN_PROGRESS')"),
        postgresql_where=sa.text("status IN ('PENDING', 'APPROVED', 'ENROLLMENT_IN_PROGRESS')"),
    )
    op.create_index(
        "ix_avr_status_expires",
        "admin_verification_requests",
        ["status", "expires_at"],
        unique=False,
    )


def downgrade() -> None:
    """Revert passkey credentials, admin verification requests, and auth policy columns."""
    op.drop_index("ix_avr_status_expires", table_name="admin_verification_requests")
    op.drop_index("uq_avr_active_user_type", table_name="admin_verification_requests")
    op.drop_index(
        op.f("ix_admin_verification_requests_expires_at"),
        table_name="admin_verification_requests",
    )
    op.drop_index(
        op.f("ix_admin_verification_requests_status"),
        table_name="admin_verification_requests",
    )
    op.drop_index(
        op.f("ix_admin_verification_requests_token_hash"),
        table_name="admin_verification_requests",
    )
    op.drop_index(
        op.f("ix_admin_verification_requests_request_type"),
        table_name="admin_verification_requests",
    )
    op.drop_index(
        op.f("ix_admin_verification_requests_organization_id"),
        table_name="admin_verification_requests",
    )
    op.drop_index(
        op.f("ix_admin_verification_requests_target_user_id"),
        table_name="admin_verification_requests",
    )
    op.drop_table("admin_verification_requests")

    op.drop_index("ix_passkey_credentials_user_active", table_name="passkey_credentials")
    op.drop_index(op.f("ix_passkey_credentials_revoked_at"), table_name="passkey_credentials")
    op.drop_index(op.f("ix_passkey_credentials_credential_id"), table_name="passkey_credentials")
    op.drop_index(op.f("ix_passkey_credentials_user_id"), table_name="passkey_credentials")
    op.drop_table("passkey_credentials")

    with op.batch_alter_table("audit_logs") as batch_op:
        batch_op.drop_column("status")
        batch_op.drop_column("user_agent")

    with op.batch_alter_table("auth_sessions") as batch_op:
        batch_op.drop_column("user_verified")
        batch_op.drop_column("authenticated_at")
        batch_op.drop_column("auth_method")

    op.drop_index("uq_users_admin_email", table_name="users")
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_constraint("ck_users_auth_policy", type_="check")
        batch_op.drop_constraint("ck_users_account_status", type_="check")
        batch_op.drop_index(op.f("ix_users_auth_policy"))
        batch_op.drop_index(op.f("ix_users_account_status"))
        batch_op.drop_column("auth_policy")
        batch_op.drop_column("account_status")
        batch_op.alter_column("github_user_id", existing_type=sa.BigInteger(), nullable=False)
