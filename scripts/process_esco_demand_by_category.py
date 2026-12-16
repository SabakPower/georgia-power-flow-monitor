"""Process ESCO buyer-side PDFs ("electricity received and purchased by qualified enterprises").

Input : data/raw/esco/shesyidva_<year>_ESCO.pdf (2022-2026; 2026 is Jan-Oct)
        data/processed/esco/supply_by_category_monthly_clean.csv (seller side, the volume reference)
        data/processed/esco/esco_bulletin_checks.csv (ESCO's published monthly pool quantities, optional)
Output (data/processed/esco/):
        demand_by_category_monthly_clean.csv   buyer categories x month (+ unassigned row)
        demand_entities_monthly_clean.csv      named suppliers / distributors (repo only)
        pool_mirror_check_monthly.csv          seller vs buyer vs ESCO bulletin, per month (repo only)
        demand_validation_report.txt

Usage : python scripts/process_esco_demand_by_category.py
        (all paths default to the repository layout; see --help to override)

Rules (agreed after the April-June 2023 investigation):
  * Seller side is the reference for pool size: it ties to ESCO's official monthly
    balancing quantity in 20 of 22 months checked (see esco_bulletin_checks.csv).
  * Buyer categories are published as-is. Where the buyer-side balancing total is
    below the reference, the difference is shown in an explicit row
    'unassigned_to_buyer' so every column sums to the reference. Nothing is
    silently reallocated.
  * Units: PDFs say kWh; values are read as million kWh = GWh. The seller side confirms this
    (its monthly supply equals ESCO's balance delivery to network minus transit), and the
    buyer total mirrors the seller total (check V5).
"""
from __future__ import annotations

import argparse
import logging
import re
import sys
from pathlib import Path

import pandas as pd
import pdfplumber

MONTHS: dict[str, int] = {
    "იანვარი": 1, "თებერვალი": 2, "მარტი": 3, "აპრილი": 4, "მაისი": 5, "ივნისი": 6,
    "ივლისი": 7, "აგვისტო": 8, "სექტემბერი": 9, "ოქტომბერი": 10, "ნოემბერი": 11,
    "დეკემბერი": 12,
}
ANNUAL = 13
VALUE_COLS = ["total", "non_balancing", "balancing"]
TOL = 0.021  # rounding tolerance for sums of 3-decimal values

# Ordered: first prefix match wins. Longer / more specific prefixes first.
GROUP_PREFIXES: list[tuple[str, str]] = [
    ("სულ მოხმარებული, ექსპორტირებული", "total_with_transit"),
    ("სულ მოხმარებული და ექსპორტირებული", "total_consumed_exported"),
    ("სულ მოხმარებული ელექტროენერგია", "total_consumed"),
    ("უნივერსალური მომსახურების", "universal_service"),
    ("საჯარო მომსახურების", "public_service"),
    ("ეპ ჯორჯია თავისუფალი", "free_supplier"),
    ("თავისუფალი მიმწოდებელი", "free_supplier"),
    ("განაწილების ქსელში დანაკარგების", "distribution_losses"),
    ("პირდაპირი მომხმარებლები", "direct_consumers"),
    ("ელექტროსადგურების მოხმარება", "own_consumption"),
    ("ექსპორტი", "export"),
    ("სსე-ს შესყიდვა", "tso_loss_purchase"),
    ("დისპეტჩერიზაციის ლიცენზიატის", "dispatch_transit_loss"),
    ("სულ ტრანზიტი", "transit_total"),
    ("ელექტროენერგიის საბითუმო", "wholesale_memo"),
    ("აფხაზეთი", "abkhazia"),
]
CATEGORY_OF_GROUP: dict[str, str] = {
    "abkhazia": "abkhazia",
    "universal_service": "universal_service_supplier",
    "public_service": "public_service_supplier",
    "free_supplier": "free_supplier",
    "distribution_losses": "distribution_network_losses",
    "direct_consumers": "direct_consumers",
    "own_consumption": "power_plants_own_use",
    "export": "export",
    "tso_loss_purchase": "tso_transmission_loss_purchase",
    "dispatch_transit_loss": "dispatcher_transit_loss_purchase",
}
CONSUMED_GROUPS = ["abkhazia", "universal_service", "public_service", "free_supplier",
                   "distribution_losses", "direct_consumers", "own_consumption"]
