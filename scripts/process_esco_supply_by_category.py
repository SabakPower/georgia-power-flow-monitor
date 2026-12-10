"""Process ESCO yearly "imported and busbar-released electricity" PDFs.

Input : gayidva_<year>_ESCO.pdf (one per year, 2022-2026; 2026 is a partial year, Jan-Oct), each a table split over
        pages with three value columns per month: total sales, non-balancing
        (direct contract; from mid-2024 also exchange sales) and balancing.
Output: data/processed/esco/supply_by_category_monthly_clean.csv  (long format)
        data/processed/esco/supply_by_category_validation_report.txt

Units  : the PDFs label values "kWh"; magnitudes (e.g. 15,521 per year) only make
         sense as million kWh = GWh. Columns are named *_gwh on that assumption;
         confirm against the unit line of the source sheet.

Scope  : balancing / non-balancing VOLUMES by seller category. No prices.
         The 'imports' category includes the Russia->Abkhazia lines. In 2022-2025 these
         were direct contract only; in 2026 'Russia (ESCO for Abkhazia)' also shows
         small balancing volumes (2.1 GWh Jan, 12.7 GWh Feb). Exclude the Abkhazia
         lines for import-dependence work, and do not assume they are balancing-free.

Usage  : python scripts/process_esco_supply_by_category.py --pdf-dir <dir> --out-dir <dir>
"""
from __future__ import annotations

import argparse
import sys


import re
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import pdfplumber

MONTHS: dict[str, int] = {
    "იანვარი": 1, "თებერვალი": 2, "მარტი": 3, "აპრილი": 4, "მაისი": 5,
    "ივნისი": 6, "ივლისი": 7, "აგვისტო": 8, "სექტემბერი": 9,
    "ოქტომბერი": 10, "ნოემბერი": 11, "დეკემბერი": 12,
}
ANNUAL = 13  # pseudo-month used for the 'total year' column

# (prefix of col-0 label) -> group key. Order matters: first match wins.
GROUP_PREFIXES: list[tuple[str, str]] = [
    ("იმპორტი სულ", "import_total"),
    ("სულ თბოსადგურები", "thermal_total"),
    ("მ.შ. გარანტირებული", "thermal_guar_memo"),
    ("სულ ჰიდროელექტროსადგურები", "hydro_total"),
    ("წარმოების ლიცენზიატები", "hydro_fixed_tariff"),
    ("დერეგულირებული სადგურები (ზედა", "hydro_upper_limit"),
    ("დერეგულირებული სადგურები 13 - 40", "hydro_13_40mw"),
    ("დერეგულირებული სადგურები 13 მვტ-მდე", "hydro_under_13mw"),
    # 2026 labels: ESCO replaced the '13 - 40 MW' / 'up to 13 MW' groups
    ("ლიცენზიატი დერეგულირებული სადგურები", "hydro_13_40mw"),
    ("მცირე სიმძლავრის დერეგულირებული", "hydro_under_13mw"),
    ("გარანტირებული შესყიდვის", "hydro_guaranteed_purchase"),
    ("„მხარდაჭერის სქემით“", "support_scheme"),
    ("იმპორტი და სალტეზე გაცემული", "grand_total"),
    ("დისპეტჩერიზაციის ლიცენზიატის მიერ", "dispatch_transit_loss"),
    ("სულ ტრანზიტი", "transit_total"),
    ("იმპორტი, სალტ", "grand_total_with_transit"),
    ("მ.შ. ელექტროენერგიის საბითუმო", "wholesale_memo"),
    # 2026 footnote: July output of Chiora HPP without qualified-enterprise status
    ("ჭიორაჰესის, როგორც კვალიფიციური", "chiora_memo"),
]
# Groups that are subtotals of other groups or memo lines (never add to totals)
MEMO_GROUPS = {"thermal_guar_memo", "wholesale_memo", "chiora_memo"}
# Plant-level groups: rows between a group row and the next group row
TOP_LEVEL_SUPPLY = ["import_total", "thermal_total", "hydro_fixed_tariff",
                    "hydro_upper_limit", "hydro_13_40mw", "hydro_under_13mw",
                    "hydro_guaranteed_purchase", "support_scheme"]


def _clean(cell: str | None) -> str:
    """Collapse whitespace in a table cell."""
    return re.sub(r"\s+", " ", cell or "").strip()


