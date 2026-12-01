"""Extract monthly balancing-pool values from ESCO's settlement-indicator posts (Stage B).

Input:
    data/processed/esco/settlement_release_index.csv   (Stage A: one link per report month)
    data/processed/gnerc/balancing_tariff_sold_monthly_clean.csv  (final tariff, for the revision check)
Outputs:
    data/raw/esco/settlement_posts/YYYY-MM.html          (each post saved once, as downloaded)
    data/processed/esco/settlement_monthly_clean.csv     (one row per report month)

Each post states, for one month: the balancing volume bought (sold) through ESCO, its share
of total grid delivery, its cost, the weighted average balancing tariff as FIRST published
(Electricity Market Rules, Art. 14(3); a regulated settlement tariff, not a market price),
the deregulated plant price, and the seller shares (hydro, thermal, import, wind, solar).

Values are found by the fixed words ESCO writes around them. A value that cannot be found
is left empty and logged by month; it is never guessed or filled.

Usage:
    python scripts/extract_esco_settlement_values.py --max-posts 3   # quick test
    python scripts/extract_esco_settlement_values.py                 # all posts
    python scripts/extract_esco_settlement_values.py --from-cache    # re-parse saved posts only
"""

import argparse
import logging
import re
import time
from pathlib import Path

import pandas as pd
import requests
from bs4 import BeautifulSoup

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

REPO_ROOT: Path = Path(__file__).resolve().parents[1]
INDEX_PATH: Path = REPO_ROOT / "data" / "processed" / "esco" / "settlement_release_index.csv"
GNERC_PATH: Path = REPO_ROOT / "data" / "processed" / "gnerc" / "balancing_tariff_sold_monthly_clean.csv"
RAW_DIR: Path = REPO_ROOT / "data" / "raw" / "esco" / "settlement_posts"
OUT_PATH: Path = REPO_ROOT / "data" / "processed" / "esco" / "settlement_monthly_clean.csv"

REQUEST_PAUSE_SECONDS: float = 1.5
REQUEST_TIMEOUT_SECONDS: int = 30
USER_AGENT: str = "georgia-power-flow-monitor (github.com/SabakPower; research use)"

NUMBER = r"(\d[\d\s\u00a0,]*(?:\.\d+)?)"  # digits; spaces or commas as thousands separators
BODY_ANCHOR: str = "რაოდენობამ"  # first sentence of every settlement post
BODY_WINDOW_BEFORE: int = 300
BODY_WINDOW_AFTER: int = 3000
SHARES_ANCHOR: str = "მთლიან მოცულობაში"  # "...in the total volume of balancing electricity..."
SHARES_END_MARKERS: tuple[str, ...] = ("ესკო-დან", "მყიდველ", "პირდაპირი მომხმარებლების")
SHARES_WINDOW: int = 400

FIELD_PATTERNS: dict[str, re.Pattern[str]] = {
    "balancing_volume_kwh": re.compile(r"რაოდენობამ\W*" + NUMBER + r"\s*კვტ"),
    "share_of_grid_delivery_pct": re.compile(r"მიწოდების\s*" + NUMBER + r"\s*%"),
    "balancing_cost_gel": re.compile(r"ღირებულებამ\W*" + NUMBER + r"\s*ლარ"),
    "tariff_first_published_tetri_per_kwh": re.compile(r"კილოვატ\s*საათზე\W*" + NUMBER + r"\s*თეთრ"),
    "deregulated_price_tetri_per_kwh": re.compile(r"დერეგულირებული[^0-9]{0,150}?" + NUMBER + r"\s*თეთრ"),
    "guaranteed_capacity_cost_gel": re.compile(r"გარანტირებული\s*სიმძლავრის\s*მთლიანი\s*ღირებულება[^0-9]{0,20}" + NUMBER + r"\s*ლარ"),
}
# Seller shares: word stem, then the first percentage after it (wording changed over the years,
# e.g. "თბოსადგურის" in 2016, "თბოელექტროსადგურების" in 2026).
SHARE_STEMS: dict[str, str] = {
    "share_hydro_pct": "ჰიდრო",
    "share_thermal_pct": "თბო",
    "share_import_pct": "იმპორტ",
    "share_wind_pct": "ქარის",
    "share_solar_pct": "მზის",
}
SHARE_COLUMNS: list[str] = list(SHARE_STEMS)
SHARES_SUM_TOLERANCE_PCT: float = 1.0
REVISION_FLAG_TETRI: float = 0.001
COST_RATIO_FLAG_PCT: float = 1.0  # cost / volume should be within 1% of the tariff


