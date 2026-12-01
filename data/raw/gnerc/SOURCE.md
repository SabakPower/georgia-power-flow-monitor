# GNERC balancing electricity tariff (sold by ESCO), 2015–2026

- Publisher: GNERC (secondary source; republication of ESCO's tariff)
- Primary source: ESCO, the publisher that calculates the tariff (Electricity Market Rules, Art. 14(3))
- Access: https://data.gnerc.org/ → "დეტალური მონაცემების გადმოწერა"
- Downloaded: 2026-11-28
- Original file name: საბალანსო ელექტროენერგიის ფასები 2015 - 2026 წლები.xlsx
- Saved as: balancing_tariff_sold_2015_2026.xlsx (renamed only, contents unchanged)
- Coverage: 2015-01 to 2026-09, tetri/kWh, final (corrected) values
- Verification: identical to ESCO's own tariff table for all 48 overlapping months, 2022-01 to 2025-12 (scripts/validate_gnerc_vs_esco_balancing_tariff.py)
- Lag: on 2026-11-28 this file ended at 2026-09, while ESCO had published 2026-10 on 2026-11-13. Use ESCO for the latest months.
- Rule: where ESCO and GNERC disagree, ESCO wins.