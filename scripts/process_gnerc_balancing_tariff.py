"""Process the GNERC balancing electricity tariff (sold by ESCO) into a clean monthly series.

Input:  data/raw/gnerc/balancing_tariff_sold_2015_2026.xlsx (GNERC, downloaded 2026-11-28)
Output: data/processed/gnerc/balancing_tariff_sold_monthly_clean.csv

The series is ESCO's monthly weighted average balancing electricity tariff
(Electricity Market Rules, Art. 14(3)), in tetri/kWh. It is a regulated
settlement tariff, not a market price.

Steps: load the wide sheet (months x years), reshape to one row per month,
validate, and save. Empty cells (months not yet published) are dropped and
logged, never filled.
"""

import logging
from pathlib import Path

import pandas as pd

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

REPO_ROOT: Path = Path(__file__).resolve().parents[1]
RAW_PATH: Path = REPO_ROOT / "data" / "raw" / "gnerc" / "balancing_tariff_sold_2015_2026.xlsx"
OUT_PATH: Path = (
    REPO_ROOT / "data" / "processed" / "gnerc" / "balancing_tariff_sold_monthly_clean.csv"
)

HEADER_ROW: int = 4  # 5th row of the sheet holds "თვე, 2015 ... 2026"
N_MONTH_ROWS: int = 12  # January to December
MONTH_COLUMN: str = "თვე"
VALUE_COLUMN: str = "tariff_tetri_per_kwh"

GEORGIAN_MONTHS: dict[str, int] = {
    "იანვარი": 1, "თებერვალი": 2, "მარტი": 3, "აპრილი": 4,
    "მაისი": 5, "ივნისი": 6, "ივლისი": 7, "აგვისტო": 8,
    "სექტემბერი": 9, "ოქტომბერი": 10, "ნოემბერი": 11, "დეკემბერი": 12,
}

# Validation expectations for the 2026-11-28 download.
EXPECTED_FIRST_MONTH: str = "2015-01-01"
EXPECTED_LAST_MONTH: str = "2026-09-01"
EXPECTED_ROWS: int = 141
EXPECTED_FIRST_VALUE: float = 13.365249
EXPECTED_LAST_VALUE: float = 16.068489
VALUE_TOLERANCE: float = 1e-5
PLAUSIBLE_MIN: float = 5.0  # tetri/kWh, sanity bounds only
PLAUSIBLE_MAX: float = 25.0


def load_raw(path: Path) -> pd.DataFrame:
    """Read the GNERC tariff sheet: one row per calendar month, one column per year.

    Args:
        path: Location of the raw GNERC xlsx file.

    Returns:
        Wide DataFrame with the month-name column followed by one column per year.

    Raises:
        FileNotFoundError: If the file does not exist.
        ValueError: If the file cannot be read as an Excel sheet.
    """
    try:
        df = pd.read_excel(path, header=HEADER_ROW, nrows=N_MONTH_ROWS)
    except FileNotFoundError:
        logger.error("Raw file not found: %s", path)
        raise
    except ValueError as exc:
        logger.error("Could not read %s as Excel: %s", path, exc)
        raise

    logger.info("Loaded raw sheet with shape %s", df.shape)
    return df


def reshape_to_long(wide: pd.DataFrame) -> pd.DataFrame:
    """Turn the months x years sheet into one row per month with a real date.

    Args:
        wide: Output of load_raw.

    Returns:
        DataFrame with columns ``month`` (first day of month) and the tariff value,
        sorted by month, with unpublished (empty) months removed.

    Raises:
        ValueError: If the month column is missing or a month name cannot be mapped.
    """
    if MONTH_COLUMN not in wide.columns:
        raise ValueError(f"Expected column '{MONTH_COLUMN}' not found: {list(wide.columns)}")

    df = wide.copy()
    names = df[MONTH_COLUMN].astype(str).str.strip()
    df["month_number"] = names.map(GEORGIAN_MONTHS)
    unmapped = names[df["month_number"].isna()].tolist()
    if unmapped:
        raise ValueError(f"Unrecognised month names: {unmapped}")

    year_columns = [c for c in df.columns if c not in (MONTH_COLUMN, "month_number")]
    long = df.melt(
        id_vars="month_number",
        value_vars=year_columns,
        var_name="year",
        value_name=VALUE_COLUMN,
    )

    # Header cells may arrive as int, float or text; normalise to int before building dates.
    long["year"] = long["year"].astype(str).str.strip().astype(float).astype(int)
    long["month"] = pd.to_datetime(
        {"year": long["year"], "month": long["month_number"].astype(int), "day": 1}
    )

    n_empty = int(long[VALUE_COLUMN].isna().sum())
    if n_empty:
        empty_months = long.loc[long[VALUE_COLUMN].isna(), "month"].dt.strftime("%Y-%m").tolist()
        logger.info("Dropping %d empty (unpublished) months: %s", n_empty, empty_months)
    long = long.dropna(subset=[VALUE_COLUMN])

    long = long[["month", VALUE_COLUMN]].sort_values("month").reset_index(drop=True)
    logger.info(
        "Reshaped to %d monthly rows: %s to %s",
        len(long),
        long["month"].min().strftime("%Y-%m"),
        long["month"].max().strftime("%Y-%m"),
    )
    return long


