from __future__ import annotations

import io
import json
from datetime import date

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from typer.testing import CliRunner

from api.index import app as vercel_app
from bidradar.cli import app as cli_app
from bidradar.engine import Engine
from bidradar.models import Tender
from bidradar.web import clear_search_cache

FORBIDDEN_UI_STRINGS = (
    "Vercel Serverless",
    "SAM_API_KEY 未配置",
    "SearXNG 可选未启用",
    "SQLite (/tmp)",
    "极速回退（免外部请求）",
    "精选回退模式（免密钥开箱可用）",
    "实时接口直出",
)


@pytest.fixture()
def client(monkeypatch, tmp_path):
    clear_search_cache()
    monkeypatch.setenv("BIDRADAR_DB", str(tmp_path / "web_test.db"))
    monkeypatch.delenv("SAM_API_KEY", raising=False)
    monkeypatch.delenv("SEARXNG_URL", raising=False)
    return TestClient(vercel_app)


def test_static_ui_and_health(client):
    res = client.get("/")
    assert res.status_code == 200
    assert "BidRadar" in res.text
    assert "<dialog" in res.text
    assert 'rel="icon"' in res.text

    head_res = client.head("/")
    assert head_res.status_code == 200

    fav_res = client.get("/favicon.ico")
    assert fav_res.status_code == 200
    assert client.head("/favicon.ico").status_code == 200

    css = client.get("/static/styles.css")
    assert css.status_code == 200
    js = client.get("/static/app.js")
    assert js.status_code == 200
    assert "Postgres" not in js.text
    for forbidden in FORBIDDEN_UI_STRINGS:
        assert forbidden not in res.text
        assert forbidden not in js.text
        assert forbidden not in css.text

    health = client.get("/api/health")
    assert health.status_code == 200
    data = health.json()
    assert data["status"] == "ok"
    assert data["storage"]["backend"] == "sqlite_local"
    assert "postgres_configured" not in data["storage"]
    assert "POSTGRES_URL" not in data["optional_env"]
    assert data["optional_env"]["SAM_API_KEY"] is False
    assert data["optional_env"]["BIDRADAR_DB"] is True


def test_health_reports_sqlite_tmp_in_serverless(monkeypatch):
    monkeypatch.delenv("BIDRADAR_DB", raising=False)
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("POSTGRES_URL", "postgres://unused-example")
    test_client = TestClient(vercel_app)
    res = test_client.get("/api/health")
    assert res.status_code == 200
    data = res.json()
    assert data["serverless"] is True
    assert data["storage"]["backend"] == "sqlite_tmp"
    assert data["storage"]["sqlite_path"].replace("\\", "/") == "/tmp/bidradar.db"
    assert "postgres_configured" not in data["storage"]


def test_sources_endpoint(client):
    res = client.get("/api/sources")
    assert res.status_code == 200
    sources = {item["id"]: item for item in res.json()["sources"]}
    for expected in ("cebpub", "ggzy", "gd", "js", "zj", "ccgp", "ted", "worldbank", "sam", "searxng"):
        assert expected in sources
    assert sources["worldbank"]["optional"] is False
    assert sources["worldbank"]["key_configured"] is True
    assert sources["sam"]["optional"] is True
    assert sources["sam"]["key_configured"] is False


def test_search_fallback_mode_and_filters(client):
    res = client.get("/api/search", params={"mode": "fallback", "keyword": "人工智能", "days": 30})
    assert res.status_code == 200
    payload = res.json()
    assert payload["total"] >= 2
    assert payload["summary"]["fallback_count"] == payload["total"]
    assert all(item["origin"] == "fallback" for item in payload["tenders"])
    assert "banner" in payload["summary"]

    # Region + min_amount filter
    filtered = client.get(
        "/api/search",
        params={"mode": "fallback", "region": "深圳", "min_amount": 10_000_000, "days": 30},
    )
    assert filtered.status_code == 200
    items = filtered.json()["tenders"]
    assert items
    assert all("深圳" in (i["region"] or "") for i in items)
    assert all((i["amount"] or 0) >= 10_000_000 for i in items)


