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
    assert "sqlite_path" not in data["storage"]
    assert "postgres_configured" not in data["storage"]
    assert "optional_env" not in data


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
    assert "sqlite_path" not in data["storage"]
    assert "postgres_configured" not in data["storage"]
    assert "optional_env" not in data


def test_sources_endpoint(client):
    res = client.get("/api/sources")
    assert res.status_code == 200
    sources = {item["id"]: item for item in res.json()["sources"]}
    for expected in ("cebpub", "ggzy", "gd", "js", "zj", "ccgp", "ted", "worldbank", "sam", "searxng"):
        assert expected in sources
    assert sources["worldbank"]["optional"] is False
    assert sources["worldbank"]["key_configured"] is True
    assert sources["cebpub"]["enabled"] is False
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

    # P1-6: revokeObjectURL is deferred
    assert "setTimeout(() => URL.revokeObjectURL(url), 1500)" in js
    # SingSeq unified account chip without localStorage token storage
    assert "/api/auth/session" in js
    assert "/api/auth/login" in js


def test_ssrf_blocked_on_detail_endpoint_and_validator(client, monkeypatch):
    # Metadata IP, loopback, file scheme, non-allowlisted external domain all return HTTP 400
    for bad_url in (
        "http://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1:8000/api/health",
        "file:///etc/passwd",
        "https://evil.example.com/steal",
        "https://www.ggzy.gov.cn:8443/notice/1",
        "https://user:pass@www.ggzy.gov.cn/notice/1",
    ):
        res = client.post(
            "/api/detail",
            json={
                "tender": {
                    "id": "x",
                    "source": "ggzy",
                    "title": "t",
                    "url": bad_url,
                }
            },
        )
        assert res.status_code == 400, f"Expected 400 for {bad_url}, got {res.status_code}"

    # DNS rebinding / private IP resolution for an allowlisted host MUST also be rejected
    import socket as _socket

    def fake_getaddrinfo(host, port, type=0):
        return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))]

    monkeypatch.setattr(_socket, "getaddrinfo", fake_getaddrinfo)
    rebind_res = client.post(
        "/api/detail",
        json={
            "tender": {
                "id": "ggzy:rebind",
                "source": "ggzy",
                "title": "Rebind test",
                "url": "https://www.ggzy.gov.cn/information/html/a/1.shtml",
            },
            "enrich": True,
        },
    )
    assert rebind_res.status_code == 400


def test_detail_footer_noise_does_not_overwrite_summary():
    from bidradar.detail import _parse_generic, enrich_tender

    noisy_html = """
    <html><body>
      <div class="content">
        网站地图 | 网站声明 | 联系我们
        主办单位：某中心 版权所有 京ICP备12345678号 政府网站找错
      </div>
    </body></html>
    """
    parsed = _parse_generic(noisy_html, "https://www.ggzy.gov.cn/deal/1.html")
    assert parsed.content == ""

    tender = Tender(
        source="ggzy",
        external_id="n1",
        title="某政务云招标公告",
        summary="已有干净摘要，不应被页脚覆盖",
        url="https://www.ggzy.gov.cn/deal/1.html",
    )
    # Simulate fetch_detail returning noisy boilerplate
    import bidradar.detail as detail_mod

    orig_fetch = detail_mod.fetch_detail
    detail_mod.fetch_detail = lambda _t: detail_mod.Detail(
        content="网站地图\n网站声明\n版权所有",
    )
    try:
        enriched = enrich_tender(tender)
        assert enriched.content is None
        assert enriched.summary == "已有干净摘要，不应被页脚覆盖"
    finally:
        detail_mod.fetch_detail = orig_fetch


def test_multi_keyword_watch_or_matching_and_dedupe(client, monkeypatch):
    def fake_search(self, keyword, days=7, sources=None, limit=50, apply_config_filters=True, timeout=None, fast=False):
        today = date.today().isoformat()
        if keyword == "人工智能":
            return [
                Tender(
                    source="gd",
                    external_id="AI-1",
                    title="广东省人工智能算力平台项目",
                    publish_date=today,
                    region="广东省",
                    url="https://ygp.gdzwfw.gov.cn/#/44/detail?noticeId=AI-1",
                ),
                Tender(
                    source="gd",
                    external_id="DUP-1",
                    title="共享重复公告",
                    publish_date=today,
                    region="广东省",
                    url="https://ygp.gdzwfw.gov.cn/#/44/detail?noticeId=DUP-1",
                ),
            ], []
        if keyword == "网络安全":
            return [
                Tender(
                    source="zj",
                    external_id="SEC-1",
                    title="浙江省政务网络安全升级项目",
                    publish_date=today,
                    region="浙江省",
                    url="https://ggzy.zj.gov.cn/detail/SEC-1",
                ),
                # Same (source, title, publish_date) with different id should be deduplicated
                Tender(
                    source="gd",
                    external_id="DUP-2",
                    title="共享重复公告",
                    publish_date=today,
                    region="广东省",
                    url="https://ygp.gdzwfw.gov.cn/#/44/detail?noticeId=DUP-2",
                ),
            ], []
        return [], []

    monkeypatch.setattr(Engine, "search", fake_search)
    res = client.post(
        "/api/watches/run",
        json={
            "mode": "live",
            "days": 14,
            "watches": [
                {
                    "name": "AI 或 安全",
                    "keywords": ["人工智能", "网络安全"],
                    "regions": [],
                    "sources": ["gd", "zj"],
                    "exclude": [],
                    "min_amount": 0,
                    "enabled": True,
                }
            ],
        },
    )
    assert res.status_code == 200
    runs = res.json()["runs"]
    assert len(runs) == 1
    titles = {t["title"] for t in runs[0]["tenders"]}
    assert "广东省人工智能算力平台项目" in titles
    assert "浙江省政务网络安全升级项目" in titles
    assert runs[0]["matched"] == 2


def test_follow_status_exported_in_csv_and_xlsx(client):
    import csv

    rows = [
        {
            "id": "gd:fs-1",
            "source": "gd",
            "title": "带跟进状态的收藏标讯",
            "publish_date": date.today().isoformat(),
            "region": "广东省",
            "amount": 3_000_000,
            "currency": "CNY",
            "follow_status": "已投标",
        }
    ]
    csv_res = client.post("/api/export", json={"format": "csv", "rows": rows})
    assert csv_res.status_code == 200
    parsed = list(csv.DictReader(io.StringIO(csv_res.content.decode("utf-8-sig"))))
    assert parsed[0]["follow_status"] == "已投标"

    xlsx_res = client.post("/api/export", json={"format": "xlsx", "rows": rows})
    assert xlsx_res.status_code == 200
    wb = load_workbook(io.BytesIO(xlsx_res.content))
    ws_rows = list(wb["tenders"].iter_rows(values_only=True))
    header = ws_rows[0]
    assert "follow_status" in header
    assert ws_rows[1][header.index("follow_status")] == "已投标"


def test_min_amount_unannounced_hint_and_dedupe_in_search(client, monkeypatch):
    today = date.today().isoformat()

    def fake_search(self, keyword, days=7, sources=None, limit=50, apply_config_filters=True, timeout=None, fast=False):
        return [
            Tender(
                source="ted",
                external_id="T-1",
                title="EU Cloud Platform",
                publish_date=today,
                amount=None,
                currency="EUR",
                url="https://ted.europa.eu/en/notice/T-1",
            ),
            Tender(
                source="ted",
                external_id="T-2",
                title="EU Cloud Platform",
                publish_date=today,
                amount=None,
                currency="EUR",
                url="https://ted.europa.eu/en/notice/T-2",
            ),
        ], []

    monkeypatch.setattr(Engine, "search", fake_search)
    res_all = client.get("/api/search", params={"mode": "live", "sources": "ted"})
    assert res_all.status_code == 200
    assert res_all.json()["total"] == 1  # deduplicated by (source, title, publish_date)

    res_amt = client.get("/api/search", params={"mode": "live", "sources": "ted", "min_amount": 1_000_000})
    assert res_amt.status_code == 200
    data = res_amt.json()
    assert data["total"] == 0
    assert data["summary"]["min_amount_excluded_unannounced"] == 1
    assert "未公布" in data["summary"]["banner"]["detail"]


