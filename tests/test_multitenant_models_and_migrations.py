from datetime import UTC, datetime, timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.database.base import Base
from app.models import (
    AuditLog,
    BackgroundJob,
    GitHubInstallation,
    Invitation,
    Organization,
    OrganizationMember,
    PullRequest,
    Repository,
    RepositoryMember,
    Review,
    User,
)


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fks(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    session = session_local()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)


def _seed_org_and_users(db):
    super_admin = User(
        github_user_id=1,
        username="root_admin",
        role="admin",
        platform_role="super_admin",
    )
    alice = User(github_user_id=101, username="alice", platform_role="user")
    bob = User(github_user_id=202, username="bob", platform_role="user")
    charlie = User(github_user_id=303, username="charlie", platform_role="user")
    db.add_all([super_admin, alice, bob, charlie])
    db.flush()

    org_a = Organization(
        name="Org A",
        slug="org-a",
        created_by_user_id=super_admin.id,
    )
    org_b = Organization(
        name="Org B",
        slug="org-b",
        created_by_user_id=super_admin.id,
    )
    db.add_all([org_a, org_b])
    db.flush()

    db.add_all([
        OrganizationMember(organization_id=org_a.id, user_id=alice.id, role="member"),
        OrganizationMember(organization_id=org_a.id, user_id=bob.id, role="member"),
        OrganizationMember(organization_id=org_b.id, user_id=charlie.id, role="member"),
    ])
    db.commit()
    return super_admin, alice, bob, charlie, org_a, org_b


def test_multitenant_tables_registered_in_metadata():
    expected = {
        "organizations",
        "organization_members",
        "github_installations",
        "repository_members",
        "invitations",
        "audit_logs",
    }
    assert expected.issubset(set(Base.metadata.tables.keys()))


