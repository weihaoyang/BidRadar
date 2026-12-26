# Changelog

## 1.1.0 — 2026-12-26 (YC `gstack` Round 3 & Round 4 Production Polish)

### Added
- Portable JSON workspace backup & restore (`备份规则与收藏` / `导入备份`) for watchlists and saved tenders with schema validation and deduplicated merging.
- `/` keyboard shortcut to immediately focus the keyword search input.
- Formal verified `DESIGN.md` linted by `gstack-design-md.ts` (`0 warnings`) and checked against live screenshots via `gstack-design-measure.ts`.
- Complete WAI-ARIA Tabs semantics (`aria-controls`, roving `tabindex`, `Home`/`End` keyboard navigation) and high-contrast `.topbar :focus-visible` indicator (`#93c5fd`, `> 9.5:1` on `#11182C`).

### Fixed
- Case-insensitive exclude-keyword filtering in `matchingWatches()` for English/global tender titles (EU TED / World Bank).
- Destructive-action confirmation guard before clearing all saved tenders.
- Bounded in-memory `_SEARCH_CACHE` (max 64 entries with oldest-entry eviction) to prevent unbounded memory growth.
- Reject whitespace-only watch names/keywords and `/` in watch names on both client and Pydantic server validation; enforce explicit Pydantic bounds on `ExportRequest` (`days`, `limit`, `rows`) and `WatchRunRequest` (`watches`, `days`).
- Flush `#watch-dialog` footer outside `<form>`, distinct header `关闭` button label, and unconditional `Cache-Control: no-store` on `/api/watches` endpoints.
- Hardened `sanitize_return_to` against ASCII control characters (`\t`, `\n`, `\r`, `\x7f`) and verified empty `urlsplit` scheme/netloc to prevent open redirects.