def test_singseq_platform_sdk_guardrails_and_bff_routes(client, monkeypatch):
    from urllib.parse import parse_qs, urlparse

    from bidradar import singseq_platform as sp
    from bidradar import web as web_mod

    # 3 SDK contract guardrails
    with pytest.raises(sp.PlatformContractError) as exc1:
        sp.assert_platform_base_url("https://id.singseq.com")
    assert exc1.value.code == "forbidden_direct_idp_base_url"

    with pytest.raises(sp.PlatformContractError) as exc2:
        sp.assert_platform_base_url("https://app.singseq.com")
    assert exc2.value.code == "retired_legacy_base_url"

    for bad_client in ("quant-arena", "singseq-platform", "app-built-in", "singseq-website"):
        with pytest.raises(sp.PlatformContractError) as exc3:
            sp.assert_product_oauth_client_id(bad_client)
        assert exc3.value.code == "forbidden_casdoor_client_id"

    assert sp.sanitize_return_to("//evil.example") == "/"
    assert sp.sanitize_return_to("https://evil.example") == "/"
    assert sp.sanitize_return_to("/?tab=watches") == "/?tab=watches"

    # 1. GET /api/auth/login -> 302 to platform.singseq.com S256 PKCE + Secure cookies in serverless
    monkeypatch.setenv("VERCEL", "1")
    login_res = client.get("/api/auth/login?return_to=%2F", follow_redirects=False)
    assert login_res.status_code == 302
    loc = login_res.headers["location"]
    parsed_loc = urlparse(loc)
    assert parsed_loc.scheme == "https"
    assert parsed_loc.netloc == "platform.singseq.com"
    assert parsed_loc.path == "/api/v1/oauth/authorize"
    qs = parse_qs(parsed_loc.query)
    assert qs["client_id"] == ["0d2b0141ccf54d339c88707cd4e9f4bf"]
    assert qs["code_challenge_method"] == ["S256"]
    assert qs["response_type"] == ["code"]
    assert "account.read" in qs["scope"][0] and "usage.write" in qs["scope"][0]
    set_cookies = login_res.headers.get_list("set-cookie")
    state_cookie = [c for c in set_cookies if "bidradar_platform_oauth_state=" in c][0]
    assert "HttpOnly" in state_cookie
    assert "Secure" in state_cookie
    assert "samesite=lax" in state_cookie.lower()

    # 2. GET /auth/callback validates state & exchanges code
    state_val = qs["state"][0]
    monkeypatch.delenv("VERCEL", raising=False)
    client.cookies.clear()
    client.cookies.set(web_mod.OAUTH_STATE_COOKIE, state_val)
    client.cookies.set(web_mod.OAUTH_VERIFIER_COOKIE, "v" * 48)
    client.cookies.set(web_mod.OAUTH_RETURN_COOKIE, "/?ok=1")

    # Unauthenticated session before callback
    anon_session = client.get("/api/auth/session")
    assert anon_session.status_code == 200
    anon_body = anon_session.json()
    assert anon_body["authenticated"] is False
    assert anon_body["product_code"] == "bidradar"
    assert "platform.singseq.com/account?product=bidradar" in anon_body["plans_url"]

    bad_cb = client.get("/auth/callback?code=abc&state=wrong", follow_redirects=False)
    assert bad_cb.status_code == 400

    monkeypatch.setattr(
        web_mod,
        "exchange_authorization_code",
        lambda **kwargs: {
            "access_token": "tok_access_123",
            "refresh_token": "tok_refresh_456",
            "token_type": "Bearer",
            "expires_in": 3600,
        },
    )
    monkeypatch.setattr(
        web_mod,
        "fetch_account_me",
        lambda **kwargs: {
            "id": "u_bidradar_1",
            "name": "测试采购经理",
            "email": "pm@singseq.com",
            "subject_id": "sub_1",
        },
    )
    monkeypatch.setattr(
        web_mod,
        "fetch_usage_balance",
        lambda **kwargs: [{"id": "b1", "product_code": "bidradar", "metric": "watch_scan", "remaining": 100}],
    )

    client.cookies.set(web_mod.OAUTH_STATE_COOKIE, state_val)
    client.cookies.set(web_mod.OAUTH_VERIFIER_COOKIE, "v" * 48)
    client.cookies.set(web_mod.OAUTH_RETURN_COOKIE, "/?ok=1")
    ok_cb = client.get(f"/auth/callback?code=goodcode&state={state_val}", follow_redirects=False)
    assert ok_cb.status_code == 302
    assert ok_cb.headers["location"] == "/?ok=1"

    # 3. GET /api/auth/session (authenticated via cookies set by /auth/callback)
    authed_session = client.get("/api/auth/session")
    assert authed_session.status_code == 200
    authed_body = authed_session.json()
    assert authed_body["authenticated"] is True
    assert authed_body["user"]["display_name"] == "测试采购经理"
    assert authed_body["balance"][0]["remaining"] == 100

    # 4. POST /api/auth/session refresh + DELETE /api/auth/session logout
    monkeypatch.setattr(
        web_mod,
        "refresh_oauth_token",
        lambda **kwargs: {
            "access_token": "tok_access_new",
            "refresh_token": "tok_refresh_new",
            "expires_in": 3600,
        },
    )
    ref_res = client.post("/api/auth/session")
    assert ref_res.status_code == 200
    assert ref_res.json()["authenticated"] is True

    revoked = []
    monkeypatch.setattr(web_mod, "revoke_oauth_token", lambda **kwargs: revoked.append(kwargs["token"]) or True)
    del_res = client.delete("/api/auth/session")
    assert del_res.status_code == 200
    assert del_res.json()["authenticated"] is False
    assert revoked == ["tok_refresh_new"]

    # 5. POST /api/auth/device Device Flow init
    monkeypatch.setattr(
        web_mod,
        "initiate_device_authorization",
        lambda **kwargs: {
            "device_code": "dev_123",
            "user_code": "ABCD-1234",
            "verification_uri": "https://platform.singseq.com/device",
            "expires_in": 600,
            "interval": 5,
        },
    )
    dev_res = client.post("/api/auth/device", json={})
    assert dev_res.status_code == 200
    assert dev_res.json()["user_code"] == "ABCD-1234"
    assert dev_res.json()["product_code"] == "bidradar"


def test_search_skips_300s_cache_when_majority_sources_fail(client, monkeypatch):
    calls = {"count": 0}
    from bidradar import web as web_mod

    def flaky_search(self, keyword, days=7, sources=None, limit=50, apply_config_filters=True, timeout=None, fast=False):
        calls["count"] += 1
        live_hit = Tender(
            source="ted",
            external_id=f"T-{calls['count']}",
            title="Live TED Notice",
            publish_date=date.today().isoformat(),
            url="https://ted.europa.eu/en/notice/T-1",
        )
        # 2 out of 3 sources fail (>50%) -> must NOT be written to 300s cache
        warnings = [
            {"source": "ggzy", "error": "timeout"},
            {"source": "gd", "error": "timeout"},
        ]
        return [live_hit], warnings

    monkeypatch.setattr(Engine, "search", flaky_search)
    monkeypatch.setattr(web_mod, "_ORIG_ENGINE_SEARCH", flaky_search)

    r1 = client.get("/api/search", params={"mode": "live", "sources": "ted,ggzy,gd"})
    r2 = client.get("/api/search", params={"mode": "live", "sources": "ted,ggzy,gd"})
    assert r1.status_code == 200 and r2.status_code == 200
    assert r2.json()["cache_hit"] is False
    assert calls["count"] == 2


