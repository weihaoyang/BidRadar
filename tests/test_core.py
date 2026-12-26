from __future__ import annotations

import csv
import io
import json
from datetime import date, timedelta

import pytest
from openpyxl import load_workbook

from bidradar.config import db_path, load_config, sites_dir
from bidradar.db import Store
from bidradar.engine import Engine
from bidradar.exporters import export_bytes
from bidradar.fallback import build_curated_tenders, get_curated_by_id, search_curated
from bidradar.models import Tender
from bidradar.sources.ted import TedSource
from bidradar.sources.worldbank import WorldBankSource
from bidradar.textutil import clean_text, contains_any, flatten, parse_amount, parse_date


def test_textutil_helpers():
    assert clean_text("<b>Hello &amp;  World</b>") == "Hello & World"
    assert parse_date("2026年12月5日") == "2026-12-05"
    assert parse_date("20261225") == "2026-12-25"
    assert parse_amount("预算金额：125.5万元") == 1_255_000.0
    assert parse_amount("1.2 亿元") == 120_000_000.0
    assert contains_any("某政务信息化招标公告", ["信息化", "网络安全"]) is True
    assert flatten({"eng": "European Cloud Platform"}) == "European Cloud Platform"


def test_config_serverless_db_and_sites(monkeypatch, tmp_path):
    cfg = load_config()
    monkeypatch.delenv("BIDRADAR_DB", raising=False)
    monkeypatch.setenv("VERCEL", "1")
    resolved = db_path(cfg)
    assert resolved.as_posix() == "/tmp/bidradar.db"

    monkeypatch.setenv("BIDRADAR_DB", str(tmp_path / "custom.db"))
    assert db_path(cfg) == tmp_path / "custom.db"

    sdir = sites_dir(cfg)
    assert sdir.exists()
    assert (sdir / "gd.yaml").exists()


def test_store_crud_and_exports(tmp_path):
    store = Store(tmp_path / "test.db")
    try:
        t1 = Tender(
            source="cebpub",
            external_id="1001",
            title="某市人工智能算力中心招标",
            publish_date=date.today().isoformat(),
            region="广东省 深圳市",
            buyer="深圳市大数据中心",
            amount=5_000_000.0,
            url="https://example.com/1001",
            summary="建设算力集群",
            attachments=[{"name": "招标文件.pdf", "url": "https://example.com/doc.pdf"}],
        )
        inserted, updated = store.upsert([t1])
        assert (inserted, updated) == (1, 0)

        rows = store.search(keyword="人工智能", region="深圳", min_amount=1_000_000)
        assert len(rows) == 1
        assert rows[0]["id"] == "cebpub:1001"

        wid = store.add_watch("AI规则", ["人工智能"], regions=["深圳"], min_amount=1_000_000)
        assert wid > 0
        watches = store.list_watches()
        assert len(watches) == 1
        assert watches[0]["name"] == "AI规则"
        assert store.remove_watch("AI规则") is True

        csv_out = store.export(tmp_path / "out.csv", fmt="csv")
        assert csv_out.exists()
        assert "某市人工智能算力中心招标" in csv_out.read_text(encoding="utf-8-sig")

        xlsx_out = store.export(tmp_path / "out.xlsx", fmt="xlsx")
        assert xlsx_out.exists()
    finally:
        store.close()


def test_curated_fallback_filtering():
    all_items = build_curated_tenders()
    assert len(all_items) >= 20
    sources = {item.source for item in all_items}
    assert {"cebpub", "ggzy", "gd", "js", "zj", "ted", "sam"}.issubset(sources)

    ai_hits = search_curated(keyword="人工智能", days=30)
    assert len(ai_hits) >= 2

    ted_hits = search_curated(keyword="Cloud", sources=["ted"], days=30)
    assert ted_hits and all(t.source == "ted" for t in ted_hits)

    high_budget = search_curated(min_amount=20_000_000, days=30)
    assert high_budget and all((t.amount or 0) >= 20_000_000 for t in high_budget)

    first = all_items[0]
    fetched = get_curated_by_id(first.id)
    assert fetched is not None
    assert fetched.title == first.title


