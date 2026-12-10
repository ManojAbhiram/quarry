import base64
import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "apps" / "api" / "app"


def test_production_env_example_documents_every_variable():
    text = (ROOT / ".env.production.example").read_text(encoding="utf-8")
    names = set()
    for f in APP.rglob("*.py"):
        src = f.read_text(encoding="utf-8")
        names |= set(re.findall(r'(?:getenv|environ\.get)\(\s*"([A-Z][A-Z0-9_]+)"', src))
    missing = sorted(n for n in names if not re.search(rf"^#?\s*{n}=", text, re.M))
    assert not missing, f"undocumented env vars: {missing}"


def test_production_env_example_has_no_real_looking_secrets():
    text = (ROOT / ".env.production.example").read_text(encoding="utf-8")
    assert not re.search(r"(sk_live|sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{12,})", text)


def test_health_endpoint(client):
    r = client.get("/api/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_readiness_returns_503_without_a_database(client):
    assert client.get("/api/ready").status_code == 503


async def test_readiness_checks_the_initialized_database(db):
    from app.main import ready

    assert await ready() == {"status": "ok"}


def test_deploy_files_exist():
    for p in (
        "apps/api/Dockerfile",
        "apps/web/Dockerfile",
        "docker-compose.yml",
        "docs/product/05-Deployment-and-Operations.md",
    ):
        assert (ROOT / p).is_file(), p


def test_proxy_policy_allows_the_theme_bootstrap_and_omits_query_strings_from_logs():
    proxy = (ROOT / "apps/web/nginx.conf").read_text(encoding="utf-8")
    html = (ROOT / "apps/web/index.html").read_text(encoding="utf-8")
    script = re.search(r"<script>(.*?)</script>", html, re.S)[1]
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    assert f"script-src 'self' 'sha256-{digest}'" in proxy
    assert "$request_method $uri $server_protocol" in proxy
    assert "add_header Referrer-Policy no-referrer always;" in proxy