def test_detail_redirect_hop_ssrf_blocked(monkeypatch):
    import socket as _socket
    import httpx
    from bidradar import detail as detail_mod

    monkeypatch.setattr(
        _socket,
        "getaddrinfo",
        lambda host, port, type=0: [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})

    orig_client_cls = httpx.Client

    def fake_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return orig_client_cls(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", fake_client)
    with pytest.raises(detail_mod.URLValidationError):
        detail_mod._fetch_http("https://www.ggzy.gov.cn/deal/1.html")


def test_serverless_watches_block_anonymous_writes_and_cors_restricted(client, monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    list_res = client.get("/api/watches")
    assert list_res.status_code == 200
    assert list_res.json()["watches"] == []
    assert list_res.json()["storage"] == "browser_local"

    add_res = client.post(
        "/api/watches",
        json={"name": "anon-rule", "keywords": ["AI"]},
    )
    assert add_res.status_code == 401

    del_res = client.delete("/api/watches/anon-rule")
    assert del_res.status_code == 401

    # CORS must NOT echo untrusted origin or wildcard *
    cors_bad = client.get("/api/health", headers={"Origin": "https://evil.example"})
    assert cors_bad.headers.get("access-control-allow-origin") is None

    cors_ok = client.get("/api/health", headers={"Origin": "https://bidradar-eight.vercel.app"})
    assert cors_ok.headers.get("access-control-allow-origin") == "https://bidradar-eight.vercel.app"


def test_contains_any_and_watches_run_case_insensitive_english(client, monkeypatch):
    from bidradar.textutil import contains_any

    sample_text = "industry specific software package ... cloud licencií"
    assert contains_any(sample_text, ["Software", "Cloud"]) is True
    assert contains_any(sample_text, ["SOFTWARE"]) is True
    assert contains_any(sample_text, ["CLOUD"]) is True
    assert contains_any(sample_text, ["Blockchain"]) is False

    today = date.today().isoformat()

    def fake_search(self, keyword, days=7, sources=None, limit=50, apply_config_filters=True, timeout=None, fast=False):
        return [
            Tender(
                source="ted",
                external_id="TED-MIX-1",
                title="industry specific software package ... cloud licencií",
                publish_date=today,
                region="SVK",
                buyer="Ministry of Finance",
                currency="EUR",
                url="https://ted.europa.eu/en/notice/TED-MIX-1",
            ),
            Tender(
                source="ted",
                external_id="TED-MIX-2",
                title="Enterprise Software Maintenance Framework",
                publish_date=today,
                region="DEU",
                buyer="Bund",
                currency="EUR",
                url="https://ted.europa.eu/en/notice/TED-MIX-2",
            ),
        ], []

    monkeypatch.setattr(Engine, "search", fake_search)

    res_title = client.post(
        "/api/watches/run",
        json={
            "mode": "live",
            "days": 14,
            "watches": [
                {
                    "name": "Mixed Case Rule",
                    "keywords": ["Software", "Cloud"],
                    "regions": [],
                    "sources": ["ted"],
                    "exclude": [],
                    "min_amount": 0,
                    "enabled": True,
                }
            ],
        },
    )
    assert res_title.status_code == 200
    run_title = res_title.json()["runs"][0]
    assert run_title["matched"] == 2
    assert any("cloud licencií" in t["title"] for t in run_title["tenders"])

    res_upper = client.post(
        "/api/watches/run",
        json={
            "mode": "live",
            "days": 14,
            "watches": [
                {
                    "name": "Upper Software",
                    "keywords": ["Software"],
                    "sources": ["ted"],
                    "enabled": True,
                }
            ],
        },
    )
    res_lower = client.post(
        "/api/watches/run",
        json={
            "mode": "live",
            "days": 14,
            "watches": [
                {
                    "name": "Lower software",
                    "keywords": ["software"],
                    "sources": ["ted"],
                    "enabled": True,
                }
            ],
        },
    )
    assert res_upper.status_code == 200 and res_lower.status_code == 200
    assert res_upper.json()["runs"][0]["matched"] == res_lower.json()["runs"][0]["matched"] == 2


def test_get_auth_session_transparent_silent_refresh_and_cookie_clearing(client, monkeypatch):
    from bidradar import singseq_platform as sp
    from bidradar import web as web_mod

    monkeypatch.setenv("VERCEL", "1")
    refreshed_calls = []

    def fake_refresh(**kwargs):
        refreshed_calls.append(kwargs["refresh_token"])
        if kwargs["refresh_token"] == "bad_refresh":
            raise sp.PlatformAPIError(401, "invalid_grant")
        return {
            "access_token": "tok_access_rotated",
            "refresh_token": "tok_refresh_rotated",
            "expires_in": 3600,
        }

    def fake_me(**kwargs):
        if kwargs["access_token"] == "tok_access_expired":
            raise sp.PlatformAPIError(401, "expired")
        return {
            "id": "u_silent_1",
            "name": "静默续期用户",
            "email": "silent@singseq.com",
            "subject_id": "sub_silent",
        }

    monkeypatch.setattr(web_mod, "refresh_oauth_token", fake_refresh)
    monkeypatch.setattr(web_mod, "fetch_account_me", fake_me)
    monkeypatch.setattr(
        web_mod,
        "fetch_usage_balance",
        lambda **kwargs: [{"metric": "watch_scan", "remaining": 42}],
    )

    # Case 1: Missing ACCESS_COOKIE + valid REFRESH_COOKIE -> silent refresh succeeds and rotates Secure cookies
    client.cookies.clear()
    client.cookies.set(web_mod.REFRESH_COOKIE, "valid_refresh_1")
    r1 = client.get("/api/auth/session")
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["authenticated"] is True
    assert b1["user"]["display_name"] == "静默续期用户"
    assert b1["balance"][0]["remaining"] == 42
    set_cookies_1 = r1.headers.get_list("set-cookie")
    acc_cookie = [c for c in set_cookies_1 if f"{web_mod.ACCESS_COOKIE}=tok_access_rotated" in c][0]
    ref_cookie = [c for c in set_cookies_1 if f"{web_mod.REFRESH_COOKIE}=tok_refresh_rotated" in c][0]
    for c in (acc_cookie, ref_cookie):
        assert "HttpOnly" in c
        assert "Secure" in c
        assert "samesite=lax" in c.lower()

    # Case 2: Expired ACCESS_COOKIE (401 from /account/me) + valid REFRESH_COOKIE -> transparent refresh
    client.cookies.clear()
    client.cookies.set(web_mod.ACCESS_COOKIE, "tok_access_expired")
    client.cookies.set(web_mod.REFRESH_COOKIE, "valid_refresh_2")
    r2 = client.get("/api/auth/session")
    assert r2.status_code == 200
    assert r2.json()["authenticated"] is True
    assert refreshed_calls == ["valid_refresh_1", "valid_refresh_2"]

    # Case 3: Rejected REFRESH_COOKIE (400/401) -> clears session cookies and returns authenticated=False
    client.cookies.clear()
    client.cookies.set(web_mod.REFRESH_COOKIE, "bad_refresh")
    r3 = client.get("/api/auth/session")
    assert r3.status_code == 200
    assert r3.json()["authenticated"] is False
    set_cookies_3 = r3.headers.get_list("set-cookie")
    cleared = [c for c in set_cookies_3 if "Max-Age=0" in c]
    assert len(cleared) >= 2


def test_html_to_text_whitespace_and_yaml_site_truncated_snippet():
    from bidradar.sources.yaml_site import YamlSiteSource
    from bidradar.textutil import html_to_text

    raw_plain = "项目概况    江苏省   \u3000\t 招标公告   \n\n   预算金额：\u00a0\u00a0 500万元  "
    assert html_to_text(raw_plain) == "项目概况 江苏省 招标公告\n预算金额： 500万元"

    raw_html = "<div><p>第一段    多个空格\u3000文本</p><p>第二段\t\t内容</p></div>"
    assert html_to_text(raw_html) == "第一段 多个空格 文本\n第二段 内容"

    src = YamlSiteSource(
        {
            "id": "js",
            "name": "江苏省公共资源交易平台",
            "url": "https://jsggzy.jszwfw.gov.cn/api",
            "fields": {
                "external_id": "infoid",
                "title": "titlenew",
                "publish_date": "infodatepx",
                "content": "content",
                "url_template": "https://jsggzy.jszwfw.gov.cn{linkurl}",
            },
        }
    )
    try:
        # Short / truncated ES snippet -> summary only, content=None so /api/detail triggers enrichment
        t_short = src._map_item(
            {
                "infoid": "js-1",
                "titlenew": "江苏省政务云采购公告",
                "infodatepx": "2026-12-20 00:00:00",
                "content": "项目名称：   江苏省政务云采购   预算 500万元...",
                "linkurl": "/jyxx/003001/1.html",
            },
            ["%Y-%m-%d %H:%M:%S"],
        )
        assert t_short is not None
        assert t_short.content is None
        assert t_short.summary == "项目名称： 江苏省政务云采购 预算 500万元..."
        assert t_short.amount == 5_000_000.0

        # Long complete notice (>= 220 chars, no trailing ellipsis) -> keeps content
        full_body = "一、项目基本情况：" + ("江苏省公共资源交易中心采购详细说明。" * 20)
        t_full = src._map_item(
            {
                "infoid": "js-2",
                "titlenew": "完整正文公告",
                "infodatepx": "2026-12-20 00:00:00",
                "content": full_body,
                "linkurl": "/jyxx/003001/2.html",
            },
            ["%Y-%m-%d %H:%M:%S"],
        )
        assert t_full is not None
        assert t_full.content == full_body
        assert t_full.summary == full_body[:500]
    finally:
        src.close()


def test_cli_device_flow_login_whoami_and_logout(monkeypatch, tmp_path):
    from bidradar import cli as cli_mod
    from bidradar import singseq_platform as sp

    auth_file = tmp_path / "home_config" / "auth.json"
    monkeypatch.setenv("BIDRADAR_AUTH_FILE", str(auth_file))
    monkeypatch.setattr(cli_mod.time, "sleep", lambda _s: None)

    poll_state = {"calls": 0}

    monkeypatch.setattr(
        cli_mod,
        "start_device_authorization",
        lambda **kwargs: {
            "device_code": "dev_cli_1",
            "user_code": "BRDR-9988",
            "verification_uri": "https://platform.singseq.com/device",
            "expires_in": 300,
            "interval": 1,
        },
    )

    def fake_poll(**kwargs):
        poll_state["calls"] += 1
        if poll_state["calls"] == 1:
            raise sp.PlatformAPIError(400, "authorization_pending", payload={"error": "authorization_pending"})
        return {
            "access_token": "cli_access_1",
            "refresh_token": "cli_refresh_1",
            "token_type": "Bearer",
            "expires_in": 3600,
        }

    def fake_me(**kwargs):
        if kwargs["access_token"] == "cli_access_1":
            return {"id": "u_cli_1", "name": "CLI工程师", "email": "cli@singseq.com", "subject_id": "sub_cli"}
        if kwargs["access_token"] == "cli_access_expired":
            raise sp.PlatformAPIError(401, "expired")
        if kwargs["access_token"] == "cli_access_2":
            return {"id": "u_cli_1", "name": "CLI工程师", "email": "cli@singseq.com", "subject_id": "sub_cli"}
        raise sp.PlatformAPIError(401, "unauthorized")

    monkeypatch.setattr(cli_mod, "poll_device_token", fake_poll)
    monkeypatch.setattr(cli_mod, "fetch_account_me", fake_me)
    monkeypatch.setattr(
        cli_mod,
        "fetch_usage_balance",
        lambda **kwargs: [{"metric": "watch_scan", "remaining": 88}],
    )
    monkeypatch.setattr(
        cli_mod,
        "refresh_oauth_token",
        lambda **kwargs: {
            "access_token": "cli_access_2",
            "refresh_token": "cli_refresh_2",
            "expires_in": 3600,
        },
    )
    revoked = []
    monkeypatch.setattr(cli_mod, "revoke_oauth_token", lambda **kwargs: revoked.append(kwargs["token"]) or True)

    runner = CliRunner()

    # 1. bidradar login --no-browser
    login_res = runner.invoke(cli_app, ["login", "--no-browser"])
    assert login_res.exit_code == 0, login_res.stdout
    assert "BRDR-9988" in login_res.stdout
    assert "CLI工程师" in login_res.stdout
    assert auth_file.exists()
    saved = json.loads(auth_file.read_text(encoding="utf-8"))
    assert saved["access_token"] == "cli_access_1"
    assert saved["refresh_token"] == "cli_refresh_1"

    # 2. bidradar whoami --json (with expired access token -> triggers transparent refresh)
    saved["access_token"] = "cli_access_expired"
    auth_file.write_text(json.dumps(saved), encoding="utf-8")
    who_res = runner.invoke(cli_app, ["whoami", "--json"])
    assert who_res.exit_code == 0, who_res.stdout
    who_data = json.loads(who_res.stdout)
    assert who_data["authenticated"] is True
    assert who_data["user"]["display_name"] == "CLI工程师"
    assert who_data["balance"][0]["remaining"] == 88
    refreshed_saved = json.loads(auth_file.read_text(encoding="utf-8"))
    assert refreshed_saved["access_token"] == "cli_access_2"

    # 3. bidradar logout revokes refresh token & removes file
    out_res = runner.invoke(cli_app, ["logout"])
    assert out_res.exit_code == 0, out_res.stdout
    assert revoked == ["cli_refresh_2"]
    assert not auth_file.exists()


def test_design_tokens_mobile_cascade_and_watch_dedupe_guards(client):
    css = client.get("/static/styles.css").text
    html = client.get("/").text
    js = client.get("/static/app.js").text
    fav = client.get("/favicon.ico").text

    # DESIGN.md color tokens & monospace tabular-nums
    for token in ("#FBFCFD", "#11182C", "#154571", "#4E6F8A", "#D0D6DD", "#494752", "#64676C"):
        assert token in css
    assert "JetBrains Mono" in css
    assert "@font-face" in css
    assert "/static/fonts/inter-latin-wght-normal.woff2" in css
    assert "/static/fonts/jetbrains-mono-latin-wght-normal.woff2" in css
    f_inter = client.get("/static/fonts/inter-latin-wght-normal.woff2")
    f_mono = client.get("/static/fonts/jetbrains-mono-latin-wght-normal.woff2")
    assert f_inter.status_code == 200 and f_inter.headers.get("content-type") == "font/woff2"
    assert f_mono.status_code == 200 and f_mono.headers.get("content-type") == "font/woff2"
    assert "#154571" in fav
    assert "%23154571" in html

    # Dialog autofocus on field #1 (#w-name), not field #2 (#w-keywords)
    assert 'id="w-name"' in html and 'placeholder="例如：华南人工智能与政务云" autofocus' in html
    assert 'id="w-keywords" name="keywords" required placeholder="例如：人工智能, 算力, 网络安全">' in html

    # Mobile cascade: no min-height: 36px rule AFTER @media (max-width: 640px)
    mobile_idx = css.index("@media (max-width: 640px)")
    assert "min-height: 36px" not in css[mobile_idx:]
    assert "min-height: 44px" in css[mobile_idx:]

    # Watch deduplication, honest sqlite_tmp copy & checked fetch
    assert "seenHitIds" in js
    assert "hydrateCloudWatches" in js
    assert "watch-storage-note" in html
    assert "BidRadar-v1.1.0-win64.exe" in html
    assert "当前为无状态云端演示环境，监控规则保存在本机浏览器（登录奇点序列账号可同步身份与额度）" in js


def test_ggzy_portal_shell_footer_noise_stripped():
    from bidradar.detail import _clean_extracted_content, _parse_generic

    html = """
    <html><body>
      <div class="detail-content">
        <p>一、项目基本情况</p>
        <p>项目名称：国家政务算力基础设施公开招标公告</p>
        <p>预算金额：680万元</p>
        <p>阅读次数：128</p>
        <p>添加收藏</p>
        <p>【我要打印】</p>
        <p>【关闭】</p>
        <p>|</p>
        <p>主办：国家信息中心</p>
        <p>指导单位：国家发展和改革委员会</p>
        <p>邮政编码：100045</p>
      </div>
    </body></html>
    """
    parsed = _parse_generic(html, "https://www.ggzy.gov.cn/information/html/a/999.shtml")
    assert "国家政务算力基础设施公开招标公告" in parsed.content
    assert "680万元" in parsed.content
    for noise in ("主办：", "指导单位", "邮政编码", "添加收藏", "【我要打印】", "【关闭】", "阅读次数"):
        assert noise not in parsed.content
    assert "\n|\n" not in f"\n{parsed.content}\n"

    only_noise = _clean_extracted_content("主办:某中心\n指导单位：某委\n邮政编码：100000\n|\n【我要打印】\n【关闭】")
    assert only_noise == ""


def test_watches_silent_refresh_and_enabled_persistence(client, monkeypatch):
    from bidradar import singseq_platform as sp
    from bidradar import web as web_mod

    monkeypatch.setenv("VERCEL", "1")
    refresh_calls = []

    def fake_refresh(**kwargs):
        refresh_calls.append(kwargs["refresh_token"])
        if kwargs["refresh_token"] == "bad_ref":
            raise sp.PlatformAPIError(401, "invalid_grant")
        return {
            "access_token": "tok_acc_fresh",
            "refresh_token": "tok_ref_fresh",
            "expires_in": 3600,
        }

    def fake_me(**kwargs):
        if kwargs["access_token"] == "tok_acc_expired":
            raise sp.PlatformAPIError(401, "expired")
        if kwargs["access_token"] == "tok_acc_fresh":
            return {"id": "u_watch_1", "name": "规则用户", "email": "w@singseq.com", "subject_id": "sub_w1"}
        raise sp.PlatformAPIError(401, "unauthorized")

    monkeypatch.setattr(web_mod, "refresh_oauth_token", fake_refresh)
    monkeypatch.setattr(web_mod, "fetch_account_me", fake_me)

    # POST /api/watches with expired access cookie + valid refresh cookie -> silent refresh rotates cookies and persists enabled=False
    client.cookies.clear()
    client.cookies.set(web_mod.ACCESS_COOKIE, "tok_acc_expired")
    client.cookies.set(web_mod.REFRESH_COOKIE, "ref_1")
    post_res = client.post(
        "/api/watches",
        json={"name": "静默续期规则", "keywords": ["算力"], "enabled": False},
    )
    assert post_res.status_code == 200
    assert post_res.json()["watch"]["enabled"] is False
    post_cookies = post_res.headers.get_list("set-cookie")
    assert any(f"{web_mod.ACCESS_COOKIE}=tok_acc_fresh" in c for c in post_cookies)
    assert any(f"{web_mod.REFRESH_COOKIE}=tok_ref_fresh" in c for c in post_cookies)

    # GET /api/watches with the rotated fresh access cookie reflects persisted enabled=False
    client.cookies.clear()
    client.cookies.set(web_mod.ACCESS_COOKIE, "tok_acc_fresh")
    get_res = client.get("/api/watches")
    assert get_res.status_code == 200
    assert get_res.json()["watches"][0]["enabled"] is False

    # PATCH /api/watches/{name} with missing access cookie + valid refresh cookie -> rotates cookies and updates enabled=True
    client.cookies.clear()
    client.cookies.set(web_mod.REFRESH_COOKIE, "ref_2")
    patch_res = client.patch("/api/watches/静默续期规则", json={"enabled": True})
    assert patch_res.status_code == 200
    assert patch_res.json()["updated"] is True
    assert patch_res.json()["watch"]["enabled"] is True
    patch_cookies = patch_res.headers.get_list("set-cookie")
    assert any(f"{web_mod.ACCESS_COOKIE}=tok_acc_fresh" in c for c in patch_cookies)

    # Invalid refresh token on PATCH -> 401 and clears cookies
    client.cookies.clear()
    client.cookies.set(web_mod.REFRESH_COOKIE, "bad_ref")
    bad_patch = client.patch("/api/watches/静默续期规则", json={"enabled": False})
    assert bad_patch.status_code == 401
    assert any("Max-Age=0" in c for c in bad_patch.headers.get_list("set-cookie"))
    assert refresh_calls == ["ref_1", "ref_2", "bad_ref"]


def test_cli_whoami_json_error_and_sources_and_mcp_list_sources(monkeypatch, tmp_path):
    from bidradar import cli as cli_mod
    from bidradar import mcp_server as mcp_mod
    from bidradar import singseq_platform as sp

    auth_file = tmp_path / "auth.json"
    monkeypatch.setenv("BIDRADAR_AUTH_FILE", str(auth_file))
    monkeypatch.setenv("BIDRADAR_DB", str(tmp_path / "cli_mcp.db"))

    # 1. Expired access + failed refresh -> whoami --json MUST emit valid JSON
    auth_file.write_text(
        json.dumps({"access_token": "expired_tok", "refresh_token": "bad_ref_tok", "product_code": "bidradar"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(cli_mod, "fetch_account_me", lambda **kwargs: (_ for _ in ()).throw(sp.PlatformAPIError(401, "expired")))
    monkeypatch.setattr(cli_mod, "refresh_oauth_token", lambda **kwargs: (_ for _ in ()).throw(sp.PlatformAPIError(401, "invalid_grant")))

    runner = CliRunner()
    res_expired = runner.invoke(cli_app, ["whoami", "--json"])
    assert res_expired.exit_code == 1
    parsed = json.loads(res_expired.stdout)
    assert parsed["authenticated"] is False
    assert parsed["reason_code"] == "session_expired"
    assert not auth_file.exists()

    # 2. Expired access without refresh token -> whoami --json MUST emit valid JSON
    auth_file.write_text(
        json.dumps({"access_token": "expired_tok", "refresh_token": "", "product_code": "bidradar"}),
        encoding="utf-8",
    )
    res_no_ref = runner.invoke(cli_app, ["whoami", "--json"])
    assert res_no_ref.exit_code == 1
    parsed_no_ref = json.loads(res_no_ref.stdout)
    assert parsed_no_ref["authenticated"] is False

    # 3. bidradar sources includes worldbank description
    src_res = runner.invoke(cli_app, ["sources"])
    assert src_res.exit_code == 0
    assert "worldbank" in src_res.stdout
    assert "世界银行" in src_res.stdout

    # 4. MCP list_sources() includes YAML provincial sites (gd, js, zj) and worldbank
    mcp_sources = json.loads(mcp_mod.list_sources())
    mcp_ids = {item["id"] for item in mcp_sources}
    for expected in ("gd", "js", "zj", "worldbank", "ted", "ggzy"):
        assert expected in mcp_ids


def test_round4_watch_validation_pydantic_bounds_and_no_store(client, monkeypatch):
    # 1. Whitespace-only name, slash in name, and empty/whitespace keywords -> 422
    assert client.post("/api/watches", json={"name": "   ", "keywords": ["AI"]}).status_code == 422
    assert client.post("/api/watches", json={"name": "foo/bar", "keywords": ["AI"]}).status_code == 422
    assert client.post("/api/watches", json={"name": "有效规则", "keywords": []}).status_code == 422
    assert client.post("/api/watches", json={"name": "有效规则", "keywords": ["  ", "\t"]}).status_code == 422

    # Valid rule trims whitespace around name & keywords and returns Cache-Control: no-store
    ok_post = client.post(
        "/api/watches",
        json={"name": "  算力规则  ", "keywords": [" 人工智能 ", "", "  算力"]},
    )
    assert ok_post.status_code == 200
    assert "no-store" in (ok_post.headers.get("cache-control") or "")
    assert ok_post.json()["watch"]["name"] == "算力规则"
    assert ok_post.json()["watch"]["keywords"] == ["人工智能", "算力"]

    # GET / PATCH / DELETE /api/watches all return Cache-Control: no-store
    get_res = client.get("/api/watches")
    assert get_res.status_code == 200
    assert "no-store" in (get_res.headers.get("cache-control") or "")

    bad_patch = client.patch("/api/watches/算力规则", json={"keywords": ["   "]})
    assert bad_patch.status_code == 422

    ok_patch = client.patch("/api/watches/算力规则", json={"enabled": False})
    assert ok_patch.status_code == 200
    assert "no-store" in (ok_patch.headers.get("cache-control") or "")

    del_res = client.delete("/api/watches/算力规则")
    assert del_res.status_code == 200
    assert "no-store" in (del_res.headers.get("cache-control") or "")

    # Serverless anonymous GET /api/watches must also carry Cache-Control: no-store
    monkeypatch.setenv("VERCEL", "1")
    anon_get = client.get("/api/watches")
    assert anon_get.status_code == 200
    assert "no-store" in (anon_get.headers.get("cache-control") or "")
    monkeypatch.delenv("VERCEL", raising=False)

    # 2. Explicit Pydantic bounds on ExportRequest & WatchRunRequest
    assert client.post("/api/export", json={"format": "csv", "days": 366}).status_code == 422
    assert client.post("/api/export", json={"format": "csv", "days": -1}).status_code == 422
    assert client.post("/api/export", json={"format": "csv", "limit": 0}).status_code == 422
    assert client.post("/api/export", json={"format": "csv", "limit": 501}).status_code == 422
    assert client.post("/api/export", json={"format": "csv", "rows": [{"id": str(i)} for i in range(1001)]}).status_code == 422

    too_many_watches = [{"name": f"rule-{i}", "keywords": ["AI"]} for i in range(21)]
    assert client.post("/api/watches/run", json={"watches": too_many_watches}).status_code == 422
    assert client.post("/api/watches/run", json={"days": 366}).status_code == 422
    assert client.post("/api/watches/run", json={"days": -1}).status_code == 422


def test_round4_sanitize_return_to_control_chars_and_open_redirect(client, monkeypatch):
    from bidradar import singseq_platform as sp

    for bad in (
        "/\t/evil.example",
        "/\n/evil.example",
        "/\r/evil.example",
        "\t//evil.example",
        "/\x00/evil.example",
        "/\x7f/evil.example",
        "/\\evil.example",
        "//evil.example",
        "https://evil.example",
    ):
        assert sp.sanitize_return_to(bad) == "/", f"failed to reject {bad!r}"

    assert sp.sanitize_return_to("/?tab=watches") == "/?tab=watches"
    assert sp.sanitize_return_to("/") == "/"

    # End-to-end via /api/auth/login with %09 and %0A encoded control chars
    monkeypatch.setenv("VERCEL", "1")
    for encoded in ("%2F%09%2Fevil.example", "%2F%0A%2Fevil.example"):
        res = client.get(f"/api/auth/login?return_to={encoded}", follow_redirects=False)
        assert res.status_code == 302
        return_cookies = [c for c in res.headers.get_list("set-cookie") if "bidradar_platform_oauth_return=" in c]
        assert return_cookies
        assert return_cookies[0].startswith(('bidradar_platform_oauth_return=/', 'bidradar_platform_oauth_return="/"'))
        assert "evil.example" not in return_cookies[0]


def test_round4_version_alignment_a11y_tabs_focus_and_dialog_footer(client):
    from pathlib import Path

    from bidradar import __version__

    root = Path(__file__).resolve().parents[1]
    assert __version__ == "1.1.0"
    assert 'version = "1.1.0"' in (root / "pyproject.toml").read_text(encoding="utf-8")
    assert (root / "CHANGELOG.md").read_text(encoding="utf-8").splitlines()[2].startswith("## 1.1.0 ")
    health = client.get("/api/health").json()
    assert health["version"] == "1.1.0"

    css = client.get("/static/styles.css").text
    html = client.get("/").text
    js = client.get("/static/app.js").text

    # High-contrast focus-visible ring inside dark .topbar
    assert ".topbar :focus-visible" in css
    assert "#93c5fd" in css

    # Complete ARIA Tabs with aria-controls & roving tabindex
    for tab_id, panel_id, ti in (
        ("tab-radar", "panel-radar", "0"),
        ("tab-watches", "panel-watches", "-1"),
        ("tab-saved", "panel-saved", "-1"),
    ):
        assert f'id="{tab_id}"' in html
        assert f'aria-controls="{panel_id}"' in html
        assert f'aria-controls="{panel_id}" tabindex="{ti}"' in html
    assert 't.setAttribute("tabindex", active ? "0" : "-1")' in js

    # Flush #watch-dialog footer outside <form id="watch-form"> & distinct header 关闭 button
    dialog_section = html[html.index('id="watch-dialog"') : html.index("</dialog>", html.index('id="watch-dialog"'))]
    assert 'aria-label="关闭弹窗">关闭</button>' in dialog_section
    assert dialog_section.index("</form>", dialog_section.index('id="watch-form"')) < dialog_section.index('<footer class="dialog-footer">')
    assert 'type="submit" form="watch-form"' in dialog_section
    assert "if (!rule.name || rule.name.includes(\"/\"))" in js
    assert "if (!rule.keywords.length)" in js


def test_round5_sanitize_return_to_dot_segments_and_c1_controls(client, monkeypatch):
    from urllib.parse import quote

    from bidradar import singseq_platform as sp

    for bad in (
        "/.//evil.example",
        "/..//evil.example",
        "/a/..//evil.example",
        "/%2e%2e//evil.example",
        "/%2E//evil.example",
        "/a/b/../..//evil.example",
        "/.//",
        "/\x85/evil.example",
        "/\x80/evil.example",
        "/\x9f/evil.example",
        "/%C2%85/evil.example",
        "/%c2%80/evil.example",
        "/%C2%9F/evil.example",
        "/%09/evil.example",
        "/%7f/evil.example",
        "/%5cevil.example",
    ):
        assert sp.sanitize_return_to(bad) == "/", f"failed to reject {bad!r}"

    for good in (
        "/",
        "/?tab=watches",
        "/?q=%E7%AE%97%E5%8A%9B",
        "/v1.0/status?ok=1",
    ):
        assert sp.sanitize_return_to(good) == good, f"wrongly rejected {good!r}"

    monkeypatch.setenv("VERCEL", "1")
    for raw_target in ("/.//evil.example", "/a/..//evil.example", "/%C2%85/evil.example"):
        encoded = quote(raw_target, safe="")
        res = client.get(f"/api/auth/login?return_to={encoded}", follow_redirects=False)
        assert res.status_code == 302
        return_cookies = [
            c for c in res.headers.get_list("set-cookie") if "bidradar_platform_oauth_return=" in c
        ]
        assert return_cookies
        assert return_cookies[0].startswith(
            ("bidradar_platform_oauth_return=/", 'bidradar_platform_oauth_return="/"')
        )
        assert "evil.example" not in return_cookies[0]


def test_round5_csrf_same_origin_guard_on_auth_and_watches(client, monkeypatch):
    from bidradar import web as web_mod

    monkeypatch.setattr(
        web_mod,
        "refresh_oauth_token",
        lambda **kwargs: {
            "access_token": "tok_acc_csrf",
            "refresh_token": "tok_ref_csrf",
            "expires_in": 3600,
        },
    )
    monkeypatch.setattr(
        web_mod,
        "fetch_account_me",
        lambda **kwargs: {
            "id": "u_csrf_1",
            "name": "CSRF用户",
            "email": "csrf@singseq.com",
            "subject_id": "sub_csrf",
        },
    )
    monkeypatch.setattr(web_mod, "fetch_usage_balance", lambda **kwargs: [])
    monkeypatch.setattr(web_mod, "revoke_oauth_token", lambda **kwargs: True)

    client.cookies.clear()
    client.cookies.set(web_mod.ACCESS_COOKIE, "tok_acc_csrf")
    client.cookies.set(web_mod.REFRESH_COOKIE, "tok_ref_csrf")

    # Cross-site headers -> 403 on POST/DELETE /api/auth/session and POST/PATCH/DELETE /api/watches
    bad_headers_list = [
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Referer": "https://evil.example/attack.html"},
    ]
    for bad_hdr in bad_headers_list:
        r_post_auth = client.post("/api/auth/session", headers=bad_hdr)
        assert r_post_auth.status_code == 403, bad_hdr
        assert "no-store" in (r_post_auth.headers.get("cache-control") or "")

        r_del_auth = client.delete("/api/auth/session", headers=bad_hdr)
        assert r_del_auth.status_code == 403, bad_hdr

        r_post_w = client.post(
            "/api/watches",
            json={"name": "csrf-rule", "keywords": ["AI"]},
            headers=bad_hdr,
        )
        assert r_post_w.status_code == 403, bad_hdr

        r_patch_w = client.patch(
            "/api/watches/csrf-rule",
            json={"enabled": False},
            headers=bad_hdr,
        )
        assert r_patch_w.status_code == 403, bad_hdr

        r_del_w = client.delete("/api/watches/csrf-rule", headers=bad_hdr)
        assert r_del_w.status_code == 403, bad_hdr

    # Same-origin browser requests succeed
    same_origin = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    assert client.post("/api/auth/session", headers=same_origin).status_code == 200
    assert (
        client.post(
            "/api/watches",
            json={"name": "same-origin-rule", "keywords": ["算力"]},
            headers=same_origin,
        ).status_code
        == 200
    )
    assert (
        client.patch(
            "/api/watches/same-origin-rule",
            json={"enabled": False},
            headers=same_origin,
        ).status_code
        == 200
    )
    assert client.delete("/api/watches/same-origin-rule", headers=same_origin).status_code == 200
    assert client.delete("/api/auth/session", headers=same_origin).status_code == 200

    # Non-browser client without Origin/Sec-Fetch-Site/Referer still allowed
    client.cookies.set(web_mod.REFRESH_COOKIE, "tok_ref_csrf")
    assert client.post("/api/auth/session").status_code == 200


def test_round5_auth_session_empty_access_token_502_and_rotated_refresh_preserved(client, monkeypatch):
    from bidradar import singseq_platform as sp
    from bidradar import web as web_mod

    monkeypatch.setenv("VERCEL", "1")
    me_calls: list[str] = []

    # 1. Empty access_token from refresh_oauth_token -> 502 without calling fetch_account_me
    monkeypatch.setattr(
        web_mod,
        "refresh_oauth_token",
        lambda **kwargs: {"access_token": "", "refresh_token": "rot_ref_only", "expires_in": 3600},
    )
    monkeypatch.setattr(
        web_mod,
        "fetch_account_me",
        lambda **kwargs: me_calls.append(kwargs["access_token"]) or {"id": "u1"},
    )
    client.cookies.clear()
    client.cookies.set(web_mod.REFRESH_COOKIE, "old_ref_0")
    res_empty = client.post("/api/auth/session")
    assert res_empty.status_code == 502
    assert "no-store" in (res_empty.headers.get("cache-control") or "")
    assert "访问令牌" in res_empty.json()["detail"]
    assert me_calls == []
    assert any(f"{web_mod.REFRESH_COOKIE}=rot_ref_only" in c for c in res_empty.headers.get_list("set-cookie"))

    # 2. POST /api/auth/session: rotated tokens + transient 503 from fetch_account_me -> 503 AND rotated cookies persisted
    monkeypatch.setattr(
        web_mod,
        "refresh_oauth_token",
        lambda **kwargs: {
            "access_token": "rot_acc_503",
            "refresh_token": "rot_ref_503",
            "expires_in": 3600,
        },
    )
    monkeypatch.setattr(
        web_mod,
        "fetch_account_me",
        lambda **kwargs: (_ for _ in ()).throw(sp.PlatformAPIError(503, "upstream down")),
    )
    client.cookies.clear()
    client.cookies.set(web_mod.REFRESH_COOKIE, "old_ref_1")
    res_post_503 = client.post("/api/auth/session")
    assert res_post_503.status_code == 503
    assert "no-store" in (res_post_503.headers.get("cache-control") or "")
    post_cookies = res_post_503.headers.get_list("set-cookie")
    assert any(f"{web_mod.ACCESS_COOKIE}=rot_acc_503" in c for c in post_cookies)
    assert any(f"{web_mod.REFRESH_COOKIE}=rot_ref_503" in c for c in post_cookies)

    # 3. GET /api/auth/session silent refresh: rotated tokens + transient 503 -> 503 AND rotated cookies persisted
    client.cookies.clear()
    client.cookies.set(web_mod.REFRESH_COOKIE, "old_ref_2")
    res_get_503 = client.get("/api/auth/session")
    assert res_get_503.status_code == 503
    get_cookies = res_get_503.headers.get_list("set-cookie")
    assert any(f"{web_mod.ACCESS_COOKIE}=rot_acc_503" in c for c in get_cookies)
    assert any(f"{web_mod.REFRESH_COOKIE}=rot_ref_503" in c for c in get_cookies)

    # 4. _resolve_authenticated_user on POST /api/watches: rotated tokens + transient 503 -> rotated cookies preserved on 401 fallback
    client.cookies.clear()
    client.cookies.set(web_mod.REFRESH_COOKIE, "old_ref_3")
    res_watch_503 = client.post("/api/watches", json={"name": "transient-rule", "keywords": ["AI"]})
    assert res_watch_503.status_code == 401
    watch_cookies = res_watch_503.headers.get_list("set-cookie")
    assert any(f"{web_mod.ACCESS_COOKIE}=rot_acc_503" in c for c in watch_cookies)
    assert any(f"{web_mod.REFRESH_COOKIE}=rot_ref_503" in c for c in watch_cookies)

    # 5. Auth error (401) from fetch_account_me still clears session cookies
    monkeypatch.setattr(
        web_mod,
        "fetch_account_me",
        lambda **kwargs: (_ for _ in ()).throw(sp.PlatformAPIError(401, "invalid_token")),
    )
    client.cookies.clear()
    client.cookies.set(web_mod.REFRESH_COOKIE, "old_ref_4")
    res_401 = client.post("/api/auth/session")
    assert res_401.status_code == 401
    cleared = [c for c in res_401.headers.get_list("set-cookie") if "Max-Age=0" in c]
    assert len(cleared) >= 2


def test_round5_watches_run_no_store_and_frontend_restore_and_dialog_polish(client, monkeypatch):
    # 1. POST /api/watches/run unconditionally carries Cache-Control: no-store
    r_inline = client.post(
        "/api/watches/run",
        json={
            "mode": "fallback",
            "days": 14,
            "watches": [{"name": "缓存测试", "keywords": ["算力"], "enabled": True}],
        },
    )
    assert r_inline.status_code == 200
    assert "no-store" in (r_inline.headers.get("cache-control") or "")

    monkeypatch.setenv("VERCEL", "1")
    client.cookies.clear()
    r_anon = client.post("/api/watches/run", json={"mode": "fallback", "days": 14})
    assert r_anon.status_code == 200
    assert r_anon.json() == {"runs": []}
    assert "no-store" in (r_anon.headers.get("cache-control") or "")
    monkeypatch.delenv("VERCEL", raising=False)

    # 2. #w-name maxlength="120" and no duplicate showToast(msg) inside #watch-form inline validation
    html = client.get("/").text
    js = client.get("/static/app.js").text
    assert 'id="w-name" name="name" required maxlength="120"' in html
    watch_form_start = js.index('document.getElementById("watch-form").addEventListener("submit"')
    watch_form_validation = js[watch_form_start : js.index('setWatchFormError("");', watch_form_start)]
    assert "setWatchFormError(msg)" in watch_form_validation
    assert "showToast(msg)" not in watch_form_validation

    # 3. Workspace JSON restore validation & shared 20-rule cap
    assert "const MAX_WATCHES = 20;" in js
    restore_start = js.index('restoreInput?.addEventListener("change"')
    restore_end = js.index('window.addEventListener("keydown"', restore_start)
    restore_block = js[restore_start:restore_end]
    assert "state.watches.length >= MAX_WATCHES" in restore_block
    assert "trimmedName.length > 120 || trimmedName.includes(\"/\")" in restore_block
    assert "if (!keywords.length)" in restore_block
    assert "existingNames.has(trimmedName)" in restore_block
    assert "skippedInvalidWatches" in restore_block
    assert "skippedCappedWatches" in restore_block


def _cookie_names(response) -> list[str]:
    return [c.split("=", 1)[0].strip() for c in response.headers.get_list("set-cookie")]


def test_round6_rfc6265_unique_set_cookie_and_callback_logout_csrf_hardening(client, monkeypatch):
    from urllib.parse import parse_qs, urlparse

    from bidradar import singseq_platform as sp
    from bidradar import web as web_mod

    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setattr(
        web_mod,
        "fetch_account_me",
        lambda **kwargs: {
            "id": "u_r6_1",
            "name": "RFC用户",
            "email": "r6@singseq.com",
            "subject_id": "sub_r6",
        },
    )
    monkeypatch.setattr(web_mod, "fetch_usage_balance", lambda **kwargs: [])
    monkeypatch.setattr(web_mod, "revoke_oauth_token", lambda **kwargs: True)

    # 1. GET /api/auth/login preserves active session cookies & emits unique Set-Cookie names
    client.cookies.clear()
    client.cookies.set(web_mod.ACCESS_COOKIE, "active_access_tok")
    client.cookies.set(web_mod.REFRESH_COOKIE, "active_refresh_tok")
    login_res = client.get("/api/auth/login?return_to=%2F", follow_redirects=False)
    assert login_res.status_code == 302
    login_names = _cookie_names(login_res)
    assert len(login_names) == len(set(login_names))
    assert web_mod.ACCESS_COOKIE not in login_names
    assert web_mod.REFRESH_COOKIE not in login_names
    state_val = parse_qs(urlparse(login_res.headers["location"]).query)["state"][0]

    # 2. GET /auth/callback?error=access_denied WITHOUT valid state -> 400, zero session cookies cleared
    client.cookies.clear()
    client.cookies.set(web_mod.ACCESS_COOKIE, "active_access_tok")
    client.cookies.set(web_mod.REFRESH_COOKIE, "active_refresh_tok")
    err_no_state = client.get(
        "/auth/callback?error=access_denied&error_description=phishing+injected+text",
        follow_redirects=False,
    )
    assert err_no_state.status_code == 400
    assert "no-store" in (err_no_state.headers.get("cache-control") or "")
    err_no_state_names = _cookie_names(err_no_state)
    assert len(err_no_state_names) == len(set(err_no_state_names))
    assert web_mod.ACCESS_COOKIE not in err_no_state_names
    assert web_mod.REFRESH_COOKIE not in err_no_state_names

    # Mismatched state on ?error=... -> 400, zero session cookies cleared
    client.cookies.set(web_mod.OAUTH_STATE_COOKIE, state_val)
    err_bad_state = client.get(
        "/auth/callback?error=access_denied&state=wrong_state",
        follow_redirects=False,
    )
    assert err_bad_state.status_code == 400
    assert web_mod.ACCESS_COOKIE not in _cookie_names(err_bad_state)
    assert web_mod.REFRESH_COOKIE not in _cookie_names(err_bad_state)

    # 3. GET /auth/callback?error=... WITH valid state -> bounded auth_error, never reflects error_description, preserves session
    client.cookies.set(web_mod.OAUTH_STATE_COOKIE, state_val)
    client.cookies.set(web_mod.OAUTH_VERIFIER_COOKIE, "v" * 48)
    client.cookies.set(web_mod.OAUTH_RETURN_COOKIE, "/?tab=watches")
    err_valid = client.get(
        f"/auth/callback?error=access_denied&error_description=Injected+Spoof+Msg&state={state_val}",
        follow_redirects=False,
    )
    assert err_valid.status_code == 302
    assert err_valid.headers["location"] == "/?tab=watches&auth_error=access_denied"
    assert "Injected" not in err_valid.headers["location"]
    err_valid_names = _cookie_names(err_valid)
    assert len(err_valid_names) == len(set(err_valid_names))
    assert web_mod.ACCESS_COOKIE not in err_valid_names
    assert web_mod.REFRESH_COOKIE not in err_valid_names

    # Unknown error code maps to bounded "oauth_error"
    client.cookies.set(web_mod.OAUTH_STATE_COOKIE, state_val)
    client.cookies.set(web_mod.OAUTH_RETURN_COOKIE, "/")
    err_unknown = client.get(
        f"/auth/callback?error=arbitrary_untrusted_code&state={state_val}",
        follow_redirects=False,
    )
    assert err_unknown.status_code == 302
    assert err_unknown.headers["location"] == "/?auth_error=oauth_error"
    assert web_mod.ACCESS_COOKIE not in _cookie_names(err_unknown)
    assert web_mod.REFRESH_COOKIE not in _cookie_names(err_unknown)

    # 4. Token-exchange failure on /auth/callback clears only OAuth cookies, never active session
    monkeypatch.setattr(
        web_mod,
        "exchange_authorization_code",
        lambda **kwargs: (_ for _ in ()).throw(sp.PlatformAPIError(502, "upstream_failed")),
    )
    client.cookies.set(web_mod.OAUTH_STATE_COOKIE, state_val)
    client.cookies.set(web_mod.OAUTH_VERIFIER_COOKIE, "v" * 48)
    client.cookies.set(web_mod.OAUTH_RETURN_COOKIE, "/")
    fail_cb = client.get(f"/auth/callback?code=badcode&state={state_val}", follow_redirects=False)
    assert fail_cb.status_code == 502
    fail_names = _cookie_names(fail_cb)
    assert len(fail_names) == len(set(fail_names))
    assert web_mod.ACCESS_COOKIE not in fail_names
    assert web_mod.REFRESH_COOKIE not in fail_names

    # 5. GET /auth/callback WITH refresh_token -> RFC 6265 unique Set-Cookie names
    monkeypatch.setattr(
        web_mod,
        "exchange_authorization_code",
        lambda **kwargs: {
            "access_token": "tok_r6_acc_1",
            "refresh_token": "tok_r6_ref_1",
            "expires_in": 3600,
        },
    )
    client.cookies.set(web_mod.OAUTH_STATE_COOKIE, state_val)
    client.cookies.set(web_mod.OAUTH_VERIFIER_COOKIE, "v" * 48)
    client.cookies.set(web_mod.OAUTH_RETURN_COOKIE, "/?signed_in=1")
    ok_with_ref = client.get(f"/auth/callback?code=good1&state={state_val}", follow_redirects=False)
    assert ok_with_ref.status_code == 302
    names_with_ref = _cookie_names(ok_with_ref)
    assert len(names_with_ref) == len(set(names_with_ref))
    assert web_mod.ACCESS_COOKIE in names_with_ref
    assert web_mod.REFRESH_COOKIE in names_with_ref
    ref_hdr_1 = [c for c in ok_with_ref.headers.get_list("set-cookie") if c.startswith(f"{web_mod.REFRESH_COOKIE}=")][0]
    assert "tok_r6_ref_1" in ref_hdr_1
    assert "Max-Age=0" not in ref_hdr_1

    # 6. GET /auth/callback WITHOUT refresh_token -> RFC 6265 unique Set-Cookie names, single Max-Age=0 for REFRESH_COOKIE
    monkeypatch.setattr(
        web_mod,
        "exchange_authorization_code",
        lambda **kwargs: {
            "access_token": "tok_r6_acc_only",
            "expires_in": 3600,
        },
    )
    client.cookies.set(web_mod.OAUTH_STATE_COOKIE, state_val)
    client.cookies.set(web_mod.OAUTH_VERIFIER_COOKIE, "v" * 48)
    client.cookies.set(web_mod.OAUTH_RETURN_COOKIE, "/")
    ok_no_ref = client.get(f"/auth/callback?code=good2&state={state_val}", follow_redirects=False)
    assert ok_no_ref.status_code == 302
    names_no_ref = _cookie_names(ok_no_ref)
    assert len(names_no_ref) == len(set(names_no_ref))
    assert web_mod.ACCESS_COOKIE in names_no_ref
    assert web_mod.REFRESH_COOKIE in names_no_ref
    ref_hdr_2 = [c for c in ok_no_ref.headers.get_list("set-cookie") if c.startswith(f"{web_mod.REFRESH_COOKIE}=")][0]
    assert "Max-Age=0" in ref_hdr_2

    # 7. GET / POST / DELETE /api/auth/session -> RFC 6265 unique Set-Cookie names
    monkeypatch.setattr(
        web_mod,
        "refresh_oauth_token",
        lambda **kwargs: {
            "access_token": "tok_r6_acc_rot",
            "refresh_token": "tok_r6_ref_rot",
            "expires_in": 3600,
        },
    )
    client.cookies.clear()
    client.cookies.set(web_mod.REFRESH_COOKIE, "tok_r6_ref_1")
    r_get = client.get("/api/auth/session")
    assert r_get.status_code == 200
    assert len(_cookie_names(r_get)) == len(set(_cookie_names(r_get)))

    r_post = client.post("/api/auth/session")
    assert r_post.status_code == 200
    assert len(_cookie_names(r_post)) == len(set(_cookie_names(r_post)))

    r_del = client.delete("/api/auth/session")
    assert r_del.status_code == 200
    del_names = _cookie_names(r_del)
    assert len(del_names) == len(set(del_names))


def test_round6_watches_run_csrf_and_frontend_caps_and_topbar_css(client):
    from bidradar import web as web_mod

    client.cookies.clear()
    client.cookies.set(web_mod.ACCESS_COOKIE, "tok_acc_run")

    # 1. POST /api/watches/run cross-site CSRF -> 403 with Cache-Control: no-store
    payload = {
        "mode": "fallback",
        "days": 14,
        "watches": [{"name": "CSRF扫描规则", "keywords": ["算力"], "enabled": True}],
    }
    for bad_hdr in (
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Referer": "https://evil.example/pwn.html"},
    ):
        res = client.post("/api/watches/run", json=payload, headers=bad_hdr)
        assert res.status_code == 403, bad_hdr
        assert "no-store" in (res.headers.get("cache-control") or "")

    # Same-origin browser request succeeds
    ok_same = client.post(
        "/api/watches/run",
        json=payload,
        headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
    )
    assert ok_same.status_code == 200
    assert "no-store" in (ok_same.headers.get("cache-control") or "")

    # 2. Frontend MAX_WATCHES cap in #watch-form & enabled-only filtering in runWatches
    js = client.get("/static/app.js").text
    assert "const MAX_WATCHES = 20;" in js
    assert "existingIdx < 0 && state.watches.length >= MAX_WATCHES" in js
    assert "最多支持 ${MAX_WATCHES} 条监控规则，请先删除或编辑已有规则" in js
    assert "state.watches.filter((w) => w.enabled)" in js

    # 3. CSS pill cascade specificity & compact mobile topbar rules
    css = client.get("/static/styles.css").text
    assert ".topbar .btn-topbar {" in css
    mobile_css = css[css.index("@media (max-width: 640px)") :]
    assert "#auth-slot {" in mobile_css and "display: contents;" in mobile_css
    assert ".auth-user-chip {" in mobile_css and "min-height: 44px;" in mobile_css
    assert ".topbar .btn-topbar {" in mobile_css and "min-height: 44px;" in mobile_css


def test_round7_ascii_return_to_fragment_safe_error_and_frontend_hardening(client, monkeypatch):
    from urllib.parse import parse_qs, urlparse

    from bidradar import singseq_platform as sp
    from bidradar import web as web_mod

    # 1. Non-ASCII return_to percent-encoded to RFC 6265 ASCII-safe cookie & 302 to platform.singseq.com
    monkeypatch.setenv("VERCEL", "1")
    login_res = client.get(
        "/api/auth/login?return_to=%2F%3Fq%3D%E6%B5%8B%E8%AF%95",
        follow_redirects=False,
    )
    assert login_res.status_code == 302
    loc = login_res.headers["location"]
    parsed_loc = urlparse(loc)
    assert parsed_loc.scheme == "https"
    assert parsed_loc.netloc == "platform.singseq.com"
    assert parsed_loc.path == "/api/v1/oauth/authorize"
    assert "login_init_failed" not in loc
    return_cookies = [
        c for c in login_res.headers.get_list("set-cookie") if c.startswith(f"{web_mod.OAUTH_RETURN_COOKIE}=")
    ]
    assert len(return_cookies) == 1
    cookie_val = return_cookies[0].split("=", 1)[1].split(";", 1)[0].strip('"')
    assert cookie_val == "/?q=%E6%B5%8B%E8%AF%95"
    assert all(ord(ch) < 128 for ch in cookie_val)

    # 2. Reject Unicode line/paragraph/format controls (Zl, Zp, Cf) in sanitize_return_to
    for bad in (
        "/\u2028/evil.example",
        "/\u2029/evil.example",
        "/\u200b/evil.example",
        "/\u202e/evil.example",
        "/%E2%80%A8/evil.example",
        "/%E2%80%A9/evil.example",
        "/%E2%80%8B/evil.example",
    ):
        assert sp.sanitize_return_to(bad) == "/", f"failed to reject {bad!r}"

    assert sp.sanitize_return_to("/?q=测试") == "/?q=%E6%B5%8B%E8%AF%95"
    assert sp.sanitize_return_to("/foo?q=测试#节") == "/foo?q=%E6%B5%8B%E8%AF%95#%E8%8A%82"

    # 3. Fragment-safe _append_query_param unit + end-to-end callback test
    assert web_mod._append_query_param("/foo#bar", "auth_error", "access_denied") == "/foo?auth_error=access_denied#bar"
    assert (
        web_mod._append_query_param("/foo?tab=watches#bar", "auth_error", "access_denied")
        == "/foo?tab=watches&auth_error=access_denied#bar"
    )

    state_val = parse_qs(parsed_loc.query)["state"][0]
    monkeypatch.delenv("VERCEL", raising=False)
    client.cookies.clear()
    client.cookies.set(web_mod.OAUTH_STATE_COOKIE, state_val)
    client.cookies.set(web_mod.OAUTH_RETURN_COOKIE, "/foo#bar")
    cb_err = client.get(f"/auth/callback?error=access_denied&state={state_val}", follow_redirects=False)
    assert cb_err.status_code == 302
    assert cb_err.headers["location"] == "/foo?auth_error=access_denied#bar"

    # 4. Bounded AUTH_ERROR_MESSAGES allowlist & .auth-user-name ellipsis markup in app.js / styles.css
    js = client.get("/static/app.js").text
    assert "const AUTH_ERROR_MESSAGES = Object.freeze({" in js
    assert "AUTH_ERROR_FALLBACK" in js
    assert "`统一账号登录提示：${authError}`" not in js
    for expected_code in (
        *web_mod.OAUTH_CALLBACK_ERROR_ALLOWLIST.values(),
        "oauth_error",
        "login_init_failed",
    ):
        assert f"{expected_code}:" in js, f"missing allowlist entry for {expected_code}"
    assert 'nameEl.className = "auth-user-name";' in js

    css = client.get("/static/styles.css").text
    assert ".auth-user-name {" in css
    name_block = css[css.index(".auth-user-name {") : css.index("}", css.index(".auth-user-name {")) + 1]
    assert "display: block;" in name_block
    assert "overflow: hidden;" in name_block
    assert "text-overflow: ellipsis;" in name_block
    assert "white-space: nowrap;" in name_block
    assert "min-width: 0;" in name_block
    chip_block = css[css.index(".auth-user-chip {") : css.index("}", css.index(".auth-user-chip {")) + 1]
    assert "display: inline-flex;" in chip_block
    assert "min-width: 0;" in chip_block
    assert "overflow: hidden;" in chip_block


def test_round8_watch_cap_run_slice_logout_guard_single_hydrate_and_mobile_chips(client, monkeypatch):
    from pathlib import Path

    from bidradar import web as web_mod

    # 1. Server-side POST /api/watches enforces MAX_WATCHES = 20 for brand-new names,
    #    while updating an existing watch name among the 20 still succeeds.
    assert web_mod.MAX_WATCHES == 20
    for idx in range(web_mod.MAX_WATCHES):
        res = client.post(
            "/api/watches",
            json={
                "name": f"规则-{idx:02d}",
                "keywords": ["人工智能"],
                "enabled": True,
            },
        )
        assert res.status_code == 200, f"watch {idx} failed: {res.text}"

    # 21st distinct watch MUST be rejected with HTTP 400
    over_cap = client.post(
        "/api/watches",
        json={
            "name": "规则-20-超限",
            "keywords": ["算力"],
            "enabled": True,
        },
    )
    assert over_cap.status_code == 400
    assert "最多支持 20 条监控规则" in over_cap.json()["detail"]

    # Updating an existing watch name when already at 20 MUST succeed
    update_existing = client.post(
        "/api/watches",
        json={
            "name": "规则-00",
            "keywords": ["人工智能", "网络安全"],
            "enabled": True,
        },
    )
    assert update_existing.status_code == 200
    assert len(client.get("/api/watches").json()["watches"]) == 20

    # 2. api_run_watches slices DB-stored watches to [:20] even if >20 exist in SQLite
    engine = web_mod._get_engine()
    try:
        for extra in range(20, 23):
            engine.store.add_watch(name=f"直接入库-{extra}", keywords=["算力"], enabled=True)
        assert len(engine.store.list_watches()) == 23
    finally:
        engine.close()

    run_res = client.post("/api/watches/run", json={"mode": "fallback", "days": 14})
    assert run_res.status_code == 200
    runs = run_res.json()["runs"]
    assert len(runs) == 20

    # 3. app.js guards non-2xx logout BEFORE clearing state.auth and only hydrates cloud watches once
    js = client.get("/static/app.js").text
    logout_start = js.index('logoutBtn.addEventListener("click"')
    logout_end = js.index("slot.append(chip, plansLink, logoutBtn);", logout_start)
    logout_block = js[logout_start:logout_end]
    assert 'credentials: "same-origin"' in logout_block
    assert "if (!res.ok) throw new Error(`HTTP ${res.status}`);" in logout_block
    assert logout_block.index("if (!res.ok) throw new Error(`HTTP ${res.status}`);") < logout_block.index("state.auth =")
    assert logout_block.index("if (!res.ok) throw new Error(`HTTP ${res.status}`);") < logout_block.index("已退出奇点序列统一账号")

    # hydrateCloudWatches() called once (in boot()), NOT inside loadAuthSession()
    load_auth_start = js.index("async function loadAuthSession()")
    load_auth_end = js.index("async function loadSources()", load_auth_start)
    load_auth_block = js[load_auth_start:load_auth_end]
    assert "hydrateCloudWatches(" not in load_auth_block
    assert js.count("await hydrateCloudWatches();") == 1

    # 4. styles.css mobile <= 640px single-row horizontal scrollable .quick-chips
    css = client.get("/static/styles.css").text
    mobile_css = css[css.index("@media (max-width: 640px)") :]
    assert ".quick-chips {" in mobile_css
    assert "flex-wrap: nowrap;" in mobile_css
    assert "overflow-x: auto;" in mobile_css
    assert ".quick-chips .chip" in mobile_css
    assert "flex: 0 0 auto;" in mobile_css

    # 5. README.md reflects v1.1.0 reality without hardcoded local developer path
    readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
    assert "D:\\投标数据获取" not in readme
    assert "D:/投标数据获取" not in readme
    assert "https://bidradar-eight.vercel.app" in readme
    assert "worldbank" in readme
    assert "bidradar login" in readme
    assert "bidradar whoami" in readme
    assert "bidradar logout" in readme
    assert "- [x] Web UI（FastAPI + 专业情报看板）" in readme


def test_round9_hygiene_mcp_cli_cloud_sync_a11y_and_mobile_fold(client, tmp_path, monkeypatch):
    import json
    from pathlib import Path

    from typer.testing import CliRunner

    from bidradar import cli as cli_mod
    from bidradar import mcp_server as mcp_mod

    repo_root = Path(__file__).resolve().parent.parent

    # 1. Public repo hygiene: zero D:/ or D:\ across README.md, opencode.example.json, .env.example
    #    and zero hardcoded local directory path in config templates
    for rel_name in ("README.md", "opencode.example.json", ".env.example"):
        content = (repo_root / rel_name).read_text(encoding="utf-8")
        assert "D:/" not in content, f"Hardcoded D:/ path found in {rel_name}"
        assert "D:\\" not in content, f"Hardcoded D:\\ path found in {rel_name}"
        assert "D:/投标数据获取" not in content, f"Hardcoded local dir found in {rel_name}"
        assert "D:\\投标数据获取" not in content, f"Hardcoded local dir found in {rel_name}"
    for tpl_name in ("opencode.example.json", ".env.example"):
        tpl_content = (repo_root / tpl_name).read_text(encoding="utf-8")
        assert "投标数据获取" not in tpl_content
        assert "<path-to-BidRadar>" in tpl_content

    # 2. MCP FastMCP instructions list all active sources including worldbank, gd, js, zj
    instructions = str(getattr(mcp_mod.mcp, "instructions", "") or "")
    for src_id in ("cebpub", "ggzy", "ccgp", "gd", "js", "zj", "ted", "worldbank", "sam"):
        assert src_id in instructions, f"Missing source {src_id} in FastMCP instructions"

    # 3. cli.py whoami & logout catch PlatformContractError cleanly (exit 1, no unhandled traceback)
    runner = CliRunner()
    auth_file = tmp_path / "auth.json"
    auth_file.write_text(
        json.dumps(
            {
                "access_token": "tok_test",
                "refresh_token": "ref_test",
                "base_url": "https://id.singseq.com",
                "client_id": "0d2b0141ccf54d339c88707cd4e9f4bf",
                "product_code": "bidradar",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("BIDRADAR_AUTH_FILE", str(auth_file))
    monkeypatch.delenv("SINGSEQ_PLATFORM_BASE_URL", raising=False)
    monkeypatch.delenv("SINGSEQ_CLIENT_ID", raising=False)

    res_whoami = runner.invoke(cli_mod.app, ["whoami"])
    assert res_whoami.exit_code == 1
    assert res_whoami.exception is None or isinstance(res_whoami.exception, SystemExit)
    assert "Traceback" not in res_whoami.output
    assert "查询统一账号失败" in res_whoami.output

    res_whoami_json = runner.invoke(cli_mod.app, ["whoami", "--json"])
    assert res_whoami_json.exit_code == 1
    parsed_whoami = json.loads(res_whoami_json.output)
    assert parsed_whoami["authenticated"] is False
    assert parsed_whoami["reason_code"] == "forbidden_direct_idp_base_url"

    res_logout = runner.invoke(cli_mod.app, ["logout"])
    assert res_logout.exit_code == 0
    assert res_logout.exception is None
    assert "Traceback" not in res_logout.output
    assert "已跳过远程令牌撤销" in res_logout.output
    assert not auth_file.exists()

    # Invalid env config in resolve_platform_config() is also caught cleanly in whoami & logout
    monkeypatch.setenv("SINGSEQ_PLATFORM_BASE_URL", "https://id.singseq.com")
    res_whoami_env = runner.invoke(cli_mod.app, ["whoami"])
    assert res_whoami_env.exit_code == 1
    assert "统一平台配置异常" in res_whoami_env.output

    res_logout_env = runner.invoke(cli_mod.app, ["logout"])
    assert res_logout_env.exit_code == 1
    assert "统一平台配置异常" in res_logout_env.output

    # 4. app.js cloud-first hydrateCloudWatches(), restore cloud sync, and / keyboard shortcut guards
    js = client.get("/static/app.js").text
    hydrate_start = js.index("async function hydrateCloudWatches()")
    hydrate_end = js.index("function renderAuthSlot()", hydrate_start)
    hydrate_block = js[hydrate_start:hydrate_end]
    assert "const byName = new Map();" in hydrate_block
    assert hydrate_block.index("cloudWatches.forEach") < hydrate_block.index("state.watches.forEach")
    assert "if (byName.size >= MAX_WATCHES) return;" in hydrate_block

    restore_start = js.index('restoreInput?.addEventListener("change"')
    restore_end = js.index('window.addEventListener("keydown"', restore_start)
    restore_block = js[restore_start:restore_end]
    assert "importedWatches.length && state.auth?.authenticated && isDurableWatchStorage()" in restore_block
    assert 'fetch("/api/watches"' in restore_block
    assert 'credentials: "same-origin"' in restore_block

    keydown_start = js.index('window.addEventListener("keydown"')
    keydown_end = js.index('document.getElementById("detail-save-btn")', keydown_start)
    keydown_block = js[keydown_start:keydown_end]
    assert 'document.querySelector("dialog[open]")' in keydown_block
    assert 'document.getElementById("panel-radar")' in keydown_block
    assert 'document.getElementById("tab-radar")?.click()' in keydown_block

    # 5. styles.css mobile <= 640px fold density keeps #kw-input + submit on one row & 44px targets
    css = client.get("/static/styles.css").text
    mobile_css = css[css.index("@media (max-width: 640px)") :]
    assert "grid-template-columns: minmax(0, 1fr) auto;" in mobile_css
    assert ".source-health-list {" in mobile_css
    assert ".toolbar-actions {" in mobile_css
    assert "min-height: 36px" not in mobile_css


def test_round10_final_polish_regressions(client, tmp_path, monkeypatch):
    import json
    from pathlib import Path

    import yaml
    from typer.testing import CliRunner

    from bidradar import cli as cli_mod
    from bidradar import config as config_mod
    from bidradar import singseq_platform as sp
    from bidradar import web as web_mod

    # 1. Global PlatformContractError handler returns JSON 503 with Cache-Control: no-store & reason_code
    #    across /api/auth/session (GET/POST/DELETE), /api/auth/device, and /auth/callback (clearing OAuth cookies)
    monkeypatch.setenv("SINGSEQ_PLATFORM_BASE_URL", "https://id.singseq.com")

    for method, path in (
        ("GET", "/api/auth/session"),
        ("POST", "/api/auth/session"),
        ("DELETE", "/api/auth/session"),
        ("POST", "/api/auth/device"),
    ):
        res = client.request(method, path)
        assert res.status_code == 503, f"{method} {path} returned {res.status_code}: {res.text}"
        assert "no-store" in (res.headers.get("cache-control") or "")
        assert res.headers.get("pragma") == "no-cache"
        body = res.json()
        assert body["ok"] is False
        assert body["reason_code"] == "forbidden_direct_idp_base_url"
        assert body["detail"]

    # /auth/callback clears OAuth cookies when PlatformContractError is raised
    client.cookies.clear()
    client.cookies.set(web_mod.OAUTH_STATE_COOKIE, "state_r10")
    client.cookies.set(web_mod.OAUTH_VERIFIER_COOKIE, "verifier_r10")
    client.cookies.set(web_mod.OAUTH_RETURN_COOKIE, "/")
    cb_res = client.get("/auth/callback?code=abc123&state=state_r10", follow_redirects=False)
    assert cb_res.status_code == 503
    assert "no-store" in (cb_res.headers.get("cache-control") or "")
    assert cb_res.headers.get("pragma") == "no-cache"
    cb_body = cb_res.json()
    assert cb_body["ok"] is False
    assert cb_body["reason_code"] == "forbidden_direct_idp_base_url"
    cb_cookies = cb_res.headers.get_list("set-cookie")
    for cookie_name in (
        web_mod.OAUTH_STATE_COOKIE,
        web_mod.OAUTH_VERIFIER_COOKIE,
        web_mod.OAUTH_RETURN_COOKIE,
    ):
        assert any(f"{cookie_name}=" in c and "Max-Age=0" in c for c in cb_cookies)

    monkeypatch.delenv("SINGSEQ_PLATFORM_BASE_URL", raising=False)
    client.cookies.clear()

    # 2. POST /api/detail fast-paths allowlisted '#' SPA URLs (200) when Crawl4AI is unconfigured,
    #    skipping DNS resolution and HTTP enrichment, while still rejecting non-allowlisted '#' URLs (400)
    monkeypatch.delenv("CRAWL4AI_URL", raising=False)
    monkeypatch.delenv("CRAWL4AI_API_TOKEN", raising=False)
    dns_calls = []
    orig_validate = web_mod.validate_detail_url

    def spy_validate(url: str, *, resolve_dns: bool = True) -> str:
        if resolve_dns:
            dns_calls.append(url)
        return orig_validate(url, resolve_dns=resolve_dns)

    def fail_enrich(_tender):
        raise AssertionError("enrich_tender should be skipped for '#' SPA URLs when Crawl4AI is unconfigured")

    monkeypatch.setattr(web_mod, "validate_detail_url", spy_validate)
    monkeypatch.setattr(web_mod, "enrich_tender", fail_enrich)

    spa_tender = {
        "id": "gd:r10-spa-1",
        "source": "gd",
        "external_id": "r10-spa-1",
        "title": "广东省算力平台建设项目公开招标公告",
        "url": "https://ygp.gdzwfw.gov.cn/#/44/new/announcement/detail?id=r10-spa-1",
        "summary": "广东省公共资源交易平台摘要",
    }
    spa_res = client.post("/api/detail", json={"tender": spa_tender, "enrich": True})
    assert spa_res.status_code == 200
    assert spa_res.json()["tender"]["id"] == "gd:r10-spa-1"
    assert dns_calls == []

    bad_spa_res = client.post(
        "/api/detail",
        json={
            "tender": {
                **spa_tender,
                "url": "https://evil.example/#/not-allowlisted",
            },
            "enrich": True,
        },
    )
    assert bad_spa_res.status_code == 400

    # 3. cli.py:logout clears poisoned local auth.json on PlatformContractError (legacy/invalid base_url)
    #    while still failing cleanly (exit 1) on transient PlatformAPIError
    runner = CliRunner()
    auth_file = tmp_path / "poisoned_auth.json"
    monkeypatch.setenv("BIDRADAR_AUTH_FILE", str(auth_file))
    for legacy_url in ("https://app.singseq.com", "https://id.singseq.com"):
        auth_file.write_text(
            json.dumps(
                {
                    "access_token": "tok_poisoned",
                    "refresh_token": "ref_poisoned",
                    "base_url": legacy_url,
                    "client_id": sp.DEFAULT_CLIENT_ID,
                    "product_code": "bidradar",
                }
            ),
            encoding="utf-8",
        )
        out_res = runner.invoke(cli_mod.app, ["logout"])
        assert out_res.exit_code == 0, out_res.output
        assert "已跳过远程令牌撤销" in out_res.output
        assert not auth_file.exists()

    auth_file.write_text(
        json.dumps(
            {
                "access_token": "tok_api_err",
                "refresh_token": "ref_api_err",
                "base_url": sp.PLATFORM_CANONICAL_BASE_URL,
                "client_id": sp.DEFAULT_CLIENT_ID,
                "product_code": "bidradar",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        cli_mod,
        "revoke_oauth_token",
        lambda **kwargs: (_ for _ in ()).throw(sp.PlatformAPIError(502, "upstream unavailable")),
    )
    api_err_res = runner.invoke(cli_mod.app, ["logout"])
    assert api_err_res.exit_code == 1
    assert "撤销统一账号令牌失败" in api_err_res.output
    assert auth_file.exists()

    # 4. config.example.yaml sources match DEFAULT_CONFIG["sources"] including worldbank: true
    repo_root = Path(__file__).resolve().parent.parent
    example_cfg = yaml.safe_load((repo_root / "config.example.yaml").read_text(encoding="utf-8"))
    assert example_cfg["sources"]["worldbank"] is True
    assert example_cfg["sources"] == config_mod.DEFAULT_CONFIG["sources"]

    # 5. app.js guards Array.isArray(attachments) in renderDetailDrawer & workspace restore,
    #    and styles.css uses headline-first flex column mobile tender cards
    js = client.get("/static/app.js").text
    assert "const atts = Array.isArray(item.attachments) ? item.attachments : [];" in js
    assert "attachments: Array.isArray(s.attachments) ? s.attachments : []" in js

    css = client.get("/static/styles.css").text
    container_start = css.index("@container (width < 680px)")
    container_end = css.index("/* Watch Rules */", container_start)
    container_css = css[container_start:container_end]
    assert "display: flex;" in container_css
    assert "flex-direction: column;" in container_css
    assert "td:nth-child(3)" in container_css
    assert "order: -1;" in container_css
    assert "td:nth-child(3)::before" in container_css

    mobile_css = css[css.index("@media (max-width: 640px)") :]
    assert "tbody tr {" in mobile_css
    assert "display: flex;" in mobile_css
    assert "flex-direction: column;" in mobile_css
    assert "tbody tr td:nth-child(3)" in mobile_css
    assert "order: -1;" in mobile_css
    assert "tbody tr td:nth-child(3)::before" in mobile_css
