from app.services.github_service import github_services
from app.services.repository_context_service import RepositoryContextService


def test_build_context_extracts_symbols_dependencies_frameworks_and_entrypoints():
    service = RepositoryContextService()

    files = [
        {
            "file_path": "app/main.py",
            "language": "Python",
            "content": (
                "from fastapi import FastAPI\n"
                "from app.services.user_service import get_user\n\n"
                "app = FastAPI()\n\n"
                "@app.get('/users/{user_id}')\n"
                "def read_user(user_id: int):\n"
                "    return get_user(user_id)\n"
            ),
        },
        {
            "file_path": "app/services/user_service.py",
            "language": "Python",
            "content": (
                "from sqlalchemy.orm import Session\n"
                "from app.models.user import User\n\n"
                "class UserService:\n"
                "    def fetch(self, db: Session, user_id: int) -> User | None:\n"
                "        return db.get(User, user_id)\n\n"
                "def get_user(user_id: int) -> dict:\n"
                "    return {'id': user_id}\n"
            ),
        },
        {
            "file_path": "app/models/user.py",
            "language": "Python",
            "content": (
                "from sqlalchemy.orm import DeclarativeBase\n\n"
                "class Base(DeclarativeBase):\n"
                "    pass\n\n"
                "class User(Base):\n"
                "    pass\n"
            ),
        },
        {
            "file_path": "frontend/src/api/client.ts",
            "language": "TypeScript",
            "content": (
                "import axios from 'axios';\n"
                "export async function fetchUsers(limit: number) {\n"
                "  return axios.get('/users');\n"
                "}\n"
            ),
        },
        {
            "file_path": "frontend/src/pages/UsersPage.tsx",
            "language": "TypeScript",
            "content": (
                "import { fetchUsers } from '@/api/client';\n"
                "export function UsersPage() {\n"
                "  return null;\n"
                "}\n"
            ),
        },
    ]

    manifests = [
        {
            "file_path": "frontend/package.json",
            "language": "Config",
            "content": '{"dependencies": {"react": "^18.3.1", "axios": "^1.7.0"}}',
        }
    ]

    ctx = service.build_context_from_files(
        repository="octocat/demo",
        branch="main",
        commit_sha="abcdef1234567",
        files=files,
        manifests=manifests,
    )

    assert ctx.languages == {"Python": 3, "TypeScript": 2}
    assert {"FastAPI", "SQLAlchemy", "React", "Axios"}.issubset(set(ctx.frameworks))
    assert "app/main.py" in ctx.entry_points
    assert "app/models/user.py" in ctx.components["models"]

    # Internal Python & TypeScript @/ dependency resolution.
    assert "app/services/user_service.py" in ctx.dependency_graph.edges["app/main.py"]
    assert "app/models/user.py" in ctx.dependency_graph.edges["app/services/user_service.py"]
    assert "frontend/src/api/client.ts" in ctx.dependency_graph.edges["frontend/src/pages/UsersPage.tsx"]
    assert "app/main.py" in ctx.dependency_graph.reverse_edges["app/services/user_service.py"]

    # BFS related files traversal.
    related = service.get_related_files(ctx, ["app/services/user_service.py"], depth=1)
    assert set(related) == {"app/models/user.py", "app/main.py"}

    # Symbol definition & reference lookup.
    defs = service.find_symbol_definitions(ctx, "UserService")
    assert len(defs) == 1
    assert defs[0]["kind"] == "class"
    assert "fetch" in defs[0]["methods"]

    refs = service.find_symbol_references(ctx, "get_user")
    assert any(r["kind"] == "call" and r["file_path"] == "app/main.py" for r in refs)
    assert any(r["kind"] == "import" and r["file_path"] == "app/main.py" for r in refs)

    compact = service.get_compact_prompt_context(ctx, focus_files=["app/main.py"], max_chars=500)
    assert len(compact) <= 500
    assert "octocat/demo" in compact


def test_build_context_from_github_uses_snapshot(monkeypatch):
    service = RepositoryContextService()

    monkeypatch.setattr(
        github_services,
        "get_repository_snapshot",
        lambda owner, repo_name, branch_name="main", max_files=250: {
            "github_repo_id": 123,
            "full_name": f"{owner}/{repo_name}",
            "branch": branch_name,
            "commit_sha": "9999aaa",
            "tree_paths": ["app/main.py"],
            "files": [
                {
                    "file_path": "app/main.py",
                    "language": "Python",
                    "size": 32,
                    "content": "def ping():\n    return 'ok'\n",
                }
            ],
            "manifests": [],
        },
    )

    ctx = service.build_context_from_github("octocat", "demo", "main")
    assert ctx.repository == "octocat/demo"
    assert ctx.commit_sha == "9999aaa"
    assert "ping" in [fn.name for fn in ctx.files["app/main.py"].functions]