# Categories that did not exist in the source file before 2024
NOT_IN_SOURCE_BEFORE_2024 = {"free_supplier", "dispatch_transit_loss"}
ENTITY_PATTERNS: list[tuple[str, str]] = [
    ("ეპ ჯორჯია მიწოდება", "EP Georgia Supply (JSC)"),
    ("თბილისის ელექტრომიმწოდებელი", "Tbilisi Electricity Supplier Company (LLC)"),
    ("ენერგო-პრო", "Energo-Pro Georgia (JSC)"),
    ("თელასი", "Telasi (JSC)"),
    ("თავისუფალი მიმწოდებელი", "Free Supplier (LLC)"),
    ("სითივოლტი", "CitiVolt (LLC)"),  # free supplier registered by ESCO on 28 Apr 2026
]
ENTITY_GROUPS = ["universal_service", "public_service", "distribution_losses", "free_supplier"]

BASE_DIR: Path = Path(__file__).resolve().parents[1]
DEFAULT_PDF_DIR: Path = BASE_DIR / "data" / "raw" / "esco"
DEFAULT_OUT_DIR: Path = BASE_DIR / "data" / "processed" / "esco"
DEFAULT_SUPPLY_CSV: Path = DEFAULT_OUT_DIR / "supply_by_category_monthly_clean.csv"
DEFAULT_BULLETINS: Path = DEFAULT_OUT_DIR / "esco_bulletin_checks.csv"
PDF_NAME: str = "shesyidva_{year}_ESCO.pdf"

logger: logging.Logger = logging.getLogger(__name__)

# Months where the buyer-side direct/balancing split disagrees with the seller side
# and with ESCO's official bulletin (which follows the seller side).
UNRECONCILED_MONTHS: set[tuple[int, int]] = {(2023, 4), (2023, 5), (2023, 6)}
# Documented one-off differences between buyer and seller totals
KNOWN_MIRROR_EXCEPTIONS: dict[tuple[int, int], str] = {
    (2022, 3): "total column only (0.038 GWh); ESCO footnote on Akhatani HPP, 21-31 March 2022",
    (2023, 4): "buyer-side direct exceeds seller-side direct; ESCO bulletin follows seller side",
    (2023, 5): "buyer-side direct exceeds seller-side direct; ESCO bulletin follows seller side",
    (2023, 6): "buyer-side direct exceeds seller-side direct; ESCO bulletin follows seller side",
    (2024, 7): "dispatcher line 0.694 GWh missing from seller grand total; ESCO bulletin includes it",
    (2026, 10): "buyer total 0.035 GWh below seller (balancing only); seller side ties to ESCO's "
                "published 310.2038 mln kWh; below the 0.05 GWh residual threshold",
}
# Seller grand total is short by this much (balancing) in July 2024 per the bulletin
SELLER_TOTAL_SHORT: dict[tuple[int, int], float] = {(2024, 7): 0.694}


def _clean(cell: str | None) -> str:
    """Collapse whitespace in a table cell."""
    return re.sub(r"\s+", " ", cell or "").strip()


def _num(cell: str | None) -> float:
    """Parse '1 401.895'-style numbers; blank -> NaN."""
    txt = _clean(cell).replace(" ", "")
    if not txt:
        return float("nan")
    try:
        return float(txt)
    except ValueError:
        raise ValueError(f"Unparseable numeric cell: {cell!r}")


def _group_key(label: str) -> str | None:
    """Return the group key for a label, or None."""
    for prefix, key in GROUP_PREFIXES:
        if label.startswith(prefix):
            return key
    return None


