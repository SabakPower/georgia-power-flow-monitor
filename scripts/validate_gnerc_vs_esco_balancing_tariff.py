"""Cross-check the GNERC balancing tariff series against the ESCO series where they overlap.

Inputs:
    data/processed/gnerc/balancing_tariff_sold_monthly_clean.csv  (GNERC, 2015 onward)
    data/processed/esco/balancing_tariff_sold_monthly_clean.csv   (ESCO, 2022 onward)
Output:
    outputs/tables/gnerc_vs_esco_balancing_tariff_check.csv  (one row per overlapping month)

Both files hold ESCO's monthly weighted average balancing electricity tariff
(Electricity Market Rules, Art. 14(3)), a regulated settlement tariff, in tetri/kWh.
They come from two publishers, so every overlapping month must agree within the
rounding of the less precise source. Any disagreement stops the script.
"""

import logging
import sys
from pathlib import Path

import pandas as pd

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

REPO_ROOT: Path = Path(__file__).resolve().parents[1]
GNERC_PATH: Path = REPO_ROOT / "data" / "processed" / "gnerc" / "balancing_tariff_sold_monthly_clean.csv"
ESCO_PATH: Path = REPO_ROOT / "data" / "processed" / "esco" / "balancing_tariff_sold_monthly_clean.csv"
REPORT_PATH: Path = REPO_ROOT / "outputs" / "tables" / "gnerc_vs_esco_balancing_tariff_check.csv"

VALUE_COLUMN: str = "tariff_tetri_per_kwh"
GNERC_DATE_COLUMN: str = "month"
ESCO_DATE_COLUMN: str = "date"
TOLERANCE: float = 1e-5  # tetri/kWh; GNERC publishes 6 decimals, so larger gaps are real differences
MIN_EXPECTED_OVERLAP: int = 48  # ESCO file covers at least 2022-01 to 2025-12


def load_series(path: Path, date_column: str, label: str) -> pd.Series:
    """Read one processed tariff file and return the tariff indexed by month.

    Args:
        path: Processed CSV location.
        date_column: Name of the column holding the first day of each month.
        label: Short source name used in log messages.

    Returns:
        Tariff values (tetri/kWh) indexed by month start date, sorted.

    Raises:
        FileNotFoundError: If the file does not exist.
        ValueError: If required columns are missing or months are duplicated.
    """
    try:
        df = pd.read_csv(path)
    except FileNotFoundError:
        logger.error("%s file not found: %s", label, path)
        raise
    except (pd.errors.ParserError, UnicodeDecodeError) as exc:
        logger.error("Could not parse %s file %s: %s", label, path, exc)
        raise

    missing = {date_column, VALUE_COLUMN} - set(df.columns)
    if missing:
        raise ValueError(f"{label} file is missing columns {sorted(missing)}: {path}")

    series = pd.Series(
        df[VALUE_COLUMN].to_numpy(dtype=float),
        index=pd.to_datetime(df[date_column]),
        name=label,
    ).sort_index()
    if series.index.duplicated().any():
        raise ValueError(f"{label} file has duplicate months")

    logger.info(
        "%s: %d months, %s to %s",
        label,
        len(series),
        series.index.min().strftime("%Y-%m"),
        series.index.max().strftime("%Y-%m"),
    )
    return series


def compare(gnerc: pd.Series, esco: pd.Series) -> pd.DataFrame:
    """Align both series on their common months and compute the differences.

    Args:
        gnerc: GNERC tariff series.
        esco: ESCO tariff series.

    Returns:
        One row per overlapping month with both values, the difference and a match flag.
    """
    both = pd.concat([gnerc, esco], axis=1, join="inner")
    both.columns = ["gnerc_tetri_per_kwh", "esco_tetri_per_kwh"]
    both["difference"] = both["gnerc_tetri_per_kwh"] - both["esco_tetri_per_kwh"]
    both["match"] = both["difference"].abs() <= TOLERANCE
    both.index.name = "month"
    return both


def save_report(report: pd.DataFrame, path: Path) -> None:
    """Write the month-by-month comparison table.

    Args:
        report: Output of compare.
        path: CSV destination; parent folders are created if missing.

    Raises:
        OSError: If the file cannot be written.
    """
    out = report.reset_index()
    out["month"] = out["month"].dt.strftime("%Y-%m-%d")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        out.to_csv(path, index=False)
    except OSError as exc:
        logger.error("Could not write %s: %s", path, exc)
        raise
    logger.info("Saved comparison table to %s", path)


def main() -> int:
    """Run the cross-check. Returns 0 if every overlapping month agrees, 1 otherwise."""
    gnerc = load_series(GNERC_PATH, GNERC_DATE_COLUMN, "GNERC")
    esco = load_series(ESCO_PATH, ESCO_DATE_COLUMN, "ESCO")
    report = compare(gnerc, esco)
    save_report(report, REPORT_PATH)

    n_overlap = len(report)
    mismatches = report[~report["match"]]
    logger.info(
        "Overlap: %d months, %s to %s; largest absolute difference %.2e tetri/kWh",
        n_overlap,
        report.index.min().strftime("%Y-%m"),
        report.index.max().strftime("%Y-%m"),
        report["difference"].abs().max(),
    )

    failed = False
    if n_overlap < MIN_EXPECTED_OVERLAP:
        logger.error("Only %d overlapping months, expected at least %d", n_overlap, MIN_EXPECTED_OVERLAP)
        failed = True
    for month, row in mismatches.iterrows():
        logger.error(
            "Mismatch %s: GNERC %.6f vs ESCO %.6f (difference %.6f)",
            month.strftime("%Y-%m"),
            row["gnerc_tetri_per_kwh"],
            row["esco_tetri_per_kwh"],
            row["difference"],
        )
        failed = True

    if failed:
        logger.error("Cross-check FAILED: %d mismatching month(s)", len(mismatches))
        return 1
    logger.info("Cross-check passed: all %d overlapping months agree within %.0e", n_overlap, TOLERANCE)
    return 0


if __name__ == "__main__":
    sys.exit(main())