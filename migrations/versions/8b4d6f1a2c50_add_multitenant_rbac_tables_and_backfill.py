"""add multitenant rbac tables and safe legacy backfill

Revision ID: 8b4d6f1a2c50
Revises: 7a3c5e9b1d40
Create Date: 2026-12-18 10:50:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "8b4d6f1a2c50"
down_revision: str | Sequence[str] | None = "7a3c5e9b1d40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _backfill_multitenant_data() -> None:
    """Safely backfill legacy users, repositories, reviews, and jobs without privilege escalation."""
    # 1. Map legacy User.role -> platform_role ('admin' -> 'super_admin', others -> 'user').
    op.execute(
        sa.text(
            "UPDATE users SET platform_role = CASE "
            "WHEN role = 'admin' THEN 'super_admin' ELSE 'user' END"
        )
    )

    # 2a. Create isolated personal workspace organizations for each legacy repository owner.
    op.execute(
        sa.text(
            "INSERT INTO organizations "
            "(name, slug, status, created_by_user_id, settings, created_at, updated_at) "
            "SELECT "
            "u.username || '''s Workspace', "
            "'workspace-' || CAST(u.id AS VARCHAR), "
            "'active', "
            "u.id, "
            "'{}', "
            "CURRENT_TIMESTAMP, "
            "CURRENT_TIMESTAMP "
            "FROM users u "
            "WHERE EXISTS ("
            "  SELECT 1 FROM repositories r "
            "  WHERE r.user_id = u.id AND r.organization_id IS NULL"
            ") "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM organizations o "
            "  WHERE o.slug = 'workspace-' || CAST(u.id AS VARCHAR)"
            ")"
        )
    )

    # 2b. Ensure each legacy owner is an active member of their workspace organization.
    op.execute(
        sa.text(
            "INSERT INTO organization_members "
            "(organization_id, user_id, role, status, joined_at) "
            "SELECT o.id, u.id, 'member', 'active', CURRENT_TIMESTAMP "
            "FROM users u "
            "JOIN organizations o ON o.slug = 'workspace-' || CAST(u.id AS VARCHAR) "
            "WHERE EXISTS ("
            "  SELECT 1 FROM repositories r "
            "  WHERE r.user_id = u.id AND r.organization_id IS NULL"
            ") "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM organization_members om "
            "  WHERE om.organization_id = o.id AND om.user_id = u.id"
            ")"
        )
    )

    # 2c. Backfill repositories.organization_id and owner_user_id from legacy user_id.
    op.execute(
        sa.text(
            "UPDATE repositories "
            "SET "
            "organization_id = ("
            "  SELECT o.id FROM organizations o "
            "  WHERE o.slug = 'workspace-' || CAST(repositories.user_id AS VARCHAR)"
            "), "
            "owner_user_id = repositories.user_id, "
            "updated_at = CURRENT_TIMESTAMP "
            "WHERE user_id IS NOT NULL AND organization_id IS NULL"
        )
    )

    # 2d. Create repository_members owner records matching repositories.owner_user_id.
    op.execute(
        sa.text(
            "INSERT INTO repository_members "
            "(organization_id, repository_id, user_id, role, assigned_by_user_id, created_at, updated_at) "
            "SELECT r.organization_id, r.id, r.owner_user_id, 'owner', NULL, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP "
            "FROM repositories r "
            "WHERE r.organization_id IS NOT NULL "
            "AND r.owner_user_id IS NOT NULL "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM repository_members rm "
            "  WHERE rm.repository_id = r.id AND rm.user_id = r.owner_user_id"
            ")"
        )
    )

    # 3. Backfill reviews.repository_id from pull_requests.repository_id where missing.
    op.execute(
        sa.text(
            "UPDATE reviews "
            "SET repository_id = ("
            "  SELECT pr.repository_id FROM pull_requests pr WHERE pr.id = reviews.pull_request_id"
            ") "
            "WHERE repository_id IS NULL AND pull_request_id IS NOT NULL"
        )
    )

    # 4. Backfill background_jobs.organization_id from repositories.organization_id.
    op.execute(
        sa.text(
            "UPDATE background_jobs "
            "SET organization_id = ("
            "  SELECT r.organization_id FROM repositories r WHERE r.id = background_jobs.repository_id"
            ") "
            "WHERE organization_id IS NULL AND repository_id IS NOT NULL"
        )
    )


def upgrade() -> None:
    """Create multi-tenant RBAC tables, additive columns, constraints, and backfill data."""
    # 1. Additive columns on users
    with op.batch_alter_table("users") as batch_op:
        batch_op.add_column(
            sa.Column(
                "email_verified",
                sa.Boolean(),
                server_default=sa.false(),
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "platform_role",
                sa.String(length=20),
                server_default=sa.text("'user'"),
                nullable=False,
            )
        )
        batch_op.create_index(op.f("ix_users_platform_role"), ["platform_role"], unique=False)
        batch_op.create_check_constraint(
            "ck_users_platform_role",
            "platform_role IN ('super_admin', 'user')",
        )

    # 2. organizations
    op.create_table(
        "organizations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("slug", sa.String(length=100), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default=sa.text("'active'"),
            nullable=False,
        ),
        sa.Column("created_by_user_id", sa.Integer(), nullable=False),
        sa.Column("settings", sa.JSON(), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('active', 'suspended', 'deleted')",
            name="ck_organizations_status",
        ),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("slug"),
    )
    op.create_index(op.f("ix_organizations_slug"), "organizations", ["slug"], unique=True)
    op.create_index(op.f("ix_organizations_status"), "organizations", ["status"], unique=False)
    op.create_index(
        op.f("ix_organizations_created_by_user_id"),
        "organizations",
        ["created_by_user_id"],
        unique=False,
    )

    # 3. organization_members
    op.create_table(
        "organization_members",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column(
            "role",
            sa.String(length=20),
            server_default=sa.text("'member'"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default=sa.text("'active'"),
            nullable=False,
        ),
        sa.Column("joined_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("role IN ('member', 'org_admin')", name="ck_org_members_role"),
        sa.CheckConstraint("status IN ('active', 'suspended')", name="ck_org_members_status"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "user_id", name="uq_org_member"),
    )
    op.create_index(
        op.f("ix_organization_members_organization_id"),
        "organization_members",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_organization_members_user_id"),
        "organization_members",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        "ix_org_members_user_status",
        "organization_members",
        ["user_id", "status"],
        unique=False,
    )

    # 4. github_installations
    op.create_table(
        "github_installations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("installation_id", sa.BigInteger(), nullable=False),
        sa.Column("account_login", sa.String(length=255), nullable=False),
        sa.Column("account_type", sa.String(length=30), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default=sa.text("'active'"),
            nullable=False,
        ),
        sa.Column("permissions", sa.JSON(), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('active', 'suspended', 'deleted')",
            name="ck_github_installations_status",
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("installation_id"),
    )
    op.create_index(
        op.f("ix_github_installations_organization_id"),
        "github_installations",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_github_installations_installation_id"),
        "github_installations",
        ["installation_id"],
        unique=True,
    )
    op.create_index(
        "ix_github_installations_org_status",
        "github_installations",
        ["organization_id", "status"],
        unique=False,
    )

    # 5. Additive columns & composite constraints on repositories
    with op.batch_alter_table("repositories") as batch_op:
        batch_op.alter_column("user_id", existing_type=sa.Integer(), nullable=True)
        batch_op.add_column(sa.Column("organization_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("owner_user_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("github_installation_id", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "is_private",
                sa.Boolean(),
                server_default=sa.false(),
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "status",
                sa.String(length=20),
                server_default=sa.text("'active'"),
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column("settings", sa.JSON(), server_default=sa.text("'{}'"), nullable=False)
        )
        batch_op.add_column(
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            )
        )
        batch_op.create_index(
            op.f("ix_repositories_organization_id"), ["organization_id"], unique=False
        )
        batch_op.create_index(
            op.f("ix_repositories_owner_user_id"), ["owner_user_id"], unique=False
        )
        batch_op.create_index(
            op.f("ix_repositories_github_installation_id"),
            ["github_installation_id"],
            unique=False,
        )
        batch_op.create_index(op.f("ix_repositories_status"), ["status"], unique=False)
        batch_op.create_index(
            "ix_repositories_org_status", ["organization_id", "status"], unique=False
        )
        batch_op.create_unique_constraint("uq_repo_org_id", ["organization_id", "id"])
        batch_op.create_foreign_key(
            "fk_repositories_organization_id",
            "organizations",
            ["organization_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch_op.create_foreign_key(
            "fk_repositories_owner_user_id",
            "users",
            ["owner_user_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch_op.create_foreign_key(
            "fk_repositories_github_installation_id",
            "github_installations",
            ["github_installation_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            "fk_repositories_org_owner",
            "organization_members",
            ["organization_id", "owner_user_id"],
            ["organization_id", "user_id"],
            ondelete="RESTRICT",
        )
        batch_op.create_check_constraint(
            "ck_repositories_status",
            "status IN ('active', 'archived', 'disconnected')",
        )

    # 6. repository_members
    op.create_table(
        "repository_members",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("repository_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("assigned_by_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("role IN ('owner', 'developer', 'viewer')", name="ck_repo_members_role"),
        sa.ForeignKeyConstraint(["assigned_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["organization_id", "repository_id"],
            ["repositories.organization_id", "repositories.id"],
            ondelete="CASCADE",
            name="fk_repo_members_org_repo",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "user_id"],
            ["organization_members.organization_id", "organization_members.user_id"],
            ondelete="CASCADE",
            name="fk_repo_members_org_user",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("repository_id", "user_id", name="uq_repo_member"),
    )
    op.create_index(
        op.f("ix_repository_members_organization_id"),
        "repository_members",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_repository_members_repository_id"),
        "repository_members",
        ["repository_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_repository_members_user_id"),
        "repository_members",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        "uq_repo_single_owner",
        "repository_members",
        ["repository_id"],
        unique=True,
        sqlite_where=sa.text("role = 'owner'"),
        postgresql_where=sa.text("role = 'owner'"),
    )
    op.create_index(
        "ix_repo_members_user_org",
        "repository_members",
        ["user_id", "organization_id"],
        unique=False,
    )
    op.create_index(
        "ix_repo_members_repo_role",
        "repository_members",
        ["repository_id", "role"],
        unique=False,
    )

    # 7. invitations
    op.create_table(
        "invitations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("repository_id", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("invited_github_username", sa.String(length=100), nullable=True),
        sa.Column("invited_github_user_id", sa.BigInteger(), nullable=True),
        sa.Column("invited_email", sa.String(length=255), nullable=True),
        sa.Column("token_hash", sa.String(length=128), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column("invited_by_user_id", sa.Integer(), nullable=True),
        sa.Column("accepted_by_user_id", sa.Integer(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("role IN ('developer', 'viewer')", name="ck_invitations_role"),
        sa.CheckConstraint(
            "status IN ('pending', 'accepted', 'cancelled', 'expired')",
            name="ck_invitations_status",
        ),
        sa.CheckConstraint(
            "invited_github_username IS NOT NULL OR invited_email IS NOT NULL",
            name="ck_invitations_target_present",
        ),
        sa.ForeignKeyConstraint(["accepted_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["invited_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["organization_id", "repository_id"],
            ["repositories.organization_id", "repositories.id"],
            ondelete="CASCADE",
            name="fk_invitations_org_repo",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index(op.f("ix_invitations_organization_id"), "invitations", ["organization_id"], unique=False)
    op.create_index(op.f("ix_invitations_repository_id"), "invitations", ["repository_id"], unique=False)
    op.create_index(
        op.f("ix_invitations_invited_github_user_id"),
        "invitations",
        ["invited_github_user_id"],
        unique=False,
    )
    op.create_index(op.f("ix_invitations_token_hash"), "invitations", ["token_hash"], unique=True)
    op.create_index(op.f("ix_invitations_status"), "invitations", ["status"], unique=False)
    op.create_index(op.f("ix_invitations_expires_at"), "invitations", ["expires_at"], unique=False)
    op.create_index(
        "uq_pending_invite_github",
        "invitations",
        ["repository_id", sa.text("lower(invited_github_username)")],
        unique=True,
        sqlite_where=sa.text("status = 'pending' AND invited_github_username IS NOT NULL"),
        postgresql_where=sa.text("status = 'pending' AND invited_github_username IS NOT NULL"),
    )
    op.create_index(
        "uq_pending_invite_email",
        "invitations",
        ["repository_id", sa.text("lower(invited_email)")],
        unique=True,
        sqlite_where=sa.text("status = 'pending' AND invited_email IS NOT NULL"),
        postgresql_where=sa.text("status = 'pending' AND invited_email IS NOT NULL"),
    )

    # 8. audit_logs
    op.create_table(
        "audit_logs",
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("actor_user_id", sa.Integer(), nullable=True),
        sa.Column("organization_id", sa.Integer(), nullable=True),
        sa.Column("repository_id", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(length=100), nullable=False),
        sa.Column("target_type", sa.String(length=50), nullable=False),
        sa.Column("target_id", sa.String(length=100), nullable=False),
        sa.Column("metadata", sa.JSON(), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("ip_address", sa.String(length=64), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["repository_id"], ["repositories.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_audit_logs_actor_user_id"), "audit_logs", ["actor_user_id"], unique=False)
    op.create_index(op.f("ix_audit_logs_organization_id"), "audit_logs", ["organization_id"], unique=False)
    op.create_index(op.f("ix_audit_logs_repository_id"), "audit_logs", ["repository_id"], unique=False)
    op.create_index(op.f("ix_audit_logs_action"), "audit_logs", ["action"], unique=False)
    op.create_index(op.f("ix_audit_logs_created_at"), "audit_logs", ["created_at"], unique=False)
    op.create_index("ix_audit_logs_org_created", "audit_logs", ["organization_id", "created_at"], unique=False)
    op.create_index("ix_audit_logs_repo_created", "audit_logs", ["repository_id", "created_at"], unique=False)
    op.create_index("ix_audit_logs_actor_created", "audit_logs", ["actor_user_id", "created_at"], unique=False)

    # 9. Additive columns/indexes on background_jobs and code_chunks
    with op.batch_alter_table("background_jobs") as batch_op:
        batch_op.add_column(sa.Column("organization_id", sa.Integer(), nullable=True))
        batch_op.create_index(
            op.f("ix_background_jobs_organization_id"), ["organization_id"], unique=False
        )
        batch_op.create_index(
            "ix_background_jobs_org_repo_status",
            ["organization_id", "repository_id", "status"],
            unique=False,
        )
        batch_op.create_foreign_key(
            "fk_background_jobs_organization_id",
            "organizations",
            ["organization_id"],
            ["id"],
            ondelete="CASCADE",
        )

    op.create_index(
        "ix_code_chunks_repo_id_commit",
        "code_chunks",
        ["repository_id", "commit_sha"],
        unique=False,
    )
    op.create_index(
        "ix_code_chunks_repo_id_commit_file",
        "code_chunks",
        ["repository_id", "commit_sha", "file_path"],
        unique=False,
    )

    # 10. Deterministic legacy backfill
    _backfill_multitenant_data()


def downgrade() -> None:
    """Revert multi-tenant RBAC tables, constraints, indexes, and additive columns."""
    op.drop_index("ix_code_chunks_repo_id_commit_file", table_name="code_chunks")
    op.drop_index("ix_code_chunks_repo_id_commit", table_name="code_chunks")

    with op.batch_alter_table("background_jobs") as batch_op:
        batch_op.drop_constraint("fk_background_jobs_organization_id", type_="foreignkey")
        batch_op.drop_index("ix_background_jobs_org_repo_status")
        batch_op.drop_index(op.f("ix_background_jobs_organization_id"))
        batch_op.drop_column("organization_id")

    op.drop_index("ix_audit_logs_actor_created", table_name="audit_logs")
    op.drop_index("ix_audit_logs_repo_created", table_name="audit_logs")
    op.drop_index("ix_audit_logs_org_created", table_name="audit_logs")
    op.drop_index(op.f("ix_audit_logs_created_at"), table_name="audit_logs")
    op.drop_index(op.f("ix_audit_logs_action"), table_name="audit_logs")
    op.drop_index(op.f("ix_audit_logs_repository_id"), table_name="audit_logs")
    op.drop_index(op.f("ix_audit_logs_organization_id"), table_name="audit_logs")
    op.drop_index(op.f("ix_audit_logs_actor_user_id"), table_name="audit_logs")
    op.drop_table("audit_logs")

    op.drop_index("uq_pending_invite_email", table_name="invitations")
    op.drop_index("uq_pending_invite_github", table_name="invitations")
    op.drop_index(op.f("ix_invitations_expires_at"), table_name="invitations")
    op.drop_index(op.f("ix_invitations_status"), table_name="invitations")
    op.drop_index(op.f("ix_invitations_token_hash"), table_name="invitations")
    op.drop_index(op.f("ix_invitations_invited_github_user_id"), table_name="invitations")
    op.drop_index(op.f("ix_invitations_repository_id"), table_name="invitations")
    op.drop_index(op.f("ix_invitations_organization_id"), table_name="invitations")
    op.drop_table("invitations")

    op.drop_index("ix_repo_members_repo_role", table_name="repository_members")
    op.drop_index("ix_repo_members_user_org", table_name="repository_members")
    op.drop_index("uq_repo_single_owner", table_name="repository_members")
    op.drop_index(op.f("ix_repository_members_user_id"), table_name="repository_members")
    op.drop_index(op.f("ix_repository_members_repository_id"), table_name="repository_members")
    op.drop_index(op.f("ix_repository_members_organization_id"), table_name="repository_members")
    op.drop_table("repository_members")

    with op.batch_alter_table("repositories") as batch_op:
        batch_op.drop_constraint("ck_repositories_status", type_="check")
        batch_op.drop_constraint("fk_repositories_org_owner", type_="foreignkey")
        batch_op.drop_constraint("fk_repositories_github_installation_id", type_="foreignkey")
        batch_op.drop_constraint("fk_repositories_owner_user_id", type_="foreignkey")
        batch_op.drop_constraint("fk_repositories_organization_id", type_="foreignkey")
        batch_op.drop_constraint("uq_repo_org_id", type_="unique")
        batch_op.drop_index("ix_repositories_org_status")
        batch_op.drop_index(op.f("ix_repositories_status"))
        batch_op.drop_index(op.f("ix_repositories_github_installation_id"))
        batch_op.drop_index(op.f("ix_repositories_owner_user_id"))
        batch_op.drop_index(op.f("ix_repositories_organization_id"))
        batch_op.drop_column("updated_at")
        batch_op.drop_column("settings")
        batch_op.drop_column("status")
        batch_op.drop_column("is_private")
        batch_op.drop_column("github_installation_id")
        batch_op.drop_column("owner_user_id")
        batch_op.drop_column("organization_id")

    op.drop_index("ix_github_installations_org_status", table_name="github_installations")
    op.drop_index(op.f("ix_github_installations_installation_id"), table_name="github_installations")
    op.drop_index(op.f("ix_github_installations_organization_id"), table_name="github_installations")
    op.drop_table("github_installations")

    op.drop_index("ix_org_members_user_status", table_name="organization_members")
    op.drop_index(op.f("ix_organization_members_user_id"), table_name="organization_members")
    op.drop_index(op.f("ix_organization_members_organization_id"), table_name="organization_members")
    op.drop_table("organization_members")

    op.drop_index(op.f("ix_organizations_created_by_user_id"), table_name="organizations")
    op.drop_index(op.f("ix_organizations_status"), table_name="organizations")
    op.drop_index(op.f("ix_organizations_slug"), table_name="organizations")
    op.drop_table("organizations")

    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_constraint("ck_users_platform_role", type_="check")
        batch_op.drop_index(op.f("ix_users_platform_role"))
        batch_op.drop_column("platform_role")
        batch_op.drop_column("email_verified")
