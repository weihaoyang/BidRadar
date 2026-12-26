from __future__ import annotations

import os
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .config import db_path, is_serverless, load_config
from .detail import enrich_tender, tender_from_row
from .engine import SOURCE_LABELS, Engine
from .exporters import export_bytes
from .fallback import get_curated_by_id, search_curated
from .models import Tender
from .textutil import contains_any

STATIC_DIR = Path(__file__).resolve().parent / "static"
_SEARCH_CACHE_TTL = 300.0
_MAX_SEARCH_CACHE_ENTRIES = 64
_CACHE_LOCK = threading.Lock()
_SEARCH_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
_ORIG_ENGINE_SEARCH = Engine.search


def clear_search_cache() -> None:
    with _CACHE_LOCK:
        _SEARCH_CACHE.clear()


SOURCE_METADATA: dict[str, dict[str, Any]] = {
    "cebpub": {
        "region": "CN",
        "requires_key": None,
        "description": "全国招标投标公共服务平台公开接口，覆盖央企与省市平台",
    },
    "ggzy": {
        "region": "CN",
        "requires_key": None,
        "description": "全国公共资源交易平台（工程建设与政府采购）",
    },
    "gd": {
        "region": "CN",
        "requires_key": None,
        "description": "广东省公共资源交易平台公开公告接口",
    },
    "js": {
        "region": "CN",
        "requires_key": None,
        "description": "江苏省公共资源交易平台公开检索接口",
    },
    "zj": {
        "region": "CN",
        "requires_key": None,
        "description": "浙江省公共资源交易服务平台公开检索接口",
    },
    "ccgp": {
        "region": "CN",
        "requires_key": None,
        "description": "中国政府采购网公开公告检索",
    },
    "ted": {
        "region": "Global",
        "requires_key": None,
        "description": "欧盟 EU TED 官方公开招标平台（27 成员国及欧洲机构）",
    },
    "worldbank": {
        "region": "Global",
        "requires_key": None,
        "description": "世界银行全球公开采购与国际竞标公告（World Bank Procurement）",
    },
    "sam": {
        "region": "Global",
        "requires_key": "SAM_API_KEY",
        "description": "美国 SAM.gov 联邦采购机会连接器",
    },
    "searxng": {
        "region": "Global",
        "requires_key": "SEARXNG_URL",
        "description": "自建 SearXNG 全网采购发现连接器",
    },
}


class ExportRequest(BaseModel):
    format: str = "csv"
    keyword: str = ""
    days: int = 30
    sources: str | list[str] | None = None
    region: str | None = None
    min_amount: float | None = None
    since: str | None = None
    until: str | None = None
    mode: str = "auto"
    limit: int = 100
    rows: list[dict[str, Any]] | None = None


class WatchRuleIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    keywords: list[str] = Field(default_factory=list)
    regions: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    min_amount: float = 0.0
    enabled: bool = True


class WatchRunRequest(BaseModel):
    watches: list[WatchRuleIn] | None = None
    mode: str = "auto"
    days: int = 14


class DetailRequest(BaseModel):
    id: str | None = None
    tender: dict[str, Any] | None = None
    enrich: bool = True


def _get_engine() -> Engine:
    config = load_config()
    return Engine(config=config)


def _split_csv(value: str | list[str] | None) -> list[str]:
    if not value:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [item.strip() for item in str(value).split(",") if item.strip()]


def _tender_to_dict(
    tender: Tender,
    labels: dict[str, str],
    origin: str = "live",
) -> dict[str, Any]:
    return {
        "id": tender.id,
        "source": tender.source,
        "source_label": labels.get(tender.source, tender.source),
        "external_id": tender.external_id,
        "title": tender.title,
        "publish_date": tender.publish_date,
        "deadline": tender.deadline,
        "region": tender.region,
        "buyer": tender.buyer,
        "agency": tender.agency,
        "category": tender.category,
        "amount": tender.amount,
        "currency": tender.currency or "CNY",
        "url": tender.url,
        "summary": tender.summary,
        "content": tender.content,
        "attachments": tender.attachments or [],
        "fetched_at": tender.fetched_at,
        "origin": origin,
    }


