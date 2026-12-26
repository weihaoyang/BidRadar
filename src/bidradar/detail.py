from __future__ import annotations

import ipaddress
import os
import re
import socket
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from .models import Tender
from .textutil import clean_text, html_to_text, parse_amount, parse_date

ATTACHMENT_EXT = re.compile(
    r"\.(pdf|docx?|xlsx?|pptx?|zip|rar|7z|txt|ofd)(?:\?|$)", re.I
)
ATTACHMENT_HINT = re.compile(r"附件|下载|招标文件|采购文件|标书", re.I)

ALLOWED_DETAIL_DOMAINS: tuple[str, ...] = (
    "ggzy.gov.cn",
    "cebpubservice.com",
    "ccgp.gov.cn",
    "ted.europa.eu",
    "worldbank.org",
    "gdzwfw.gov.cn",
    "jszwfw.gov.cn",
    "ggzy.zj.gov.cn",
    "sam.gov",
)
MAX_DETAIL_TIMEOUT_SECONDS = 8.0
MAX_DETAIL_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_DETAIL_REDIRECTS = 5

_FOOTER_NOISE_RE = re.compile(
    r"(网站地图|网站声明|版权所有|主办单位|主办[：:]|指导单位|承办单位|技术支持|"
    r"邮政编码|添加收藏|【我要打印】|【关闭】|阅读次数|"
    r"京ICP备|粤ICP备|苏ICP备|浙ICP备|ICP备\d+|公网安备|联系我们|隐私政策|"
    r"关于我们|无障碍浏览|政府网站找错|版权声明|免责声明|设为首页|加入收藏|"
    r"返回顶部|网站标识码|^\s*\|+\s*$)",
    re.I,
)
_PROCUREMENT_SIGNAL_RE = re.compile(
    r"(招标|采购|投标|项目概况|项目名称|预算|中标|公告|供应商|开标|截止|tender|procurement|notice|bid|contract|buyer)",
    re.I,
)


class URLValidationError(ValueError):
    """Raised when a detail URL fails scheme, domain allowlist, or IP safety checks."""


def _is_global_public_ip(ip_text: str) -> bool:
    ip = ipaddress.ip_address(ip_text)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


def validate_detail_url(url: str, *, resolve_dns: bool = True) -> str:
    """Validate that a detail URL points strictly to an allowlisted public procurement portal."""
    candidate = (url or "").strip()
    if not candidate or any(ord(ch) < 32 for ch in candidate):
        raise URLValidationError("无效的公告链接")

    parsed = urlparse(candidate)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("https", "http"):
        raise URLValidationError(f"不允许的协议: {scheme or 'unknown'}（仅允许 https/http）")
    if parsed.username or parsed.password:
        raise URLValidationError("公告链接不允许包含认证凭据")

    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise URLValidationError("公告链接缺少有效主机名")

    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise URLValidationError("不允许直接访问 IP 地址目标")

    if parsed.port is not None:
        allowed_port = 443 if scheme == "https" else 80
        if parsed.port != allowed_port:
            raise URLValidationError(f"不允许访问非标准端口: {parsed.port}")

    if not any(host == domain or host.endswith(f".{domain}") for domain in ALLOWED_DETAIL_DOMAINS):
        raise URLValidationError(f"不允许抓取非注册公开招投标平台域名: {host}")

    if resolve_dns:
        port = parsed.port or (443 if scheme == "https" else 80)
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise URLValidationError(f"无法解析目标域名 {host}: {exc}") from exc
        if not infos:
            raise URLValidationError(f"目标域名未解析到有效地址: {host}")
        for info in infos:
            addr = info[4][0]
            if not _is_global_public_ip(addr):
                raise URLValidationError(f"目标域名解析到非公网地址，已拒绝抓取: {host}")

    return candidate