# Fields holding large totals (kWh, GEL): a comma is always a thousands separator there.
LARGE_FIELDS: frozenset[str] = frozenset(
    {"balancing_volume_kwh", "balancing_cost_gel", "guaranteed_capacity_cost_gel"}
)


def parse_number(raw: str, large: bool = False) -> float:
    """Convert '332 159 450.3', '328,710,480.3', '123 456 789,0' or '15,6159665' to a float.

    Spaces are always thousands separators. With a point present, commas are thousands
    separators. Without a point:
    - large totals (``large=True``): a comma followed by exactly three digits is a thousands
      separator; a final comma followed by any other number of digits is the decimal mark;
    - prices and shares: a single comma is the decimal mark.
    """
    cleaned = raw.replace("\u00a0", "").replace(" ", "").strip().rstrip(",")
    if "." in cleaned:
        return float(cleaned.replace(",", ""))
    if "," not in cleaned:
        return float(cleaned)
    head, _, tail = cleaned.rpartition(",")
    if large and len(tail) == 3:
        return float(cleaned.replace(",", ""))
    if not large and cleaned.count(",") > 1:
        return float(cleaned.replace(",", ""))
    return float(head.replace(",", "") + "." + tail)


def fetch_post(session: requests.Session, url: str, path: Path) -> str:
    """Download one post (one retry) and save it as raw HTML.

    Raises:
        requests.RequestException: If the post cannot be downloaded after one retry.
        OSError: If the HTML cannot be saved.
    """
    for attempt in (1, 2):
        try:
            response = session.get(url, timeout=REQUEST_TIMEOUT_SECONDS)
            response.raise_for_status()
            break
        except requests.RequestException as exc:
            if attempt == 2:
                logger.error("Failed twice: %s (%s)", url, exc)
                raise
            logger.warning("Failed (%s); retrying once: %s", exc, url)
            time.sleep(REQUEST_PAUSE_SECONDS * 2)
    response.encoding = response.encoding or "utf-8"
    html = response.text
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(html, encoding="utf-8")
    except OSError as exc:
        logger.error("Could not save %s: %s", path, exc)
        raise
    return html


def post_text(html: str) -> str:
    """Return the page text with whitespace collapsed to single spaces."""
    text = BeautifulSoup(html, "html.parser").get_text(" ")
    return re.sub(r"[ \t\r\n\u00a0]+", " ", text)


def extract_values(text: str) -> dict[str, float | None]:
    """Find every field in the body of one settlement post.

    Searches a window around the post's first sentence, so numbers from other parts of the
    page (menus, other news) are not picked up.
    """
    values: dict[str, float | None] = {name: None for name in [*FIELD_PATTERNS, *SHARE_COLUMNS]}
    start = text.find(BODY_ANCHOR)
    if start < 0:
        return values
    body = text[max(0, start - BODY_WINDOW_BEFORE): start + BODY_WINDOW_AFTER]

    for name, pattern in FIELD_PATTERNS.items():
        match = pattern.search(body)
        if match:
            values[name] = parse_number(match.group(1), large=name in LARGE_FIELDS)

    shares_start = body.find(SHARES_ANCHOR)
    if shares_start >= 0:
        shares = body[shares_start: shares_start + SHARES_WINDOW]
        ends = [shares.find(marker) for marker in SHARES_END_MARKERS if shares.find(marker) > 0]
        if ends:
            shares = shares[: min(ends)]
        for name, stem in SHARE_STEMS.items():
            match = re.search(re.escape(stem) + r"[^%]{0,80}?" + NUMBER + r"\s*%", shares)
            if match:
                values[name] = parse_number(match.group(1))
    return values


