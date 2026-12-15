from pathlib import Path

import yaml


def test_production_docker_compose_security_networking_and_ordering():
    compose = yaml.safe_load(Path("docker-compose.prod.yml").read_text(encoding="utf-8"))
    services = compose["services"]

    expected = {
        "postgres",
        "redis",
        "docker-proxy",
        "backend",
        "celery-worker",
        "celery-beat",
        "frontend",
    }
    assert expected.issubset(services.keys())

    # Postgres & Redis must NOT expose public host ports in production
    assert "ports" not in services["postgres"]
    assert "ports" not in services["redis"]
    assert "--requirepass" in " ".join(services["redis"]["command"])

    # Backend & worker must wait on healthy postgres & redis and run with no-new-privileges
    for svc_name in ("backend", "celery-worker", "celery-beat"):
        svc = services[svc_name]
        assert svc["restart"] == "always"
        assert svc["depends_on"]["postgres"]["condition"] == "service_healthy"
        assert svc["depends_on"]["redis"]["condition"] == "service_healthy"
        assert "no-new-privileges:true" in svc["security_opt"]
        assert svc["environment"]["APP_ENV"] == "production"

    # Frontend depends on healthy backend
    fe = services["frontend"]
    assert fe["depends_on"]["backend"]["condition"] == "service_healthy"
    assert fe["restart"] == "always"

    # Phase 9 sandbox proxy restrictions remain intact
    worker = services["celery-worker"]
    assert worker["environment"]["DOCKER_HOST"] == "tcp://docker-proxy:2375"
    assert all("/var/run/docker.sock" not in str(v) for v in worker.get("volumes", []))
    proxy = services["docker-proxy"]
    assert proxy["environment"]["EXEC"] == 0
    assert proxy["environment"]["SECRETS"] == 0

    # Internal isolation for backend DB/Redis and Docker sandbox networks
    networks = compose["networks"]
    assert networks["codesentinel-backend-net"]["internal"] is True
    assert networks["codesentinel-sandbox-net"]["internal"] is True


def test_production_dockerfiles_are_multi_stage_and_non_root():
    for df_name in ("Dockerfile.backend", "Dockerfile.worker", "Dockerfile.frontend"):
        content = Path("docker", df_name).read_text(encoding="utf-8")
        from_count = sum(1 for line in content.splitlines() if line.strip().startswith("FROM "))
        assert from_count >= 2, f"{df_name} must be a multi-stage build"
        assert "\nUSER " in content, f"{df_name} must drop privileges to a non-root USER"
        assert "root" not in content.split("\nUSER ", 1)[1].splitlines()[0]

    # Phase 9 sandbox Dockerfile remains intact
    sandbox = Path("docker/Dockerfile.sandbox").read_text(encoding="utf-8")
    assert "pytest==8.3.5" in sandbox
    assert "USER 10001:10001" in sandbox

    # Nginx config protects /metrics and sets security headers
    nginx_conf = Path("docker/nginx.conf").read_text(encoding="utf-8")
    assert "location = /metrics" in nginx_conf
    assert "return 403;" in nginx_conf
    assert "X-Content-Type-Options" in nginx_conf
    assert "X-Frame-Options" in nginx_conf
