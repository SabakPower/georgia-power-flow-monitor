# Source: ESCO balancing electricity tariffs (raw)

These files record regulated ESCO settlement tariffs. They are NOT market prices
and must never be labelled or analysed as such.

## Current files (used by the pipeline)

### balancing_price_sold_wide_2022_2026.csv

- **Series:** Weighted average tariff of balancing electricity sold by ESCO
- **Source URL:** https://esco.ge/ka/electricity/balancing-electricity-price
- **Retrieval date:** 2026-12-04
- **Unit:** tetri/kWh (multiply by 10 for GEL/MWh)
- **Coverage in file:** 2022-01 to 2026-10 (58 monthly values). November and
  December 2026 are left empty: not yet published at retrieval.
- **Method:** Transcribed manually from the HTML table on the ESCO website
  (Georgian-language page). No file download is offered by the source.

### balancing_price_purchased_small_plants_wide_2022_2026.csv

- **Series:** Tariff of balancing electricity purchased by ESCO from small-capacity
  deregulated power plants
- **Source title (Georgian, as published):** მცირე სიმძლავრის დერეგულირებული
  ელექტროსადგურებიდან ესკო-ს მიერ შესყიდული საბალანსო ელექტროენერგიის ფასი, 2022-2026 წწ
- **Source URL:** https://esco.ge/ka/electricity/balancing-electricity-price-of-the-deregulated-power-plants
- **Retrieval date:** 2026-12-04
- **Unit:** tetri/kWh (multiply by 10 for GEL/MWh)
- **Coverage in file:** 2022-01 to 2026-10 (58 monthly values). November and
  December 2026 are left empty: not yet published at retrieval.
- **Method:** Transcribed manually from the HTML table on the ESCO website
  (Georgian-language page). No file download is offered by the source.

## Snapshot files (kept, not used by the pipeline)

- `balancing_price_sold_wide.csv` and `balancing_price_purchased_small_plants_wide.csv`:
  the first transcription, retrieved 2026-10-13, covering 2022-01 to 2025-12.
- Check on 2026-12-04: every 2022-2025 value in these files is identical to the
  source and to the 2022_2026 files. ESCO did not revise any earlier value.

## Transcription decisions (apply to all files)

1. Georgian month names were translated to English (January to December).
2. Stray whitespace around values in the source HTML was trimmed.
3. All digits are kept exactly as published, including trailing zeros.
   Published precision varies: up to 7 decimals for 2022-2025 and up to 9 for 2026.
4. Months of the current year that ESCO has not yet published are left as empty
   cells. The processing script skips trailing empty months of the last year only;
   an empty cell anywhere else is treated as an error.

## Scope change

- The October 2026 scope was 2022-2025, with 2026 deferred to January 2027.
- On 2026-12-04, 2026 (January to October) was brought forward to the dashboard.
  On 2026-12-10 the electricity balance join was extended to January-October 2026,
  once ESCO's 2026 balance data was added.

## Known source defects (preserved, not fixed)

- Sold tariff, July 2024: published as `15,6159665` (comma decimal separator).
  Kept exactly as published and quoted in the CSV so the comma is not read as a
  column separator. Correction happens in the processing step and is logged there.

## ESCO buyer-side report (PDF, used by the pipeline)

### shesyidva_2022_ESCO.pdf to shesyidva_2026_ESCO.pdf

- **Report (Georgian, as published):** კვალიფიციური საწარმოების მიერ მიღებული და
  შესყიდული ელექტროენერგია ("Electricity received and purchased by qualified enterprises")
- **Source URL:** https://esco.ge/electricity/electricity-trade
- **Retrieval date:** 2022-2025 files on 2026-11-05; 2026 file on 2026-12-10
  (taken from the files' saved dates).
- **Coverage:** one PDF per year, January 2022 to October 2026. The 2026 file covers
  January to October only.
- **Content:** purchases by buyer category and by named buyer, each month split into
  total, direct contract and exchange, and balancing.
- **Unit:** the PDFs say kWh; values are read as GWh (million kWh). The buyer total
  matches the seller-side report every month (check V5 in the processing script).
- **Processing:** scripts/process_esco_demand_by_category.py writes
  data/processed/esco/demand_by_category_monthly_clean.csv (dashboard),
  demand_entities_monthly_clean.csv and pool_mirror_check_monthly.csv (repo only),
  and demand_validation_report.txt.
- **Known source issues (kept as published):** April to June 2023 buyer split does not
  match the seller side (shown as "not assigned to a buyer"); July 2024 dispatcher line
  of 0.694 GWh missing from the seller total; free suppliers and dispatcher losses are
  not reported before 2024.

## Rules

- Files in this folder are never modified after creation.
- New data (for example November and December 2026) means saving a NEW file
  alongside these, named for its coverage, and pointing the processing script at it.