def parse_year(pdf_path: Path, year: int) -> pd.DataFrame:
    """Parse one buyer-side PDF into a long table (all pages stitched by row index)."""
    try:
        with pdfplumber.open(pdf_path) as pdf:
            tables = [page.extract_tables()[0] for page in pdf.pages]
    except Exception as exc:  # noqa: BLE001 - report any PDF failure with context
        raise RuntimeError(f"Failed to read {pdf_path}: {exc}") from exc

    base = tables[0]
    for i, t in enumerate(tables[1:], start=2):
        if len(t) != len(base):
            raise RuntimeError(f"{year} page {i}: row count differs from page 1")
        for k, (a, b) in enumerate(zip(base, t)):
            if (_clean(a[0]), _clean(a[1])) != (_clean(b[0]), _clean(b[1])):
                raise RuntimeError(f"{year} page {i}: label mismatch at row {k}")

    meta: list[dict] = []
    current: str | None = None
    for k, r in enumerate(base):
        c0, c1 = _clean(r[0]), _clean(r[1])
        if k < 2 or (not c0 and not c1):
            continue
        key: str | None = None
        if c0 and not c0.isdigit():
            key = _group_key(c0)
        elif not c0 and c1:
            key = _group_key(c1)
        elif c0.isdigit() and c1.startswith("აფხაზეთი"):
            key = "abkhazia"
        if key:
            kind, label = "group", (c0 or c1)
            current = None if key == "abkhazia" else key
        elif c0.isdigit():
            kind, label = "child", (c1 or c0)
        else:
            kind, label = "memo", (c1 or c0)
        meta.append({"row_idx": k, "kind": kind,
                     "group": key if kind == "group" else current, "label": label})

    records: list[dict] = []
    for t in tables:
        cols: list[tuple[int, int]] = []
        for c in range(2, len(t[0])):
            h = _clean(t[0][c])
            if not h:
                continue
            if h in MONTHS:
                cols.append((c, MONTHS[h]))
            elif h.startswith("სულ") and "წელი" in h:
                cols.append((c, ANNUAL))
            else:
                raise RuntimeError(f"{year}: unknown header {h!r}")
        for m in meta:
            row = t[m["row_idx"]]
            for c, mon in cols:
                try:
                    vals = [_num(row[c + j]) for j in range(3)]
                except ValueError:
                    if m["group"] != "wholesale_memo":  # merged cells only tolerated here
                        raise
                    vals = [float("nan")] * 3
                records.append({"year": year, "month": mon, **m,
                                "total": vals[0], "non_balancing": vals[1],
                                "balancing": vals[2]})
    return pd.DataFrame.from_records(records)


def _months_present(df: pd.DataFrame, year: int, include_annual: bool = True) -> list[int]:
    """Month columns present for a year (1-12; 13 = annual). 2026 is a partial year."""
    months = sorted(int(m) for m in df.loc[df.year == year, "month"].unique())
    return months if include_annual else [m for m in months if m <= 12]


def _grp(df: pd.DataFrame, y: int, m: int, g: str) -> pd.Series:
    """Value columns of a group row (zeros if the group is absent)."""
    x = df[(df.year == y) & (df.month == m) & (df.group == g) & (df.kind == "group")]
    if x.empty:
        return pd.Series({c: 0.0 for c in VALUE_COLS})
    return x.iloc[0][VALUE_COLS].astype(float).fillna(0.0)


def _export_leaves(df: pd.DataFrame, y: int, m: int) -> pd.DataFrame:
    """Leaf rows of the export block, in table order.

    Each destination has a sub-header ('ექსპორტი <country>') followed by its counterparty
    lines. Counterparty lines (3 dp) are used where present; a sub-header with no
    counterparty lines is itself the leaf (2026: 'export to Turkey' has no detail).
    """
    x = df[(df.year == y) & (df.month == m) & (df.group == "export") & (df.kind == "child")
           ].sort_values("row_idx")
    is_head = x.label.str.startswith("ექსპორტი")
    leaves: list[int] = []
    pending_head: int | None = None
    for idx, head in zip(x.index, is_head):
        if head:
            if pending_head is not None:
                leaves.append(pending_head)  # previous sub-header had no detail lines
            pending_head = idx
        else:
            pending_head = None
            leaves.append(idx)
    if pending_head is not None:
        leaves.append(pending_head)
    return x.loc[leaves]


def _export(df: pd.DataFrame, y: int, m: int) -> pd.Series:
    """Export from leaf rows (3 dp). The export group row is rounded to 1 dp."""
    return _export_leaves(df, y, m)[VALUE_COLS].sum(skipna=True)


def category_values(df: pd.DataFrame) -> pd.DataFrame:
    """One row per (year, month incl. 13, category) with published values."""
    out: list[dict] = []
    for (y, m), _ in df.groupby(["year", "month"]):
        for grp, cat in CATEGORY_OF_GROUP.items():
            present = grp == "export" or not df[(df.year == y) & (df.month == m)
                                                 & (df.group == grp) & (df.kind == "group")].empty
            vals = _export(df, y, m) if grp == "export" else _grp(df, y, m, grp)
            out.append({"year": y, "month": m, "group": grp, "buyer_category": cat,
                        "present": present, **{c: float(vals[c]) for c in VALUE_COLS}})
    return pd.DataFrame(out)


