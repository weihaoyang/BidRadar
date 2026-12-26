from __future__ import annotations

import base64
import hashlib
import os
import posixpath
import secrets
import unicodedata
from dataclasses import dataclass
from typing import Any, NamedTuple, Sequence
from urllib.parse import quote, unquote, urlencode, urlparse, urlsplit, urlunsplit

import httpx

PLATFORM_CANONICAL_BASE_URL = "https://platform.singseq.com"
DEFAULT_PRODUCT_CODE = "bidradar"
DEFAULT_CLIENT_ID = "0d2b0141ccf54d339c88707cd4e9f4bf"
DEFAULT_SCOPES: tuple[str, ...] = ("account.read", "usage.write")
DEFAULT_REDIRECT_URI = "https://bidradar-eight.vercel.app/auth/callback"
REGISTERED_REDIRECT_ORIGINS: frozenset[str] = frozenset(
    {
        "https://bidradar-eight.vercel.app",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    }
)

FORBIDDEN_DIRECT_IDP_HOSTS: frozenset[str] = frozenset({"id.singseq.com"})
RETIRED_LEGACY_HOSTS: frozenset[str] = frozenset({"app.singseq.com"})
FORBIDDEN_CASDOOR_CLIENT_IDS: frozenset[str] = frozenset(
    {
        "quant-arena",
        "singseq-platform",
        "app-built-in",
        "singseq-website",
    }
)