def _row_to_web_dict(
    row: dict[str, Any],
    labels: dict[str, str],
    origin: str = "cached",
) -> dict[str, Any]:
    raw = row.get("raw") or {}
    if isinstance(raw, dict) and raw.get("origin"):
        origin = str(raw["origin"])
    return {
        "id": row.get("id") or f"{row.get('source')}:{row.get('external_id')}",
        "source": row.get("source"),
        "source_label": labels.get(str(row.get("source") or ""), str(row.get("source") or "")),
        "external_id": row.get("external_id"),
        "title": row.get("title"),
        "publish_date": row.get("publish_date"),
        "deadline": row.get("deadline"),
        "region": row.get("region"),
        "buyer": row.get("buyer"),
        "agency": row.get("agency"),
        "category": row.get("category"),
        "amount": row.get("amount"),
        "currency": row.get("currency") or "CNY",
        "url": row.get("url"),
        "summary": row.get("summary"),
        "content": row.get("content"),
        "attachments": row.get("attachments") or [],
        "fetched_at": row.get("fetched_at"),
        "origin": origin,
    }


def _matches_filters(
    item: dict[str, Any],
    region: str | None = None,
    min_amount: float | None = None,
    since: str | None = None,
    until: str | None = None,
    exclude: list[str] | None = None,
) -> bool:
    title = str(item.get("title") or "")
    if exclude and contains_any(title, exclude):
        return False
    if region:
        haystack = " ".join(
            [
                str(item.get("region") or ""),
                str(item.get("buyer") or ""),
                title,
            ]
        ).lower()
        if region.strip().lower() not in haystack:
            return False
    if min_amount and float(item.get("amount") or 0) < float(min_amount):
        return False
    pub = item.get("publish_date")
    if since and pub and str(pub) < since:
        return False
    if until and pub and str(pub) > until:
        return False
    return True


