"""Electricity Balance: June 2026 vs. an average June (2022 to 2025).

Adds one fixed comparison to the Electricity Balance page. For each series it takes
June 2026 and subtracts the average of June 2022, 2023, 2024 and 2025 (GWh), from
ESCO's monthly electricity balance (data/processed/esco/electricity_balance_monthly_clean.csv).

Bars: exports and the three ESCO hydro categories. Consumption and imports are given
in a footer note; total hydro and total generation are computed and checked but not
drawn. The comparison does not depend on the page's year selector.

The same functions feed the PNG in the georgia-energy-analysis notebook, which loads
this module by path, so the dashboard and the PNG always show the same numbers,
labels and colours. Colours follow the Issue 03 brochure: green = trading (exports),
blue = Georgian power.

The module can also be run directly as a self-check against the agreed numbers:

    python dashboard/june_comparison.py
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

BASE_DIR: Path = Path(__file__).resolve().parents[1]
DATA_FILE: Path = BASE_DIR / "data" / "processed" / "esco" / "electricity_balance_monthly_clean.csv"

COMPARISON_MONTH: int = 6
TARGET_YEAR: int = 2026
BASELINE_YEARS: tuple[int, ...] = (2022, 2023, 2024, 2025)

RESERVOIR_LABEL: str = "Reservoir (regulatory) hydro"
# Balance column -> plain-English label. Bar order, top to bottom.
BAR_SERIES: dict[str, str] = {
    "export_mln_kwh": "Exports",
    "hydro_seasonal_mln_kwh": "Seasonal hydro",
    "hydro_small_mln_kwh": "Small hydro",
    "hydro_regulatory_mln_kwh": RESERVOIR_LABEL,
}
# Computed for the footer note and the self-check; not drawn as bars.
CONTEXT_SERIES: dict[str, str] = {
    "total_consumption_mln_kwh": "Consumption",
    "import_mln_kwh": "Imports",
    "hydro_mln_kwh": "Total hydro",
    "generation_mln_kwh": "Total generation",
}
REQUIRED_COLUMNS: list[str] = ["year", "month_number", *BAR_SERIES, *CONTEXT_SERIES]

# Axis labels: the reservoir label is split over two lines.
AXIS_LABEL_LINES: dict[str, tuple[str, ...]] = {RESERVOIR_LABEL: ("Reservoir hydro", "(regulatory)")}
# Bar positions, top to bottom: the extra step after Exports leaves a gap before the hydro bars.
BAR_POSITIONS: tuple[float, ...] = (0.0, 1.5, 2.5, 3.5)
BAR_HEIGHT: float = 0.7

# Brochure palette: teal green = exports (trading); blues = Georgian hydro.
SERIES_COLOURS: dict[str, str] = {
    "Exports": "#13A085",
    "Seasonal hydro": "#2E6FD8",
    "Small hydro": "#2E6FD8",
    RESERVOIR_LABEL: "#8FA8C8",
}
ZERO_LINE_COLOUR: str = "#444444"
CATEGORY_LABEL_COLOUR: str = "#444444"
# The x axis starts at this multiple of the largest bar (about -370 GWh). At about -320 the
# Exports value label runs into the Exports axis label, so the axis keeps this extra room.
AXIS_SPAN_FACTOR: float = 1.3

TITLE: str = "June 2026 vs. an average June (2022 to 2025)"
SUBTITLE: str = (
    "Exports fell by 285 GWh. With consumption little changed, hydro output fell by about the same "
    "amount, mostly at seasonal and small plants."
)
SOURCE_LINE: str = "Calculated from ESCO electricity balance data. geopowerflow.streamlit.app"
MINUS: str = "\u2212"  # typographic minus sign for labels

# Agreed values: label -> (baseline average, June 2026, change GWh, change %).
EXPECTED: dict[str, tuple[float, float, float, float]] = {
    "Exports": (321.6, 36.8, -284.7, -88.5),
    "Seasonal hydro": (514.3, 332.2, -182.1, -35.4),
    "Small hydro": (121.4, 80.8, -40.6, -33.4),
    RESERVOIR_LABEL: (781.8, 701.3, -80.5, -10.3),
}
EXPECTED_CONTEXT_CHANGE: dict[str, float] = {"Total hydro": -303.2, "Total generation": -303.0}
# Footer values, whole GWh.
EXPECTED_FOOTER_CHANGE: dict[str, int] = {"Consumption": -7, "Imports": 11}
TOLERANCE_GWH: float = 0.2
TOLERANCE_PCT: float = 0.1

logger: logging.Logger = logging.getLogger(__name__)


class JuneComparisonError(ValueError):
    """Raised when the balance file cannot support the June comparison."""


def read_balance_file(path: Path = DATA_FILE) -> pd.DataFrame:
    """Read the processed ESCO electricity balance and check the needed columns.

    Args:
        path: Processed balance CSV.

    Returns:
        The balance table.

    Raises:
        FileNotFoundError: If the file does not exist.
        JuneComparisonError: If the file cannot be parsed or lacks a needed column.
    """
    try:
        balance_df = pd.read_csv(path)
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Balance file not found: {path}") from exc
    except (pd.errors.EmptyDataError, pd.errors.ParserError, UnicodeDecodeError) as exc:
        raise JuneComparisonError(f"Could not read {path.name}: {exc}") from exc
    missing = [column for column in REQUIRED_COLUMNS if column not in balance_df.columns]
    if missing:
        raise JuneComparisonError(f"{path.name} is missing columns: {', '.join(missing)}")
    return balance_df


def build_june_comparison(
    balance_df: pd.DataFrame,
    target_year: int = TARGET_YEAR,
    baseline_years: tuple[int, ...] = BASELINE_YEARS,
    month: int = COMPARISON_MONTH,
) -> pd.DataFrame:
    """Compare one month of the target year with the average of the same month in baseline years.

    Args:
        balance_df: Balance table with year, month_number and the series columns.
        target_year: Year compared (June 2026 by default).
        baseline_years: Years averaged for the baseline.
        month: Month number compared.

    Returns:
        One row per series with label, baseline_avg_gwh, target_gwh, change_gwh,
        change_pct and is_context (True for the series not drawn as bars).
        Bar series come first, in BAR_SERIES order.

    Raises:
        JuneComparisonError: If any needed year is missing, duplicated or has an empty value.
    """
    month_rows = balance_df[balance_df["month_number"] == month]
    needed_years = [*baseline_years, target_year]
    counts = month_rows["year"].value_counts()
    bad_years = [year for year in needed_years if counts.get(year, 0) != 1]
    if bad_years:
        raise JuneComparisonError(
            f"Expected exactly one row for month {month} in each of {needed_years}; problem years: {bad_years}"
        )
    by_year = month_rows.set_index("year")

    rows: list[dict[str, object]] = []
    for column, label, is_context in [
        *((column, label, False) for column, label in BAR_SERIES.items()),
        *((column, label, True) for column, label in CONTEXT_SERIES.items()),
    ]:
        values = pd.to_numeric(by_year.loc[needed_years, column], errors="coerce")
        if values.isna().any():
            raise JuneComparisonError(f"{column} has an empty or non-numeric value for month {month}")
        baseline_avg = float(values.loc[list(baseline_years)].mean())
        target = float(values.loc[target_year])
        change = target - baseline_avg
        rows.append(
            {
                "series": column,
                "label": label,
                "baseline_avg_gwh": baseline_avg,
                "target_gwh": target,
                "change_gwh": change,
                "change_pct": change / baseline_avg * 100 if baseline_avg else float("nan"),
                "is_context": is_context,
            }
        )
    return pd.DataFrame(rows)


def format_signed(value: float, decimals: int = 0, plus: bool = False) -> str:
    """Format a number with a typographic minus sign for negatives.

    Args:
        value: Number to format.
        decimals: Decimal places.
        plus: Also write "+" before positive numbers.
    """
    rounded = round(value, decimals)
    text = f"{abs(value):,.{decimals}f}"
    if rounded < 0:
        return f"{MINUS}{text}"
    return f"+{text}" if plus and rounded > 0 else text


def format_change_label(change_gwh: float, change_pct: float) -> str:
    """Bar label such as "−182 GWh (−35%)"."""
    return f"{format_signed(change_gwh)} GWh ({format_signed(change_pct)}%)"


def footer_changes(comparison: pd.DataFrame) -> dict[str, int]:
    """Consumption and imports changes, rounded to whole GWh."""
    changes = comparison.set_index("label")["change_gwh"]
    return {label: int(round(float(changes[label]))) for label in EXPECTED_FOOTER_CHANGE}


def format_footer_note(comparison: pd.DataFrame) -> str:
    """Footer sentence with the consumption and imports changes (whole GWh)."""
    changes = footer_changes(comparison)
    return (
        f"In the same comparison, consumption changed by {format_signed(changes['Consumption'], plus=True)} GWh "
        f"and imports by {format_signed(changes['Imports'], plus=True)} GWh."
    )


def axis_label(label: str, line_break: str) -> str:
    """Category label for the axis, split over lines where AXIS_LABEL_LINES says so."""
    return line_break.join(AXIS_LABEL_LINES.get(label, (label,)))


def axis_limit(comparison: pd.DataFrame) -> float:
    """Left end of the x axis (negative GWh), with room for the longest bar's label."""
    bars = comparison[~comparison["is_context"]]
    return -float(bars["change_gwh"].abs().max()) * AXIS_SPAN_FACTOR