def test_stateless_exporters_all_formats():
    sample_rows = [
        {
            "id": "ted:2026-S-1",
            "source": "ted",
            "title": "EU Sovereign Cloud Procurement",
            "publish_date": date.today().isoformat(),
            "deadline": (date.today() + timedelta(days=14)).isoformat(),
            "region": "DEU",
            "buyer": "BSI",
            "agency": "EU",
            "category": "72000000",
            "amount": 4200000,
            "currency": "EUR",
            "url": "https://ted.europa.eu/en/notice/2026-S-1",
            "summary": "Cloud governance",
            "content": "Full scope",
            "attachments": [{"name": "spec.pdf", "url": "https://ted.europa.eu/spec.pdf"}],
        }
    ]

    csv_bytes, csv_ct, csv_ext = export_bytes(sample_rows, "csv")
    assert csv_ext == "csv"
    assert "text/csv" in csv_ct
    parsed_csv = list(csv.DictReader(io.StringIO(csv_bytes.decode("utf-8-sig"))))
    assert parsed_csv[0]["id"] == "ted:2026-S-1"
    assert "spec.pdf" in parsed_csv[0]["attachments"]

    json_bytes, json_ct, json_ext = export_bytes(sample_rows, "json")
    assert json_ext == "json"
    assert "application/json" in json_ct
    assert json.loads(json_bytes.decode("utf-8"))[0]["title"] == "EU Sovereign Cloud Procurement"

    jsonl_bytes, _, jsonl_ext = export_bytes(sample_rows, "jsonl")
    assert jsonl_ext == "jsonl"
    lines = [json.loads(line) for line in jsonl_bytes.decode("utf-8").splitlines() if line.strip()]
    assert len(lines) == 1
    assert lines[0]["source"] == "ted"

    xlsx_bytes, xlsx_ct, xlsx_ext = export_bytes(sample_rows, "xlsx")
    assert xlsx_ext == "xlsx"
    assert "spreadsheetml" in xlsx_ct
    wb = load_workbook(io.BytesIO(xlsx_bytes))
    ws = wb["tenders"]
    rows = list(ws.iter_rows(values_only=True))
    assert rows[0][0] == "id"
    assert rows[1][0] == "ted:2026-S-1"

    with pytest.raises(ValueError):
        export_bytes(sample_rows, "xml")


def test_ted_empty_keyword_query_and_worldbank_parsing(monkeypatch):
    captured = {}

    class FakeResp:
        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    def fake_post(self, url, **kwargs):
        captured["ted_body"] = kwargs.get("json")
        return FakeResp(
            {
                "notices": [
                    {
                        "publication-number": "888001-2026",
                        "notice-title": {"eng": "EU Cloud Security Tender"},
                        "buyer-name": {"eng": ["European Agency"]},
                        "publication-date": date.today().isoformat(),
                        "buyer-country": ["DEU"],
                        "classification-cpv": ["72000000"],
                        "links": {"html": {"ENG": "https://ted.europa.eu/en/notice/-/detail/888001-2026"}},
                    }
                ]
            }
        )

    monkeypatch.setattr(TedSource, "post", fake_post)
    ted = TedSource()
    try:
        items = ted.search(keyword="", days=7, limit=10)
        assert len(items) == 1
        assert items[0].external_id == "888001-2026"
        assert 'FT~""' not in captured["ted_body"]["query"]
        assert captured["ted_body"]["query"].startswith("PD>=")

        items_kw = ted.search(keyword="Cloud", days=7, limit=10)
        assert len(items_kw) == 1
        assert 'FT~"Cloud" AND PD>=' in captured["ted_body"]["query"]
    finally:
        ted.close()

    def fake_get(self, url, **kwargs):
        captured["wb_params"] = kwargs.get("params")
        return FakeResp(
            {
                "procnotices": [
                    {
                        "id": "OP00999111",
                        "bid_description": "National Digital Identity Platform Upgrade",
                        "project_name": "Digital Acceleration Project",
                        "notice_type": "Invitation for Bids",
                        "procurement_method_name": "Request for Bids",
                        "project_ctry_name": "Rwanda",
                        "contact_organization": "RISA",
                        "submission_date": date.today().isoformat() + "T00:00:00Z",
                        "submission_deadline_date": (date.today() + timedelta(days=20)).isoformat() + "T00:00:00Z",
                        "notice_text": "<p>Scope: PKI and software platform.</p>",
                    }
                ]
            }
        )

    monkeypatch.setattr(WorldBankSource, "get", fake_get)
    wb = WorldBankSource()
    try:
        wb_items = wb.search(keyword="", days=30, limit=15)
        assert len(wb_items) == 1
        assert wb_items[0].source == "worldbank"
        assert wb_items[0].region == "Rwanda"
        assert "qterm" not in captured["wb_params"]

        wb_kw = wb.search(keyword="software", days=30, limit=15)
        assert len(wb_kw) == 1
        assert captured["wb_params"]["qterm"] == "software"
    finally:
        wb.close()

    engine = Engine()
    try:
        assert "worldbank" in engine.enabled_sources()
        assert "worldbank" in engine.source_labels()
    finally:
        engine.close()


def test_store_query_cache_ttl(tmp_path):
    store = Store(tmp_path / "cache.db")
    try:
        store.set_cached_query("k1", {"items": [{"id": "ted:1"}], "warnings": {}})
        hit = store.get_cached_query("k1", ttl_seconds=300)
        assert hit is not None
        assert hit["items"][0]["id"] == "ted:1"
        expired = store.get_cached_query("k1", ttl_seconds=-1)
        assert expired is None
    finally:
        store.close()


