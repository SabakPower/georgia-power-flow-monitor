"""Balancing market: who buys from ESCO's balancing pool (volumes only).

Adds the buyer-side section to the Balancing Supply page. It reads ESCO's buyer-side
report (data/processed/esco/demand_by_category_monthly_clean.csv, built by
scripts/process_esco_demand_by_category.py) and shows:

  * who buys balancing electricity each month, by buyer category;
  * how much of each buyer's electricity came from the pool, by year.

The seller side (supply_by_category.py) stays the reference for the size of the pool.
Where the buyer file assigns less balancing electricity than sellers delivered, the
difference is shown as its own "not assigned" segment; nothing is reallocated.
Volumes only: no tariffs, prices or causal statements.

The section follows the year selector of the seller section above it, so the two
monthly charts always show the same period.

The module can also be run directly as a self-check against the agreed numbers:

    python dashboard/demand_by_category.py
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from supply_by_category import SUPPLY_FILE, SupplyDataError, read_supply_file

BASE_DIR: Path = Path(__file__).resolve().parents[1]
DEMAND_FILE: Path = (
    BASE_DIR / "data" / "processed" / "esco" / "demand_by_category_monthly_clean.csv"
)
# Session-state key of the seller section's year selector; this section follows it.
SELLER_YEAR_KEY: str = "supply_by_category_year"

REQUIRED_COLUMNS: list[str] = [
    "period",
    "year",
    "month",
    "buyer_category",
    "purchases_gwh",
    "non_balancing_gwh",
    "balancing_gwh",
    "data_quality_flag",
]
VALUE_COLUMNS: list[str] = ["purchases_gwh", "non_balancing_gwh", "balancing_gwh"]
BUYER_CATEGORIES: list[str] = [
    "abkhazia",
    "direct_consumers",
    "dispatcher_transit_loss_purchase",
    "distribution_network_losses",
    "export",
    "free_supplier",
    "power_plants_own_use",
    "public_service_supplier",
    "tso_transmission_loss_purchase",
    "unassigned_to_buyer",
    "universal_service_supplier",
]
FIRST_MONTH: pd.Timestamp = pd.Timestamp("2022-01-01")
MIN_MONTHS: int = 48
MONTH_ABBREVIATIONS: list[str] = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
]

UNASSIGNED: str = "unassigned_to_buyer"
UNASSIGNED_LABEL: str = "Not assigned to a buyer (buyer and seller files differ)"
OTHER_LABEL: str = "Other"
# Buyer category -> legend label for the monthly chart. Categories not listed go to "Other".
CATEGORY_LABELS: dict[str, str] = {
    "public_service_supplier": "Public service suppliers",
    "universal_service_supplier": "Universal service suppliers (households, small business)",
    "distribution_network_losses": "Distribution grid losses",
    "direct_consumers": "Large direct consumers",
    "tso_transmission_loss_purchase": "Transmission grid losses (GSE)",
    "export": "Export",
}
OTHER_CATEGORIES: set[str] = {
    "free_supplier",
    "power_plants_own_use",
    "dispatcher_transit_loss_purchase",
    "abkhazia",
}
GROUP_ORDER: list[str] = [*CATEGORY_LABELS.values(), OTHER_LABEL, UNASSIGNED_LABEL]
GROUP_COLOURS: dict[str, str] = {
    "Public service suppliers": "#636EFA",
    "Universal service suppliers (households, small business)": "#EF553B",
    "Distribution grid losses": "#00CC96",
    "Large direct consumers": "#AB63FA",
    "Transmission grid losses (GSE)": "#FFA15A",
    "Export": "#19D3F3",
    OTHER_LABEL: "#B6E880",
    UNASSIGNED_LABEL: "#9E9E9E",
}

# Reliance chart: one line per buyer category (export excluded).
RELIANCE_LABELS: dict[str, str] = {
    "public_service_supplier": "Public service suppliers",
    "universal_service_supplier": "Universal service suppliers (households, small business)",
    "distribution_network_losses": "Distribution grid losses",
    "direct_consumers": "Large direct consumers",
    "tso_transmission_loss_purchase": "Transmission grid losses (GSE)",
    "power_plants_own_use": "Power plants' own use",
}
RELIANCE_COLOURS: dict[str, str] = {
    **{label: GROUP_COLOURS[label] for label in list(RELIANCE_LABELS.values())[:5]},
    "Power plants' own use": "#B6E880",
}
UNRELIABLE_YEAR: int = 2023
UNRELIABLE_NOTE: str = "Apr–Jun 2023 buyer split unreliable"

# Agreed numbers for the self-check.
EXPECTED_ROWS: int = 638
MIRROR_TOLERANCE_GWH: float = 0.05
MIRROR_EXCEPTIONS: dict[tuple[int, int], float] = {(2024, 7): 0.695}
# ESCO 2024 annual report, % of the balancing pool. ESCO's "direct consumers" figure
# includes power plants' own use (5.02% + 0.37% = 5.39%), so the two are compared together.
ACCEPTANCE_2024_SHARES: dict[str, float] = {
    "universal_service_supplier": 17.33,
    "public_service_supplier": 49.13,
    "distribution_network_losses": 19.48,
    "direct_consumers+power_plants_own_use": 5.39,
    "tso_transmission_loss_purchase": 6.77,
}
SHARE_TOLERANCE_PP: float = 0.1
# Share of each buyer's purchases bought from the pool, %, for 2022 to 2026 (2026: Jan-Oct).
ACCEPTANCE_RELIANCE: dict[str, tuple[int, ...]] = {
    "public_service_supplier": (41, 33, 69, 69, 60),
    "universal_service_supplier": (2, 3, 16, 12, 20),
    "distribution_network_losses": (100, 100, 99, 92, 95),
    "direct_consumers": (22, 8, 7, 24, 15),
    "tso_transmission_loss_purchase": (100, 100, 97, 76, 97),
}

logger: logging.Logger = logging.getLogger(__name__)


class DemandDataError(ValueError):
    """Raised when the demand-by-category file is missing or fails validation."""


def read_demand_file(path: Path) -> pd.DataFrame:
    """Read and validate the buyer-side file.

    Args:
        path: Path to demand_by_category_monthly_clean.csv.

    Returns:
        Validated table with a month-start 'date' column added.

    Raises:
        DemandDataError: If the file is missing, unreadable or fails a check.
    """
    try:
        demand_df = pd.read_csv(path, encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise DemandDataError(f"file not found: {path.name}") from exc
    except (pd.errors.EmptyDataError, pd.errors.ParserError, UnicodeDecodeError) as exc:
        raise DemandDataError(f"file could not be read: {path.name}") from exc

    missing = [column for column in REQUIRED_COLUMNS if column not in demand_df.columns]
    if missing:
        raise DemandDataError(f"missing columns: {', '.join(missing)}")
    try:
        for column in ["year", "month", *VALUE_COLUMNS]:
            demand_df[column] = pd.to_numeric(demand_df[column], errors="raise")
    except (ValueError, TypeError) as exc:
        raise DemandDataError("non-numeric values in year, month or volume columns") from exc

    unknown = sorted(set(demand_df["buyer_category"]) - set(BUYER_CATEGORIES))
    if unknown:
        raise DemandDataError(f"unknown buyer categories: {', '.join(unknown)}")
    if demand_df.duplicated(["year", "month", "buyer_category"]).any():
        raise DemandDataError("duplicate month and category rows")

    demand_df["date"] = pd.to_datetime(
        {"year": demand_df["year"].astype(int), "month": demand_df["month"].astype(int), "day": 1}
    )
    month_index = pd.DatetimeIndex(sorted(demand_df["date"].unique()))
    expected_index = pd.date_range(FIRST_MONTH, month_index.max(), freq="MS")
    if len(month_index) < MIN_MONTHS or not month_index.equals(expected_index):
        raise DemandDataError(
            f"expected consecutive months from {FIRST_MONTH:%b %Y}, found "
            f"{len(month_index)} months with a gap or a different start"
        )
    expected_rows = len(month_index) * len(BUYER_CATEGORIES)
    if len(demand_df) != expected_rows:
        raise DemandDataError(f"expected {expected_rows} rows, found {len(demand_df)}")
    if (demand_df["balancing_gwh"] < 0).any():
        raise DemandDataError("negative balancing volumes")
    return demand_df.sort_values(["date", "buyer_category"]).reset_index(drop=True)


@st.cache_data
def load_demand_data(path_str: str, modified_ns: int = 0) -> pd.DataFrame:
    """Cached wrapper around read_demand_file.

    Args:
        path_str: Path to the demand file as a string (hashable for the cache).
        modified_ns: The file's modification time. Only part of the cache key, so a
            changed file is reloaded instead of being served from the cache.

    Returns:
        Validated buyer-side table.
    """
    return read_demand_file(Path(path_str))


def year_label(demand_df: pd.DataFrame, year: int) -> str:
    """Label a year, naming its months when the year is not complete.

    Args:
        demand_df: Buyer-side table containing the year.
        year: Calendar year.

    Returns:
        "2025" for a full year, "2026 (Jan–Oct)" for a partial one.
    """
    months = sorted(demand_df.loc[demand_df["year"] == year, "month"].astype(int).unique())
    if len(months) in (0, 12):
        return str(year)
    return f"{year} ({MONTH_ABBREVIATIONS[months[0] - 1]}–{MONTH_ABBREVIATIONS[months[-1] - 1]})"


def group_of(category: str) -> str:
    """Return the monthly-chart group for a buyer category.

    Args:
        category: buyer_category value.

    Returns:
        Legend label of the group the category is plotted in.
    """
    if category == UNASSIGNED:
        return UNASSIGNED_LABEL
    if category in OTHER_CATEGORIES:
        return OTHER_LABEL
    return CATEGORY_LABELS[category]


def build_monthly_buyers(demand_df: pd.DataFrame) -> pd.DataFrame:
    """Balancing GWh per month and buyer group, with each group's share of the month's pool.

    Only balancing_gwh is used. The unassigned row's non_balancing_gwh (negative by
    construction) is never plotted.

    Args:
        demand_df: Buyer-side table (one year or all years).

    Returns:
        Table with date, group, balancing_gwh and share_pct.
    """
    table = demand_df.assign(group=demand_df["buyer_category"].map(group_of))
    monthly = table.groupby(["date", "group"], as_index=False)["balancing_gwh"].sum()
    pool = monthly.groupby("date")["balancing_gwh"].transform("sum")
    monthly["share_pct"] = (monthly["balancing_gwh"] / pool * 100).where(pool > 0)
    return monthly


def build_reliance(demand_df: pd.DataFrame) -> pd.DataFrame:
    """Share of each buyer category's purchases bought from the pool, by year.

    A category-year whose rows are all flagged 'category_not_in_source_file' is left
    empty (NaN), so the chart shows a gap rather than a zero.

    Args:
        demand_df: Buyer-side table (all years).

    Returns:
        Table with year, label, share_pct and year_label, one row per category-year.
    """
    table = demand_df[demand_df["buyer_category"].isin(RELIANCE_LABELS)]
    grouped = table.groupby(["buyer_category", "year"]).agg(
        balancing_gwh=("balancing_gwh", "sum"),
        purchases_gwh=("purchases_gwh", "sum"),
        not_in_source=("data_quality_flag", lambda flags: (flags == "category_not_in_source_file").all()),
    ).reset_index()
    share = grouped["balancing_gwh"] / grouped["purchases_gwh"] * 100
    grouped["share_pct"] = share.where(~grouped["not_in_source"] & (grouped["purchases_gwh"] > 0))
    grouped["label"] = grouped["buyer_category"].map(RELIANCE_LABELS)
    grouped["year_label"] = [year_label(demand_df, int(year)) for year in grouped["year"]]
    return grouped


def build_buyers_chart(monthly: pd.DataFrame) -> go.Figure:
    """Stacked monthly bars of balancing purchases by buyer group.

    Args:
        monthly: Output of build_monthly_buyers.

    Returns:
        Plotly figure.
    """
    figure = go.Figure()
    for group in GROUP_ORDER:
        rows = monthly[monthly["group"] == group]
        if group == UNASSIGNED_LABEL:
            rows = rows[rows["balancing_gwh"] > 0]  # only Apr-Jun 2023; nothing to draw elsewhere
        if rows.empty:
            continue
        marker: dict[str, object] = {"color": GROUP_COLOURS[group]}
        if group == UNASSIGNED_LABEL:
            marker["pattern"] = {"shape": "/", "fgcolor": "#5A5A5A", "solidity": 0.4}
        figure.add_trace(
            go.Bar(
                x=rows["date"],
                y=rows["balancing_gwh"],
                name=group,
                marker=marker,
                offsetgroup="buyers",
                customdata=rows[["share_pct"]].to_numpy(),
                hovertemplate=(
                    f"{group}<br>%{{x|%b %Y}}: %{{y:,.1f}} GWh"
                    "<br>Share of the month's pool: %{customdata[0]:.1f}%<extra></extra>"
                ),
            )
        )
    figure.update_layout(
        title="Who Buys from the Balancing Pool, GWh",
        barmode="stack",
        bargap=0.15,
        hovermode="closest",
        legend={"title": {"text": "Buyer category"}},
    )
    figure.update_yaxes(title_text="GWh", rangemode="tozero")
    figure.update_xaxes(title_text="Month")
    return figure


def build_reliance_chart(reliance: pd.DataFrame) -> go.Figure:
    """One line per buyer category: share of its purchases bought from the pool, by year.

    The 2023 point is drawn hollow because the Apr-Jun 2023 buyer split is unreliable.

    Args:
        reliance: Output of build_reliance.

    Returns:
        Plotly figure.
    """
    year_order = list(dict.fromkeys(reliance.sort_values("year")["year_label"]))
    figure = go.Figure()
    for label in RELIANCE_LABELS.values():
        rows = reliance[reliance["label"] == label].sort_values("year")
        hollow = rows["year"] == UNRELIABLE_YEAR
        notes = [UNRELIABLE_NOTE if flag else "" for flag in hollow]
        colour = RELIANCE_COLOURS[label]
        figure.add_trace(
            go.Scatter(
                x=rows["year_label"],
                y=rows["share_pct"],
                mode="lines+markers",
                name=label,
                connectgaps=False,
                line={"color": colour, "width": 2},
                marker={
                    "size": 9,
                    "color": colour,  # open symbols draw only the outline, in this colour
                    "line": {"color": colour, "width": 2},
                    "symbol": ["circle-open" if flag else "circle" for flag in hollow],
                },
                customdata=[[note] for note in notes],
                hovertemplate=(
                    f"{label}<br>%{{x}}: %{{y:.0f}}% from the pool"
                    "<br>%{customdata[0]}<extra></extra>"
                ),
            )
        )
    figure.update_layout(
        title="How Much Each Buyer Relies on the Pool, % of Its Purchases",
        hovermode="closest",
        legend={"title": {"text": "Buyer category"}},
    )
    figure.update_xaxes(type="category", categoryorder="array", categoryarray=year_order, title_text="Year")
    figure.update_yaxes(title_text="% of purchases from the pool", ticksuffix="%", range=[0, 105])
    return figure


def render_data_notes() -> None:
    """Render the buyer-side data notes in a collapsed expander."""
    with st.expander("Data notes (buyer side)"):
        st.markdown(
            """