def run_radar_search(
    keyword: str = "",
    days: int = 30,
    sources: list[str] | None = None,
    region: str | None = None,
    min_amount: float | None = None,
    since: str | None = None,
    until: str | None = None,
    mode: str = "auto",
    limit: int = 60,
    timeout: float = 2.2,
) -> dict[str, Any]:
    started = time.perf_counter()
    engine = _get_engine()
    try:
        labels = engine.source_labels()
        all_known = list(labels.keys())
        explicit_sources = [s for s in (sources or []) if s in labels]
        requested_sources = list(explicit_sources)
        if not requested_sources:
            requested_sources = engine.enabled_sources()
            for opt_id, env_var in (("sam", "SAM_API_KEY"), ("searxng", "SEARXNG_URL")):
                if opt_id in labels and opt_id not in requested_sources and os.getenv(env_var, "").strip():
                    requested_sources.append(opt_id)

        exclude = (engine.config.get("filters") or {}).get("exclude") or []
        effective_mode = (mode or "auto").strip().lower()
        if effective_mode not in ("auto", "live", "fallback"):
            effective_mode = "auto"

        live_items: list[dict[str, Any]] = []
        warning_map: dict[str, str] = {}
        cache_hit = False

        should_query_live = effective_mode in ("auto", "live")
        if should_query_live:
            live_query = keyword.strip()
            live_targets: list[str] = []
            for src_id in requested_sources:
                req_key = (SOURCE_METADATA.get(src_id) or {}).get("requires_key")
                if req_key and not os.getenv(req_key, "").strip():
                    warning_map[src_id] = "该扩展连接器尚未配置凭据"
                else:
                    live_targets.append(src_id)

            if live_targets:
                can_use_cache = Engine.search is _ORIG_ENGINE_SEARCH
                cache_tuple = (
                    str(engine.store.path),
                    live_query.lower(),
                    int(days),
                    tuple(sorted(live_targets)),
                    int(limit),
                )
                cache_key_str = "|".join(
                    [
                        live_query.lower(),
                        str(int(days)),
                        ",".join(sorted(live_targets)),
                        str(int(limit)),
                    ]
                )
                cached_payload: dict[str, Any] | None = None
                if can_use_cache:
                    with _CACHE_LOCK:
                        mem_entry = _SEARCH_CACHE.get(cache_tuple)
                        if mem_entry and (time.monotonic() - mem_entry[0]) < _SEARCH_CACHE_TTL:
                            cached_payload = mem_entry[1]
                    if cached_payload is None:
                        try:
                            cached_payload = engine.store.get_cached_query(
                                cache_key_str, ttl_seconds=_SEARCH_CACHE_TTL
                            )
                        except Exception:
                            cached_payload = None

                if cached_payload is not None:
                    cache_hit = True
                    live_items = list(cached_payload.get("items") or [])
                    for k, v in (cached_payload.get("warnings") or {}).items():
                        warning_map[str(k)] = str(v)
                else:
                    tenders, warnings = engine.search(
                        keyword=live_query,
                        days=days,
                        sources=live_targets,
                        limit=limit,
                        apply_config_filters=True,
                        timeout=timeout,
                        fast=True,
                    )
                    for w in warnings:
                        warning_map[str(w.get("source"))] = str(w.get("error") or "上游暂不可达")
                    if tenders:
                        try:
                            engine.store.upsert(tenders)
                        except Exception:
                            pass
                    for t in tenders:
                        live_items.append(_tender_to_dict(t, labels, origin="live"))

                    if can_use_cache and live_items:
                        cache_record = {
                            "items": live_items,
                            "warnings": {k: v for k, v in warning_map.items() if k in live_targets},
                        }
                        with _CACHE_LOCK:
                            if len(_SEARCH_CACHE) >= _MAX_SEARCH_CACHE_ENTRIES and cache_tuple not in _SEARCH_CACHE:
                                oldest_key = min(_SEARCH_CACHE, key=lambda k: _SEARCH_CACHE[k][0])
                                _SEARCH_CACHE.pop(oldest_key, None)
                            _SEARCH_CACHE[cache_tuple] = (time.monotonic(), cache_record)
                        try:
                            engine.store.set_cached_query(cache_key_str, cache_record)
                        except Exception:
                            pass

        # Fallback / offline resilience items (only used in explicit fallback mode or when live sources returned zero hits)
        fallback_items: list[dict[str, Any]] = []
        if effective_mode == "fallback" or (effective_mode == "auto" and not live_items):
            try:
                cached_rows = engine.store.search(
                    keyword=keyword or None,
                    region=region or None,
                    source=",".join(requested_sources) if requested_sources else None,
                    since=since or (date.today() - timedelta(days=max(days, 0))).isoformat(),
                    until=until or None,
                    min_amount=min_amount or None,
                    limit=limit,
                )
                for row in cached_rows:
                    fallback_items.append(_row_to_web_dict(row, labels, origin="cached"))
            except Exception:
                pass

            if effective_mode == "fallback" or not fallback_items:
                curated = search_curated(
                    keyword=keyword,
                    days=days,
                    sources=requested_sources,
                    region=region,
                    since=since,
                    until=until,
                    min_amount=min_amount,
                    exclude=exclude,
                    limit=max(limit, 60),
                )
                for t in curated:
                    fallback_items.append(_tender_to_dict(t, labels, origin="fallback"))

        # Deduplicate preserving live > cached > fallback precedence
        merged: dict[str, dict[str, Any]] = {}
        for item in fallback_items:
            if _matches_filters(
                item,
                region=region,
                min_amount=min_amount,
                since=since,
                until=until,
                exclude=exclude,
            ):
                merged[item["id"]] = item
        for item in live_items:
            if _matches_filters(
                item,
                region=region,
                min_amount=min_amount,
                since=since,
                until=until,
                exclude=exclude,
            ):
                merged[item["id"]] = item

        today_iso = date.today().isoformat()
        ordered = sorted(
            merged.values(),
            key=lambda entry: (
                0 if str(entry.get("publish_date") or "") > today_iso else 1,
                entry.get("publish_date") or "",
                1 if entry.get("origin") == "live" else 0,
            ),
            reverse=True,
        )[:limit]

        # Build calm per-source status
        live_count_by_src: dict[str, int] = {}
        fallback_count_by_src: dict[str, int] = {}
        for item in ordered:
            src_id = str(item.get("source") or "")
            if item.get("origin") == "live":
                live_count_by_src[src_id] = live_count_by_src.get(src_id, 0) + 1
            else:
                fallback_count_by_src[src_id] = fallback_count_by_src.get(src_id, 0) + 1

        sources_status: list[dict[str, Any]] = []
        for src_id in all_known:
            if src_id not in requested_sources:
                continue
            meta = SOURCE_METADATA.get(src_id) or {}
            live_n = live_count_by_src.get(src_id, 0)
            fb_n = fallback_count_by_src.get(src_id, 0)
            err = warning_map.get(src_id)
            if live_n > 0:
                status = "live"
                online = True
                display_status = "在线"
                detail = f"实时返回 {live_n} 条"
            elif should_query_live and not err:
                status = "live_empty"
                online = True
                display_status = "在线"
                detail = "在线（当前条件暂无新匹配）"
            elif effective_mode == "fallback":
                status = "fallback"
                online = False
                display_status = "离线快照"
                detail = "已使用本地公开快照"
            else:
                status = "unreachable"
                online = False
                display_status = "暂不可达"
                detail = err or "上游响应超时，暂不可达"

            sources_status.append(
                {
                    "id": src_id,
                    "label": labels.get(src_id, src_id),
                    "region": meta.get("region", "CN"),
                    "status": status,
                    "online": online,
                    "display_status": display_status,
                    "live_count": live_n,
                    "fallback_count": fb_n,
                    "message": detail,
                }
            )

        live_total = sum(1 for item in ordered if item.get("origin") == "live")
        fallback_total = len(ordered) - live_total
        cutoff_7d = (date.today() - timedelta(days=7)).isoformat()
        recent_7d_count = sum(
            1 for item in ordered if str(item.get("publish_date") or "") >= cutoff_7d
        )
        online_sources_count = sum(1 for s in sources_status if s["online"])
        total_sources_count = len(sources_status)
        elapsed_ms = round((time.perf_counter() - started) * 1000)

        return {
            "total": len(ordered),
            "mode": effective_mode,
            "elapsed_ms": elapsed_ms,
            "cache_hit": cache_hit,
            "query": {
                "keyword": keyword,
                "days": days,
                "sources": requested_sources,
                "region": region or "",
                "min_amount": min_amount or 0,
                "since": since or "",
                "until": until or "",
            },
            "summary": {
                "live_count": live_total,
                "fallback_count": fallback_total,
                "recent_7d_count": recent_7d_count,
                "online_sources_count": online_sources_count,
                "total_sources_count": total_sources_count,
                "cache_hit": cache_hit,
                "live_sources": [s["id"] for s in sources_status if s["status"] == "live"],
                "online_sources": [s["id"] for s in sources_status if s["online"]],
                "unreachable_sources": [s["id"] for s in sources_status if not s["online"]],
                "banner": _build_banner(
                    effective_mode=effective_mode,
                    total=len(ordered),
                    live_total=live_total,
                    online_sources_count=online_sources_count,
                    total_sources_count=total_sources_count,
                    cache_hit=cache_hit,
                    sources_status=sources_status,
                ),
            },
            "sources_status": sources_status,
            "tenders": ordered,
        }
    finally:
        engine.close()


