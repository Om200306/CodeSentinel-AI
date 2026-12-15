from pathlib import Path

from app.services.cross_file_analyzer import cross_file_analyzer
from app.services.repository_context_service import RepositoryContextService


def _build(files: list[dict]) -> tuple:
    ctx = RepositoryContextService().build_context_from_files(
        repository="octocat/demo",
        branch="main",
        commit_sha="sha-step3",
        files=files,
    )
    return ctx, files


def test_cross_file_signature_async_and_none_return_detection():
    files = [
        {
            "file_path": "app/services/billing_service.py",
            "language": "Python",
            "content": (
                "from typing import Optional\n\n"
                "class Invoice:\n"
                "    def __init__(self, amount: int) -> None:\n"
                "        self.amount = amount\n\n"
                "def calculate_total(price: int, tax_rate: float, *, currency: str) -> float:\n"
                "    return price * (1 + tax_rate)\n\n"
                "def find_invoice(invoice_id: int) -> Optional[Invoice]:\n"
                "    if invoice_id <= 0:\n"
                "        return None\n"
                "    return Invoice(100)\n\n"
                "async def sync_ledger(account_id: str) -> bool:\n"
                "    return True\n"
            ),
        },
        {
            "file_path": "app/routes/billing.py",
            "language": "Python",
            "content": (
                "from app.services.billing_service import (\n"
                "    calculate_total,\n"
                "    find_invoice,\n"
                "    sync_ledger,\n"
                ")\n\n"
                "async def checkout_bad(account_id: str):\n"
                "    total = calculate_total(100, discount=0.1)\n"
                "    inv = find_invoice(42)\n"
                "    ok = sync_ledger(account_id)\n"
                "    return total + inv.amount, ok\n\n"
                "async def checkout_safe(account_id: str):\n"
                "    total = calculate_total(100, 0.2, currency='USD')\n"
                "    inv = find_invoice(42)\n"
                "    if inv is None:\n"
                "        return total, False\n"
                "    ok = await sync_ledger(account_id)\n"
                "    return total + inv.amount, ok\n"
            ),
        },
    ]
    ctx, parsed = _build(files)
    findings = cross_file_analyzer.analyze(
        ctx=ctx,
        files=parsed,
        focus_files=["app/routes/billing.py"],
    )

    types = {f.finding_type for f in findings}
    titles = [f.title for f in findings]

    assert "signature_mismatch" in types
    assert "return_contract_mismatch" in types
    assert any("unexpected keyword" in t.lower() for t in titles)
    assert any("missing required argument" in t.lower() for t in titles)
    assert any("missing 'await'" in t.lower() for t in titles)
    assert any("unchecked none return" in t.lower() for t in titles)

    # All defects must point to checkout_bad (lines 8-12), none in checkout_safe (lines 14+)
    assert all(f.line is not None and f.line <= 13 for f in findings)
    assert all("app/services/billing_service.py" in f.related_files for f in findings)

    # Verify Phase 5/10 finding compatibility
    compat = findings[0].to_finding_dict()
    assert {"category", "severity", "confidence", "title", "description", "file_path", "line", "evidence", "recommendation"} <= set(compat.keys())


def test_cross_file_schema_dict_and_settings_mismatch():
    files = [
        {
            "file_path": "app/config.py",
            "language": "Python",
            "content": (
                "from pydantic_settings import BaseSettings\n\n"
                "class Settings(BaseSettings):\n"
                "    DATABASE_URL: str\n"
                "    REDIS_URL: str = 'redis://localhost:6379/0'\n\n"
                "settings = Settings()\n"
            ),
        },
        {
            "file_path": "app/schemas/review.py",
            "language": "Python",
            "content": (
                "from pydantic import BaseModel\n\n"
                "class ReviewOut(BaseModel):\n"
                "    id: int\n"
                "    status: str\n"
            ),
        },
        {
            "file_path": "app/services/status_service.py",
            "language": "Python",
            "content": (
                "def get_health_payload() -> dict:\n"
                "    return {'status': 'ok', 'version': 1}\n"
            ),
        },
        {
            "file_path": "app/routes/health.py",
            "language": "Python",
            "content": (
                "from app.config import settings\n"
                "from app.schemas.review import ReviewOut\n"
                "from app.services.status_service import get_health_payload\n\n"
                "def handler():\n"
                "    dsn = settings.NONEXISTENT_TIMEOUT\n"
                "    valid_dsn = settings.DATABASE_URL\n"
                "    schema = ReviewOut(id=1, status='ok', extra_field='boom')\n"
                "    bad_attr = schema.missing_attr\n"
                "    payload = get_health_payload()\n"
                "    uptime = payload['uptime_seconds']\n"
                "    return dsn, valid_dsn, bad_attr, uptime\n"
            ),
        },
    ]
    ctx, parsed = _build(files)
    findings = cross_file_analyzer.analyze(
        ctx=ctx,
        files=parsed,
        focus_files=["app/routes/health.py"],
    )

    by_type = {f.finding_type: f for f in findings}
    assert "config_mismatch" in by_type
    assert by_type["config_mismatch"].symbol == "Settings.NONEXISTENT_TIMEOUT"
    assert by_type["config_mismatch"].related_files == ["app/config.py"]

    schema_titles = [
        f.title for f in findings if f.finding_type == "schema_contract_mismatch"
    ]
    assert any("extra_field" in t for t in schema_titles)
    assert any("missing_attr" in t for t in schema_titles)
    assert any("uptime_seconds" in t for t in schema_titles)
    assert not any("DATABASE_URL" in f.title for f in findings)