def load_index(path: Path) -> pd.DataFrame:
    """Read the Stage A index.

    Raises:
        FileNotFoundError: If the index does not exist (run Stage A first).
    """
    try:
        index = pd.read_csv(path, parse_dates=["report_month", "release_date"])
    except FileNotFoundError:
        logger.error("Index not found: %s (run extract_esco_settlement_release_index.py first)", path)
        raise
    return index.sort_values("report_month").reset_index(drop=True)


def load_gnerc_final(path: Path) -> pd.Series:
    """Read the GNERC final tariff series, indexed by month (empty if unavailable)."""
    try:
        gnerc = pd.read_csv(path, parse_dates=["month"])
    except FileNotFoundError:
        logger.warning("GNERC file not found, revision check skipped: %s", path)
        return pd.Series(dtype=float)
    return gnerc.set_index("month")["tariff_tetri_per_kwh"]


def fill_unmentioned_shares(df: pd.DataFrame) -> pd.DataFrame:
    """Set a seller share to 0 where ESCO did not mention the category and the others sum to 100.

    ESCO's posts list only the categories that sold balancing electricity that month. A share is
    set to 0 only when the shares that were found add up to 100 (within tolerance), which shows
    nothing is missing. Every filled value is logged; other gaps stay empty.
    """
    found_sum = df[SHARE_COLUMNS].sum(axis=1, min_count=1)
    complete = (found_sum - 100).abs() <= SHARES_SUM_TOLERANCE_PCT
    for column in SHARE_COLUMNS:
        to_fill = complete & df[column].isna()
        if to_fill.any():
            months = df.loc[to_fill, "report_month"].dt.strftime("%Y-%m").tolist()
            logger.info("%s not mentioned, set to 0 (other shares sum to 100) in %d month(s): %s",
                        column, len(months), months)
            df.loc[to_fill, column] = 0.0
    return df


def build_quality_flags(df: pd.DataFrame) -> pd.Series:
    """Label each month's known data problems; an empty string means no problem found.

    Values are kept exactly as ESCO published them. Flags let later steps decide what to use:
    - ``tariff_missing``: the post states no tariff (use the GNERC final value);
    - ``cost_volume_gap``: published cost / volume differs from the tariff by more than
      COST_RATIO_FLAG_PCT, so cost or volume is inconsistent in the source;
    - ``shares_incomplete``: seller shares do not sum to 100.
    """
    flags = pd.Series([[] for _ in range(len(df))], index=df.index)
    for mask, label in (
        (df["tariff_first_published_tetri_per_kwh"].isna(), "tariff_missing"),
        (df["cost_ratio_gap_pct"].abs() > COST_RATIO_FLAG_PCT, "cost_volume_gap"),
        ((df["shares_sum_pct"] - 100).abs() > SHARES_SUM_TOLERANCE_PCT, "shares_incomplete"),
    ):
        for idx in df.index[mask.fillna(False)]:
            flags[idx].append(label)
    flagged = flags.map(";".join)
    logger.info("Months with a quality flag: %d of %d", int((flagged != "").sum()), len(df))
    return flagged


