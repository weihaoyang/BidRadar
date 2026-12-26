from __future__ import annotations

import mimetypes
import os
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import __version__
from .config import db_path, is_serverless, load_config
from .detail import (
    Crawl4AIClient,
    URLValidationError,
    enrich_tender,
    tender_from_row,
    validate_detail_url,
)
from .engine import SOURCE_LABELS, Engine
from .exporters import export_bytes
from .fallback import get_curated_by_id, search_curated
from .models import Tender
from .singseq_platform import (
    PlatformAPIError,
    PlatformContractError,
    SingSeqPlatformConfig,
    build_authorize_url,
    create_pkce_pair,
    exchange_authorization_code,
    fetch_account_me,
    fetch_usage_balance,
    initiate_device_authorization,
    plans_url,
    poll_device_token,
    random_oauth_state,
    refresh_oauth_token,
    resolve_platform_config,
    revoke_oauth_token,
    sanitize_return_to,
)
from .textutil import contains_any

STATIC_DIR = Path(__file__).resolve().parent / "static"
mimetypes.add_type("font/woff2", ".woff2")
_SEARCH_CACHE_TTL = 300.0
_MAX_SEARCH_CACHE_ENTRIES = 64
_CACHE_LOCK = threading.Lock()
_SEARCH_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
_ORIG_ENGINE_SEARCH = Engine.search

ACCESS_COOKIE = "bidradar_platform_access"
REFRESH_COOKIE = "bidradar_platform_refresh"
OAUTH_STATE_COOKIE = "bidradar_platform_oauth_state"
OAUTH_VERIFIER_COOKIE = "bidradar_platform_oauth_verifier"
OAUTH_RETURN_COOKIE = "bidradar_platform_oauth_return"
OAUTH_COOKIE_MAX_AGE = 600
REFRESH_COOKIE_MAX_AGE = 60 * 60 * 24 * 30
OAUTH_CALLBACK_ERROR_ALLOWLIST: dict[str, str] = {
    "access_denied": "access_denied",
    "login_required": "login_required",
    "consent_required": "consent_required",
    "interaction_required": "interaction_required",
    "invalid_request": "invalid_request",
    "invalid_scope": "invalid_scope",
    "unauthorized_client": "unauthorized_client",
    "unsupported_response_type": "unsupported_response_type",
    "server_error": "server_error",
    "temporarily_unavailable": "temporarily_unavailable",
}


def _append_query_param(url_path: str, key: str, value: str) -> str:
    """Append or update a query parameter before any #fragment."""
    parts = urlsplit(url_path)
    params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != key]
    params.append((key, value))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment))


def clear_search_cache() -> None:
    with _CACHE_LOCK:
        _SEARCH_CACHE.clear()


