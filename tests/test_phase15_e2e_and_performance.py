import time

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.dependencies import get_current_user, get_user_github_token
from app.config import settings
from app.database.base import Base
from app.database.session import get_db
from app.main import app
from app.models import (
    CodeChunk,
    Finding,
    PullRequest,
    Repository,
    RepositoryMember,
    Review,
    User,
)
from app.services.github_service import github_services


def _setup_e2e_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    def _override_get_db():
        db = session_local()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    return engine, session_local


def test_e2e_multi_org_multi_repo_rbac_isolation_and_transfer(monkeypatch):
    engine, session_local = _setup_e2e_db()
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    monkeypatch.setattr(
        github_services,
        "get_repo_detail",
        lambda owner, repo_name: {
            "github_repo_id": abs(hash(f"{owner}/{repo_name}")) % 1_000_000 + 1000,
            "name": repo_name,
            "full_name": f"{owner}/{repo_name}",
            "url": f"https://github.com/{owner}/{repo_name}",
            "private": True,
        },
    )

    try:
        with session_local() as db:
            sa = User(github_user_id=1, username="sa", role="admin", platform_role="super_admin")
            alice = User(github_user_id=101, username="alice", email="alice@org-a.test", email_verified=True)
            bob = User(github_user_id=102, username="bob", email="bob@org-a.test", email_verified=True)
            dana = User(github_user_id=103, username="dana", email="dana@org-a.test", email_verified=True)
            charlie = User(github_user_id=201, username="charlie", email="charlie@org-b.test", email_verified=True)
            db.add_all([sa, alice, bob, dana, charlie])
            db.commit()

        active_user = {"user": sa}
        app.dependency_overrides[get_current_user] = lambda: active_user["user"]
        app.dependency_overrides[get_user_github_token] = lambda: "gho_mock_token"

        with TestClient(app) as client:
            # 1. Super Admin creates Org A and Org B
            org_a = client.post("/admin/organizations", json={"name": "Org A", "slug": "org-a"})
            org_b = client.post("/admin/organizations", json={"name": "Org B", "slug": "org-b"})
            assert org_a.status_code == 201 and org_b.status_code == 201
            org_a_id = org_a.json()["id"]
            org_b_id = org_b.json()["id"]

            # 2. Super Admin connects Repo A1 (owner: alice), Repo A2 (owner: bob), Repo B1 (owner: charlie)
            r_a1 = client.post(
                f"/admin/organizations/{org_a_id}/repositories",
                json={"owner": "orga", "repo_name": "repo-a1", "initial_owner_github_username": "alice"},
            )
            r_a2 = client.post(
                f"/admin/organizations/{org_a_id}/repositories",
                json={"owner": "orga", "repo_name": "repo-a2", "initial_owner_github_username": "bob"},
            )
            r_b1 = client.post(
                f"/admin/organizations/{org_b_id}/repositories",
                json={"owner": "orgb", "repo_name": "repo-b1", "initial_owner_github_username": "charlie"},
            )
            assert r_a1.status_code == 201 and r_a2.status_code == 201 and r_b1.status_code == 201
            repo_a1_id = r_a1.json()["id"]
            repo_a2_id = r_a2.json()["id"]
            repo_b1_id = r_b1.json()["id"]

            # 3. Alice (Repo A1 Owner) invites Bob (developer) and Dana (viewer)
            active_user["user"] = alice
            inv_bob = client.post(
                f"/repositories/{repo_a1_id}/members/invitations",
                json={"role": "developer", "github_username": "bob"},
            )
            inv_dana = client.post(
                f"/repositories/{repo_a1_id}/members/invitations",
                json={"role": "viewer", "github_username": "dana"},
            )
            assert inv_bob.status_code == 201 and inv_dana.status_code == 201
            bob_token = inv_bob.json()["invitation_url"].split("token=")[-1]
            dana_token = inv_dana.json()["invitation_url"].split("token=")[-1]

            # Charlie cannot steal Bob's invitation
            active_user["user"] = charlie
            assert client.post(f"/invitations/{bob_token}/accept").status_code == 403

            # Bob & Dana accept invitations
            active_user["user"] = bob
            assert client.post(f"/invitations/{bob_token}/accept").status_code == 200
            active_user["user"] = dana
            assert client.post(f"/invitations/{dana_token}/accept").status_code == 200

            # Token cannot be reused
            assert client.post(f"/invitations/{dana_token}/accept").status_code == 409

            # Seed PR, Review, Finding, and CodeChunk inside Repo A1 for data isolation checks
            with session_local() as db:
                pr = PullRequest(
                    repository_id=repo_a1_id,
                    number=7,
                    title="Secure PR",
                    state="open",
                    base_branch="main",
                    head_branch="feat",
                    head_sha="sha7",
                    html_url="https://github.com/orga/repo-a1/pull/7",
                )
                db.add(pr)
                db.flush()
                rev = Review(
                    pull_request_id=pr.id,
                    repository_id=repo_a1_id,
                    review_type="pull_request",
                    branch="feat",
                    head_sha="sha7",
                    status="completed",
                    overall_risk="low",
                )
                db.add(rev)
                db.flush()
                db.add(
                    Finding(
                        review_id=rev.id,
                        source="agent",
                        tool="security",
                        file_path="main.py",
                        line=3,
                        severity="low",
                        category="style",
                        title="Minor note",
                        description="Detail",
                        recommendation="Fix",
                        confidence=0.9,
                    )
                )
                db.add(
                    CodeChunk(
                        repository_id=repo_a1_id,
                        repository_name="orga/repo-a1",
                        branch="main",
                        commit_sha="sha7",
                        file_path="main.py",
                        language="Python",
                        start_line=1,
                        end_line=5,
                        content_hash="h7",
                        content="SECRET_A1 = 'alpha'",
                        embedding=[0.2, 0.4, 0.6],
                        embedding_model="local-hash-128",
                    )
                )
                db.commit()
                rev_id = rev.id

            # 4. Cross-tenant & Role Isolation Matrix
            # Charlie (Org B only) is completely blocked from Org A, Repo A1, History, RAG search
            active_user["user"] = charlie
            assert client.get(f"/organizations/{org_a_id}").status_code in (403, 404)
            assert client.get(f"/repositories/{repo_a1_id}").status_code in (403, 404)
            assert client.get(f"/history/reviews/{rev_id}").status_code in (403, 404)
            assert client.post(
                "/intelligence/rag/search",
                json={
                    "repository_id": repo_a1_id,
                    "commit_sha": "sha7",
                    "query": "alpha",
                },
            ).status_code in (403, 404)
            assert client.get("/admin/users").status_code == 403

            # Dana (Viewer on A1): can read history/repo, CANNOT run reviews, mutate settings, or read A2
            active_user["user"] = dana
            assert client.get(f"/repositories/{repo_a1_id}").status_code == 200
            assert client.get(f"/repositories/{repo_a2_id}").status_code in (403, 404)
            assert client.get(f"/history/reviews/{rev_id}").status_code == 200
            assert client.post(
                "/review/analyze",
                json={"repository_id": repo_a1_id, "code": "x=1", "file_path": "a.py", "language": "python"},
            ).status_code == 403
            assert client.patch(
                f"/repositories/{repo_a1_id}/settings",
                json={"memory_enabled": False},
            ).status_code == 403
            assert client.get(f"/repositories/{repo_a1_id}/audit-logs").status_code == 403

            # Bob (Developer on A1, Owner on A2): can update settings on A2, CANNOT update settings/transfer on A1
            active_user["user"] = bob
            assert client.patch(
                f"/repositories/{repo_a2_id}/settings",
                json={"memory_enabled": False},
            ).status_code == 200
            assert client.patch(
                f"/repositories/{repo_a1_id}/settings",
                json={"memory_enabled": False},
            ).status_code == 403
            assert client.post(
                "/review/analyze",
                json={"repository_id": repo_a1_id, "code": "x = 1", "file_path": "a.py", "language": "python"},
            ).status_code == 200

            # 5. Atomic Ownership Transfer on Repo A1 (Alice -> Bob)
            active_user["user"] = alice
            transfer = client.post(
                f"/repositories/{repo_a1_id}/transfer-ownership",
                json={"new_owner_user_id": bob.id, "previous_owner_new_role": "developer"},
            )
            assert transfer.status_code == 200
            assert transfer.json()["new_owner_user_id"] == bob.id

            # Verify DB invariant: strictly one owner on Repo A1
            with session_local() as db:
                owners = db.query(RepositoryMember).filter_by(repository_id=repo_a1_id, role="owner").all()
                assert len(owners) == 1
                assert owners[0].user_id == bob.id

            # Alice immediately lost owner rights (403 on settings & second transfer); Bob immediately gained them
            assert client.patch(
                f"/repositories/{repo_a1_id}/settings",
                json={"memory_enabled": False},
            ).status_code == 403
            assert client.post(
                f"/repositories/{repo_a1_id}/transfer-ownership",
                json={"new_owner_user_id": dana.id, "previous_owner_new_role": "viewer"},
            ).status_code == 403

            active_user["user"] = bob
            assert client.patch(
                f"/repositories/{repo_a1_id}/settings",
                json={"memory_enabled": False},
            ).status_code == 200
            assert client.get(f"/repositories/{repo_a1_id}/audit-logs").status_code == 200

            # Charlie's Repo B1 remains completely untouched
            active_user["user"] = charlie
            assert client.get(f"/repositories/{repo_b1_id}").status_code == 200
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_scalability_query_budget_and_pagination_performance(monkeypatch):
    engine, session_local = _setup_e2e_db()
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)

    try:
        with session_local() as db:
            sa = User(github_user_id=1, username="scale_sa", role="admin", platform_role="super_admin")
            dev = User(github_user_id=2, username="scale_dev", role="developer", platform_role="user")
            db.add_all([sa, dev])
            db.flush()

            from app.models import Organization, OrganizationMember

            orgs = [
                Organization(
                    name=f"Scale Org {i}",
                    slug=f"scale-org-{i}",
                    status="active",
                    created_by_user_id=sa.id,
                )
                for i in range(25)
            ]
            db.add_all(orgs)
            db.flush()

            db.add_all([
                OrganizationMember(organization_id=o.id, user_id=dev.id, role="member")
                for o in orgs
            ])
            repos = [
                Repository(
                    organization_id=orgs[i % len(orgs)].id,
                    owner_user_id=dev.id,
                    github_repo_id=50000 + i,
                    name=f"repo-{i}",
                    full_name=f"scale/repo-{i}",
                    html_url=f"https://github.com/scale/repo-{i}",
                    status="active",
                )
                for i in range(100)
            ]
            db.add_all(repos)
            db.flush()

            db.add_all([
                RepositoryMember(
                    organization_id=r.organization_id,
                    repository_id=r.id,
                    user_id=dev.id,
                    role="owner",
                )
                for r in repos
            ])
            db.commit()

        query_count = 0

        @event.listens_for(engine, "before_cursor_execute")
        def _count_queries(_conn, _cursor, _stmt, _params, _context, _executemany):
            nonlocal query_count
            query_count += 1

        app.dependency_overrides[get_current_user] = lambda: dev
        with TestClient(app) as client:
            t0 = time.perf_counter()
            query_count = 0
            r_repos = client.get("/repositories", params={"limit": 20, "offset": 0})
            elapsed = time.perf_counter() - t0
            assert r_repos.status_code == 200
            assert r_repos.json()["total"] == 100
            assert len(r_repos.json()["items"]) == 20
            # Bounded query count even with 100 repos across 25 orgs (no N+1)
            assert query_count <= 8, f"Too many queries for paginated repositories: {query_count}"
            assert elapsed < 1.0

            t1 = time.perf_counter()
            query_count = 0
            r_perms = client.get("/me/permissions")
            elapsed_perms = time.perf_counter() - t1
            assert r_perms.status_code == 200
            assert len(r_perms.json()["repositories"]) == 100
            assert query_count <= 6, f"Too many queries for /me/permissions: {query_count}"
            assert elapsed_perms < 1.0
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
