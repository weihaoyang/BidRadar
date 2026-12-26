---
# gstack: design-md-format=spec
name: bidradar-intelligence
typography:
  display:
    fontFamily: Inter
  body:
    fontFamily: Inter
  label:
    fontFamily: Inter
  mono:
    fontFamily: JetBrains Mono
    fontFeature: tnum
colors:
  surface-page: "#FBFCFD"
  surface-header: "#11182C"
  accent-primary: "#154571"
  accent-steel: "#4E6F8A"
  border-hairline: "#D0D6DD"
  ink-primary: "#11182C"
  ink-secondary: "#494752"
  ink-muted: "#717377"
  backdrop-scrim: "#898E97"
spacing:
  2xs: 2px
  xs: 4px
  sm: 8px
  md: 16px
  lg: 24px
  xl: 32px
  2xl: 48px
rounded:
  sm: 4px
  md: 8px
  lg: 12px
  full: 9999px
---

# Design System — BidRadar 招投标情报雷达

## Overview

- **What this is:** Multi-source public procurement & tender intelligence radar aggregating Chinese provincial/national public resource exchanges with EU TED and World Bank Procurement.
- **Who it's for:** B2B sales engineers, bid managers, consulting firms, and procurement analysts tracking real-time tenders.
- **Direction:** Institutional Data-Dense Financial-Intel — deep navy header bar (`#11182C`), crisp white/off-white table surfaces (`#FBFCFD`), tabular dates and budgets, slide-over reading drawer.

## Colors

- **Page Surface (`#FBFCFD`):** High-legibility daylight backdrop for dense tender tables.
- **Command Header (`#11182C`):** Authoritative institutional contrast strip.
- **Primary Action (`#154571`) & Secondary Accent (`#4E6F8A`):** Restrained cobalt-navy hierarchy.
- **Borders (`#D0D6DD`) & Muted Copy (`#717377` / `#494752`):** Clean scannability without visual clutter.

## Layout & Interaction

- **Above-the-fold operational density:** Compact KPI strip + inline search bar + collapsible advanced filters keep live tender rows immediately scannable at `1280×800`.
- **Slide-over Detail Drawer:** Native `<dialog>` drawer preserves scroll position and supports `Escape` dismissal.
- **Data Safety & Portability:** Confirmation guard on destructive bulk clear; portable JSON workspace backup/restore for watchlists and saved tenders; `/` shortcut focuses keyword search; toast dwell `>= 4000ms`.