def _clean_extracted_content(raw_text: str) -> str:
    """Strip navigation/footer shell garbage and reject boilerplate-only captures."""
    if not raw_text:
        return ""
    raw_lines = [clean_text(line) for line in raw_text.splitlines()]
    raw_lines = [line for line in raw_lines if line]
    if not raw_lines:
        return ""

    kept_lines: list[str] = []
    dropped_noise = 0
    for line in raw_lines:
        if _FOOTER_NOISE_RE.search(line) and (
            len(line) <= 160 or "网站地图" in line or "网站声明" in line
        ):
            dropped_noise += 1
            continue
        kept_lines.append(line)

    cleaned = "\n".join(kept_lines).strip()
    if not cleaned:
        return ""

    noise_ratio = dropped_noise / max(len(raw_lines), 1)
    has_signal = bool(_PROCUREMENT_SIGNAL_RE.search(cleaned))
    if len(cleaned) < 40 and not has_signal:
        return ""
    if noise_ratio >= 0.45 and not has_signal:
        return ""
    if ("网站地图" in raw_text or "网站声明" in raw_text) and len(cleaned) < 80 and not has_signal:
        return ""
    return cleaned


@dataclass
class Detail:
    content: str = ""
    buyer: str | None = None
    agency: str | None = None
    amount: float | None = None
    deadline: str | None = None
    region: str | None = None
    attachments: list[dict] = field(default_factory=list)
    html: str = ""
    method: str = "http"


class Crawl4AIClient:
    """Crawl4AI 自托管服务客户端（POST /crawl）。"""

    def __init__(self, base_url: str | None = None, token: str | None = None):
        self.base_url = (
            base_url or os.getenv("CRAWL4AI_URL") or "http://localhost:11235"
        ).rstrip("/")
        self.token = token or os.getenv("CRAWL4AI_API_TOKEN", "")

    @property
    def configured(self) -> bool:
        return bool(os.getenv("CRAWL4AI_URL") or self.token)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def fetch_html(self, url: str, timeout: float = 120.0) -> str:
        body = {
            "urls": [url],
            "crawler_config": {
                "type": "CrawlerRunConfig",
                "params": {"cache_mode": "bypass"},
            },
        }
        response = httpx.post(
            f"{self.base_url}/crawl",
            json=body,
            headers=self._headers(),
            timeout=timeout,
        )
        response.raise_for_status()
        data = response.json()
        results = data.get("results") or []
        if not results:
            raise RuntimeError(f"Crawl4AI 没有返回结果: {data}")
        item = results[0]
        if not item.get("success", True):
            raise RuntimeError(f"Crawl4AI 抓取失败: {item.get('error_message') or item}")
        return item.get("html") or item.get("markdown") or ""


def fetch_detail(tender: Tender) -> Detail:
    """抓取并解析一条公告的详情。"""
    if tender.content:
        return Detail(
            content=tender.content,
            buyer=tender.buyer,
            amount=tender.amount,
            deadline=tender.deadline,
            region=tender.region,
            attachments=tender.attachments,
            method="cached",
        )
    if not tender.url:
        return Detail()
    safe_url = validate_detail_url(tender.url, resolve_dns=True)
    if tender.source == "ccgp":
        html = _fetch_http(safe_url)
        return _parse_ccgp(html, safe_url)
    if tender.source == "cebpub":
        return _fetch_cebpub(tender, safe_url)
    # 带 # 的 SPA 详情页必须走浏览器；否则 httpx 只会拿到首页。
    if "#" in safe_url:
        client = Crawl4AIClient()
        if not client.configured:
            return Detail()
        try:
            html = client.fetch_html(safe_url, timeout=MAX_DETAIL_TIMEOUT_SECONDS)
            parsed = _parse_generic(html, safe_url)
            parsed.method = "crawl4ai"
            return parsed
        except Exception:
            return Detail()
    html = _fetch_http(safe_url)
    return _parse_generic(html, safe_url)


