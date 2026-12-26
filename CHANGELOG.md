# Changelog

## 1.2.0 — 2026-12-26 (YC `gstack` Round 3 Product-Grade Upgrade)

### Added
- Portable JSON workspace backup & restore (`备份规则与收藏` / `导入备份`) for watchlists and saved tenders with schema validation and deduplicated merging.
- `/` keyboard shortcut to immediately focus the keyword search input.
- Formal verified `DESIGN.md` linted by `gstack-design-md.ts` (`0 warnings`) and checked against live screenshots via `gstack-design-measure.ts`.

### Fixed
- Case-insensitive exclude-keyword filtering in `matchingWatches()` for English/global tender titles (EU TED / World Bank).
- Destructive-action confirmation guard before clearing all saved tenders.
- Bounded in-memory `_SEARCH_CACHE` (max 64 entries with oldest-entry eviction) to prevent unbounded memory growth.