def check_against_expected(comparison: pd.DataFrame) -> list[str]:
    """Compare the comparison table with the agreed values.

    Returns:
        One message per value outside tolerance; an empty list means everything matches.
    """
    failures: list[str] = []
    by_label = comparison.set_index("label")
    for label, (avg, target, change, pct) in EXPECTED.items():
        row = by_label.loc[label]
        checks = [
            ("average", row["baseline_avg_gwh"], avg, TOLERANCE_GWH),
            ("June 2026", row["target_gwh"], target, TOLERANCE_GWH),
            ("change GWh", row["change_gwh"], change, TOLERANCE_GWH),
            ("change %", row["change_pct"], pct, TOLERANCE_PCT),
        ]
        for name, actual, expected, tolerance in checks:
            if abs(float(actual) - expected) > tolerance:
                failures.append(f"{label} {name}: expected {expected}, got {float(actual):.2f}")
    for label, change in EXPECTED_CONTEXT_CHANGE.items():
        actual = float(by_label.loc[label, "change_gwh"])
        if abs(actual - change) > TOLERANCE_GWH:
            failures.append(f"{label} change GWh: expected {change}, got {actual:.2f}")
    for label, whole in footer_changes(comparison).items():
        if whole != EXPECTED_FOOTER_CHANGE[label]:
            failures.append(f"{label} change (whole GWh): expected {EXPECTED_FOOTER_CHANGE[label]}, got {whole}")
    return failures