class PlatformContractError(ValueError):
    """Raised when SingSeq Platform SDK contract guardrails are violated."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class PlatformAPIError(RuntimeError):
    """Raised when a SingSeq Platform API request returns an error status."""

    def __init__(self, status: int, message: str, payload: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.payload = payload


class PkcePair(NamedTuple):
    verifier: str
    challenge: str


def assert_platform_base_url(base_url: str) -> str:
    """Enforce the SingSeq Platform API boundary at runtime.

    Rejects direct Casdoor (`id.singseq.com`) and retired legacy (`app.singseq.com`)
    origins as well as malformed URLs.
    """
    trimmed = (base_url or "").strip()
    parsed = urlparse(trimmed)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise PlatformContractError(
            "invalid_platform_base_url",
            f'Invalid SingSeq platform baseUrl "{base_url}". Pass the SingSeq Platform API origin '
            f"(e.g. {PLATFORM_CANONICAL_BASE_URL}).",
        )

    host = parsed.hostname.lower().rstrip(".")
    path = (parsed.path or "").lower()

    if (
        host in FORBIDDEN_DIRECT_IDP_HOSTS
        or "/login/oauth/authorize" in path
        or "/signup/oauth/authorize" in path
    ):
        raise PlatformContractError(
            "forbidden_direct_idp_base_url",
            f'Forbidden baseUrl "{base_url}": products must authenticate via the SingSeq Platform '
            f"API ({PLATFORM_CANONICAL_BASE_URL}), never directly against Casdoor (id.singseq.com).",
        )

    if host in RETIRED_LEGACY_HOSTS:
        raise PlatformContractError(
            "retired_legacy_base_url",
            f'Retired baseUrl "{base_url}": app.singseq.com is retired; use {PLATFORM_CANONICAL_BASE_URL}.',
        )

    return trimmed.rstrip("/")


def assert_product_oauth_client_id(client_id: str) -> str:
    """Reject empty or known Casdoor application names used in place of a product client_id."""
    trimmed = (client_id or "").strip()
    if not trimmed:
        raise PlatformContractError(
            "forbidden_casdoor_client_id",
            "Missing SingSeq Platform product OAuth client_id.",
        )
    if trimmed.lower() in FORBIDDEN_CASDOOR_CLIENT_IDS:
        raise PlatformContractError(
            "forbidden_casdoor_client_id",
            f'Forbidden product OAuth clientId "{client_id}": that is a Casdoor application ID, '
            f"not a SingSeq Platform product client_id. Use the product client_id registered on "
            f"{PLATFORM_CANONICAL_BASE_URL}.",
        )
    return trimmed


@dataclass(frozen=True)
class SingSeqPlatformConfig:
    base_url: str = PLATFORM_CANONICAL_BASE_URL
    product_code: str = DEFAULT_PRODUCT_CODE
    client_id: str = DEFAULT_CLIENT_ID
    redirect_uri: str = DEFAULT_REDIRECT_URI
    scopes: tuple[str, ...] = DEFAULT_SCOPES

    def __post_init__(self) -> None:
        normalized_base = assert_platform_base_url(self.base_url)
        normalized_client = assert_product_oauth_client_id(self.client_id)
        object.__setattr__(self, "base_url", normalized_base)
        object.__setattr__(self, "client_id", normalized_client)


def resolve_platform_config(request_origin: str | None = None) -> SingSeqPlatformConfig:
    base_url = os.getenv("SINGSEQ_PLATFORM_BASE_URL", PLATFORM_CANONICAL_BASE_URL).strip()
    product_code = os.getenv("SINGSEQ_PRODUCT_CODE", DEFAULT_PRODUCT_CODE).strip() or DEFAULT_PRODUCT_CODE
    client_id = os.getenv("SINGSEQ_CLIENT_ID", DEFAULT_CLIENT_ID).strip()
    env_redirect = os.getenv("SINGSEQ_REDIRECT_URI", "").strip()
    if env_redirect:
        redirect_uri = env_redirect
    elif request_origin and request_origin.rstrip("/") in REGISTERED_REDIRECT_ORIGINS:
        redirect_uri = f"{request_origin.rstrip('/')}/auth/callback"
    else:
        redirect_uri = DEFAULT_REDIRECT_URI

    raw_scopes = os.getenv("SINGSEQ_SCOPES", "").strip()
    scopes = tuple(s for s in raw_scopes.split() if s) if raw_scopes else DEFAULT_SCOPES

    return SingSeqPlatformConfig(
        base_url=base_url,
        product_code=product_code,
        client_id=client_id,
        redirect_uri=redirect_uri,
        scopes=scopes,
    )


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def random_oauth_state(nbytes: int = 32) -> str:
    return _b64url(secrets.token_bytes(nbytes))


def create_pkce_pair() -> PkcePair:
    verifier = random_oauth_state(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return PkcePair(verifier=verifier, challenge=_b64url(digest))


def _resolve_whatwg_path(path: str) -> str:
    """Resolve dot segments (including percent-encoded %2e) per WHATWG URL rules."""
    if not path.startswith("/"):
        return path
    out: list[str] = []
    for raw_seg in path.split("/")[1:]:
        decoded_seg = unquote(raw_seg)
        if decoded_seg == ".":
            continue
        if decoded_seg == "..":
            if out:
                out.pop()
            continue
        out.append(raw_seg)
    return "/" + "/".join(out)


_FORBIDDEN_UNICODE_CATEGORIES = frozenset({"Cc", "Zl", "Zp", "Cf"})
# RFC 6265 cookie-octet safe ASCII subsets (excludes CTLs, whitespace, DQUOTE, comma, semicolon, backslash)
_RETURN_TO_PATH_SAFE = "/:@!$&'()*+=%-._~"
_RETURN_TO_QUERY_SAFE = "/?:@!$&'()*+=%-._~"
_RETURN_TO_FRAGMENT_SAFE = "/?:@!$&'()*+=%-._~"


def sanitize_return_to(value: str | None, fallback: str = "/") -> str:
    """Allow only same-origin relative paths as post-login redirect targets (RFC 6265 ASCII-safe)."""
    if not value or not isinstance(value, str):
        return fallback
    if any(unicodedata.category(ch) in _FORBIDDEN_UNICODE_CATEGORIES for ch in value):
        return fallback
    candidate = value.strip()
    if not candidate.startswith("/") or candidate.startswith("//") or "\\" in candidate:
        return fallback
    decoded = unquote(candidate)
    if any(unicodedata.category(ch) in _FORBIDDEN_UNICODE_CATEGORIES for ch in decoded) or "\\" in decoded:
        return fallback
    parsed = urlsplit(candidate)
    if parsed.scheme or parsed.netloc:
        return fallback
    if not parsed.path.startswith("/") or parsed.path.startswith("//"):
        return fallback
    whatwg_path = _resolve_whatwg_path(parsed.path)
    norm_path = posixpath.normpath(whatwg_path)
    if (
        not whatwg_path.startswith("/")
        or whatwg_path.startswith("//")
        or not norm_path.startswith("/")
        or norm_path.startswith("//")
    ):
        return fallback
    reparsed = urlsplit(whatwg_path)
    if reparsed.scheme or reparsed.netloc:
        return fallback
    safe_path = quote(parsed.path, safe=_RETURN_TO_PATH_SAFE)
    safe_query = quote(parsed.query, safe=_RETURN_TO_QUERY_SAFE)
    safe_fragment = quote(parsed.fragment, safe=_RETURN_TO_FRAGMENT_SAFE)
    encoded = urlunsplit(("", "", safe_path, safe_query, safe_fragment))
    if not encoded.startswith("/") or encoded.startswith("//"):
        return fallback
    return encoded


def build_authorize_url(
    *,
    base_url: str,
    client_id: str,
    redirect_uri: str,
    scopes: Sequence[str],
    state: str,
    code_challenge: str,
) -> str:
    normalized_base = assert_platform_base_url(base_url)
    normalized_client = assert_product_oauth_client_id(client_id)
    query = urlencode(
        {
            "client_id": normalized_client,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(scopes),
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
    )
    return f"{normalized_base}/api/v1/oauth/authorize?{query}"


def plans_url(
    base_url: str = PLATFORM_CANONICAL_BASE_URL,
    product_code: str = DEFAULT_PRODUCT_CODE,
    subject_id: str | None = None,
) -> str:
    normalized_base = assert_platform_base_url(base_url)
    params: dict[str, str] = {"product": product_code, "view": "plans"}
    if subject_id:
        params["subject"] = subject_id
    return f"{normalized_base}/account?{urlencode(params)}"


def _request_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    data: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
    params: dict[str, str] | None = None,
    timeout: float = 10.0,
    client: httpx.Client | None = None,
) -> Any:
    owns_client = client is None
    http = client or httpx.Client(timeout=timeout, follow_redirects=False)
    try:
        response = http.request(
            method,
            url,
            headers=headers,
            data=data,
            json=json_body,
            params=params,
        )
    except httpx.HTTPError as exc:
        raise PlatformAPIError(502, f"无法连接奇点序列统一平台: {exc}") from exc
    finally:
        if owns_client:
            http.close()

    payload: Any
    try:
        payload = response.json()
    except ValueError:
        payload = {"raw": response.text[:500]}

    if not (200 <= response.status_code < 300):
        detail = ""
        if isinstance(payload, dict):
            detail = str(
                payload.get("error_description")
                or payload.get("detail")
                or payload.get("error")
                or ""
            )
        raise PlatformAPIError(
            response.status_code,
            detail or f"SingSeq Platform request failed (HTTP {response.status_code})",
            payload=payload,
        )
    return payload


def exchange_authorization_code(
    *,
    base_url: str,
    client_id: str,
    code: str,
    redirect_uri: str,
    verifier: str,
    timeout: float = 10.0,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    normalized_base = assert_platform_base_url(base_url)
    normalized_client = assert_product_oauth_client_id(client_id)
    return _request_json(
        "POST",
        f"{normalized_base}/api/v1/oauth/token",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "grant_type": "authorization_code",
            "client_id": normalized_client,
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
        timeout=timeout,
        client=client,
    )


def refresh_oauth_token(
    *,
    base_url: str,
    client_id: str,
    refresh_token: str,
    timeout: float = 10.0,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    normalized_base = assert_platform_base_url(base_url)
    normalized_client = assert_product_oauth_client_id(client_id)
    return _request_json(
        "POST",
        f"{normalized_base}/api/v1/oauth/token",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "grant_type": "refresh_token",
            "client_id": normalized_client,
            "refresh_token": refresh_token,
        },
        timeout=timeout,
        client=client,
    )


def revoke_oauth_token(
    *,
    base_url: str,
    client_id: str,
    token: str,
    token_type_hint: str = "refresh_token",
    timeout: float = 10.0,
    client: httpx.Client | None = None,
) -> bool:
    normalized_base = assert_platform_base_url(base_url)
    normalized_client = assert_product_oauth_client_id(client_id)
    form: dict[str, str] = {"client_id": normalized_client, "token": token}
    if token_type_hint:
        form["token_type_hint"] = token_type_hint
    owns_client = client is None
    http = client or httpx.Client(timeout=timeout, follow_redirects=False)
    try:
        response = http.post(
            f"{normalized_base}/api/v1/oauth/revoke",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data=form,
        )
        return 200 <= response.status_code < 300
    except httpx.HTTPError:
        return False
    finally:
        if owns_client:
            http.close()


def initiate_device_authorization(
    *,
    base_url: str,
    client_id: str,
    scopes: Sequence[str] = DEFAULT_SCOPES,
    timeout: float = 10.0,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    normalized_base = assert_platform_base_url(base_url)
    normalized_client = assert_product_oauth_client_id(client_id)
    return _request_json(
        "POST",
        f"{normalized_base}/api/v1/oauth/device/authorize",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "client_id": normalized_client,
            "scope": " ".join(scopes),
        },
        timeout=timeout,
        client=client,
    )


start_device_authorization = initiate_device_authorization


def poll_device_token(
    *,
    base_url: str,
    client_id: str,
    device_code: str,
    timeout: float = 10.0,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    normalized_base = assert_platform_base_url(base_url)
    normalized_client = assert_product_oauth_client_id(client_id)
    return _request_json(
        "POST",
        f"{normalized_base}/api/v1/oauth/token",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "client_id": normalized_client,
            "device_code": device_code,
        },
        timeout=timeout,
        client=client,
    )


def fetch_account_me(
    *,
    base_url: str,
    access_token: str,
    timeout: float = 10.0,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Verify user identity via GET /api/v1/account/me (account.read)."""
    normalized_base = assert_platform_base_url(base_url)
    return _request_json(
        "GET",
        f"{normalized_base}/api/v1/account/me",
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=timeout,
        client=client,
    )