def _build_banner(
    effective_mode: str,
    total: int,
    live_total: int,
    online_sources_count: int,
    total_sources_count: int,
    cache_hit: bool,
    sources_status: list[dict[str, Any]],
) -> dict[str, str]:
    online_labels = [s["label"] for s in sources_status if s["online"]]
    if effective_mode == "fallback":
        return {
            "level": "info",
            "title": f"本地快照数据 · 已检索 {total} 条公开招投标记录",
            "detail": "当前展示离线公开数据，支持多维筛选、详情研判、监控规则匹配与文件导出。",
        }
    if live_total > 0:
        cache_note = " · 5 分钟智能缓存命中" if cache_hit else ""
        return {
            "level": "live",
            "title": f"实时多源同步完成 · 命中 {total} 条最新标讯{cache_note}",
            "detail": (
                f"当前 {online_sources_count}/{total_sources_count} 个公开信源在线"
                + (f"（含 {', '.join(online_labels[:4])}{' 等' if len(online_labels) > 4 else ''}）。" if online_labels else "。")
            ),
        }
    if online_sources_count > 0:
        return {
            "level": "info",
            "title": f"{online_sources_count}/{total_sources_count} 个信源在线 · 当前筛选条件暂无新增标讯",
            "detail": "可尝试放宽关键词、地区或时间窗口以扩大检索范围。",
        }
    return {
        "level": "info",
        "title": f"已加载 {total} 条公开标讯记录",
        "detail": "部分外部站点当前响应较慢，已展示本地可用公开数据，可稍后点击刷新重试。",
    }


