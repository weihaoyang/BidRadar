from __future__ import annotations

from datetime import datetime

from ..models import Tender
from ..textutil import clean_text, html_to_text, parse_date
from .base import BaseSource, SourceError

API = "https://search.worldbank.org/api/v2/procnotices"
DETAIL_BASE = "https://projects.worldbank.org/en/projects-operations/procurement-detail"


def _parse_wb_date(value: object) -> str | None:
    parsed = parse_date(value)
    if parsed:
        return parsed
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%d-%b-%Y", "%Y/%m/%d", "%d %b %Y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


class WorldBankSource(BaseSource):
    """世界银行公开采购招标公告 API（无需 Key）。"""

    id = "worldbank"
    label = "World Bank Procurement"
    min_interval = 0.5

    def search(
        self,
        keyword: str,
        days: int = 30,
        limit: int = 20,
    ) -> list[Tender]:
        rows = min(max(limit, 1), 50)
        params: dict[str, str | int] = {
            "format": "json",
            "rows": rows,
            "srt": "submission_date",
            "order": "desc",
        }
        cleaned_kw = (keyword or "").strip()
        if cleaned_kw:
            params["qterm"] = cleaned_kw

        response = self.get(API, params=params)
        try:
            data = response.json()
        except ValueError as exc:
            raise SourceError("World Bank 返回了非 JSON 内容") from exc

        raw_notices = data.get("procnotices") or []
        if isinstance(raw_notices, dict):
            notices = list(raw_notices.values())
        elif isinstance(raw_notices, list):
            notices = raw_notices
        else:
            notices = []

        cutoff = self.cutoff(days) if days >= 0 else None
        results: list[Tender] = []
        for notice in notices:
            if not isinstance(notice, dict):
                continue
            notice_id = clean_text(notice.get("id"))
            title = clean_text(
                notice.get("bid_description") or notice.get("project_name") or ""
            )
            if not notice_id or not title:
                continue
            publish_date = _parse_wb_date(
                notice.get("submission_date") or notice.get("noticedate")
            )
            if cutoff and publish_date and publish_date < cutoff:
                continue
            deadline = _parse_wb_date(notice.get("submission_deadline_date"))
            region = (
                clean_text(notice.get("project_ctry_name"))
                or clean_text(notice.get("contact_ctry_name"))
                or None
            )
            buyer = (
                clean_text(notice.get("contact_organization"))
                or clean_text(notice.get("project_name"))
                or None
            )
            category = " / ".join(
                part
                for part in (
                    clean_text(notice.get("notice_type")),
                    clean_text(notice.get("procurement_method_name")),
                )
                if part
            ) or None
            content_text = html_to_text(notice.get("notice_text") or "")
            summary_parts = [
                clean_text(notice.get("project_name")),
                clean_text(notice.get("notice_type")),
                clean_text(notice.get("bid_reference_no")),
            ]
            summary = " · ".join(p for p in summary_parts if p)
            if content_text:
                summary = (summary + "\n" + content_text[:320]).strip() if summary else content_text[:360]

            results.append(
                Tender(
                    source=self.id,
                    external_id=notice_id,
                    title=title,
                    publish_date=publish_date,
                    deadline=deadline,
                    region=region,
                    buyer=buyer,
                    category=category,
                    currency="USD",
                    url=clean_text(notice.get("url")) or f"{DETAIL_BASE}/{notice_id}",
                    summary=summary[:500] or None,
                    content=content_text[:15000] or None,
                    raw=notice,
                )
            )
            if len(results) >= limit:
                break

        return results
