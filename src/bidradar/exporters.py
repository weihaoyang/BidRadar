from __future__ import annotations

import csv
import io
import json
from typing import Any, Iterable

EXPORT_FIELDS = [
    "id",
    "source",
    "title",
    "publish_date",
    "deadline",
    "region",
    "buyer",
    "agency",
    "category",
    "amount",
    "currency",
    "url",
    "summary",
    "content",
    "attachments",
]


def normalize_export_row(row: dict[str, Any]) -> dict[str, Any]:
    item = dict(row)
    if not item.get("id") and item.get("source") and item.get("external_id"):
        item["id"] = f"{item['source']}:{item['external_id']}"
    attachments = item.get("attachments") or []
    if isinstance(attachments, list):
        item["attachments"] = " | ".join(
            entry.get("url") or entry.get("name") or ""
            for entry in attachments
            if isinstance(entry, dict)
        )
    elif not isinstance(attachments, str):
        item["attachments"] = str(attachments)
    return item


def export_bytes(rows: Iterable[dict[str, Any]], fmt: str = "csv") -> tuple[bytes, str, str]:
    """Stateless in-memory export returning (payload_bytes, media_type, file_extension)."""
    row_list = [dict(row) for row in rows]
    normalized_fmt = (fmt or "csv").strip().lower()

    if normalized_fmt == "json":
        text = json.dumps(row_list, ensure_ascii=False, indent=2, default=str)
        return text.encode("utf-8"), "application/json; charset=utf-8", "json"

    if normalized_fmt == "jsonl":
        lines = [json.dumps(row, ensure_ascii=False, default=str) for row in row_list]
        payload = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
        return payload, "application/x-ndjson; charset=utf-8", "jsonl"

    if normalized_fmt == "csv":
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=EXPORT_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for row in row_list:
            writer.writerow(normalize_export_row(row))
        return buf.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8", "csv"

    if normalized_fmt in ("xlsx", "excel"):
        try:
            from openpyxl import Workbook
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError("导出 xlsx 需要安装 openpyxl") from exc
        wb = Workbook(write_only=True)
        sheet = wb.create_sheet("tenders")
        sheet.append(EXPORT_FIELDS)
        for row in row_list:
            flat = normalize_export_row(row)
            sheet.append([flat.get(field) for field in EXPORT_FIELDS])
        out = io.BytesIO()
        wb.save(out)
        return (
            out.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "xlsx",
        )

    raise ValueError(f"不支持的导出格式: {fmt}")