def validate(df: pd.DataFrame, cats: pd.DataFrame, seller: pd.DataFrame) -> tuple[list[str], list[str]]:
    """Run footing and mirror checks. Raises AssertionError on any undocumented failure."""
    report: list[str] = []
    notes: list[str] = []
    fails: list[str] = []
    years = sorted(df.year.unique())

    # V1 row footing (category group rows and children, months only)
    d = df[(df.month <= 12) & df.group.isin(list(CATEGORY_OF_GROUP) + ["transit_total"])
           & df.kind.isin(["group", "child"]) & ~((df.group == "export") & (df.kind == "group"))]
    d = d.dropna(subset=VALUE_COLS)
    gap = (d.total - d.non_balancing - d.balancing).abs()
    bad = d[gap > TOL]
    allowed = bad[(bad.year == 2024) & (bad.month == 7) & (bad.group == "dispatch_transit_loss")]
    n_unexpected = len(bad) - len(allowed)
    report.append(f"V1 total = direct + balancing, {len(d)} category rows: {n_unexpected} unexpected fail "
                  f"({len(allowed)} documented: July 2024 dispatcher line shows 0.694 balancing with blank total)")
    if n_unexpected:
        fails.append("V1 row footing")

    # V2 children -> group (incl. annual)
    n = bad2 = 0
    for (y, m, g), sub in df[df.group.isin(["universal_service", "public_service", "free_supplier",
                                            "distribution_losses", "direct_consumers", "transit_total"])
                             ].groupby(["year", "month", "group"]):
        grow, ch = sub[sub.kind == "group"], sub[sub.kind == "child"]
        if grow.empty or ch.empty:
            continue
        for c in VALUE_COLS:
            n += 1
            if abs(grow.iloc[0][c] - ch[c].sum(skipna=True)) > TOL:
                bad2 += 1
                fails.append(f"V2 {y}-{m} {g} {c}")
    for (y, m), sub in df[df.group == "export"].groupby(["year", "month"]):
        grow = sub[sub.kind == "group"].iloc[0]
        ch = _export_leaves(df, y, m)
        for c in VALUE_COLS:
            n += 1
            if abs(grow[c] - ch[c].sum(skipna=True)) > 0.051:  # group row is 1 dp
                bad2 += 1
                fails.append(f"V2 export {y}-{m} {c}")
    report.append(f"V2 children sum to group row, {n} comparisons: {bad2} fail")

    # V3 groups -> total consumed
    n = bad3 = 0
    for y in years:
        for m in _months_present(df, y):
            s = sum((_grp(df, y, m, g) for g in CONSUMED_GROUPS), start=pd.Series({c: 0.0 for c in VALUE_COLS}))
            t = _grp(df, y, m, "total_consumed")
            for c in VALUE_COLS:
                n += 1
                if abs(t[c] - s[c]) > TOL:
                    bad3 += 1
                    fails.append(f"V3 {y}-{m} {c}")
    report.append(f"V3 consumer groups sum to 'total consumed', {n} comparisons: {bad3} fail")

    # V4 months -> annual (category rows)
    n = bad4 = 0
    for (y, cat), sub in cats.groupby(["year", "buyer_category"]):
        mon = sub[sub.month <= 12][VALUE_COLS].sum()
        ann = sub[sub.month == ANNUAL][VALUE_COLS].iloc[0]
        for c in VALUE_COLS:
            n += 1
            if abs(mon[c] - ann[c]) > 0.05:
                bad4 += 1
                fails.append(f"V4 {y} {cat} {c}")
    report.append(f"V4 sum of 12 months = annual column, {n} comparisons: {bad4} fail")

    # V5 mirror against seller side
    n = 0
    mirror_hits: list[str] = []
    for y in years:
        for m in _months_present(df, y, include_annual=False):
            b = _grp(df, y, m, "total_consumed_exported") + _grp(df, y, m, "tso_loss_purchase") \
                + _grp(df, y, m, "dispatch_transit_loss")
            s = seller.loc[(y, m)]
            diff = (b - s)
            n += 1
            if (diff.abs() > TOL).any():
                if (y, m) in KNOWN_MIRROR_EXCEPTIONS:
                    mirror_hits.append(f"{y}-{m:02d}: " + ", ".join(f"{c} {diff[c]:+.3f}" for c in VALUE_COLS
                                                                    if abs(diff[c]) > TOL)
                                       + f"  [{KNOWN_MIRROR_EXCEPTIONS[(y, m)]}]")
                else:
                    fails.append(f"V5 {y}-{m} unexplained mirror gap {diff.round(3).to_dict()}")
    report.append(f"V5 buyer side (consumed+export+TSO+dispatcher) = seller grand total, {n} months: "
                  f"{len(mirror_hits)} documented exceptions, {sum(1 for f in fails if f.startswith('V5'))} unexplained")
    notes += mirror_hits

    if fails:
        raise AssertionError("Validation failed:\n  " + "\n  ".join(fails[:25]))
    return report, notes