def test_engine_fast_timeout_does_not_close_active_source_client(tmp_path):
    import threading

    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    events = {"closed_while_running": False, "closed_after_finish": False}

    class SlowSource:
        def __init__(self):
            self.running = False

        def search(self, keyword: str, days: int = 7, limit: int = 50):
            self.running = True
            started.set()
            release.wait(timeout=2.0)
            self.running = False
            return []

        def close(self):
            if self.running:
                events["closed_while_running"] = True
            events["closed_after_finish"] = True
            finished.set()

    slow = SlowSource()
    cfg = load_config()
    store = Store(tmp_path / "timeout_test.db")
    engine = Engine(config=cfg, store=store)
    orig_get_source = engine.get_source

    def fake_get_source(name: str, **kwargs):
        if name == "ted":
            return slow
        return orig_get_source(name, **kwargs)

    engine.get_source = fake_get_source  # type: ignore[method-assign]
    try:
        results, warnings = engine.search(
            keyword="cloud",
            days=7,
            sources=["ted"],
            limit=5,
            timeout=0.05,
            fast=True,
        )
        assert results == []
        assert any(w["source"] == "ted" for w in warnings)
        assert started.wait(timeout=1.0)
        assert events["closed_while_running"] is False
        assert events["closed_after_finish"] is False

        release.set()
        assert finished.wait(timeout=2.0)
        assert events["closed_while_running"] is False
        assert events["closed_after_finish"] is True
    finally:
        release.set()
        engine.close()
        store.close()


def test_export_neutralizes_spreadsheet_formula_injection():
    """Value: protects=CSV and XLSX exports neutralize DDE/formula cells while keeping JSON lossless."""
    rows = [
        {
            "id": "ted:formula-1",
            "source": "ted",
            "title": '=HYPERLINK("https://evil.example","Click")',
            "buyer": "+cmd|' /C calc'!A0",
            "region": "@SUM(1+1)",
            "summary": " -123.45",
            "amount": "-500.25",
            "content": "  =1+1",
        }
    ]
    csv_bytes, _, _ = export_bytes(rows, "csv")
    parsed_csv = list(csv.DictReader(io.StringIO(csv_bytes.decode("utf-8-sig"))))[0]
    assert parsed_csv["title"].startswith("'=")
    assert parsed_csv["buyer"].startswith("'+")
    assert parsed_csv["region"].startswith("'@")
    assert parsed_csv["content"].startswith("'  =")
    assert parsed_csv["summary"] == " -123.45"
    assert parsed_csv["amount"] == "-500.25"

    xlsx_bytes, _, _ = export_bytes(rows, "xlsx")
    wb = load_workbook(io.BytesIO(xlsx_bytes))
    ws = wb["tenders"]
    headers = list(ws.iter_rows(values_only=True))[0]
    vals = dict(zip(headers, list(ws.iter_rows(values_only=True))[1]))
    assert vals["title"].startswith("'=")
    assert vals["buyer"].startswith("'+")

    json_bytes, _, _ = export_bytes(rows, "json")
    assert json.loads(json_bytes.decode("utf-8"))[0]["title"].startswith("=HYPERLINK")


def test_store_export_neutralizes_dde_formula_injection_and_watch_enabled(tmp_path):
    """Value: protects=CLI/MCP Store.export() shares hardened DDE neutralization in CSV and XLSX."""
    store = Store(tmp_path / "dde.db")
    try:
        malicious = Tender(
            source="ggzy",
            external_id="dde-1",
            title="=CMD|' /C calc'!A0",
            publish_date=date.today().isoformat(),
            region="@SUM(1+1)",
            buyer="+cmd|' /C notepad'!A0",
            summary="-2+3+cmd|' /C calc'!A0",
            url="https://www.ggzy.gov.cn/deal/dde-1.html",
        )
        store.upsert([malicious])

        csv_path = store.export(tmp_path / "dde.csv", fmt="csv")
        parsed_csv = list(csv.DictReader(io.StringIO(csv_path.read_text(encoding="utf-8-sig"))))[0]
        assert parsed_csv["title"] == "'=CMD|' /C calc'!A0"
        assert parsed_csv["buyer"].startswith("'+")
        assert parsed_csv["region"].startswith("'@")
        assert parsed_csv["summary"].startswith("'-")

        xlsx_path = store.export(tmp_path / "dde.xlsx", fmt="xlsx")
        wb = load_workbook(xlsx_path)
        ws = wb["tenders"]
        rows = list(ws.iter_rows(values_only=True))
        vals = dict(zip(rows[0], rows[1]))
        assert vals["title"] == "'=CMD|' /C calc'!A0"
        assert vals["buyer"].startswith("'+")
        assert vals["region"].startswith("'@")
        assert vals["summary"].startswith("'-")

        json_path = store.export(tmp_path / "dde.json", fmt="json")
        assert json.loads(json_path.read_text(encoding="utf-8"))[0]["title"] == "=CMD|' /C calc'!A0"

        # Watch enabled persistence & update_watch
        store.add_watch("暂停规则", ["算力"], enabled=False)
        listed = store.list_watches()
        assert listed[0]["enabled"] is False
        updated = store.update_watch("暂停规则", enabled=True)
        assert updated is not None and updated["enabled"] is True
        assert store.list_watches()[0]["enabled"] is True
    finally:
        store.close()