- **(a) Apr–Jun 2023.** The buyer file shows more direct-contract purchases than sellers
  report selling; the difference is shown as "not assigned". ESCO's monthly settlement
  bulletins match the seller figures, so the seller side is the reference.
- **(b) July 2024.** ESCO's seller total leaves out a 0.694 GWh dispatcher line that its
  official bulletin includes; the buyer side is shown as published.
- **(c)** Free suppliers and dispatcher losses are not reported in ESCO's files before 2024.
- **(d)** 2026 = January–October.
- **(e) Units.** ESCO's PDFs say kWh; values are read as GWh (million kWh).
- **(f) Source.** ESCO, "Electricity received and purchased by qualified enterprises", 2022–2026.
"""
        )


def render_demand_by_category_section() -> None:
    """Render the 'Who buys from the balancing pool' section.

    Follows the seller section's year selector for the monthly chart; the reliance
    chart always shows every year. On any data problem it shows a plain error and
    returns, so the rest of the page still renders.
    """
    st.subheader("Who buys from the balancing pool")

    try:
        demand_df = load_demand_data(str(DEMAND_FILE), DEMAND_FILE.stat().st_mtime_ns)
    except OSError as exc:
        logger.error("Demand by category file not found: %s", exc)
        st.error(f"Buyer-side data could not be loaded: data file not found ({DEMAND_FILE.name}).")
        return
    except DemandDataError as exc:
        logger.error("Demand by category could not be loaded: %s", exc)
        st.error(f"Buyer-side data could not be loaded: {exc}.")
        return
    except Exception:  # UI boundary: a failure here must never take the page down
        logger.exception("Unexpected error loading demand by category")
        st.error("Buyer-side data could not be loaded because of an unexpected error.")
        return

    st.write(
        "ESCO sells balancing electricity from one pool at one monthly price. "
        "These charts show who buys it and how much each buyer depends on it."
    )

    selected = st.session_state.get(SELLER_YEAR_KEY, "All")
    view_df = demand_df if selected == "All" else demand_df[demand_df["year"] == selected]
    if view_df.empty:
        view_df = demand_df
    period = "all years" if selected == "All" else year_label(demand_df, int(selected))
    st.caption(f"Period: {period} (follows the year selector above). Unit: GWh.")

    st.plotly_chart(build_buyers_chart(build_monthly_buyers(view_df)), width="stretch")

    st.plotly_chart(build_reliance_chart(build_reliance(demand_df)), width="stretch")
    st.caption(
        "Public and universal service suppliers bought a larger share of their electricity "
        "from the pool from 2024. All years shown. Hollow 2023 points: the Apr–Jun 2023 buyer "
        "split is unreliable (note a)."
    )

    render_data_notes()


def run_acceptance_check(path: Path = DEMAND_FILE, supply_path: Path = SUPPLY_FILE) -> bool:
    """Run the agreed self-checks and log each result.

    Args:
        path: Path to the demand file.
        supply_path: Path to the seller-side file (the pool reference).

    Returns:
        True if every check passes, False otherwise.
    """
    try:
        demand_df = read_demand_file(path)
        supply_df = read_supply_file(supply_path)
    except (DemandDataError, SupplyDataError) as exc:
        logger.error("Validation failed: %s", exc)
        return False
    failures = 0

    def report(name: str, expected: object, actual: object, ok: bool) -> None:
        nonlocal failures
        failures += 0 if ok else 1
        logger.log(logging.INFO if ok else logging.ERROR, "%s: expected %s | actual %s | %s",
                   name, expected, actual, "OK" if ok else "MISMATCH")

    # 1. Row count
    report("1. rows", EXPECTED_ROWS, len(demand_df), len(demand_df) == EXPECTED_ROWS)

    # 2. Buyer pool (incl. unassigned) vs seller pool, every month
    buyer_pool = demand_df.groupby(["year", "month"])["balancing_gwh"].sum()
    seller_pool = supply_df.groupby(["year", "month"])["balancing_gwh"].sum()
    gaps = (buyer_pool - seller_pool.reindex(buyer_pool.index)).round(3)
    unexpected = {
        key: value for key, value in gaps.items()
        if abs(value - MIRROR_EXCEPTIONS.get(key, 0.0)) > MIRROR_TOLERANCE_GWH
    }
    report("2. months where buyer pool != seller pool (beyond documented Jul 2024 +0.695)",
           0, len(unexpected), not unexpected)

    # 3. 2024 shares of the pool vs ESCO's 2024 annual report
    pool_2024 = demand_df[demand_df["year"] == 2024].groupby("buyer_category")["balancing_gwh"].sum()
    shares = pool_2024 / pool_2024.sum() * 100
    for key, expected in ACCEPTANCE_2024_SHARES.items():
        actual = round(float(sum(shares[part] for part in key.split("+"))), 2)
        report(f"3. 2024 share of pool, {key}, %", expected, actual,
               abs(actual - expected) <= SHARE_TOLERANCE_PP)

    # 4. Reliance chart values
    reliance = build_reliance(demand_df)
    for category, expected_values in ACCEPTANCE_RELIANCE.items():
        rows = reliance[reliance["buyer_category"] == category].sort_values("year")
        actual_values = tuple(int(round(value)) for value in rows["share_pct"])
        report(f"4. % from pool by year, {category}", expected_values, actual_values,
               actual_values == expected_values)

    # 5. No negative bar segments in the monthly chart
    monthly = build_monthly_buyers(demand_df)
    negatives = int((monthly["balancing_gwh"] < 0).sum())
    report("5. negative bar segments", 0, negatives, negatives == 0)

    logger.info("Self-check: %s", "ALL PASS" if failures == 0 else f"{failures} FAILED")
    return failures == 0


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    sys.exit(0 if run_acceptance_check() else 1)