def _num(cell: str | None) -> float:
    """Parse '1 401.895' style numbers; blank -> NaN."""
    txt = _clean(cell).replace(" ", "")
    if not txt:
        return float("nan")
    try:
        return float(txt)
    except ValueError:
        raise ValueError(f"Unparseable numeric cell: {cell!r}")


def _group_key(label: str) -> str | None:
    """Return the group key for a column-0 label, or None."""
    for prefix, key in GROUP_PREFIXES:
        if label.startswith(prefix):
            return key
    return None


@dataclass
class ParseResult:
    """Long-format data plus parse notes."""
    data: pd.DataFrame
    notes: list[str]


def parse_year(pdf_path: Path, year: int) -> ParseResult:
    """Parse one yearly ESCO PDF into a long DataFrame.

    Columns: year, month (1-12, 13=annual), row_idx, kind (group|plant|memo),
    group, label, total, non_balancing, balancing.
    """
    notes: list[str] = []
    try:
        with pdfplumber.open(pdf_path) as pdf:
            tables = [page.extract_tables()[0] for page in pdf.pages]
    except Exception as exc:  # noqa: BLE001 - surface any PDF failure with context
        raise RuntimeError(f"Failed to read {pdf_path}: {exc}") from exc

    base = tables[0]
    n_rows = len(base)
    for i, t in enumerate(tables[1:], start=2):
        if len(t) != n_rows:
            raise RuntimeError(f"{year} page {i}: {len(t)} rows vs {n_rows} on page 1")
        for k, (a, b) in enumerate(zip(base, t)):
            if (_clean(a[0]), _clean(a[1])) != (_clean(b[0]), _clean(b[1])):
                raise RuntimeError(f"{year} page {i}: label mismatch at row {k}")

    # Row classification from page-1 labels
    rows_meta: list[dict] = []
    current_group = None
    for k, r in enumerate(base):
        c0, c1 = _clean(r[0]), _clean(r[1])
        if k < 2 or (c0 == "№" and c1 == "დასახელება"):
            continue
        key = _group_key(c0) if c0 and not c0.isdigit() else None
        if key is None and not c0 and c1:
            key = _group_key(c1)  # e.g. wholesale-suppliers memo sits in column 1
        if key:
            if key != "thermal_guar_memo":
                # The thermal 'of which guaranteed purchase' memo sits *between*
                # thermal plants 4 and 5; plant 5 still belongs to thermal_total.
                current_group = key
            kind = "group"
            label = c0 or c1
        elif c0.isdigit() and c1:
            kind, label = "plant", c1
        elif not c0 and c1:
            kind, label = "memo", c1
        else:
            continue
        grp = key if (kind == "group" and key) else current_group
        rows_meta.append({"row_idx": k, "kind": kind, "group": grp,
                          "label": label})

    # Values
    records: list[dict] = []
    for t in tables:
        header = t[0]
        month_cols: list[tuple[int, int]] = []
        for c in range(2, len(header)):
            h = _clean(header[c])
            if not h:
                continue
            if h in MONTHS:
                month_cols.append((c, MONTHS[h]))
            elif h.startswith("სულ") and "წელი" in h:
                month_cols.append((c, ANNUAL))
            else:
                raise RuntimeError(f"{year}: unknown header {h!r}")
        for meta in rows_meta:
            row = t[meta["row_idx"]]
            for col, mon in month_cols:
                try:
                    vals = [_num(row[col + j]) if col + j < len(row) else float("nan")
                            for j in range(3)]
                except ValueError:
                    # Only tolerated in the wholesale-suppliers memo block, where the
                    # PDF has merged cells ('0.000 0.000'); anywhere else it is fatal.
                    if meta["group"] != "wholesale_memo":
                        raise
                    vals = [float("nan")] * 3
                    notes.append(f"{year} row {meta['row_idx']} ({meta['label'][:30]}) "
                                 f"month {mon}: merged cell, set to NaN")
                records.append({"year": year, "month": mon, **meta,
                                "total": vals[0], "non_balancing": vals[1],
                                "balancing": vals[2]})
    df = pd.DataFrame.from_records(records)

    # Page-1 headers tell us the column semantics; record them
    notes.append(f"{year}: {len(rows_meta)} rows, "
                 f"{df['month'].nunique()} month columns incl. annual")
    return ParseResult(df, notes)


def parse_all(pdf_dir: Path, years: list[int]) -> ParseResult:
    """Parse several years and concatenate."""
    frames, notes = [], []
    for y in years:
        res = parse_year(pdf_dir / f"gayidva_{y}_ESCO.pdf", y)
        frames.append(res.data)
        notes += res.notes
    return ParseResult(pd.concat(frames, ignore_index=True), notes)