def test_cross_file_security_taint_and_error_handling():
    files = [
        {
            "file_path": "app/services/report_dao.py",
            "language": "Python",
            "content": (
                "def fetch_user_report(cursor, username: str) -> str:\n"
                "    if not username:\n"
                "        raise ValueError('username required')\n"
                "    cursor.execute(f'SELECT * FROM reports WHERE owner = {username}')\n"
                "    with open(f'/var/reports/{username}', 'r') as fh:\n"
                "        return fh.read()\n"
            ),
        },
        {
            "file_path": "app/routes/reports.py",
            "language": "Python",
            "content": (
                "from app.services.report_dao import fetch_user_report\n\n"
                "def get_report_endpoint(cursor, username: str):\n"
                "    return fetch_user_report(cursor, username)\n\n"
                "def get_report_handled(cursor, username: str):\n"
                "    try:\n"
                "        return fetch_user_report(cursor, 'safe_static')\n"
                "    except ValueError:\n"
                "        return ''\n"
            ),
        },
    ]
    ctx, parsed = _build(files)
    findings = cross_file_analyzer.analyze(
        ctx=ctx,
        files=parsed,
        focus_files=["app/routes/reports.py"],
    )

    sec_findings = [f for f in findings if f.finding_type == "cross_file_security"]
    err_findings = [f for f in findings if f.finding_type == "missing_error_handling"]

    assert len(sec_findings) >= 1
    assert sec_findings[0].category == "security"
    assert sec_findings[0].severity == "high"
    assert sec_findings[0].related_files == ["app/services/report_dao.py"]

    assert len(err_findings) == 1
    assert err_findings[0].line == 4  # Only the un-guarded call on line 4


def test_codebase_conventions_and_aware_recommendations():
    files = [
        {
            "file_path": "app/config.py",
            "language": "Python",
            "content": (
                "from pydantic_settings import BaseSettings\n\n"
                "class Settings(BaseSettings):\n"
                "    DATABASE_URL: str\n"
            ),
        },
        {
            "file_path": "app/models/review.py",
            "language": "Python",
            "content": (
                "from app.database.base import Base\n\n"
                "class Review(Base):\n"
                "    id: int\n"
            ),
        },
        {
            "file_path": "app/services/token_service.py",
            "language": "Python",
            "content": (
                "class TokenService:\n"
                "    def count_tokens(self, text: str) -> int:\n"
                "        return len(text) // 4\n\n"
                "def compute_content_hash(file_path: str, content: str) -> str:\n"
                "    return f'{file_path}:{len(content)}'\n\n"
                "token_service = TokenService()\n"
            ),
        },
        {
            "file_path": "app/services/new_helper_service.py",
            "language": "Python",
            "content": (
                "def compute_content_hash(file_path: str, body: str) -> str:\n"
                "    return f'{file_path}:{len(body)}'\n"
            ),
        },
        {
            "file_path": "app/routes/new_route.py",
            "language": "Python",
            "content": (
                "import os\n"
                "from sqlalchemy import select\n\n"
                "def list_items(db):\n"
                "    secret = os.getenv('DATABASE_URL')\n"
                "    return db.query(object).all(), secret\n"
            ),
        },
    ]
    ctx, parsed = _build(files)
    result = cross_file_analyzer.analyze_repository(
        ctx=ctx,
        files=parsed,
        focus_files=["app/services/new_helper_service.py", "app/routes/new_route.py"],
    )

    assert "Layered" in result.conventions.architectural_pattern
    assert "app/services/token_service.py:token_service" in result.conventions.service_singletons

    categories = {rec.category for rec in result.codebase_recommendations}
    assert "reuse_existing" in categories
    assert "architecture_alignment" in categories
    assert "naming_convention" in categories

    reuse_recs = [r for r in result.codebase_recommendations if r.category == "reuse_existing"]
    assert "app/services/token_service.py" in reuse_recs[0].affected_files


def test_cross_file_analysis_runs_cleanly_on_repository_app():
    repo_root = Path(".")
    files = []
    for path in sorted((repo_root / "app").rglob("*.py"))[:35]:
        files.append(
            {
                "file_path": path.as_posix(),
                "language": "Python",
                "content": path.read_text(encoding="utf-8", errors="ignore"),
            }
        )
    ctx, parsed = _build(files)
    result = cross_file_analyzer.analyze_repository(ctx=ctx, files=parsed)
    assert result.analyzed_relationships >= 0
    assert result.conventions.architectural_pattern != ""