def enrich_tender(tender: Tender) -> Tender:
    detail = fetch_detail(tender)
    cleaned_content = _clean_extracted_content(detail.content)
    if cleaned_content:
        tender.content = cleaned_content
        if not (tender.summary or "").strip() or len((tender.summary or "").strip()) < 20:
            tender.summary = cleaned_content[:500]
    tender.buyer = detail.buyer or tender.buyer
    tender.agency = detail.agency or tender.agency
    tender.amount = detail.amount or tender.amount
    tender.deadline = detail.deadline or tender.deadline
    tender.region = detail.region or tender.region
    if detail.attachments:
        tender.attachments = detail.attachments
    tender.raw = dict(tender.raw or {})
    tender.raw["detail"] = {
        "method": detail.method,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    return tender


def tender_from_row(row: dict) -> Tender:
    return Tender(
        source=row["source"],
        external_id=row["external_id"],
        title=row["title"],
        publish_date=row.get("publish_date"),
        deadline=row.get("deadline"),
        region=row.get("region"),
        buyer=row.get("buyer"),
        agency=row.get("agency"),
        category=row.get("category"),
        amount=row.get("amount"),
        currency=row.get("currency") or "CNY",
        url=row.get("url"),
        summary=row.get("summary"),
        content=row.get("content"),
        attachments=row.get("attachments") or [],
        raw=row.get("raw") or {},
    )


# ---- 抓取 ----
def _fetch_http(
    url: str,
    timeout: float = MAX_DETAIL_TIMEOUT_SECONDS,
    max_bytes: int = MAX_DETAIL_RESPONSE_BYTES,
    max_redirects: int = MAX_DETAIL_REDIRECTS,
) -> str:
    effective_timeout = min(max(float(timeout), 0.5), MAX_DETAIL_TIMEOUT_SECONDS)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    current_url = url
    with httpx.Client(timeout=effective_timeout, follow_redirects=False) as client:
        for _ in range(max_redirects + 1):
            validate_detail_url(current_url, resolve_dns=True)
            with client.stream("GET", current_url, headers=headers) as response:
                if 300 <= response.status_code < 400 and response.headers.get("location"):
                    next_url = urljoin(current_url, response.headers["location"])
                    current_url = next_url
                    continue
                response.raise_for_status()
                content_length = response.headers.get("content-length")
                if content_length:
                    try:
                        if int(content_length) > max_bytes:
                            raise ValueError("详情页面超过 2MB 体积限制")
                    except ValueError as exc:
                        if "体积限制" in str(exc):
                            raise
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_bytes():
                    if not chunk:
                        continue
                    remaining = max_bytes - total
                    if remaining <= 0:
                        break
                    if len(chunk) > remaining:
                        chunks.append(chunk[:remaining])
                        total += remaining
                        break
                    chunks.append(chunk)
                    total += len(chunk)
                encoding = response.encoding or "utf-8"
                return b"".join(chunks).decode(encoding, errors="replace")
    raise URLValidationError("重定向次数过多，已终止抓取")


def _fetch_cebpub(tender: Tender, safe_url: str | None = None) -> Detail:
    target_url = safe_url or validate_detail_url(tender.url or "", resolve_dns=True)
    client = Crawl4AIClient()
    if client.configured and target_url:
        try:
            html = client.fetch_html(target_url, timeout=MAX_DETAIL_TIMEOUT_SECONDS)
            if any(marker in html for marker in ("v-token", "验证码", "VAPTCHA", "访问过于频繁")):
                return Detail()
            parsed = _parse_generic(html, target_url)
            parsed.method = "crawl4ai"
            if parsed.content:
                return parsed
        except Exception:
            pass
    try:
        html = _fetch_http(target_url)
    except URLValidationError:
        raise
    except Exception:
        return Detail()
    if any(marker in html for marker in ("v-token", "验证码", "VAPTCHA", "访问过于频繁")):
        return Detail()
    parsed = _parse_generic(html, target_url)
    if "v-token" in html or "验证码" in html or "暂无详细数据" in html:
        parsed.content = ""
    # 没有 Crawl4AI 时，cebpub 详情页只是壳，避免把导航文字当正文。
    if (
        not parsed.buyer
        and not parsed.amount
        and ("招标" not in parsed.content and "采购" not in parsed.content)
    ):
        parsed.content = ""
    return parsed


# ---- ccgp 详情 ----
def _parse_ccgp(html: str, base_url: str) -> Detail:
    soup = BeautifulSoup(html, "lxml")
    content_el = soup.select_one(".vF_detail_content")
    content = (
        content_el.get_text("\n", strip=True)
        if content_el
        else soup.get_text("\n", strip=True)
    )
    labels: dict[str, str] = {}
    table = soup.select_one(".table")
    if table:
        for row in table.find_all("tr"):
            cells = row.find_all(["td", "th"])
            values = [clean_text(cell.get_text(" ", strip=True)) for cell in cells]
            if len(values) >= 4:
                labels.setdefault(values[0], values[1])
                labels.setdefault(values[2], values[3])
            elif len(values) >= 2:
                labels.setdefault(values[0], values[1])

    def pick(*names: str) -> str | None:
        for name in names:
            for key, value in labels.items():
                if key.startswith(name) and value:
                    return value
        return None

    buyer = pick("采购单位", "采购人", "招标人", "建设单位")
    agency = pick("代理机构名称", "代理机构", "采购代理机构")
    region = pick("行政区域", "所在地区")
    amount = parse_amount(pick("预算金额", "合同估算价", "最高限价"), content)
    deadline = parse_date(pick("提交文件截止时间", "投标截止时间", "递交截止时间"))
    attachments = _extract_attachments(soup, base_url)
    return Detail(
        content=content[:20000],
        buyer=buyer,
        agency=agency,
        region=region,
        amount=amount,
        deadline=deadline,
        attachments=attachments,
        html=html,
    )


# ---- 通用详情 ----
def _parse_generic(html: str, base_url: str) -> Detail:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "nav", "header", "footer", "noscript"]):
        tag.decompose()

    candidates = []
    for selector in (
        ".ewb-trade-con",
        ".ewb-trade-main",
        ".vF_detail_content",
        ".article-content",
        ".content",
        "article",
        "#content",
        "main",
        ".detail",
        ".detail-content",
    ):
        for element in soup.select(selector):
            text = element.get_text("\n", strip=True)
            if len(text) > 200:
                candidates.append(text)
    content = max(candidates, key=len) if candidates else soup.get_text("\n", strip=True)
    content = content[:30000]
    for marker in ("项目概况", "一、项目基本情况", "招标公告", "采购公告"):
        index = content.find(marker)
        if 0 <= index < 1200:
            content = content[index:]
            break
    content = _clean_extracted_content(content)

    def search(*patterns: str) -> str | None:
        for pattern in patterns:
            match = re.search(pattern + r"\s*[:：]\s*([^\n]{2,80})", content)
            if match:
                return clean_text(match.group(1))
        return None

    lines = [clean_text(line) for line in content.splitlines()]

    def line_value(*names: str) -> str | None:
        for index, line in enumerate(lines):
            bare = line.rstrip("：:").strip()
            if bare in names:
                for following in lines[index + 1 : index + 4]:
                    if following and not following.endswith(("：", ":")) and len(following) <= 80:
                        return following
        return None

    buyer = search(r"采购人", r"采购单位", r"招标人", r"建设单位") or line_value(
        "采购人", "采购单位", "招标人", "建设单位"
    )
    agency = search(r"代理机构", r"招标代理机构", r"采购代理机构") or line_value(
        "代理机构", "代理机构名称", "招标代理机构"
    )
    region = search(r"行政区域", r"项目所在地", r"建设地点") or line_value(
        "行政区域", "项目所在地", "建设地点", "所在地区"
    )
    amount_text = search(r"预算金额", r"合同估算价", r"最高限价", r"招标控制价") or line_value(
        "预算金额", "合同估算价", "最高限价", "招标控制价"
    )
    amount = parse_amount(amount_text, content)
    deadline = parse_date(
        search(r"投标截止时间", r"递交截止时间", r"提交文件截止时间", r"开标时间")
        or line_value("投标截止时间", "递交截止时间", "提交文件截止时间", "开标时间")
    )
    attachments = _extract_attachments(soup, base_url)
    return Detail(
        content=content,
        buyer=buyer,
        agency=agency,
        region=region,
        amount=amount,
        deadline=deadline,
        attachments=attachments,
        html=html,
    )


def _extract_attachments(soup: BeautifulSoup, base_url: str) -> list[dict]:
    attachments: list[dict] = []
    seen: set[str] = set()
    for link in soup.find_all("a", href=True):
        href = link.get("href") or ""
        text = clean_text(link.get_text(" ", strip=True))
        if not href or href.startswith(("javascript:", "#")):
            continue
        if not (ATTACHMENT_EXT.search(href) or ATTACHMENT_HINT.search(text)):
            continue
        url = urljoin(base_url, href)
        if url in seen:
            continue
        seen.add(url)
        attachments.append({"name": text or url.rsplit("/", 1)[-1], "url": url})
    return attachments[:50]