def build_demand_table(cats: pd.DataFrame, seller: pd.DataFrame) -> pd.DataFrame:
    """Monthly category table with flags and an explicit 'unassigned_to_buyer' row."""
    m = cats[cats.month <= 12].copy()
    rows: list[dict] = []
    for (y, mon), sub in m.groupby(["year", "month"]):
        reference_bal = float(seller.loc[(y, mon), "balancing"]) + SELLER_TOTAL_SHORT.get((y, mon), 0.0)
        gap = reference_bal - float(sub.balancing.sum())
        gap = round(gap, 3) if abs(gap) > 0.05 else 0.0
        for _, r in sub.iterrows():
            flag = "ok"
            if not r.present and r.group in NOT_IN_SOURCE_BEFORE_2024 and y < 2024:
                flag = "category_not_in_source_file"
            elif (y, mon) in UNRECONCILED_MONTHS:
                flag = "buyer_split_unreconciled"
            elif abs(r.total - r.non_balancing - r.balancing) > TOL:
                flag = "published_row_does_not_foot"
            rows.append({"year": y, "month": mon, "buyer_category": r.buyer_category,
                         "purchases_gwh": r.total, "non_balancing_gwh": r.non_balancing,
                         "balancing_gwh": r.balancing, "data_quality_flag": flag})
        rows.append({"year": y, "month": mon, "buyer_category": "unassigned_to_buyer",
                     "purchases_gwh": 0.0, "non_balancing_gwh": -gap, "balancing_gwh": gap,
                     "data_quality_flag": "derived_residual" if gap else "ok"})
    out = pd.DataFrame(rows)
    out["period"] = pd.to_datetime(dict(year=out.year, month=out.month, day=1))
    cols = ["period", "year", "month", "buyer_category", "purchases_gwh", "non_balancing_gwh",
            "balancing_gwh", "data_quality_flag"]
    out = out[cols].sort_values(["period", "buyer_category"]).reset_index(drop=True)
    out[["purchases_gwh", "non_balancing_gwh", "balancing_gwh"]] = \
        out[["purchases_gwh", "non_balancing_gwh", "balancing_gwh"]].round(3)
    return out


def build_entities(df: pd.DataFrame) -> pd.DataFrame:
    """Named suppliers / distributors inside the four supplier-type categories."""
    x = df[(df.month <= 12) & (df.kind == "child") & df.group.isin(ENTITY_GROUPS)].copy()

    def en(label: str) -> str:
        for pat, name in ENTITY_PATTERNS:
            if pat in label:
                return name
        raise ValueError(f"Unmapped entity label: {label!r}")

    x["entity_en"] = x.label.map(en)
    x["buyer_category"] = x.group.map(CATEGORY_OF_GROUP)
    x["period"] = pd.to_datetime(dict(year=x.year, month=x.month, day=1))
    x["data_quality_flag"] = [("buyer_split_unreconciled" if (y, m) in UNRECONCILED_MONTHS else "ok")
                              for y, m in zip(x.year, x.month)]
    x = x.rename(columns={"label": "entity_ka", "total": "purchases_gwh",
                          "non_balancing": "non_balancing_gwh", "balancing": "balancing_gwh"})
    cols = ["period", "year", "month", "buyer_category", "entity_ka", "entity_en", "purchases_gwh",
            "non_balancing_gwh", "balancing_gwh", "data_quality_flag"]
    x = x[cols].sort_values(["period", "buyer_category", "entity_en"]).reset_index(drop=True)
    x[["purchases_gwh", "non_balancing_gwh", "balancing_gwh"]] = \
        x[["purchases_gwh", "non_balancing_gwh", "balancing_gwh"]].fillna(0.0).round(3)
    return x