def validate(df: pd.DataFrame) -> None:
    """Check the clean series against structural and value expectations.

    Args:
        df: Output of reshape_to_long.

    Raises:
        ValueError: Listing every failed check, if any fail.
    """
    problems: list[str] = []

    if len(df) != EXPECTED_ROWS:
        problems.append(f"expected {EXPECTED_ROWS} rows, found {len(df)}")
    if df["month"].duplicated().any():
        dupes = df.loc[df["month"].duplicated(), "month"].dt.strftime("%Y-%m").tolist()
        problems.append(f"duplicate months: {dupes}")

    full_range = pd.date_range(df["month"].min(), df["month"].max(), freq="MS")
    missing = full_range.difference(pd.DatetimeIndex(df["month"]))
    if len(missing):
        problems.append(f"missing months inside range: {missing.strftime('%Y-%m').tolist()}")

    if df["month"].min() != pd.Timestamp(EXPECTED_FIRST_MONTH):
        problems.append(f"first month is {df['month'].min():%Y-%m}, expected {EXPECTED_FIRST_MONTH[:7]}")
    if df["month"].max() != pd.Timestamp(EXPECTED_LAST_MONTH):
        problems.append(f"last month is {df['month'].max():%Y-%m}, expected {EXPECTED_LAST_MONTH[:7]}")

    if df[VALUE_COLUMN].isna().any():
        problems.append("empty tariff values remain")
    out_of_range = df[(df[VALUE_COLUMN] < PLAUSIBLE_MIN) | (df[VALUE_COLUMN] > PLAUSIBLE_MAX)]
    if not out_of_range.empty:
        problems.append(f"values outside {PLAUSIBLE_MIN}-{PLAUSIBLE_MAX}: {len(out_of_range)} rows")

    first_value = float(df[VALUE_COLUMN].iloc[0])
    last_value = float(df[VALUE_COLUMN].iloc[-1])
    if abs(first_value - EXPECTED_FIRST_VALUE) > VALUE_TOLERANCE:
        problems.append(f"first value {first_value} != {EXPECTED_FIRST_VALUE}")
    if abs(last_value - EXPECTED_LAST_VALUE) > VALUE_TOLERANCE:
        problems.append(f"last value {last_value} != {EXPECTED_LAST_VALUE}")

    if problems:
        for problem in problems:
            logger.error("Validation failed: %s", problem)
        raise ValueError(f"{len(problems)} validation check(s) failed")

    logger.info(
        "Validation passed: %d rows, min %.3f, max %.3f tetri/kWh",
        len(df),
        df[VALUE_COLUMN].min(),
        df[VALUE_COLUMN].max(),
    )


def save(df: pd.DataFrame, path: Path) -> None:
    """Write the clean series to CSV with the month as YYYY-MM-01.

    Args:
        df: Validated clean series.
        path: Output CSV location; parent folders are created if missing.

    Raises:
        OSError: If the file cannot be written.
    """
    out = df.copy()
    out["month"] = out["month"].dt.strftime("%Y-%m-%d")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        out.to_csv(path, index=False)
    except OSError as exc:
        logger.error("Could not write %s: %s", path, exc)
        raise
    logger.info("Saved %d rows to %s", len(out), path)


def main() -> None:
    """Load, reshape, validate and save the GNERC balancing tariff series."""
    wide = load_raw(RAW_PATH)
    clean = reshape_to_long(wide)
    validate(clean)
    save(clean, OUT_PATH)


if __name__ == "__main__":
    main()