def test_search_auto_queries_live_even_on_empty_keyword(client, monkeypatch):
    calls = []

    def fake_search(self, keyword, days=7, sources=None, limit=50, apply_config_filters=True, timeout=None, fast=False):
        calls.append({"keyword": keyword, "sources": sources})
        live_hit = Tender(
            source="ted",
            external_id="LIVE-TED-999",
            title=f"Live {keyword or 'EU'} Digital Procurement",
            publish_date=date.today().isoformat(),
            region="DEU",
            buyer="EU Commission",
            currency="EUR",
            amount=3_100_000.0,
            url="https://ted.europa.eu/en/notice/LIVE-TED-999",
        )
        wb_hit = Tender(
            source="worldbank",
            external_id="OP00999",
            title="World Bank Grid Modernization",
            publish_date=date.today().isoformat(),
            region="Jordan",
            buyer="Ministry of Energy",
            currency="USD",
            url="https://projects.worldbank.org/en/projects-operations/procurement-detail/OP00999",
        )
        warnings = [{"source": "cebpub", "error": "上游超时"}]
        return [live_hit, wb_hit], warnings

    monkeypatch.setattr(Engine, "search", fake_search)

    # Empty keyword default load MUST execute live search and hide unconfigured sam/searxng
    default_res = client.get("/api/search", params={"mode": "auto", "keyword": "", "days": 30})
    assert default_res.status_code == 200
    assert len(calls) == 1
    assert calls[0]["keyword"] == ""
    assert "sam" not in calls[0]["sources"]
    assert "searxng" not in calls[0]["sources"]
    assert "worldbank" in calls[0]["sources"]
    default_data = default_res.json()
    assert default_data["summary"]["live_count"] == 2
    assert default_data["summary"]["online_sources_count"] >= 2
    assert default_data["summary"]["recent_7d_count"] == 2
    for forbidden in FORBIDDEN_UI_STRINGS:
        assert forbidden not in json.dumps(default_data, ensure_ascii=False)

    # Explicit source list preserves calm status reporting
    res = client.get(
        "/api/search",
        params={"mode": "auto", "keyword": "Cloud", "sources": "ted,cebpub,sam", "days": 30},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["summary"]["live_count"] >= 1
    origins = {t["id"]: t["origin"] for t in data["tenders"]}
    assert origins["ted:LIVE-TED-999"] == "live"
    statuses = {s["id"]: s for s in data["sources_status"]}
    assert statuses["ted"]["status"] == "live"
    assert statuses["ted"]["display_status"] == "在线"
    assert statuses["cebpub"]["status"] == "unreachable"
    assert statuses["cebpub"]["display_status"] == "暂不可达"
    assert statuses["sam"]["online"] is False


def test_tender_detail_and_not_found(client):
    res = client.get("/api/tenders/cebpub:2026-CN-AI-001")
    assert res.status_code == 200
    tender = res.json()["tender"]
    assert tender["id"] == "cebpub:2026-CN-AI-001"
    assert tender["content"]

    post_res = client.post("/api/detail", json={"id": "ted:TED-2026-S-148201", "enrich": False})
    assert post_res.status_code == 200
    assert post_res.json()["tender"]["source"] == "ted"

    missing = client.get("/api/tenders/unknown:not-exists")
    assert missing.status_code == 404


def test_stateless_export_get_and_post(client):
    for fmt in ("csv", "json", "jsonl", "xlsx"):
        res = client.get("/api/export", params={"format": fmt, "mode": "fallback", "keyword": "信息化"})
        assert res.status_code == 200
        assert "attachment" in res.headers.get("content-disposition", "")
        if fmt == "xlsx":
            wb = load_workbook(io.BytesIO(res.content))
            assert "tenders" in wb.sheetnames
        elif fmt == "json":
            assert isinstance(json.loads(res.content.decode("utf-8")), list)

    custom_rows = [
        {
            "id": "custom:1",
            "source": "gd",
            "title": "Stateless Export Verification Tender",
            "publish_date": date.today().isoformat(),
            "region": "广东省",
            "amount": 2_500_000,
            "currency": "CNY",
        }
    ]
    post_xlsx = client.post("/api/export", json={"format": "xlsx", "rows": custom_rows})
    assert post_xlsx.status_code == 200
    wb = load_workbook(io.BytesIO(post_xlsx.content))
    rows = list(wb["tenders"].iter_rows(values_only=True))
    assert rows[1][2] == "Stateless Export Verification Tender"

    bad = client.get("/api/export", params={"format": "badfmt", "mode": "fallback"})
    assert bad.status_code == 400


def test_watches_crud_and_stateless_run(client):
    add_res = client.post(
        "/api/watches",
        json={
            "name": "测试算力规则",
            "keywords": ["人工智能", "算力"],
            "regions": [],
            "sources": [],
            "exclude": ["废标"],
            "min_amount": 1_000_000,
        },
    )
    assert add_res.status_code == 200
    list_res = client.get("/api/watches")
    assert len(list_res.json()["watches"]) == 1

    # Stateless run supplying browser-stored watches directly
    run_res = client.post(
        "/api/watches/run",
        json={
            "mode": "fallback",
            "days": 30,
            "watches": [
                {
                    "name": "客户端本地规则",
                    "keywords": ["网络安全"],
                    "regions": [],
                    "sources": [],
                    "exclude": ["废标"],
                    "min_amount": 0,
                    "enabled": True,
                }
            ],
        },
    )
    assert run_res.status_code == 200
    runs = run_res.json()["runs"]
    assert len(runs) == 1
    assert runs[0]["watch"] == "客户端本地规则"
    assert runs[0]["matched"] >= 1

    del_res = client.delete("/api/watches/测试算力规则")
    assert del_res.status_code == 200
    assert del_res.json()["removed"] is True


def test_cli_and_mcp_entrypoints_remain_working(monkeypatch, tmp_path):
    monkeypatch.setenv("BIDRADAR_DB", str(tmp_path / "cli.db"))
    runner = CliRunner()
    res = runner.invoke(cli_app, ["sources"])
    assert res.exit_code == 0
    assert "cebpub" in res.stdout

    stats_res = runner.invoke(cli_app, ["stats"])
    assert stats_res.exit_code == 0

    import bidradar.mcp_server as mcp_server

    assert mcp_server.mcp is not None


def test_app_js_url_sanitization_and_search_abort_guards(client):
    js_res = client.get("/static/app.js")
    assert js_res.status_code == 200
    js = js_res.text

    # P1: URL scheme validation and safe DOM construction for links/attachments
    assert "function safeHttpUrl(" in js
    assert 'parsed.protocol === "http:" || parsed.protocol === "https:"' in js
    assert '<a href="${escapeHtml(a.url)}' not in js
    assert "link.removeAttribute(\"href\")" in js

    # P2: AbortController + sequence guard against out-of-order search races
    assert "new AbortController()" in js
    assert "activeSearchController.abort()" in js
    assert "signal: controller.signal" in js
    assert "seq !== searchSeq" in js

    # Evaluate safeHttpUrl directly via Node if available on PATH
    import shutil
    import subprocess

    node_bin = shutil.which("node")
    if node_bin:
        start = js.index("function safeHttpUrl(")
        end = js.index("\n  function formatAmount(", start)
        fn_src = js[start:end]
        probe = (
            "globalThis.window = { location: { origin: 'https://bidradar.test' } };\n"
            + fn_src
            + "\nconst assert = require('assert');\n"
            + "assert.strictEqual(safeHttpUrl('javascript:alert(1)'), null);\n"
            + "assert.strictEqual(safeHttpUrl('JAVASCRIPT:alert(1)'), null);\n"
            + "assert.strictEqual(safeHttpUrl('data:text/html,<script>alert(1)</script>'), null);\n"
            + "assert.strictEqual(safeHttpUrl('vbscript:msgbox(1)'), null);\n"
            + "assert.strictEqual(safeHttpUrl('https://ted.europa.eu/en/notice/1'), 'https://ted.europa.eu/en/notice/1');\n"
            + "assert.strictEqual(safeHttpUrl('http://example.com/a?x=1'), 'http://example.com/a?x=1');\n"
            + "console.log('OK');\n"
        )
        proc = subprocess.run([node_bin, "-e", probe], capture_output=True, text=True, check=True)
        assert "OK" in proc.stdout