def build_mirror(df: pd.DataFrame, seller: pd.DataFrame, bulletins: pd.DataFrame | None) -> pd.DataFrame:
    """Seller vs buyer vs ESCO bulletin, per month."""
    rows: list[dict] = []
    for y in sorted(df.year.unique()):
        for m in _months_present(df, y, include_annual=False):
            b = _grp(df, y, m, "total_consumed_exported") + _grp(df, y, m, "tso_loss_purchase") \
                + _grp(df, y, m, "dispatch_transit_loss")
            s = seller.loc[(y, m)]
            rows.append({"year": y, "month": m,
                         "seller_pool_gwh": s.balancing, "buyer_pool_gwh": b.balancing,
                         "seller_direct_gwh": s.non_balancing, "buyer_direct_gwh": b.non_balancing,
                         "seller_minus_buyer_pool_gwh": s.balancing - b.balancing,
                         "buyer_minus_seller_direct_gwh": b.non_balancing - s.non_balancing,
                         "note": KNOWN_MIRROR_EXCEPTIONS.get((y, m), "")})
    out = pd.DataFrame(rows)
    if bulletins is not None:
        bl = bulletins[["year", "month", "quantity_kwh"]].assign(
            official_bulletin_gwh=lambda t: t.quantity_kwh / 1e6).drop(columns="quantity_kwh")
        out = out.merge(bl, on=["year", "month"], how="left")
        out["seller_minus_official_gwh"] = out.seller_pool_gwh - out.official_bulletin_gwh
        out["buyer_minus_official_gwh"] = out.buyer_pool_gwh - out.official_bulletin_gwh
    out["period"] = pd.to_datetime(dict(year=out.year, month=out.month, day=1))
    num = [c for c in out.columns if c.endswith("_gwh")]
    out[num] = out[num].round(3)
    first = ["period", "year", "month"]
    return out[first + [c for c in out.columns if c not in first]]


def main(argv: list[str] | None = None) -> int:
    """Parse, validate and write the buyer-side CSVs."""
    ap = argparse.ArgumentParser(description="Process ESCO buyer-side PDFs.")
    ap.add_argument("--pdf-dir", type=Path, default=DEFAULT_PDF_DIR)
    ap.add_argument("--supply-csv", type=Path, default=DEFAULT_SUPPLY_CSV)
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    ap.add_argument("--bulletins", type=Path, default=DEFAULT_BULLETINS,
                    help="esco_bulletin_checks.csv; skipped with a warning if the file is missing")
    ap.add_argument("--years", type=int, nargs="+", default=[2022, 2023, 2024, 2025, 2026])
    args = ap.parse_args(argv)

    try:
        frames = []
        for year in args.years:
            pdf_path = args.pdf_dir / PDF_NAME.format(year=year)
            if not pdf_path.exists():
                raise FileNotFoundError(f"PDF not found: {pdf_path}")
            frames.append(parse_year(pdf_path, year))
            logger.info("Parsed %s", pdf_path.name)
        df = pd.concat(frames, ignore_index=True)
        supply = pd.read_csv(args.supply_csv)
        seller = supply.groupby(["year", "month"])[["supply_gwh", "non_balancing_gwh", "balancing_gwh"]].sum()
        seller.columns = ["total", "non_balancing", "balancing"]
        if args.bulletins.exists():
            bulletins = pd.read_csv(args.bulletins)
            logger.info("Read %s | rows: %d", args.bulletins.name, len(bulletins))
        else:
            bulletins = None
            logger.warning("No bulletin file at %s; mirror check written without official quantities",
                           args.bulletins)
        cats = category_values(df)
        report, notes = validate(df, cats, seller)
        demand = build_demand_table(cats, seller)
        entities = build_entities(df)
        mirror = build_mirror(df, seller, bulletins)
    except (RuntimeError, AssertionError, ValueError, FileNotFoundError, KeyError,
            pd.errors.ParserError) as exc:
        logger.error("%s", exc)
        return 1

    try:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        demand.to_csv(args.out_dir / "demand_by_category_monthly_clean.csv", index=False)
        entities.to_csv(args.out_dir / "demand_entities_monthly_clean.csv", index=False)
        mirror.to_csv(args.out_dir / "pool_mirror_check_monthly.csv", index=False)
        lines = ["ESCO demand-side processing - validation report", ""] + report
        lines += ["", "Documented exceptions (buyer vs seller totals):"] + [f"  {n}" for n in notes]
        lines += ["", f"Rows written: demand {len(demand)}, entities {len(entities)}, mirror {len(mirror)}"]
        (args.out_dir / "demand_validation_report.txt").write_text("\n".join(lines), encoding="utf-8")
    except OSError as exc:
        logger.error("Could not write outputs: %s", exc)
        return 1
    for line in lines:
        if line:
            logger.info("%s", line)
    return 0


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    sys.exit(main())
