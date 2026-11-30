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