# --------------------------------------------------------------------------- #
# Category table
# --------------------------------------------------------------------------- #
VALUE_COLS = ["total", "non_balancing", "balancing"]
TOL = 0.021  # rounding tolerance for sums of 3-decimal values
HYDRO_GROUPS = ["hydro_fixed_tariff", "hydro_upper_limit", "hydro_13_40mw",
                "hydro_under_13mw", "hydro_guaranteed_purchase", "support_scheme"]
CATEGORY_OF_GROUP = {
    "import_total": "imports",
    "hydro_guaranteed_purchase": "hydro_guaranteed_purchase",
    "hydro_under_13mw": "hydro_deregulated_under_13mw",
    "hydro_13_40mw": "hydro_deregulated_13_40mw",
    "hydro_upper_limit": "hydro_deregulated_upper_limit",
    "hydro_fixed_tariff": "hydro_fixed_tariff",
    "support_scheme": "support_scheme",
}
# Rows exempt from row-level footing: one-decimal memo row; 2024 transit-loss line
FOOTING_EXEMPT_GROUPS = {"thermal_guar_memo", "dispatch_transit_loss", "grand_total_with_transit"}
# Notes written into the validation report (facts about the source, not parse results)
SOURCE_NOTES: list[str] = [
    "2026 is a partial year (Jan-Oct, ten months); the annual column is Jan-Oct.",
    "2026 category definitions changed. ESCO replaced the '13 - 40 MW' and 'up to 13 MW' "
    "hydro groups with 'licensee deregulated stations' and 'small-capacity deregulated "
    "stations'. Mapped to hydro_deregulated_13_40mw and hydro_deregulated_under_13mw.",
    "Three Energo-Pro plants (Shaori, Gumati, Rioni) moved from the 'upper limit' group to "
    "'licensee deregulated' in 2026, so hydro_deregulated_upper_limit and "
    "hydro_deregulated_13_40mw are NOT comparable across 2025/2026 on their own; the sum "
    "of the three deregulated categories is. Balancing volumes there are ~0 in most "
    "months but not in summer (July 2026: 22.9 + 14.7 + 22.7, about 60.4 GWh unrounded), so pool shares "
    "by these three categories must be compared only as their sum across 2025/2026.",
    "2026 support scheme: the group row includes 0.067 GWh (July) from a Chiora HPP "
    "footnote line that is not itemised among the plants.",
    "2026 import supplier detail leaves unitemised balancing volume of 1.520 GWh (Feb), "
    "0.910 GWh (Mar) and 8.786 GWh (Apr). Import totals foot to the grand total.",
    "Turkey (ESCO) appears as an import supplier from 2026.",
]


# (year, month, group) cells where ESCO's own source breaks V1. Memo block only: in
# Aug 2026 (and the annual column) the wholesale-suppliers 'balancing' cells hold
# September totals (66.484 = 61.299 + 5.185) although total == direct. Not in any
# category; reported as a warning, never silently dropped.
KNOWN_SOURCE_DEFECTS: set[tuple[int, int, str]] = {
    (2026, 8, "wholesale_memo"), (2026, 13, "wholesale_memo"),
}


def _months_present(df: pd.DataFrame, year: int) -> list[int]:
    """Month columns (1-12, plus 13 = annual) present in the parsed table for a year."""
    return sorted(int(m) for m in df.loc[df.year == year, "month"].unique())


def _group_row(df: pd.DataFrame, year: int, month: int, group: str) -> pd.Series:
    """Return the value columns of a group row (zeros if the group is absent that year)."""
    sub = df[(df.year == year) & (df.month == month) & (df.group == group) & (df.kind == "group")]
    if sub.empty:
        return pd.Series({c: 0.0 for c in VALUE_COLS})
    return sub.iloc[0][VALUE_COLS].astype(float).fillna(0.0)