def add_checks(df: pd.DataFrame, gnerc_final: pd.Series) -> pd.DataFrame:
    """Add derived check columns and log every problem found."""
    df = fill_unmentioned_shares(df)
    df["shares_sum_pct"] = df[SHARE_COLUMNS].sum(axis=1, min_count=1)
    df["cost_over_volume_tetri_per_kwh"] = df["balancing_cost_gel"] / df["balancing_volume_kwh"] * 100
    df["gnerc_final_tetri_per_kwh"] = df["report_month"].map(gnerc_final)
    df["revision_tetri_per_kwh"] = df["gnerc_final_tetri_per_kwh"] - df["tariff_first_published_tetri_per_kwh"]

    value_columns = [*FIELD_PATTERNS, *SHARE_COLUMNS]
    for column in value_columns:
        missing = df.loc[df[column].isna(), "report_month"].dt.strftime("%Y-%m").tolist()
        if missing:
            logger.warning("%s missing in %d month(s): %s", column, len(missing), missing)

    bad_sum = df[(df["shares_sum_pct"] - 100).abs() > SHARES_SUM_TOLERANCE_PCT]
    for _, row in bad_sum.iterrows():
        logger.warning("Shares sum to %.2f%% in %s", row["shares_sum_pct"], f"{row['report_month']:%Y-%m}")

    gap_pct = (df["cost_over_volume_tetri_per_kwh"] / df["tariff_first_published_tetri_per_kwh"] - 1) * 100
    df["cost_ratio_gap_pct"] = gap_pct
    for _, row in df[gap_pct.abs() > COST_RATIO_FLAG_PCT].iterrows():
        logger.warning(
            "Cost / volume %.4f differs from tariff %.4f by %+.1f%% in %s",
            row["cost_over_volume_tetri_per_kwh"],
            row["tariff_first_published_tetri_per_kwh"],
            row["cost_ratio_gap_pct"],
            f"{row['report_month']:%Y-%m}",
        )

    df["quality_flag"] = build_quality_flags(df)

    revised = df[df["revision_tetri_per_kwh"].abs() > REVISION_FLAG_TETRI]
    for _, row in revised.iterrows():
        logger.info(
            "Revised %s: first published %.7f, GNERC final %.6f (difference %+.4f)",
            f"{row['report_month']:%Y-%m}",
            row["tariff_first_published_tetri_per_kwh"],
            row["gnerc_final_tetri_per_kwh"],
            row["revision_tetri_per_kwh"],
        )
    logger.info(
        "Complete rows (all fields found): %d of %d",
        int(df[value_columns[:5]].notna().all(axis=1).sum()),
        len(df),
    )
    return df


def save(df: pd.DataFrame, path: Path) -> None:
    """Write the monthly table with ISO dates.

    Raises:
        OSError: If the file cannot be written.
    """
    out = df.copy()
    for column in ("report_month", "release_date"):
        out[column] = out[column].dt.strftime("%Y-%m-%d")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        out.to_csv(path, index=False, encoding="utf-8")
    except OSError as exc:
        logger.error("Could not write %s: %s", path, exc)
        raise
    logger.info("Saved %d months to %s", len(out), path)


def main() -> None:
    """Download (or re-read) every settlement post, extract its values and write the table."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--max-posts", type=int, default=None)
    parser.add_argument("--from-cache", action="store_true",
                        help="parse saved posts only; make no web requests")
    args = parser.parse_args()

    index = load_index(INDEX_PATH)
    if args.max_posts:
        index = index.tail(args.max_posts)  # newest posts first in a quick test
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT

    rows: list[dict] = []
    for _, entry in index.iterrows():
        month_label = f"{entry['report_month']:%Y-%m}"
        path = RAW_DIR / f"{month_label}.html"
        if path.exists():
            html = path.read_text(encoding="utf-8")
        elif args.from_cache:
            logger.warning("%s not saved yet; skipped", month_label)
            continue
        else:
            html = fetch_post(session, entry["url"], path)
            time.sleep(REQUEST_PAUSE_SECONDS)

        values = extract_values(post_text(html))
        rows.append({"report_month": entry["report_month"], "release_date": entry["release_date"],
                     **values, "url": entry["url"]})

    df = pd.DataFrame(rows)
    if df.empty:
        logger.error("No posts processed")
        return
    df = add_checks(df, load_gnerc_final(GNERC_PATH))
    save(df, OUT_PATH)


if __name__ == "__main__":
    main()