def fetch_usage_balance(
    *,
    base_url: str,
    access_token: str,
    product_code: str = DEFAULT_PRODUCT_CODE,
    timeout: float = 10.0,
    client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """Fetch product quota balances via GET /api/v1/usage/balance?product_code=..."""
    normalized_base = assert_platform_base_url(base_url)
    data = _request_json(
        "GET",
        f"{normalized_base}/api/v1/usage/balance",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"product_code": product_code},
        timeout=timeout,
        client=client,
    )
    return data if isinstance(data, list) else []


def create_usage_reservation(
    *,
    base_url: str,
    access_token: str,
    product_code: str,
    metric: str,
    quantity: int,
    idempotency_key: str,
    timeout: float = 10.0,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Reserve metered quota server-side via POST /api/v1/usage/reservations."""
    normalized_base = assert_platform_base_url(base_url)
    return _request_json(
        "POST",
        f"{normalized_base}/api/v1/usage/reservations",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
        json_body={
            "product_code": product_code,
            "metric": metric,
            "quantity": int(quantity),
            "idempotency_key": idempotency_key,
        },
        timeout=timeout,
        client=client,
    )


def consume_usage_reservation(
    *,
    base_url: str,
    access_token: str,
    reservation_id: str,
    timeout: float = 10.0,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    normalized_base = assert_platform_base_url(base_url)
    return _request_json(
        "POST",
        f"{normalized_base}/api/v1/usage/reservations/{reservation_id}/consume",
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=timeout,
        client=client,
    )


def release_usage_reservation(
    *,
    base_url: str,
    access_token: str,
    reservation_id: str,
    timeout: float = 10.0,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    normalized_base = assert_platform_base_url(base_url)
    return _request_json(
        "POST",
        f"{normalized_base}/api/v1/usage/reservations/{reservation_id}/release",
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=timeout,
        client=client,
    )