def build_june_figure(comparison: pd.DataFrame) -> go.Figure:
    """Horizontal bar chart of the change per series, with value labels and a zero line.

    Args:
        comparison: Output of build_june_comparison.

    Returns:
        Plotly figure; bars top to bottom in BAR_SERIES order, with a gap after Exports.
    """
    bars = comparison[~comparison["is_context"]].reset_index(drop=True)
    labels = bars["label"].tolist()
    positions = list(BAR_POSITIONS[: len(labels)])
    figure = go.Figure(
        go.Bar(
            x=bars["change_gwh"],
            y=positions,
            orientation="h",
            width=BAR_HEIGHT,
            marker_color=[SERIES_COLOURS[label] for label in labels],
            text=[format_change_label(c, p) for c, p in zip(bars["change_gwh"], bars["change_pct"])],
            textposition="outside",
            textfont={"size": 13, "color": "#444444"},
            cliponaxis=False,
            customdata=list(zip(labels, bars["baseline_avg_gwh"], bars["target_gwh"], bars["change_pct"])),
            hovertemplate=(
                "<b>%{customdata[0]}</b><br>Average June 2022 to 2025: %{customdata[1]:,.1f} GWh"
                "<br>June 2026: %{customdata[2]:,.1f} GWh"
                "<br>Change: %{x:,.1f} GWh (%{customdata[3]:.1f}%)<extra></extra>"
            ),
        )
    )
    figure.update_layout(
        title={"text": TITLE, "subtitle": {"text": SUBTITLE.replace(". ", ".<br>", 1)}},
        xaxis_title="Change, GWh",
        showlegend=False,
        margin={"t": 100},
    )
    figure.update_xaxes(
        range=[axis_limit(comparison), 0],
        zeroline=True,
        zerolinecolor=ZERO_LINE_COLOUR,
        zerolinewidth=2,
    )
    figure.update_yaxes(
        tickvals=positions,
        ticktext=[axis_label(label, "<br>") for label in labels],
        tickfont={"size": 14, "color": CATEGORY_LABEL_COLOUR},
        range=[positions[-1] + 0.6, positions[0] - 0.6],  # reversed: first series on top
        showgrid=False,
        automargin=True,
    )
    return figure


def render_june_comparison_section(balance_df: pd.DataFrame | None = None) -> None:
    """Render the June comparison section on the Electricity Balance page.

    Args:
        balance_df: Balance table already loaded by the page. When None, the module
            reads DATA_FILE itself. Errors are shown in the section, not raised, so the
            rest of the page still renders.
    """
    st.markdown(f"#### {TITLE}")
    try:
        source_df = balance_df if balance_df is not None else read_balance_file()
        comparison = build_june_comparison(source_df)
    except (OSError, JuneComparisonError) as exc:
        logger.error("June comparison could not be built: %s", exc)
        st.error(f"June comparison could not be built: {exc}")
        return
    except Exception as exc:  # noqa: BLE001 - keep the rest of the page alive
        logger.exception("Unexpected error in the June comparison")
        st.error(f"June comparison could not be built: {exc}")
        return

    st.plotly_chart(build_june_figure(comparison), width="stretch")
    st.caption(f"{format_footer_note(comparison)} Fixed comparison: it does not follow the year selector.")
    st.caption(SOURCE_LINE)


def run_acceptance_check(path: Path = DATA_FILE) -> bool:
    """Build the comparison from the balance file and check it against the agreed values.

    Returns:
        True if every value is within tolerance.
    """
    comparison = build_june_comparison(read_balance_file(path))
    for row in comparison.itertuples():
        logger.info(
            "%-30s average %7.1f | June 2026 %7.1f | change %7.1f GWh (%6.1f%%)",
            row.label, row.baseline_avg_gwh, row.target_gwh, row.change_gwh, row.change_pct,
        )
    logger.info("Footer: %s", format_footer_note(comparison))
    failures = check_against_expected(comparison)
    for message in failures:
        logger.error("MISMATCH: %s", message)
    logger.info("Self-check: %s", "ALL PASS" if not failures else f"{len(failures)} FAILED")
    return not failures


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-7s | %(message)s")
    try:
        sys.exit(0 if run_acceptance_check() else 1)
    except (OSError, JuneComparisonError) as exc:
        logger.error("Self-check could not run: %s", exc)
        sys.exit(1)
