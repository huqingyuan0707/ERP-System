"""N-01 部署配置回归：Compose 服务、健康检查、HTTPS 与 Celery 入口。"""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from app.tasks import celery_app

ROOT = Path(__file__).resolve().parents[2]


def test_compose_services_build_and_healthchecks() -> None:
    data = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = data["services"]
    required = {
        "postgres",
        "redis",
        "minio",
        "backup",
        "cert-init",
        "backend",
        "celery-worker",
        "celery-beat",
        "frontend",
        "nginx",
    }
    assert required <= services.keys()

    for name in ("backend", "celery-worker", "celery-beat", "frontend"):
        assert "build" in services[name], name
    for name in required - {"cert-init"}:
        assert "healthcheck" in services[name], name

    assert services["nginx"]["depends_on"]["cert-init"]["condition"] == (
        "service_completed_successfully"
    )
    assert "443:443" in services["nginx"]["ports"]
    assert "restart" in services["backend"]
    assert "pgdata" in data["volumes"]


def test_nginx_enables_https_and_proxies_api() -> None:
    text = (ROOT / "nginx" / "nginx.conf").read_text(encoding="utf-8")
    assert "listen 443 ssl" in text
    assert "return 301 https://$host$request_uri" in text
    assert "proxy_pass http://backend:8000" in text
    assert "proxy_pass http://frontend:80" in text


def test_env_example_covers_runtime_admin_and_secrets() -> None:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for key in (
        "ENVIRONMENT=",
        "DB_PASSWORD=",
        "DATABASE_URL=",
        "REDIS_URL=",
        "MINIO_USER=",
        "MINIO_PASSWORD=",
        "SECRET_KEY=",
        "INITIAL_ADMIN_PASSWORD=",
        "BACKUP_INTERVAL_SECONDS=",
        "BACKUP_KEEP_DAILY=",
        "BACKUP_KEEP_MONTHLY=",
        "ALERT_WEBHOOK_URL=",
    ):
        assert key in text


def test_celery_entrypoint_and_beat_schedule() -> None:
    assert celery_app.main == "erp"
    assert "erp-heartbeat" in celery_app.conf.beat_schedule


def test_backup_and_restore_scripts_cover_n02() -> None:
    scripts = ROOT / "scripts"
    lib = (scripts / "backup-lib.sh").read_text(encoding="utf-8")
    backup = (scripts / "backup.sh").read_text(encoding="utf-8")
    container = (scripts / "backup-container.sh").read_text(encoding="utf-8")
    daemon = (scripts / "backup-daemon.sh").read_text(encoding="utf-8")
    restore = (scripts / "restore.sh").read_text(encoding="utf-8")

    assert "pg_dump -Fc" in backup and "pg_dump -Fc" in container
    assert "sha256sum -c" in lib and "SHA256SUMS" in lib
    assert "BACKUP_KEEP_DAILY" in lib and "BACKUP_KEEP_MONTHLY" in lib
    assert "mc mirror" in backup and "mc mirror" in container
    assert "BACKUP_INTERVAL_SECONDS" in daemon
    assert "pg_restore" in restore and "alembic upgrade head" in restore
    assert "inv_stock_flow" in restore

    bash = shutil.which("bash")
    if bash:
        try:
            subprocess.run([bash, "--version"], capture_output=True, check=True, timeout=5)
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
            bash = None
    if not bash:
        pytest.skip("当前环境没有可用的 bash，跳过 shell 语法检查")
    for name in (
        "backup-lib.sh",
        "backup.sh",
        "backup-container.sh",
        "backup-daemon.sh",
        "restore.sh",
    ):
        subprocess.run([bash, "-n", str(scripts / name)], check=True)
