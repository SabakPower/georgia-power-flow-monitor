"""Validate the internal consistency of the raw ESCO electricity balance.

Checks every month of every raw yearly file (2021-2025 and the partial 2026
file) against the accounting identities of ESCO's balance table: supply side
(generation, hydro split, resource, delivery) and demand side (consumers,
exports, transport losses, total consumption). A failed identity means a
transcription error and stops the pipeline.

The electricity balance is ESCO commercial settlement data, not GSE physical
grid flows.

Usage:
    python scripts/validate_esco_balance.py
"""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

REPO_ROOT: Path = Path(__file__).resolve().parents[1]
RAW_DIR: Path = REPO_ROOT / "data" / "raw" / "esco"
INPUT_FILES: tuple[Path, ...] = (
    RAW_DIR / "electricity_balance_monthly.csv",
    RAW_DIR / "electricity_balance_monthly_2026.csv",
)

# ESCO publishes volumes to 3 decimals; sums of rounded rows can be off by a few
# thousandths. 0.1 GWh absorbs that and still catches any transcription error.
TOLERANCE_GWH: float = 0.1

# Solar is published only from 2026; an empty value means "no solar row" and is
# counted as 0 in the generation identity.
OPTIONAL_COLUMNS: list[str] = ["solar_mln_kwh"]

logger: logging.Logger = logging.getLogger("validate_esco_balance")


@dataclass(frozen=True)
class Identity:
    """One accounting identity: the sum of parts must equal the reported total.

    Attributes:
        name: Readable description used in log messages.
        parts: Columns added together (a leading "-" subtracts the column).
        total: Column holding the reported total.
    """

    name: str
    parts: tuple[str, ...]
    total: str


IDENTITIES: tuple[Identity, ...] = (
    Identity(
        "Generation = thermal + wind + solar + hydro + other",
        ("thermal_mln_kwh", "wind_mln_kwh", "solar_mln_kwh", "hydro_mln_kwh", "other_generation_mln_kwh"),
        "generation_mln_kwh",
    ),
    Identity(
        "Hydro = regulatory + seasonal + small",
        ("hydro_regulatory_mln_kwh", "hydro_seasonal_mln_kwh", "hydro_small_mln_kwh"),
        "hydro_mln_kwh",
    ),
    Identity(
        "Total resource = generation + import + transit",
        ("generation_mln_kwh", "import_mln_kwh", "transit_mln_kwh"),
        "total_resource_mln_kwh",
    ),
    Identity(
        "Delivery to network = total resource - plant losses and self-consumption",
        ("total_resource_mln_kwh", "-plant_losses_self_consumption_mln_kwh"),
        "delivery_to_network_mln_kwh",
    ),
    Identity(
        "Supplied to consumers = distribution companies + direct customers + stopped plants",
        ("distribution_companies_mln_kwh", "direct_customers_mln_kwh", "self_consumption_stopped_plants_mln_kwh"),
        "supplied_to_consumers_mln_kwh",
    ),
    Identity(
        "Supplied and export = supplied to consumers + export + transit",
        ("supplied_to_consumers_mln_kwh", "export_mln_kwh", "transit_mln_kwh"),
        "supplied_consumers_and_export_mln_kwh",
    ),
    Identity(
        "Total demand incl. losses = supplied and export + transportation losses",
        ("supplied_consumers_and_export_mln_kwh", "transportation_expenses_mln_kwh"),
        "total_demand_including_losses_mln_kwh",
    ),
    Identity(
        "Total demand incl. losses = delivery to network",
        ("delivery_to_network_mln_kwh",),
        "total_demand_including_losses_mln_kwh",
    ),
    Identity(
        "Total consumption = supplied to consumers + transportation losses + plant losses",
        (
            "supplied_to_consumers_mln_kwh",
            "transportation_expenses_mln_kwh",
            "plant_losses_self_consumption_mln_kwh",
        ),
        "total_consumption_mln_kwh",
    ),
)


