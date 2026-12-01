## ESCO — Electricity Balance

Date checked:
2026-05-08

Source:
ESCO — Electricity Balance 2025

Source URL:
https://esco.ge/en/energy-balance/by-year-1/balance-2025

Data category:
Electricity balance

Dataset created:
data/raw/esco/electricity_balance_monthly.csv

Collection method:
Manual extraction from ESCO electricity balance table.

Format observed:
Web table / PDF-style balance page.

Frequency:
Annual page with monthly values.

Granularity:
Monthly.

Coverage added:
2025, January to December.

Rows:
12

Columns:
28

Key fields:
- generation_mln_kwh
- thermal_mln_kwh
- wind_mln_kwh
- hydro_mln_kwh
- other_generation_mln_kwh
- import_mln_kwh
- export_mln_kwh
- transit_mln_kwh
- total_resource_mln_kwh
- total_demand_including_losses_mln_kwh

Validation:
Passed structural and mathematical validation using scripts/validate_esco_balance.py.

Important modelling note:
The residual between total generation and visible generation categories was added as other_generation_mln_kwh. It should not be labelled as solar or any other technology until verified from an official source.

Limitations:
- Manual extraction may introduce typing errors.
- Source structure must be checked for other years.
- Need to verify whether values are final or preliminary.
- Need to confirm exact unit convention from ESCO source.

Decision:
Selected as the first dataset candidate for the dashboard.

## 2026-11-30: ESCO settlement-indicator posts (index)

- Index built from all 89 ESCO news list pages (https://esco.ge/ka/chvens-shesakheb/esco-news?page=N): 130 settlement posts, report months 2015-12 to 2026-10.
- Gap: September 2016 has no settlement post. Checked all saved Georgian list pages and the English list pages 81–82 by hand. The tariff for that month is available from GNERC; pool volume, cost and seller shares are missing for that month only.
- Late release: December 2017 was published on 2018-01-29 (holiday period). All other 129 months were published between the 10th and the 19th of the following month.
- Decision: the forecast issue date stays the 20th of each month; the backtest uses each month's actual release date from the index.
- Corrections: 7 ESCO correction posts found (list pages 6, 15, 56, 76, 84, 87, 88), covering several months in 2016, 2017–2019, 2024 (to confirm) and 2025. Example: July 2016 corrected to 9.2944467 tetri/kWh on 2016-08-30, then corrected again later; GNERC holds 9.300883, probably the final value. To be tabulated in data/reference/esco_tariff_corrections.csv after Stage B.
- Finding: post esco-826 states that a September tariff was corrected to include exchange-rate difference costs, which is direct evidence that the GEL/USD rate enters the balancing tariff.

## 2026-12-01: ESCO settlement-indicator values (Stage B)

- Extracted from 130 saved settlement posts (data/raw/esco/settlement_posts/) by scripts/extract_esco_settlement_values.py into data/processed/esco/settlement_monthly_clean.csv. Values are kept exactly as published; problems are marked in the quality_flag column.
- Number formats: spaces as thousands separators until 2024; commas as thousands separators from 2025 (328,710,480.3); comma as decimal mark in some 2021 and 2024 posts (e.g. volumes like 123 456 789,0). All handled; an early version misread the decimal commas as thousands (factor 10), caught by the cost / volume check and fixed.
- Complete rows: 129 of 130. December 2017 post (published 2018-01-29) states no tariff and no deregulated price (flag: tariff_missing); GNERC supplies the final tariff.
- Cost / volume vs tariff: within 1% in 122 months. Seven months differ by more than 1% (flag: cost_volume_gap): 2016-05 (-30.8%), 2016-06, 2016-07, 2017-06, 2020-06 (+1.3% to +1.9%), 2023-05 (+22.5%), 2023-06 (+2.5%). Checked 2016-05 and 2023-05 against the post text: the script reads them correctly; the inconsistency is in ESCO's figures. The 2016-05 cost (1,300,722.72 GEL) is identical to the cost ESCO's English page gives for 2016-06, so it is probably a copy error at source. Cause of the 2023-05 gap unknown.
- Seller shares: ESCO lists only categories that sold that month. A missing share is set to 0 only when the listed shares sum to 100 (±1); 150 such fills, all logged (wind before 2018-03, solar before 2026-03, thermal in 20 months, imports in 2022-08 and 2022-09).
- Revisions (first published vs GNERC final): 25 months, all below 0.6% of the tariff. 2016 and 2017 revisions match ESCO correction notices; 2018-02 to 2019-06 are the months of the 2020 correction notice, which named none; 2022-02 (−0.1204 tetri) has no correction notice.