def build_category_table(df: pd.DataFrame) -> pd.DataFrame:
    """Collapse the plant-level table to nine non-overlapping seller categories.

    Thermal is split into Gardabani TPP 2 (guaranteed purchase) and the rest.
    """
    out: list[dict] = []
    for (year, month), _ in df.groupby(["year", "month"]):
        cats: dict[str, pd.Series] = {
            cat: _group_row(df, year, month, grp) for grp, cat in CATEGORY_OF_GROUP.items()}
        thermal = _group_row(df, year, month, "thermal_total")
        g2 = df[(df.year == year) & (df.month == month) & (df.group == "thermal_total")
                & (df.kind == "plant") & df.label.str.contains("გარდაბნის თბოსადგური 2")]
        g2_vals = g2[VALUE_COLS].sum(skipna=True)
        cats["thermal_gardabani_2_guaranteed"] = g2_vals
        cats["thermal_other"] = thermal - g2_vals
        for cat, vals in cats.items():
            out.append({"year": year, "month": month, "category": cat,
                        "supply_gwh": vals["total"], "non_balancing_gwh": vals["non_balancing"],
                        "balancing_gwh": vals["balancing"]})
    return pd.DataFrame(out)


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
def validate(df: pd.DataFrame, cats: pd.DataFrame) -> tuple[list[str], list[str]]:
    """Run footing checks. Returns (report_lines, warnings); raises on any hard failure."""
    report: list[str] = []
    warns: list[str] = []
    failures: list[str] = []

    # V1 row footing
    d = df.dropna(subset=VALUE_COLS)
    d = d[~d.group.isin(FOOTING_EXEMPT_GROUPS)]
    is_known = pd.Series([(y, m, g) in KNOWN_SOURCE_DEFECTS
                          for y, m, g in zip(d.year, d.month, d.group)], index=d.index)
    gap = (d.total - d.non_balancing - d.balancing).abs()
    n_known = int(((gap > TOL) & is_known).sum())
    if n_known:
        warns.append(f"Source defect: {n_known} wholesale-suppliers memo cells (2026-08 and 2026 "
                     "annual) do not foot; 'balancing' cells hold September totals in ESCO's file. "
                     "Memo block only, not used in any category.")
    d, gap = d[~is_known], gap[~is_known]
    n_bad = int((gap > TOL).sum())
    report.append(f"V1 total = non_balancing + balancing, {len(d)} cells: {n_bad} fail")
    if n_bad:
        failures.append("V1 row footing")

    # V2 plants -> group rows
    n = bad = 0
    for (y, m, grp), sub in df.groupby(["year", "month", "group"]):
        if grp in ("import_total", "wholesale_memo", None) or grp in {"thermal_guar_memo"}:
            continue
        g = sub[sub.kind == "group"]
        p = sub[sub.kind == "plant"]
        if g.empty or p.empty:
            continue
        # 2026 footnote: Chiora HPP output without qualified status is counted in the
        # support-scheme group row but not itemised among its plants.
        extra = pd.Series({c: 0.0 for c in VALUE_COLS})
        if grp == "support_scheme":
            chi = df[(df.year == y) & (df.month == m) & (df.group == "chiora_memo")]
            if not chi.empty:
                extra = chi[VALUE_COLS].sum(skipna=True)
        for c in VALUE_COLS:
            n += 1
            if abs(g.iloc[0][c] - p[c].sum(skipna=True) - extra[c]) > TOL:
                bad += 1
                failures.append(f"V2 {y}-{m} {grp} {c}")
    report.append(f"V2 plant rows sum to group row, {n} comparisons: {bad} fail")

    # V2b import detail (Abkhazia line is a memo in 2022-Q1 2023, additive later)
    for y in sorted(df.year.unique()):
        for m in _months_present(df, y):
            sub = df[(df.year == y) & (df.month == m) & (df.group == "import_total")]
            tot = sub[sub.kind == "group"].iloc[0][VALUE_COLS].astype(float)
            pl = sub[sub.kind == "plant"][VALUE_COLS].sum(skipna=True)
            me = sub[sub.kind == "memo"][VALUE_COLS].sum(skipna=True)
            ok_plain = ((tot - pl).abs() <= TOL).all()
            ok_add = ((tot - pl - me).abs() <= TOL).all()
            if not (ok_plain or ok_add):
                miss = (tot - pl - me)
                worst = miss.abs().idxmax()
                note = "annual column mixes memo and additive Abkhazia lines" if (y, m) == (2023, 13) else ""
                warns.append(f"Import supplier detail does not foot: {y}-{m:02d} "
                             f"(largest gap {miss[worst]:+.3f} GWh in '{worst}', memo added) {note}".rstrip())
    report.append("V2b import supplier detail: see warnings (group-level import total is "
                  "validated by V3b)")

    # V3a hydro subtotal row (absent in 2025) and V3b grand total
    n = bad = 0
    for y in sorted(df.year.unique()):
        for m in _months_present(df, y):
            tot_row = df[(df.year == y) & (df.month == m) & (df.group == "hydro_total") & (df.kind == "group")]
            hyd = sum((_group_row(df, y, m, h) for h in HYDRO_GROUPS), start=pd.Series({c: 0.0 for c in VALUE_COLS}))
            if not tot_row.empty:
                for c in VALUE_COLS:
                    n += 1
                    if abs(tot_row.iloc[0][c] - hyd[c]) > TOL:
                        bad += 1
                        failures.append(f"V3a {y}-{m} {c}")
    report.append(f"V3a hydro subtotal row = sum of hydro groups, {n} comparisons: {bad} fail")

    n = bad = 0
    for y in sorted(df.year.unique()):
        for m in _months_present(df, y):
            gt = _group_row(df, y, m, "grand_total")
            s = _group_row(df, y, m, "import_total") + _group_row(df, y, m, "thermal_total")
            for h in HYDRO_GROUPS:
                s = s + _group_row(df, y, m, h)
            for c in VALUE_COLS:
                n += 1
                if abs(gt[c] - s[c]) > TOL:
                    bad += 1
                    failures.append(f"V3b {y}-{m} {c}")
    report.append(f"V3b grand total = imports + thermal + hydro groups, {n} comparisons: {bad} fail")

    # V4 months sum to annual column
    n = bad = 0
    for (y, grp, label), sub in df[df.kind == "group"].groupby(["year", "group", "label"]):
        if grp in FOOTING_EXEMPT_GROUPS or grp == "wholesale_memo":
            continue
        mon = sub[sub.month <= 12][VALUE_COLS].sum(skipna=True)
        ann = sub[sub.month == 13][VALUE_COLS].iloc[0]
        for c in VALUE_COLS:
            n += 1
            if abs(mon[c] - ann[c]) > 0.05:
                bad += 1
                failures.append(f"V4 {y} {grp} {c}")
    report.append(f"V4 sum of 12 months = annual column, {n} comparisons: {bad} fail")

    # V5 category table sums to the grand total
    n = bad = 0
    for (y, m), sub in cats.groupby(["year", "month"]):
        gt = _group_row(df, y, m, "grand_total")
        for col, c in (("supply_gwh", "total"), ("non_balancing_gwh", "non_balancing"),
                       ("balancing_gwh", "balancing")):
            n += 1
            if abs(sub[col].sum() - gt[c]) > TOL:
                bad += 1
                failures.append(f"V5 {y}-{m} {col}")
    report.append(f"V5 category table sums to grand total, {n} comparisons: {bad} fail")

    if failures:
        raise AssertionError("Validation failed:\n  " + "\n  ".join(failures[:25]))
    return report, warns


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    """Parse PDFs, validate, write the clean CSV and a validation report."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--pdf-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--years", type=int, nargs="+", default=[2022, 2023, 2024, 2025, 2026])
    args = ap.parse_args(argv)

    try:
        res = parse_all(args.pdf_dir, args.years)
        cats = build_category_table(res.data)
        report, warns = validate(res.data, cats)
    except (RuntimeError, AssertionError, ValueError, FileNotFoundError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    monthly = cats[cats.month <= 12].copy()
    monthly["period"] = pd.to_datetime(dict(year=monthly.year, month=monthly.month, day=1))
    monthly = monthly[["period", "year", "month", "category", "supply_gwh",
                       "non_balancing_gwh", "balancing_gwh"]].sort_values(["period", "category"])
    try:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        num_cols = ["supply_gwh", "non_balancing_gwh", "balancing_gwh"]
        monthly[num_cols] = monthly[num_cols].round(3)
        monthly.to_csv(args.out_dir / "supply_by_category_monthly_clean.csv", index=False)
        lines = ["ESCO supply by category - validation report", ""] + report
        lines += ["", "Parse notes:"] + [f"  {n}" for n in res.notes if "merged cell" not in n]
        merged = [n for n in res.notes if "merged cell" in n]
        lines += [f"  {len(merged)} merged cells in the wholesale-suppliers memo block set to NaN"]
        lines += ["", "Warnings:"] + [f"  {w}" for w in warns]
        lines += ["", "Source notes:"] + [f"  {n}" for n in SOURCE_NOTES]
        (args.out_dir / "supply_by_category_validation_report.txt").write_text("\n".join(lines), encoding="utf-8")
    except OSError as exc:
        print(f"ERROR writing outputs: {exc}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
