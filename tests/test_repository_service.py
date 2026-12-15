import pytest
from github.GithubException import GithubException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.database.base import Base
from app.models import Repository, User
from app.services.github_service import github_services
from app.services.repository_service import RepositoryService


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fks(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    session_local = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    session = session_local()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)


def test_register_user_creates_and_deduplicates_user(db_session, monkeypatch):
    service = RepositoryService()
    monkeypatch.setattr(
        github_services,
        "get_authenticated_user",
        lambda: {"github_user_id": 424242, "username": "octocat"},
    )

    first = service.register_user(db_session)
    assert first.id is not None
    assert first.github_user_id == 424242
    assert first.username == "octocat"

    # Second call with updated username updates the existing user instead of duplicating.
    monkeypatch.setattr(
        github_services,
        "get_authenticated_user",
        lambda: {"github_user_id": 424242, "username": "octocat-renamed"},
    )
    second = service.register_user(db_session)

    assert second.id == first.id
    assert second.username == "octocat-renamed"
    assert db_session.query(User).count() == 1


def test_register_repository_creates_updates_and_deduplicates(db_session, monkeypatch):
    service = RepositoryService()
    monkeypatch.setattr(
        github_services,
        "get_authenticated_user",
        lambda: {"github_user_id": 1001, "username": "alice"},
    )
    monkeypatch.setattr(
        github_services,
        "get_repo_detail",
        lambda owner, repo_name: {
            "github_repo_id": 9001,
            "name": repo_name,
            "full_name": f"{owner}/{repo_name}",
            "description": "Demo repo",
            "language": "Python",
            "private": False,
            "default_branch": "main",
            "stars": 10,
            "url": f"https://github.com/{owner}/{repo_name}",
        },
    )

    repo = service.register_repository(db_session, owner="alice", repo_name="codesentinel")
    assert repo.id is not None
    assert repo.github_repo_id == 9001
    assert repo.full_name == "alice/codesentinel"
    assert repo.html_url == "https://github.com/alice/codesentinel"

    # Re-registering with updated metadata (e.g., renamed repo with same github_repo_id)
    # updates the existing row instead of creating a duplicate.
    monkeypatch.setattr(
        github_services,
        "get_repo_detail",
        lambda owner, repo_name: {
            "github_repo_id": 9001,
            "name": "codesentinel-v2",
            "full_name": "alice/codesentinel-v2",
            "description": "Renamed repo",
            "language": "Python",
            "private": False,
            "default_branch": "main",
            "stars": 12,
            "url": "https://github.com/alice/codesentinel-v2",
        },
    )
    updated = service.register_repository(db_session, owner="alice", repo_name="codesentinel")

    assert updated.id == repo.id
    assert updated.name == "codesentinel-v2"
    assert updated.full_name == "alice/codesentinel-v2"
    assert updated.html_url == "https://github.com/alice/codesentinel-v2"
    assert db_session.query(Repository).count() == 1


def test_register_repository_missing_on_github_raises_lookup_error(db_session, monkeypatch):
    service = RepositoryService()
    monkeypatch.setattr(
        github_services,
        "get_authenticated_user",
        lambda: {"github_user_id": 1001, "username": "alice"},
    )

    def _raise_404(owner, repo_name):
        raise GithubException(status=404, data={"message": "Not Found"}, headers={})

    monkeypatch.setattr(github_services, "get_repo_detail", _raise_404)

    with pytest.raises(LookupError, match="alice/missing"):
        service.register_repository(db_session, owner="alice", repo_name="missing")

    assert db_session.query(Repository).count() == 0


def test_register_repository_rolls_back_on_commit_error(db_session, monkeypatch):
    service = RepositoryService()
    monkeypatch.setattr(
        github_services,
        "get_authenticated_user",
        lambda: {"github_user_id": 1001, "username": "alice"},
    )
    monkeypatch.setattr(
        github_services,
        "get_repo_detail",
        lambda owner, repo_name: {
            "github_repo_id": 9002,
            "name": repo_name,
            "full_name": f"{owner}/{repo_name}",
            "url": f"https://github.com/{owner}/{repo_name}",
        },
    )

    user = service.register_user(db_session)
    rolled_back = {"called": False}
    original_rollback = db_session.rollback

    def _track_rollback():
        rolled_back["called"] = True
        original_rollback()

    def _fail_commit():
        raise RuntimeError("simulated db failure")

    monkeypatch.setattr(db_session, "rollback", _track_rollback)
    monkeypatch.setattr(db_session, "commit", _fail_commit)

    with pytest.raises(RuntimeError, match="simulated db failure"):
        service.register_repository(db_session, owner="alice", repo_name="demo", user=user)

    assert rolled_back["called"] is True