SOURCE_METADATA: dict[str, dict[str, Any]] = {
    "cebpub": {
        "region": "CN",
        "requires_key": None,
        "description": "全国招标投标公共服务平台（上游常限流/405，按需手动勾选启用）",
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
    days: int = Field(default=30, ge=0, le=365)
    sources: str | list[str] | None = None
    region: str | None = None
    min_amount: float | None = Field(default=None, ge=0.0)
    since: str | None = None
    until: str | None = None
    mode: str = "auto"
    limit: int = Field(default=100, ge=1, le=500)
    rows: list[dict[str, Any]] | None = Field(default=None, max_length=1000)


MAX_WATCHES = 20


class WatchRuleIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    keywords: list[str] = Field(default_factory=list)
    regions: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    min_amount: float = Field(default=0.0, ge=0.0)
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("规则名称不能为空")
        if "/" in stripped:
            raise ValueError("规则名称不能包含斜杠 '/'")
        return stripped

    @field_validator("keywords")
    @classmethod
    def validate_keywords(cls, v: list[str]) -> list[str]:
        cleaned = [item.strip() for item in v if isinstance(item, str) and item.strip()]
        if not cleaned:
            raise ValueError("至少需要一个有效关键词")
        return cleaned


class WatchPatchIn(BaseModel):
    enabled: bool | None = None
    keywords: list[str] | None = None
    regions: list[str] | None = None
    sources: list[str] | None = None
    exclude: list[str] | None = None
    min_amount: float | None = Field(default=None, ge=0.0)

    @field_validator("keywords")
    @classmethod
    def validate_keywords(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        cleaned = [item.strip() for item in v if isinstance(item, str) and item.strip()]
        if not cleaned:
            raise ValueError("至少需要一个有效关键词")
        return cleaned


class WatchRunRequest(BaseModel):
    watches: list[WatchRuleIn] | None = Field(default=None, max_length=MAX_WATCHES)
    mode: str = "auto"
    days: int = Field(default=14, ge=0, le=365)


class DetailRequest(BaseModel):
    id: str | None = None
    tender: dict[str, Any] | None = None
    enrich: bool = True


class DeviceFlowRequest(BaseModel):
    device_code: str | None = None


def _request_origin(request: Request) -> str:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
    if host:
        return f"{proto}://{host}"
    return f"{request.url.scheme}://{request.url.netloc}"


def _normalize_origin(raw: str) -> str | None:
    text = raw.strip()
    if not text:
        return None
    parsed = urlsplit(text)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        return None
    host = parsed.hostname.lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is None or (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def _is_cookie_or_browser_auth(request: Request) -> bool:
    auth_header = (request.headers.get("authorization") or "").strip()
    parts = auth_header.split(None, 1)
    has_bearer = len(parts) == 2 and parts[0].lower() == "bearer" and bool(parts[1].strip())
    has_session_cookies = bool(
        (request.cookies.get(ACCESS_COOKIE) or "").strip()
        or (request.cookies.get(REFRESH_COOKIE) or "").strip()
    )
    return has_session_cookies or not has_bearer


def _assert_same_origin(request: Request) -> None:
    """Reject cross-site browser mutations via Sec-Fetch-Site / Origin / Referer.

    Non-browser API and test clients that send none of these headers are allowed.
    """
    sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    origin = (request.headers.get("origin") or "").strip()
    referer = (request.headers.get("referer") or "").strip()
    if not sec_fetch_site and not origin and not referer:
        return
    no_store_headers = {"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"}
    if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
        raise HTTPException(
            status_code=403,
            detail="拒绝跨站请求（CSRF 校验未通过）。",
            headers=no_store_headers,
        )
    expected = _normalize_origin(_request_origin(request))
    if origin:
        norm_origin = _normalize_origin(origin)
        if not expected or not norm_origin or norm_origin != expected:
            raise HTTPException(
                status_code=403,
                detail="拒绝跨站请求（Origin 不匹配）。",
                headers=no_store_headers,
            )
    elif referer:
        norm_referer = _normalize_origin(referer)
        if not expected or not norm_referer or norm_referer != expected:
            raise HTTPException(
                status_code=403,
                detail="拒绝跨站请求（Referer 不匹配）。",
                headers=no_store_headers,
            )


def _is_secure_cookie(request: Request) -> bool:
    if is_serverless():
        return True
    if os.getenv("BIDRADAR_SECURE_COOKIES", "").strip().lower() in ("1", "true", "yes"):
        return True
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").split(",")[0].strip().lower()
    return proto == "https"


def _apply_no_store(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"
    return response


def _set_oauth_cookies(
    response: Response,
    *,
    state: str,
    verifier: str,
    return_to: str,
    secure: bool,
) -> None:
    for name, value in (
        (OAUTH_STATE_COOKIE, state),
        (OAUTH_VERIFIER_COOKIE, verifier),
        (OAUTH_RETURN_COOKIE, return_to),
    ):
        response.set_cookie(
            key=name,
            value=value,
            max_age=OAUTH_COOKIE_MAX_AGE,
            path="/",
            httponly=True,
            secure=secure,
            samesite="lax",
        )


def _clear_oauth_cookies(response: Response, *, secure: bool) -> None:
    for name in (OAUTH_STATE_COOKIE, OAUTH_VERIFIER_COOKIE, OAUTH_RETURN_COOKIE):
        response.set_cookie(
            key=name,
            value="",
            max_age=0,
            path="/",
            httponly=True,
            secure=secure,
            samesite="lax",
        )


def _set_session_cookies(response: Response, tokens: dict[str, Any], *, secure: bool) -> None:
    expires_in = max(int(tokens.get("expires_in") or 3600), 60)
    access_token = str(tokens.get("access_token") or "").strip()
    refresh_token = str(tokens.get("refresh_token") or "").strip()
    if access_token:
        response.set_cookie(
            key=ACCESS_COOKIE,
            value=access_token,
            max_age=expires_in,
            path="/",
            httponly=True,
            secure=secure,
            samesite="lax",
        )
    if refresh_token:
        response.set_cookie(
            key=REFRESH_COOKIE,
            value=refresh_token,
            max_age=REFRESH_COOKIE_MAX_AGE,
            path="/",
            httponly=True,
            secure=secure,
            samesite="lax",
        )
    else:
        response.set_cookie(
            key=REFRESH_COOKIE,
            value="",
            max_age=0,
            path="/",
            httponly=True,
            secure=secure,
            samesite="lax",
        )


def _clear_session_cookies(response: Response, *, secure: bool) -> None:
    for name in (ACCESS_COOKIE, REFRESH_COOKIE):
        response.set_cookie(
            key=name,
            value="",
            max_age=0,
            path="/",
            httponly=True,
            secure=secure,
            samesite="lax",
        )


def _read_access_token(request: Request) -> str:
    auth_header = (request.headers.get("authorization") or "").strip()
    if auth_header:
        parts = auth_header.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            return parts[1].strip()
    return (request.cookies.get(ACCESS_COOKIE) or "").strip()


def _format_user(account: dict[str, Any] | None) -> dict[str, Any] | None:
    if not account or not isinstance(account, dict):
        return None
    user_id = str(account.get("id") or "")
    if not user_id:
        return None
    return {
        "user_id": user_id,
        "display_name": str(account.get("name") or f"用户{user_id[:8]}"),
        "email": account.get("email"),
        "subject_id": account.get("subject_id"),
    }


def _storage_backend_name() -> str:
    config = load_config()
    resolved_db = db_path(config)
    if str(resolved_db) == ":memory:":
        return "sqlite_memory"
    if is_serverless() or str(resolved_db).replace("\\", "/").startswith("/tmp"):
        return "sqlite_tmp"
    return "sqlite_local"


def _session_response_payload(
    cfg: SingSeqPlatformConfig,
    account: dict[str, Any] | None,
    balance: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    user = _format_user(account)
    subject_id = str(user.get("subject_id") or "") if user else None
    return {
        "authenticated": bool(user),
        "user": user,
        "balance": balance if balance is not None else [],
        "product_code": cfg.product_code,
        "plans_url": plans_url(cfg.base_url, cfg.product_code, subject_id=subject_id or None),
        "storage": {"backend": _storage_backend_name()},
    }


def _resolve_authenticated_user(
    request: Request,
    response: Response | None = None,
) -> dict[str, Any] | None:
    access_token = _read_access_token(request)
    refresh_token = (request.cookies.get(REFRESH_COOKIE) or "").strip()
    if not access_token and not refresh_token:
        return None
    try:
        cfg = resolve_platform_config(_request_origin(request))
    except PlatformContractError:
        return None

    if access_token:
        try:
            account = fetch_account_me(base_url=cfg.base_url, access_token=access_token, timeout=6.0)
            return _format_user(account)
        except PlatformAPIError as exc:
            if exc.status != 401:
                return None
        except PlatformContractError:
            return None

    if not refresh_token:
        return None

    secure = _is_secure_cookie(request)
    rotated_tokens: dict[str, Any] | None = None
    try:
        tokens = refresh_oauth_token(
            base_url=cfg.base_url,
            client_id=cfg.client_id,
            refresh_token=refresh_token,
            timeout=6.0,
        )
        if not tokens.get("refresh_token"):
            tokens = {**tokens, "refresh_token": refresh_token}
        rotated_tokens = tokens
        new_access = str(tokens.get("access_token") or "")
        if not new_access:
            if response is not None and tokens.get("refresh_token") != refresh_token:
                _set_session_cookies(response, tokens, secure=secure)
                _apply_no_store(response)
            return None
        account = fetch_account_me(base_url=cfg.base_url, access_token=new_access, timeout=6.0)
        user = _format_user(account)
        if user and response is not None:
            _set_session_cookies(response, tokens, secure=secure)
            _apply_no_store(response)
        return user
    except PlatformAPIError as exc:
        if response is not None:
            if exc.status in (400, 401):
                _clear_session_cookies(response, secure=secure)
                _apply_no_store(response)
            elif rotated_tokens and exc.status >= 500:
                _set_session_cookies(response, rotated_tokens, secure=secure)
                _apply_no_store(response)
        return None
    except PlatformContractError:
        return None


def _unauthenticated_watch_response(response: Response) -> JSONResponse:
    err = JSONResponse(
        status_code=401,
        content={
            "detail": "云端监控规则同步需要登录奇点序列统一账号；未登录状态下规则仅保存在当前浏览器本地。",
        },
    )
    for cookie_hdr in response.headers.getlist("set-cookie"):
        err.headers.append("set-cookie", cookie_hdr)
    return _apply_no_store(err)


def _tender_dedupe_key(item: dict[str, Any]) -> tuple[str, str, str]:
    src = str(item.get("source") or "").strip().lower()
    norm_title = " ".join(str(item.get("title") or "").split()).lower()
    pub = str(item.get("publish_date") or "").strip()
    return (src, norm_title, pub)


def _merge_dedupe_tenders(items_by_precedence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate by both id and normalized (source, title, publish_date).

    Later items in items_by_precedence overwrite earlier ones (e.g. live > cached > fallback).
    """
    by_id: dict[str, dict[str, Any]] = {}
    id_by_sig: dict[tuple[str, str, str], str] = {}
    for item in items_by_precedence:
        item_id = str(item.get("id") or "")
        sig = _tender_dedupe_key(item)
        if sig[1]:
            existing_id = id_by_sig.get(sig)
            if existing_id and existing_id != item_id:
                by_id.pop(existing_id, None)
            id_by_sig[sig] = item_id
        by_id[item_id] = item
    return list(by_id.values())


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
    timeout: float = 3.8,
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

                    failed_live_count = sum(1 for s in live_targets if s in warning_map)
                    mostly_failed = bool(live_targets) and (failed_live_count * 2 > len(live_targets))
                    if can_use_cache and live_items and not mostly_failed:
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

        # Deduplicate preserving live > cached > fallback precedence (by id and (source, title, publish_date))
        candidates_without_amount = _merge_dedupe_tenders(
            [
                item
                for item in (fallback_items + live_items)
                if _matches_filters(
                    item,
                    region=region,
                    min_amount=None,
                    since=since,
                    until=until,
                    exclude=exclude,
                )
            ]
        )
        min_amount_excluded_unannounced = 0
        if min_amount and float(min_amount) > 0:
            min_amount_excluded_unannounced = sum(
                1 for item in candidates_without_amount if not item.get("amount")
            )
            filtered_candidates = [
                item
                for item in candidates_without_amount
                if float(item.get("amount") or 0) >= float(min_amount)
            ]
        else:
            filtered_candidates = candidates_without_amount

        today_iso = date.today().isoformat()
        ordered = sorted(
            filtered_candidates,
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
                "min_amount_excluded_unannounced": min_amount_excluded_unannounced,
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
                    min_amount_excluded_unannounced=min_amount_excluded_unannounced,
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
    min_amount_excluded_unannounced: int = 0,
) -> dict[str, str]:
    online_labels = [s["label"] for s in sources_status if s["online"]]
    amount_hint = (
        f" 已因最低预算筛选过滤 {min_amount_excluded_unannounced} 条预算「未公布」的标讯；如需查看未披露预算项目，请将最低预算调回「不限金额」。"
        if min_amount_excluded_unannounced > 0
        else ""
    )
    if effective_mode == "fallback":
        return {
            "level": "info",
            "title": f"本地快照数据 · 已检索 {total} 条公开招投标记录",
            "detail": (
                "当前展示离线公开数据，支持多维筛选、详情研判、监控规则匹配与文件导出。"
                + amount_hint
            ),
        }
    if live_total > 0:
        cache_note = " · 5 分钟智能缓存命中" if cache_hit else ""
        return {
            "level": "live",
            "title": f"实时多源同步完成 · 命中 {total} 条最新标讯{cache_note}",
            "detail": (
                f"当前 {online_sources_count}/{total_sources_count} 个公开信源在线"
                + (f"（含 {', '.join(online_labels[:4])}{' 等' if len(online_labels) > 4 else ''}）。" if online_labels else "。")
                + amount_hint
            ),
        }
    if online_sources_count > 0:
        return {
            "level": "info",
            "title": f"{online_sources_count}/{total_sources_count} 个信源在线 · 当前筛选条件暂无新增标讯",
            "detail": (
                "可尝试放宽关键词、地区或时间窗口以扩大检索范围。"
                + amount_hint
            ),
        }
    return {
        "level": "info",
        "title": f"已加载 {total} 条公开标讯记录",
        "detail": (
            "部分外部站点当前响应较慢，已展示本地可用公开数据，可稍后点击刷新重试。"
            + amount_hint
        ),
    }


def _cors_allowed_origins() -> list[str]:
    defaults = [
        "https://bidradar-eight.vercel.app",
        "https://platform.singseq.com",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ]
    extra = [
        origin.strip().rstrip("/")
        for origin in os.getenv("BIDRADAR_CORS_ORIGINS", "").split(",")
        if origin.strip()
    ]
    return list(dict.fromkeys(defaults + extra))


def create_app() -> FastAPI:
    app = FastAPI(
        title="BidRadar Web Radar",
        version=__version__,
        description="中国 + 海外公开招投标多源雷达、监控与无状态导出平台",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_allowed_origins(),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "HEAD", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
    )

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.exception_handler(PlatformContractError)
    def handle_platform_contract_error(
        request: Request, exc: PlatformContractError
    ) -> JSONResponse:
        response = JSONResponse(
            status_code=503,
            content={
                "ok": False,
                "detail": str(exc),
                "reason_code": exc.code,
            },
            headers={
                "Cache-Control": "no-store, max-age=0",
                "Pragma": "no-cache",
            },
        )
        if request.url.path == "/auth/callback":
            _clear_oauth_cookies(response, secure=_is_secure_cookie(request))
        return response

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
            '<rect width="64" height="64" rx="14" fill="#154571"/>'
            '<text x="32" y="42" text-anchor="middle" font-family="system-ui,sans-serif" '
            'font-size="28" font-weight="800" fill="#ffffff">BR</text></svg>'
        )
        return Response(
            content=svg,
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    # ---- SingSeq Platform OAuth2 BFF Routes (RFC 9700 S256 PKCE + RFC 8628 Device Flow) ----
    @app.get("/api/auth/login", include_in_schema=False)
    def api_auth_login(request: Request, return_to: str = Query("/")) -> Response:
        safe_return = sanitize_return_to(return_to)
        secure = _is_secure_cookie(request)
        try:
            cfg = resolve_platform_config(_request_origin(request))
            pkce = create_pkce_pair()
            state = random_oauth_state()
            authorize_location = build_authorize_url(
                base_url=cfg.base_url,
                client_id=cfg.client_id,
                redirect_uri=cfg.redirect_uri,
                scopes=cfg.scopes,
                state=state,
                code_challenge=pkce.challenge,
            )
            response = RedirectResponse(url=authorize_location, status_code=302)
            _apply_no_store(response)
            _set_oauth_cookies(
                response,
                state=state,
                verifier=pkce.verifier,
                return_to=safe_return,
                secure=secure,
            )
            return response
        except (PlatformContractError, Exception):
            target = _append_query_param(safe_return, "auth_error", "login_init_failed")
            response = RedirectResponse(url=target, status_code=302)
            _apply_no_store(response)
            return response

    @app.get("/auth/callback", include_in_schema=False)
    def auth_callback(
        request: Request,
        code: str = Query(""),
        state: str = Query(""),
        error: str = Query(""),
        error_description: str = Query(""),
    ) -> Response:
        del error_description  # Never reflect arbitrary untrusted query text
        secure = _is_secure_cookie(request)
        return_to = sanitize_return_to(request.cookies.get(OAUTH_RETURN_COOKIE))
        expected_state = (request.cookies.get(OAUTH_STATE_COOKIE) or "").strip()
        verifier = (request.cookies.get(OAUTH_VERIFIER_COOKIE) or "").strip()
        clean_code = code.strip()
        clean_state = state.strip()
        clean_error = error.strip().lower()

        if not clean_state or not expected_state:
            response = JSONResponse(
                status_code=400,
                content={
                    "detail": "登录回调缺少必要参数或授权请求已过期，请重新登录。",
                    "reason_code": "identity_callback_incomplete",
                },
            )
            _apply_no_store(response)
            _clear_oauth_cookies(response, secure=secure)
            return response

        if not secrets.compare_digest(clean_state, expected_state):
            response = JSONResponse(
                status_code=400,
                content={
                    "detail": "登录回调的 state 校验失败，请重新登录。",
                    "reason_code": "identity_state_mismatch",
                },
            )
            _apply_no_store(response)
            _clear_oauth_cookies(response, secure=secure)
            return response

        if clean_error:
            safe_error = OAUTH_CALLBACK_ERROR_ALLOWLIST.get(clean_error, "oauth_error")
            target = _append_query_param(return_to, "auth_error", safe_error)
            response = RedirectResponse(url=target, status_code=302)
            _apply_no_store(response)
            _clear_oauth_cookies(response, secure=secure)
            return response

        if not clean_code or not verifier:
            response = JSONResponse(
                status_code=400,
                content={
                    "detail": "登录回调缺少必要参数或授权请求已过期，请重新登录。",
                    "reason_code": "identity_callback_incomplete",
                },
            )
            _apply_no_store(response)
            _clear_oauth_cookies(response, secure=secure)
            return response

        try:
            cfg = resolve_platform_config(_request_origin(request))
            tokens = exchange_authorization_code(
                base_url=cfg.base_url,
                client_id=cfg.client_id,
                code=clean_code,
                redirect_uri=cfg.redirect_uri,
                verifier=verifier,
            )
            access_token = str(tokens.get("access_token") or "")
            if not access_token:
                raise PlatformAPIError(502, "统一平台未返回有效的访问令牌。")
            fetch_account_me(base_url=cfg.base_url, access_token=access_token)
            response = RedirectResponse(url=return_to, status_code=302)
            _apply_no_store(response)
            _clear_oauth_cookies(response, secure=secure)
            _set_session_cookies(response, tokens, secure=secure)
            return response
        except PlatformAPIError as exc:
            status_code = 502 if exc.status >= 500 else exc.status
            response = JSONResponse(
                status_code=status_code,
                content={
                    "detail": str(exc) or "登录失败，请重新登录。",
                    "reason_code": "platform_oauth_exchange_failed",
                },
            )
            _apply_no_store(response)
            _clear_oauth_cookies(response, secure=secure)
            return response

    @app.get("/api/auth/session")
    def api_auth_session_get(request: Request) -> Response:
        secure = _is_secure_cookie(request)
        cfg = resolve_platform_config(_request_origin(request))
        access_token = _read_access_token(request)
        refresh_token = (request.cookies.get(REFRESH_COOKIE) or "").strip()

        def _try_silent_refresh() -> Response:
            if not refresh_token:
                return _apply_no_store(JSONResponse(content=_session_response_payload(cfg, None)))
            rotated_tokens: dict[str, Any] | None = None
            try:
                tokens = refresh_oauth_token(
                    base_url=cfg.base_url,
                    client_id=cfg.client_id,
                    refresh_token=refresh_token,
                )
                if not tokens.get("refresh_token"):
                    tokens = {**tokens, "refresh_token": refresh_token}
                rotated_tokens = tokens
                new_access = str(tokens.get("access_token") or "")
                if not new_access:
                    raise PlatformAPIError(502, "统一平台未返回有效的访问令牌。")
                account = fetch_account_me(base_url=cfg.base_url, access_token=new_access)
                try:
                    balance = fetch_usage_balance(
                        base_url=cfg.base_url,
                        access_token=new_access,
                        product_code=cfg.product_code,
                    )
                except PlatformAPIError:
                    balance = []
                response = JSONResponse(
                    content=_session_response_payload(cfg, account, balance=balance)
                )
                _apply_no_store(response)
                _set_session_cookies(response, tokens, secure=secure)
                return response
            except PlatformAPIError as exc:
                if exc.status in (400, 401):
                    response = JSONResponse(content=_session_response_payload(cfg, None))
                    _apply_no_store(response)
                    _clear_session_cookies(response, secure=secure)
                    return response
                status_code = 502 if exc.status == 502 else (503 if exc.status >= 500 else exc.status)
                response = JSONResponse(
                    status_code=status_code,
                    content={
                        "detail": str(exc) if exc.status == 502 else "统一账户服务暂时不可用。",
                        "reason_code": "platform_account_unavailable",
                    },
                )
                _apply_no_store(response)
                if rotated_tokens and exc.status >= 500:
                    _set_session_cookies(response, rotated_tokens, secure=secure)
                return response

        if not access_token:
            return _try_silent_refresh()

        try:
            account = fetch_account_me(base_url=cfg.base_url, access_token=access_token)
            try:
                balance = fetch_usage_balance(
                    base_url=cfg.base_url,
                    access_token=access_token,
                    product_code=cfg.product_code,
                )
            except PlatformAPIError:
                balance = []
            return _apply_no_store(
                JSONResponse(content=_session_response_payload(cfg, account, balance=balance))
            )
        except PlatformAPIError as exc:
            if exc.status == 401:
                return _try_silent_refresh()
            status_code = 503 if exc.status >= 500 else exc.status
            return _apply_no_store(
                JSONResponse(
                    status_code=status_code,
                    content={
                        "detail": "统一账户服务暂时不可用。",
                        "reason_code": "platform_account_unavailable",
                    },
                )
            )

    @app.post("/api/auth/session")
    def api_auth_session_refresh(request: Request) -> Response:
        _assert_same_origin(request)
        secure = _is_secure_cookie(request)
        cfg = resolve_platform_config(_request_origin(request))
        refresh_token = (request.cookies.get(REFRESH_COOKIE) or "").strip()
        if not refresh_token:
            return _apply_no_store(
                JSONResponse(
                    status_code=401,
                    content={
                        "detail": "登录已过期，请重新登录。",
                        "reason_code": "identity_refresh_missing",
                    },
                )
            )
        rotated_tokens: dict[str, Any] | None = None
        try:
            tokens = refresh_oauth_token(
                base_url=cfg.base_url,
                client_id=cfg.client_id,
                refresh_token=refresh_token,
            )
            if not tokens.get("refresh_token"):
                tokens = {**tokens, "refresh_token": refresh_token}
            rotated_tokens = tokens
            access_token = str(tokens.get("access_token") or "")
            if not access_token:
                raise PlatformAPIError(502, "统一平台未返回有效的访问令牌。")
            account = fetch_account_me(base_url=cfg.base_url, access_token=access_token)
            try:
                balance = fetch_usage_balance(
                    base_url=cfg.base_url,
                    access_token=access_token,
                    product_code=cfg.product_code,
                )
            except PlatformAPIError:
                balance = []
            response = JSONResponse(content=_session_response_payload(cfg, account, balance=balance))
            _apply_no_store(response)
            _set_session_cookies(response, tokens, secure=secure)
            return response
        except PlatformAPIError as exc:
            is_auth_err = exc.status in (400, 401)
            status_code = (
                401
                if is_auth_err
                else (502 if exc.status == 502 else (503 if exc.status >= 500 else exc.status))
            )
            response = JSONResponse(
                status_code=status_code,
                content={
                    "detail": (
                        "登录已过期，请重新登录。"
                        if is_auth_err
                        else (str(exc) if exc.status == 502 else "统一账户会话暂时无法恢复。")
                    ),
                    "reason_code": "identity_refresh_rejected" if is_auth_err else "platform_refresh_unavailable",
                },
            )
            _apply_no_store(response)
            if is_auth_err:
                _clear_session_cookies(response, secure=secure)
            elif rotated_tokens and exc.status >= 500:
                _set_session_cookies(response, rotated_tokens, secure=secure)
            return response

    @app.delete("/api/auth/session")
    def api_auth_session_logout(request: Request) -> Response:
        _assert_same_origin(request)
        secure = _is_secure_cookie(request)
        cfg = resolve_platform_config(_request_origin(request))
        refresh_token = (request.cookies.get(REFRESH_COOKIE) or "").strip()
        access_token = _read_access_token(request)
        token_to_revoke = refresh_token or access_token
        hint = "refresh_token" if refresh_token else "access_token"
        if token_to_revoke:
            revoke_oauth_token(
                base_url=cfg.base_url,
                client_id=cfg.client_id,
                token=token_to_revoke,
                token_type_hint=hint,
            )
        response = JSONResponse(content=_session_response_payload(cfg, None))
        _apply_no_store(response)
        _clear_session_cookies(response, secure=secure)
        _clear_oauth_cookies(response, secure=secure)
        return response

    @app.post("/api/auth/device")
    def api_auth_device(request: Request, payload: DeviceFlowRequest | None = None) -> Response:
        cfg = resolve_platform_config(_request_origin(request))
        body = payload or DeviceFlowRequest()
        try:
            if body.device_code and body.device_code.strip():
                tokens = poll_device_token(
                    base_url=cfg.base_url,
                    client_id=cfg.client_id,
                    device_code=body.device_code.strip(),
                )
                return _apply_no_store(
                    JSONResponse(content={"product_code": cfg.product_code, **tokens})
                )
            device_data = initiate_device_authorization(
                base_url=cfg.base_url,
                client_id=cfg.client_id,
                scopes=cfg.scopes,
            )
            return _apply_no_store(
                JSONResponse(
                    content={
                        "product_code": cfg.product_code,
                        "client_id": cfg.client_id,
                        **device_data,
                    }
                )
            )
        except PlatformAPIError as exc:
            status_code = 502 if exc.status >= 500 else exc.status
            return _apply_no_store(
                JSONResponse(
                    status_code=status_code,
                    content={
                        "detail": str(exc),
                        "payload": exc.payload,
                        "reason_code": "platform_device_flow_error",
                    },
                )
            )

    @app.api_route("/api/health", methods=["GET", "HEAD"])
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "serverless": is_serverless(),
            "storage": {
                "backend": _storage_backend_name(),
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

            if enrich and not data.get("content") and data.get("url"):
                try:
                    validate_detail_url(str(data["url"]), resolve_dns=False)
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
                except URLValidationError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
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
            raw_url = str(tender_data.get("url") or "").strip()
            if payload.tender and raw_url:
                try:
                    validate_detail_url(raw_url, resolve_dns=False)
                except URLValidationError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
            if payload.enrich and not tender_data.get("content") and raw_url:
                try:
                    validate_detail_url(raw_url, resolve_dns=False)
                    if "#" in raw_url and not Crawl4AIClient().configured:
                        return {"tender": tender_data}
                    validate_detail_url(raw_url, resolve_dns=True)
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
                except URLValidationError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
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
    def api_list_watches(request: Request, response: Response) -> dict[str, Any]:
        _apply_no_store(response)
        owner_id: str | None = None
        if is_serverless():
            user = _resolve_authenticated_user(request, response=response)
            if not user:
                return {"watches": [], "storage": "browser_local", "authenticated": False}
            owner_id = str(user["user_id"])
        engine = _get_engine()
        try:
            return {
                "watches": engine.store.list_watches(owner_id=owner_id),
                "storage": _storage_backend_name(),
            }
        finally:
            engine.close()

    @app.post("/api/watches")
    def api_add_watch(request: Request, response: Response, rule: WatchRuleIn) -> Any:
        _apply_no_store(response)
        if _is_cookie_or_browser_auth(request):
            _assert_same_origin(request)
        owner_id: str | None = None
        if is_serverless():
            user = _resolve_authenticated_user(request, response=response)
            if not user:
                return _unauthenticated_watch_response(response)
            owner_id = str(user["user_id"])
        engine = _get_engine()
        try:
            watch_name = rule.name.strip()
            existing_watches = engine.store.list_watches(owner_id=owner_id)
            existing_names = {str(w.get("name") or "") for w in existing_watches}
            if watch_name not in existing_names and len(existing_watches) >= MAX_WATCHES:
                raise HTTPException(
                    status_code=400,
                    detail=f"最多支持 {MAX_WATCHES} 条监控规则，请先删除或编辑已有规则",
                )
            watch_id = engine.store.add_watch(
                name=watch_name,
                keywords=rule.keywords,
                regions=rule.regions,
                sources=rule.sources,
                exclude=rule.exclude,
                min_amount=rule.min_amount,
                enabled=rule.enabled,
                owner_id=owner_id,
            )
            return {"id": watch_id, "watch": rule.model_dump()}
        finally:
            engine.close()

    @app.patch("/api/watches/{name}")
    def api_patch_watch(request: Request, response: Response, name: str, patch: WatchPatchIn) -> Any:
        _apply_no_store(response)
        if _is_cookie_or_browser_auth(request):
            _assert_same_origin(request)
        owner_id: str | None = None
        if is_serverless():
            user = _resolve_authenticated_user(request, response=response)
            if not user:
                return _unauthenticated_watch_response(response)
            owner_id = str(user["user_id"])
        engine = _get_engine()
        try:
            updated = engine.store.update_watch(
                name,
                owner_id=owner_id,
                enabled=patch.enabled,
                keywords=patch.keywords,
                regions=patch.regions,
                sources=patch.sources,
                exclude=patch.exclude,
                min_amount=patch.min_amount,
            )
            if not updated:
                raise HTTPException(status_code=404, detail=f"未找到监控规则: {name}")
            return {"updated": True, "watch": updated}
        finally:
            engine.close()

    @app.delete("/api/watches/{name}")
    def api_delete_watch(request: Request, response: Response, name: str) -> Any:
        _apply_no_store(response)
        if _is_cookie_or_browser_auth(request):
            _assert_same_origin(request)
        owner_id: str | None = None
        if is_serverless():
            user = _resolve_authenticated_user(request, response=response)
            if not user:
                return _unauthenticated_watch_response(response)
            owner_id = str(user["user_id"])
        engine = _get_engine()
        try:
            removed = engine.store.remove_watch(name, owner_id=owner_id)
            return {"removed": removed, "name": name}
        finally:
            engine.close()

    @app.post("/api/watches/run")
    def api_run_watches(
        request: Request,
        response: Response,
        req: WatchRunRequest | None = None,
    ) -> dict[str, Any]:
        _apply_no_store(response)
        if _is_cookie_or_browser_auth(request):
            _assert_same_origin(request)
        payload = req or WatchRunRequest()
        if payload.watches is not None:
            watches = [w.model_dump() for w in payload.watches if w.enabled]
        else:
            owner_id: str | None = None
            if is_serverless():
                user = _resolve_authenticated_user(request, response=response)
                if not user:
                    return {"runs": []}
                owner_id = str(user["user_id"])
            engine = _get_engine()
            try:
                watches = [
                    w for w in engine.store.list_watches(owner_id=owner_id) if w.get("enabled", True)
                ][:MAX_WATCHES]
            finally:
                engine.close()

        results: list[dict[str, Any]] = []
        for watch in watches:
            keywords = list(
                dict.fromkeys(
                    str(k).strip() for k in (watch.get("keywords") or []) if str(k).strip()
                )
            )
            sources = watch.get("sources") or None
            min_amt = watch.get("min_amount") or None

            # True OR semantics: execute bounded parallel per-keyword searches and union matches
            search_terms = keywords[:6] if keywords else [""]
            if len(keywords) > 6:
                search_terms.append("")

            sub_results: list[dict[str, Any]] = []
            if len(search_terms) == 1:
                sub_results.append(
                    run_radar_search(
                        keyword=search_terms[0],
                        days=payload.days,
                        sources=sources,
                        min_amount=min_amt,
                        mode=payload.mode,
                        limit=50,
                        timeout=3.5,
                    )
                )
            else:
                with ThreadPoolExecutor(max_workers=min(4, len(search_terms))) as pool:
                    futures = [
                        pool.submit(
                            run_radar_search,
                            keyword=term,
                            days=payload.days,
                            sources=sources,
                            min_amount=min_amt,
                            mode=payload.mode,
                            limit=40,
                            timeout=3.5,
                        )
                        for term in search_terms
                    ]
                    for fut in as_completed(futures):
                        try:
                            sub_results.append(fut.result())
                        except Exception:
                            pass

            # Collect candidates with fallback < cached < live precedence so live always wins dedupe
            fallback_pool: list[dict[str, Any]] = []
            cached_pool: list[dict[str, Any]] = []
            live_pool: list[dict[str, Any]] = []
            last_summary: dict[str, Any] = {}
            for sub in sub_results:
                last_summary = sub.get("summary") or last_summary
                for item in sub.get("tenders") or []:
                    origin = item.get("origin")
                    if origin == "live":
                        live_pool.append(item)
                    elif origin == "cached":
                        cached_pool.append(item)
                    else:
                        fallback_pool.append(item)

            merged_items = _merge_dedupe_tenders(fallback_pool + cached_pool + live_pool)
            regions = watch.get("regions") or []
            exclude = watch.get("exclude") or []
            matched_tenders: list[dict[str, Any]] = []
            for item in merged_items:
                title = str(item.get("title") or "")
                text = " ".join(
                    [
                        title,
                        str(item.get("region") or ""),
                        str(item.get("buyer") or ""),
                        str(item.get("summary") or ""),
                        str(item.get("category") or ""),
                    ]
                )
                if exclude and contains_any(title, exclude):
                    continue
                if regions and not contains_any(text, regions):
                    continue
                if min_amt and float(item.get("amount") or 0) < float(min_amt):
                    continue
                if keywords and not contains_any(text, keywords):
                    continue
                matched_tenders.append(item)

            matched_tenders.sort(
                key=lambda entry: (
                    entry.get("publish_date") or "",
                    1 if entry.get("origin") == "live" else 0,
                ),
                reverse=True,
            )
            results.append(
                {
                    "watch": watch.get("name"),
                    "keywords": keywords,
                    "matched": len(matched_tenders),
                    "tenders": matched_tenders[:25],
                    "summary": last_summary,
                }
            )
        return {"runs": results}

    @app.get("/api/stats")
    def api_stats() -> dict[str, Any]:
        engine = _get_engine()
        try:
            stats = engine.store.stats()
            if is_serverless():
                stats.pop("db", None)
            curated = search_curated(keyword="", days=365, limit=500)
            stats["curated_count"] = len(curated)
            stats["serverless"] = is_serverless()
            return stats
        finally:
            engine.close()

    return app


app = create_app()
