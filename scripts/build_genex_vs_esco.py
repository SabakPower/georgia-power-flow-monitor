"""Build the GENEX vs ESCO comparison and the GENEX corridor tables.

Inputs : data/processed/genex/genex_dam_monthly_clean.csv
         data/processed/esco/balancing_tariff_sold_monthly_clean.csv
         data/processed/esco/balancing_tariff_purchased_small_plants_monthly_clean.csv
Outputs: data/processed/genex/genex_vs_esco_monthly.csv   (one row per month with cleared volume)
         data/processed/genex/genex_corridor_monthly.csv  (one row per GENEX month, Jul 2024 onwards)

Both ESCO figures are regulated settlement tariffs, not market prices:
  * ESCO balancing tariff (sold): what a buyer pays ESCO for balancing electricity
    (Electricity Market Rules, Art. 14(3)).
  * ESCO small-plant tariff: what ESCO pays small deregulated plants for electricity
    they did not sell under a direct contract or on the exchange (Art. 36¹(2)).
The GENEX figure is the traded price on GENEX (monthly, volume-weighted).

Run from the repository root:

    python scripts/build_genex_vs_esco.py
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pandas as pd

BASE_DIR: Path = Path(__file__).resolve().parents[1]
GENEX_DIR: Path = BASE_DIR / "data" / "processed" / "genex"
ESCO_DIR: Path = BASE_DIR / "data" / "processed" / "esco"
MONTHLY_FILE: Path = GENEX_DIR / "genex_dam_monthly_clean.csv"
SOLD_TARIFF_FILE: Path = ESCO_DIR / "balancing_tariff_sold_monthly_clean.csv"
SMALL_PLANT_TARIFF_FILE: Path = ESCO_DIR / "balancing_tariff_purchased_small_plants_monthly_clean.csv"
COMPARISON_FILE: Path = GENEX_DIR / "genex_vs_esco_monthly.csv"
CORRIDOR_FILE: Path = GENEX_DIR / "genex_corridor_monthly.csv"

# A month counts as representative with 10 or more traded days.
REPRESENTATIVE_MIN_DAYS: int = 10
# Months in which the small-plant tariff follows the lowest regulated plant tariff (Enguri).
SUMMER_MONTHS: tuple[int, ...] = (5, 6, 7, 8)

# Agreed acceptance numbers (Issue 03 and the GENEX Day-Ahead page).
ACCEPTANCE_MONTHS_INSIDE: tuple[int, int] = (13, 13)
ACCEPTANCE_MEAN_GAP_REPRESENTATIVE: float = -20.3
ACCEPTANCE_IMPLIED_2025_GEL: int = 2264722
ACCEPTANCE_TARIFF_GAP_SUMMER: float = 110.5
ACCEPTANCE_TARIFF_GAP_OTHER: float = 38.2
ACCEPTANCE_SUMMER_VOLUME_SHARE_PCT: float = 86.1

logger: logging.Logger = logging.getLogger(__name__)


class BuildError(RuntimeError):
    """Raised when an input is missing or a check fails."""


def read_csv_checked(path: Path, required_columns: list[str]) -> pd.DataFrame:
    """Read a CSV and confirm the required columns are present.

    Args:
        path: File to read.
        required_columns: Columns that must exist.

    Returns:
        The table as read.

    Raises:
        BuildError: If the file is missing, unreadable or lacks a column.
    """
    try:
        table = pd.read_csv(path, encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise BuildError(f"input not found: {path}") from exc
    except (pd.errors.EmptyDataError, pd.errors.ParserError, UnicodeDecodeError) as exc:
        raise BuildError(f"input could not be read: {path}") from exc
    missing = [column for column in required_columns if column not in table.columns]
    if missing:
        raise BuildError(f"{path.name} is missing columns: {', '.join(missing)}")
    return table


def load_tariff(path: Path, value_name: str) -> pd.DataFrame:
    """Load one ESCO tariff file as year, month and a GEL/MWh column.

    Args:
        path: Tariff file.
        value_name: Name for the GEL/MWh column in the result.

    Returns:
        Table with year, month and value_name.
    """
    table = read_csv_checked(path, ["year", "month_number", "tariff_gel_per_mwh"])
    try:
        table[value_name] = pd.to_numeric(table["tariff_gel_per_mwh"], errors="raise")
    except (ValueError, TypeError) as exc:
        raise BuildError(f"{path.name} has non-numeric tariffs") from exc
    # The tariff files hold the month name in "month"; the number is in "month_number".
    table = table[["year", "month_number", value_name]].rename(columns={"month_number": "month"})
    if table.duplicated(["year", "month"]).any():
        raise BuildError(f"{path.name} has duplicate months")
    return table


def build_corridor(monthly: pd.DataFrame, sold: pd.DataFrame, small: pd.DataFrame) -> pd.DataFrame:
    """One row per GENEX month: both ESCO tariffs, the gap between them and GENEX trading.

    Args:
        monthly: GENEX monthly table.
        sold: ESCO balancing tariff (sold), GEL/MWh.
        small: ESCO small-plant tariff, GEL/MWh.

    Returns:
        Corridor table, ordered by month.

    Raises:
        BuildError: If a GENEX month has no tariff, or the tariffs are inverted.
    """
    corridor = monthly[["year", "month", "days_traded", "volume_mwh", "price_gel_per_mwh"]].merge(
        small, on=["year", "month"], how="left"
    ).merge(sold, on=["year", "month"], how="left")
    no_tariff = corridor[corridor[["small_plant_tariff_gel_per_mwh", "sold_tariff_gel_per_mwh"]].isna().any(axis=1)]
    if not no_tariff.empty:
        months = ", ".join(f"{row.year}-{row.month:02d}" for row in no_tariff.itertuples())
        raise BuildError(f"no ESCO tariff for GENEX month(s): {months}")
    if (corridor["small_plant_tariff_gel_per_mwh"] >= corridor["sold_tariff_gel_per_mwh"]).any():
        raise BuildError("small-plant tariff is not below the sold tariff in every month")

    traded = corridor["volume_mwh"] > 0
    corridor["genex_traded_price_gel_per_mwh"] = corridor["price_gel_per_mwh"].where(traded)
    corridor["tariff_gap_gel_per_mwh"] = (
        corridor["sold_tariff_gel_per_mwh"] - corridor["small_plant_tariff_gel_per_mwh"]
    )
    inside = (corridor["genex_traded_price_gel_per_mwh"] > corridor["small_plant_tariff_gel_per_mwh"]) & (
        corridor["genex_traded_price_gel_per_mwh"] < corridor["sold_tariff_gel_per_mwh"]
    )
    corridor["inside_corridor"] = inside.map({True: "yes", False: "no"}).where(traded, "not_traded")
    corridor["period"] = pd.to_datetime({"year": corridor["year"], "month": corridor["month"], "day": 1})
    corridor = corridor.sort_values("period").reset_index(drop=True)
    return corridor[
        [
            "period",
            "year",
            "month",
            "small_plant_tariff_gel_per_mwh",
            "sold_tariff_gel_per_mwh",
            "tariff_gap_gel_per_mwh",
            "genex_traded_price_gel_per_mwh",
            "volume_mwh",
            "days_traded",
            "inside_corridor",
        ]
    ]


def build_comparison(corridor: pd.DataFrame) -> pd.DataFrame:
    """One row per month with cleared volume: traded price on GENEX against the sold tariff.

    Gap and implied gross difference use the traded price as published (2 decimals)
    and the sold tariff at full precision from the tariff file.

    Args:
        corridor: Output of build_corridor.

    Returns:
        Comparison table in the column order the dashboard expects.
    """
    traded = corridor[corridor["volume_mwh"] > 0].copy()
    tariff = traded["sold_tariff_gel_per_mwh"]
    price = traded["genex_traded_price_gel_per_mwh"]
    gap = price - tariff
    comparison = pd.DataFrame(
        {
            "period": traded["period"],
            "year": traded["year"],
            "month": traded["month"],
            "days_traded": traded["days_traded"],
            "volume_mwh": traded["volume_mwh"],
            "genex_price_gel_mwh": price.round(2),
            "esco_series2_gel_mwh": tariff.round(2),
            "gap_gel_mwh": gap.round(2),
            "gap_pct": (gap / tariff * 100).round(1),
            "implied_gross_difference_gel": (traded["volume_mwh"] * -gap).round().astype(int),
            "representative_month": [
                "yes" if days >= REPRESENTATIVE_MIN_DAYS else "no_fewer_than_10_traded_days"
                for days in traded["days_traded"]
            ],
        }
    )
    return comparison.reset_index(drop=True)


def check_acceptance(corridor: pd.DataFrame, comparison: pd.DataFrame) -> list[str]:
    """Compare the outputs with the agreed acceptance numbers.

    Args:
        corridor: Output of build_corridor.
        comparison: Output of build_comparison.

    Returns:
        List of mismatch descriptions; empty if everything matches.
    """
    mismatches: list[str] = []

    def check(name: str, expected: object, actual: object) -> None:
        ok = expected == actual
        logger.log(logging.INFO if ok else logging.ERROR, "%s: expected %s | actual %s | %s",
                   name, expected, actual, "OK" if ok else "MISMATCH")
        if not ok:
            mismatches.append(name)

    traded = corridor[corridor["inside_corridor"] != "not_traded"]
    check("traded months inside the corridor",
          ACCEPTANCE_MONTHS_INSIDE, (int((traded["inside_corridor"] == "yes").sum()), len(traded)))

    representative = comparison[comparison["representative_month"] == "yes"]
    check("mean gap, months with 10+ traded days, GEL/MWh",
          ACCEPTANCE_MEAN_GAP_REPRESENTATIVE, round(float(representative["gap_gel_mwh"].mean()), 1))

    implied_2025 = int(comparison.loc[comparison["year"] == 2025, "implied_gross_difference_gel"].sum())
    check("2025 implied gross difference, GEL", ACCEPTANCE_IMPLIED_2025_GEL, implied_2025)

    summer = corridor["month"].isin(SUMMER_MONTHS)
    check("mean tariff gap May-Aug, GEL/MWh",
          ACCEPTANCE_TARIFF_GAP_SUMMER, round(float(corridor.loc[summer, "tariff_gap_gel_per_mwh"].mean()), 1))
    check("mean tariff gap other months, GEL/MWh",
          ACCEPTANCE_TARIFF_GAP_OTHER, round(float(corridor.loc[~summer, "tariff_gap_gel_per_mwh"].mean()), 1))

    summer_share = float(corridor.loc[summer, "volume_mwh"].sum()) / float(corridor["volume_mwh"].sum()) * 100
    check("share of GENEX volume traded May-Aug, %", ACCEPTANCE_SUMMER_VOLUME_SHARE_PCT, round(summer_share, 1))
    return mismatches


def main() -> int:
    """Build both tables, check them and write them. Nothing is written if a check fails."""
    try:
        monthly = read_csv_checked(MONTHLY_FILE, ["year", "month", "days_traded", "volume_mwh", "price_gel_per_mwh"])
        sold = load_tariff(SOLD_TARIFF_FILE, "sold_tariff_gel_per_mwh")
        small = load_tariff(SMALL_PLANT_TARIFF_FILE, "small_plant_tariff_gel_per_mwh")
        corridor = build_corridor(monthly, sold, small)
        comparison = build_comparison(corridor)
    except BuildError as exc:
        logger.error("%s", exc)
        return 1

    logger.info("Corridor: %d months, %s to %s | comparison: %d traded months",
                len(corridor), f"{corridor['period'].min():%b %Y}", f"{corridor['period'].max():%b %Y}",
                len(comparison))
    mismatches = check_acceptance(corridor, comparison)
    if mismatches:
        logger.error("Nothing written: %d acceptance mismatch(es).", len(mismatches))
        return 1

    # Tariffs are kept at full precision for the calculations and rounded only for the file.
    corridor_out = corridor.copy()
    for column in ["small_plant_tariff_gel_per_mwh", "sold_tariff_gel_per_mwh", "tariff_gap_gel_per_mwh"]:
        corridor_out[column] = corridor_out[column].round(4)
    try:
        corridor_out.to_csv(CORRIDOR_FILE, index=False, date_format="%Y-%m-%d")
        comparison.to_csv(COMPARISON_FILE, index=False, date_format="%Y-%m-%d")
    except OSError as exc:
        logger.error("Could not write outputs: %s", exc)
        return 1
    logger.info("Wrote %s and %s", CORRIDOR_FILE.relative_to(BASE_DIR), COMPARISON_FILE.relative_to(BASE_DIR))
    return 0


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    sys.exit(main())