def test_repository_single_owner_and_cross_org_constraints(db_session):
    _sa, alice, bob, charlie, org_a, org_b = _seed_org_and_users(db_session)

    # Owner must belong to the same organization (charlie is in org_b, not org_a).
    bad_repo = Repository(
        organization_id=org_a.id,
        owner_user_id=charlie.id,
        github_repo_id=1001,
        name="repo-a1",
        full_name="org-a/repo-a1",
        html_url="https://github.com/org-a/repo-a1",
    )
    db_session.add(bad_repo)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Valid repo in org_a owned by alice
    repo_a1 = Repository(
        organization_id=org_a.id,
        owner_user_id=alice.id,
        github_repo_id=1001,
        name="repo-a1",
        full_name="org-a/repo-a1",
        html_url="https://github.com/org-a/repo-a1",
    )
    db_session.add(repo_a1)
    db_session.flush()

    owner_member = RepositoryMember(
        organization_id=org_a.id,
        repository_id=repo_a1.id,
        user_id=alice.id,
        role="owner",
    )
    dev_member = RepositoryMember(
        organization_id=org_a.id,
        repository_id=repo_a1.id,
        user_id=bob.id,
        role="developer",
    )
    db_session.add_all([owner_member, dev_member])
    db_session.commit()

    # Second owner on the same repository violates uq_repo_single_owner.
    db_session.add(
        OrganizationMember(organization_id=org_a.id, user_id=charlie.id, role="member")
    )
    db_session.flush()
    db_session.add(
        RepositoryMember(
            organization_id=org_a.id,
            repository_id=repo_a1.id,
            user_id=charlie.id,
            role="owner",
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Duplicate repository membership violates uq_repo_member.
    db_session.add(
        RepositoryMember(
            organization_id=org_a.id,
            repository_id=repo_a1.id,
            user_id=bob.id,
            role="viewer",
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Cross-organization repository_members insert violates composite FK.
    db_session.add(
        RepositoryMember(
            organization_id=org_b.id,
            repository_id=repo_a1.id,
            user_id=charlie.id,
            role="viewer",
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Cannot delete active repository owner due to ON DELETE RESTRICT.
    db_session.delete(alice)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_invitation_and_audit_log_constraints(db_session):
    _sa, alice, _bob, _charlie, org_a, _org_b = _seed_org_and_users(db_session)

    inst = GitHubInstallation(
        organization_id=org_a.id,
        installation_id=777001,
        account_login="org-a",
        account_type="Organization",
    )
    db_session.add(inst)
    db_session.flush()

    repo = Repository(
        organization_id=org_a.id,
        owner_user_id=alice.id,
        github_installation_id=inst.id,
        github_repo_id=2002,
        name="api",
        full_name="org-a/api",
        html_url="https://github.com/org-a/api",
    )
    db_session.add(repo)
    db_session.commit()

    # Inviting as 'owner' is forbidden by ck_invitations_role.
    db_session.add(
        Invitation(
            organization_id=org_a.id,
            repository_id=repo.id,
            role="owner",
            invited_github_username="new_dev",
            token_hash="hash-owner-invalid",
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Valid pending GitHub invitation
    inv1 = Invitation(
        organization_id=org_a.id,
        repository_id=repo.id,
        role="developer",
        invited_github_username="New_Dev",
        token_hash="hash-valid-1",
        invited_by_user_id=alice.id,
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )
    db_session.add(inv1)
    db_session.commit()

    # Case-insensitive duplicate pending invite for same username + repo is rejected.
    db_session.add(
        Invitation(
            organization_id=org_a.id,
            repository_id=repo.id,
            role="viewer",
            invited_github_username="new_dev",
            token_hash="hash-dup-1",
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # After cancelling inv1, a new pending invite for the same username succeeds.
    inv1.status = "cancelled"
    db_session.flush()
    db_session.add(
        Invitation(
            organization_id=org_a.id,
            repository_id=repo.id,
            role="viewer",
            invited_github_username="new_dev",
            token_hash="hash-valid-2",
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
    )
    db_session.add(
        AuditLog(
            actor_user_id=alice.id,
            organization_id=org_a.id,
            repository_id=repo.id,
            action="invitation.created",
            target_type="invitation",
            target_id="2",
            metadata_json={"role": "viewer"},
        )
    )
    db_session.commit()
    assert db_session.query(AuditLog).count() == 1


def test_migration_backfill_preserves_legacy_data_without_privilege_escalation():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    with session_local() as db:
        admin = User(github_user_id=1, username="boss", role="admin")
        dev = User(github_user_id=2, username="dev1", role="developer")
        viewer = User(github_user_id=3, username="view1", role="viewer")
        db.add_all([admin, dev, viewer])
        db.flush()

        # Legacy repositories without organization_id or owner_user_id
        repo_dev = Repository(
            user_id=dev.id,
            github_repo_id=8801,
            name="service",
            full_name="dev1/service",
            html_url="https://github.com/dev1/service",
        )
        db.add(repo_dev)
        db.flush()

        pr = PullRequest(
            repository_id=repo_dev.id,
            number=10,
            title="Legacy PR",
            state="open",
            base_branch="main",
            head_branch="feat",
            head_sha="sha123",
            html_url="https://github.com/dev1/service/pull/10",
        )
        db.add(pr)
        db.flush()

        # Legacy review missing repository_id
        review = Review(
            pull_request_id=pr.id,
            repository_id=None,
            review_type="pull_request",
            head_sha="sha123",
            status="completed",
            overall_risk="low",
        )
        db.add(review)
        db.add(
            BackgroundJob(
                task_id="legacy-job-1",
                task_type="pull_request_review",
                user_id=dev.id,
                repository_id=repo_dev.id,
                organization_id=None,
                status="SUCCESS",
                payload={},
            )
        )
        db.commit()

    mig_path = (
        Path(__file__).resolve().parent.parent
        / "migrations"
        / "versions"
        / "8b4d6f1a2c50_add_multitenant_rbac_tables_and_backfill.py"
    )
    spec = spec_from_file_location("mig_8b4d", mig_path)
    assert spec is not None and spec.loader is not None
    mig_mod = module_from_spec(spec)
    spec.loader.exec_module(mig_mod)

    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mig_mod._backfill_multitenant_data()
            # Run twice to verify idempotency
            mig_mod._backfill_multitenant_data()

    with session_local() as db:
        refreshed_admin = db.get(User, admin.id)
        refreshed_dev = db.get(User, dev.id)
        refreshed_viewer = db.get(User, viewer.id)
        assert refreshed_admin.platform_role == "super_admin"
        assert refreshed_dev.platform_role == "user"
        assert refreshed_viewer.platform_role == "user"

        orgs = db.query(Organization).all()
        assert len(orgs) == 1
        assert orgs[0].slug == f"workspace-{dev.id}"

        refreshed_repo = db.get(Repository, repo_dev.id)
        assert refreshed_repo.organization_id == orgs[0].id
        assert refreshed_repo.owner_user_id == dev.id

        rm = db.query(RepositoryMember).filter_by(repository_id=repo_dev.id).one()
        assert rm.user_id == dev.id
        assert rm.role == "owner"
        assert rm.organization_id == orgs[0].id

        # Viewer did not get added to dev's workspace or repository
        assert db.query(OrganizationMember).filter_by(user_id=viewer.id).count() == 0
        assert db.query(RepositoryMember).filter_by(user_id=viewer.id).count() == 0

        # Review.repository_id & BackgroundJob.organization_id backfilled
        refreshed_review = db.execute(text("SELECT repository_id FROM reviews")).scalar_one()
        assert refreshed_review == repo_dev.id
        refreshed_job_org = db.execute(
            text("SELECT organization_id FROM background_jobs")
        ).scalar_one()
        assert refreshed_job_org == orgs[0].id