def read_raw_file(path: Path) -> pd.DataFrame:
    """Read one raw yearly balance file.

    Args:
        path: Path to the raw CSV.

    Returns:
        Raw DataFrame.

    Raises:
        FileNotFoundError: If the file does not exist.
        ValueError: If the file is empty, unparseable or not UTF-8.
    """
    try:
        return pd.read_csv(path, encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Raw electricity balance file not found: {path}") from exc
    except pd.errors.EmptyDataError as exc:
        raise ValueError(f"Raw electricity balance file is empty: {path}") from exc
    except pd.errors.ParserError as exc:
        raise ValueError(f"Could not parse raw electricity balance file {path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ValueError(f"Raw electricity balance file is not valid UTF-8: {path}") from exc


def load_balance(paths: tuple[Path, ...]) -> pd.DataFrame:
    """Combine the raw files and convert every identity column to numbers.

    Args:
        paths: Raw yearly files.

    Returns:
        Combined DataFrame; optional columns missing from a file are 0.

    Raises:
        ValueError: If a required column is missing, a value is not numeric,
            or a month appears twice.
    """
    combined = pd.concat([read_raw_file(path) for path in paths], ignore_index=True, sort=False)
    columns = sorted({column.lstrip("-") for identity in IDENTITIES for column in (*identity.parts, identity.total)})

    for column in OPTIONAL_COLUMNS:
        if column not in combined.columns:
            combined[column] = 0.0
        combined[column] = combined[column].fillna(0.0)

    missing = [column for column in columns if column not in combined.columns]
    if missing:
        raise ValueError(f"Raw electricity balance is missing columns: {missing}")

    try:
        for column in columns:
            combined[column] = pd.to_numeric(combined[column], errors="raise")
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Non-numeric value in the raw electricity balance: {exc}") from exc

    if combined[columns].isna().any().any():
        raise ValueError("Empty values in the raw electricity balance")

    duplicates = combined.duplicated(subset=["year", "month_number"])
    if duplicates.any():
        raise ValueError(f"{int(duplicates.sum())} months appear twice across the raw files")

    return combined.sort_values(["year", "month_number"]).reset_index(drop=True)


def check_identity(balance_df: pd.DataFrame, identity: Identity) -> list[str]:
    """Return one message per month that breaks the identity.

    Args:
        balance_df: Combined numeric balance.
        identity: Identity to check.

    Returns:
        Failure messages; empty if every month passes.
    """
    calculated = pd.Series(0.0, index=balance_df.index)
    for part in identity.parts:
        sign = -1.0 if part.startswith("-") else 1.0
        calculated = calculated + sign * balance_df[part.lstrip("-")]

    difference = (calculated - balance_df[identity.total]).abs()
    failed = balance_df.loc[difference > TOLERANCE_GWH]
    return [
        f"{identity.name}: {int(row.year)}-{int(row.month_number):02d} off by {difference[index]:.3f} GWh"
        for index, row in failed.iterrows()
    ]


def main() -> int:
    """Run every identity on every month and log the result.

    Returns:
        Process exit code: 0 if every identity holds, 1 otherwise.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    try:
        balance_df = load_balance(INPUT_FILES)
    except (FileNotFoundError, ValueError) as exc:
        logger.error("Validation could not start: %s", exc)
        return 1

    logger.info(
        "Checking %d months, %s to %d-%02d, tolerance %.1f GWh",
        len(balance_df),
        f"{int(balance_df['year'].iloc[0])}-{int(balance_df['month_number'].iloc[0]):02d}",
        int(balance_df["year"].iloc[-1]),
        int(balance_df["month_number"].iloc[-1]),
        TOLERANCE_GWH,
    )

    failures = 0
    for identity in IDENTITIES:
        messages = check_identity(balance_df, identity)
        if messages:
            failures += len(messages)
            for message in messages:
                logger.error(message)
        else:
            logger.info("PASS | %s", identity.name)

    if failures:
        logger.error("Validation FAILED: %d month(s) break an identity.", failures)
        return 1

    logger.info("Validation passed: all %d identities hold in every month.", len(IDENTITIES))
    return 0


if __name__ == "__main__":
    sys.exit(main())