def create_app() -> FastAPI:
    app = FastAPI(
        title="BidRadar Web Radar",
        version=__version__,
        description="中国 + 海外公开招投标多源雷达、监控与无状态导出平台",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    def index() -> FileResponse:
        index_file = STATIC_DIR / "index.html"
        if not index_file.exists():
            raise HTTPException(status_code=404, detail="Web UI static/index.html not found")
        return FileResponse(index_file)

    @app.api_route("/favicon.ico", methods=["GET", "HEAD"], include_in_schema=False)
    def favicon() -> Response:
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
            '<rect width="64" height="64" rx="14" fill="#2563eb"/>'
            '<text x="32" y="42" text-anchor="middle" font-family="system-ui,sans-serif" '
            'font-size="28" font-weight="800" fill="#ffffff">BR</text></svg>'
        )
        return Response(
            content=svg,
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.api_route("/api/health", methods=["GET", "HEAD"])
    def health() -> dict[str, Any]:
        config = load_config()
        resolved_db = db_path(config)
        storage_backend = (
            "sqlite_memory"
            if str(resolved_db) == ":memory:"
            else (
                "sqlite_tmp"
                if is_serverless() or str(resolved_db).replace("\\", "/").startswith("/tmp")
                else "sqlite_local"
            )
        )
        return {
            "status": "ok",
            "version": __version__,
            "serverless": is_serverless(),
            "storage": {
                "backend": storage_backend,
                "sqlite_path": str(resolved_db),
            },
            "optional_env": {
                "SAM_API_KEY": bool(os.getenv("SAM_API_KEY", "").strip()),
                "SEARXNG_URL": bool(os.getenv("SEARXNG_URL", "").strip()),
                "CRAWL4AI_URL": bool(os.getenv("CRAWL4AI_URL", "").strip()),
                "BIDRADAR_DB": bool(os.getenv("BIDRADAR_DB", "").strip()),
            },
        }

    @app.api_route("/api/sources", methods=["GET", "HEAD"])
    def list_sources() -> dict[str, Any]:
        engine = _get_engine()
        try:
            labels = engine.source_labels()
            enabled = set(engine.enabled_sources())
            items = []
            for src_id, label in labels.items():
                meta = SOURCE_METADATA.get(src_id) or {}
                req_key = meta.get("requires_key")
                key_configured = bool(os.getenv(req_key, "").strip()) if req_key else True
                items.append(
                    {
                        "id": src_id,
                        "label": label,
                        "region": meta.get("region", "CN"),
                        "enabled": src_id in enabled,
                        "optional": bool(req_key),
                        "requires_key": req_key,
                        "key_configured": key_configured,
                        "description": meta.get("description", ""),
                    }
                )
            return {"sources": items}
        finally:
            engine.close()

    @app.api_route("/api/search", methods=["GET", "HEAD"])
    def api_search(
        keyword: str = Query("", description="搜索关键词（空格分隔）"),
        days: int = Query(30, ge=0, le=365),
        sources: str = Query("", description="逗号分隔的数据源 ID"),
        region: str = Query("", description="地区过滤"),
        min_amount: float = Query(0, ge=0),
        since: str = Query("", description="起始日期 YYYY-MM-DD"),
        until: str = Query("", description="结束日期 YYYY-MM-DD"),
        mode: str = Query("auto", description="auto | live | fallback"),
        limit: int = Query(60, ge=1, le=200),
    ) -> dict[str, Any]:
        return run_radar_search(
            keyword=keyword,
            days=days,
            sources=_split_csv(sources) or None,
            region=region or None,
            min_amount=min_amount or None,
            since=since or None,
            until=until or None,
            mode=mode,
            limit=limit,
        )

    @app.get("/api/tenders/{tender_id:path}")
    def api_tender_detail(
        tender_id: str,
        enrich: bool = Query(False, description="是否尝试实时补全详情"),
    ) -> dict[str, Any]:
        engine = _get_engine()
        try:
            labels = engine.source_labels()
            row = engine.store.get(tender_id)
            if row:
                data = _row_to_web_dict(row, labels)
            else:
                curated = get_curated_by_id(tender_id)
                if not curated:
                    raise HTTPException(status_code=404, detail=f"未找到标讯: {tender_id}")
                data = _tender_to_dict(curated, labels, origin="fallback")

            if enrich and not data.get("content"):
                try:
                    t = tender_from_row(
                        {
                            **data,
                            "external_id": data.get("external_id") or tender_id.split(":", 1)[-1],
                        }
                    )
                    enriched = enrich_tender(t)
                    if enriched.content:
                        engine.store.upsert([enriched])
                        data = _tender_to_dict(enriched, labels, origin=data.get("origin", "live"))
                except Exception:
                    pass
            return {"tender": data}
        finally:
            engine.close()

    @app.post("/api/detail")
    def api_detail_post(payload: DetailRequest) -> dict[str, Any]:
        engine = _get_engine()
        try:
            labels = engine.source_labels()
            tender_data = dict(payload.tender or {})
            tender_id = payload.id or str(tender_data.get("id") or "")
            if not tender_data and tender_id:
                row = engine.store.get(tender_id)
                if row:
                    tender_data = _row_to_web_dict(row, labels)
                else:
                    curated = get_curated_by_id(tender_id)
                    if curated:
                        tender_data = _tender_to_dict(curated, labels, origin="fallback")
            if not tender_data:
                raise HTTPException(status_code=404, detail="未找到标讯详情")
            if payload.enrich and not tender_data.get("content") and tender_data.get("url"):
                try:
                    t = tender_from_row(
                        {
                            **tender_data,
                            "external_id": tender_data.get("external_id")
                            or str(tender_id).split(":", 1)[-1],
                        }
                    )
                    enriched = enrich_tender(t)
                    if enriched.content:
                        tender_data = _tender_to_dict(
                            enriched, labels, origin=str(tender_data.get("origin") or "live")
                        )
                except Exception:
                    pass
            return {"tender": tender_data}
        finally:
            engine.close()

    @app.api_route("/api/export", methods=["GET", "HEAD"])
    def api_export_get(
        format: str = Query("csv", description="csv | json | jsonl | xlsx"),
        keyword: str = Query(""),
        days: int = Query(30, ge=0, le=365),
        sources: str = Query(""),
        region: str = Query(""),
        min_amount: float = Query(0, ge=0),
        since: str = Query(""),
        until: str = Query(""),
        mode: str = Query("auto"),
        limit: int = Query(100, ge=1, le=500),
    ) -> Response:
        result = run_radar_search(
            keyword=keyword,
            days=days,
            sources=_split_csv(sources) or None,
            region=region or None,
            min_amount=min_amount or None,
            since=since or None,
            until=until or None,
            mode=mode,
            limit=limit,
        )
        try:
            payload, media_type, ext = export_bytes(result["tenders"], fmt=format)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        filename = f"bidradar_{date.today().strftime('%Y%m%d')}.{ext}"
        return Response(
            content=payload,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.post("/api/export")
    def api_export_post(req: ExportRequest) -> Response:
        if req.rows is not None:
            rows = req.rows
        else:
            result = run_radar_search(
                keyword=req.keyword,
                days=req.days,
                sources=_split_csv(req.sources) or None,
                region=req.region,
                min_amount=req.min_amount,
                since=req.since,
                until=req.until,
                mode=req.mode,
                limit=req.limit,
            )
            rows = result["tenders"]
        try:
            payload, media_type, ext = export_bytes(rows, fmt=req.format)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        filename = f"bidradar_{date.today().strftime('%Y%m%d')}.{ext}"
        return Response(
            content=payload,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/api/watches")
    def api_list_watches() -> dict[str, Any]:
        engine = _get_engine()
        try:
            return {"watches": engine.store.list_watches()}
        finally:
            engine.close()

    @app.post("/api/watches")
    def api_add_watch(rule: WatchRuleIn) -> dict[str, Any]:
        engine = _get_engine()
        try:
            watch_id = engine.store.add_watch(
                name=rule.name.strip(),
                keywords=rule.keywords,
                regions=rule.regions,
                sources=rule.sources,
                exclude=rule.exclude,
                min_amount=rule.min_amount,
            )
            return {"id": watch_id, "watch": rule.model_dump()}
        finally:
            engine.close()

    @app.delete("/api/watches/{name}")
    def api_delete_watch(name: str) -> dict[str, Any]:
        engine = _get_engine()
        try:
            removed = engine.store.remove_watch(name)
            return {"removed": removed, "name": name}
        finally:
            engine.close()

    @app.post("/api/watches/run")
    def api_run_watches(req: WatchRunRequest | None = None) -> dict[str, Any]:
        payload = req or WatchRunRequest()
        engine = _get_engine()
        try:
            if payload.watches is not None:
                watches = [w.model_dump() for w in payload.watches if w.enabled]
            else:
                watches = engine.store.list_watches()
        finally:
            engine.close()

        results: list[dict[str, Any]] = []
        for watch in watches:
            keywords = watch.get("keywords") or []
            kw_str = " ".join(k for k in keywords if k)
            sources = watch.get("sources") or None
            search_res = run_radar_search(
                keyword=kw_str,
                days=payload.days,
                sources=sources,
                min_amount=watch.get("min_amount") or None,
                mode=payload.mode,
                limit=50,
            )
            regions = watch.get("regions") or []
            exclude = watch.get("exclude") or []
            matched_tenders = []
            for item in search_res["tenders"]:
                text = f"{item.get('title') or ''} {item.get('region') or ''} {item.get('summary') or ''}"
                if exclude and contains_any(str(item.get("title") or ""), exclude):
                    continue
                if regions and not contains_any(text, regions):
                    continue
                matched_tenders.append(item)
            results.append(
                {
                    "watch": watch.get("name"),
                    "keywords": keywords,
                    "matched": len(matched_tenders),
                    "tenders": matched_tenders[:25],
                    "summary": search_res["summary"],
                }
            )
        return {"runs": results}

    @app.get("/api/stats")
    def api_stats() -> dict[str, Any]:
        engine = _get_engine()
        try:
            stats = engine.store.stats()
            curated = search_curated(keyword="", days=365, limit=500)
            stats["curated_count"] = len(curated)
            stats["serverless"] = is_serverless()
            return stats
        finally:
            engine.close()

    return app


app = create_app()
