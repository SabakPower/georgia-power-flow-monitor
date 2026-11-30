"""Build an index of ESCO's monthly settlement-indicator posts (Stage A of the settlement pipeline).

Source: ESCO news list, https://esco.ge/ka/chvens-shesakheb/esco-news?page=N (10 posts per page).
Each month ESCO posts "<YEAR> წლის <MONTH> თვის ანგარიშსწორების მაჩვენებლები" with the
balancing volume, cost, weighted average balancing tariff and seller shares for that month.

This script only reads the list pages. It saves every list page as raw HTML, keeps the
settlement posts, and writes one row per post: report month, release date, title, link.
The release dates are the publication-lag history used by the forecast's as-of rule.

Outputs:
    data/raw/esco/news_list_pages/page_NNN.html          (raw list pages, as downloaded)
    data/processed/esco/settlement_release_index.csv      (one row per settlement post)

Usage:
    python scripts/extract_esco_settlement_release_index.py --max-pages 2   # quick test
    python scripts/extract_esco_settlement_release_index.py                 # all pages
    python scripts/extract_esco_settlement_release_index.py --from-cache    # re-parse saved pages
"""

import argparse
import logging
import re
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urljoin

import pandas as pd
import requests
from bs4 import BeautifulSoup, Tag

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

REPO_ROOT: Path = Path(__file__).resolve().parents[1]
RAW_DIR: Path = REPO_ROOT / "data" / "raw" / "esco" / "news_list_pages"
OUT_PATH: Path = REPO_ROOT / "data" / "processed" / "esco" / "settlement_release_index.csv"

BASE_URL: str = "https://esco.ge"
LIST_URL: str = "https://esco.ge/ka/chvens-shesakheb/esco-news?page={page}"
POST_PATH_MARKER: str = "/chvens-shesakheb/esco-news/"
SETTLEMENT_TITLE_MARKER: str = "ანგარიშსწორების მაჩვენებლები"
DEFAULT_MAX_PAGES: int = 89
REQUEST_PAUSE_SECONDS: float = 1.5  # be polite to ESCO's server
REQUEST_TIMEOUT_SECONDS: int = 30
USER_AGENT: str = "georgia-power-flow-monitor (github.com/SabakPower; research use)"

DATE_PATTERN = re.compile(r"\b(\d{2})/(\d{2})/(\d{4})\b")  # list pages show DD/MM/YYYY
YEAR_PATTERN = re.compile(r"(\d{4})\s*წლის")
# Month names appear in the genitive ("აგვისტოს თვის"); match on the stem.
MONTH_STEMS: dict[str, int] = {
    "იანვ": 1, "თებერვ": 2, "მარტ": 3, "აპრილ": 4, "მაის": 5, "ივნის": 6,
    "ივლის": 7, "აგვისტ": 8, "სექტემბ": 9, "ოქტომბ": 10, "ნოემბ": 11, "დეკემბ": 12,
}


@dataclass(frozen=True)
class SettlementPost:
    """One settlement-indicator post found on a list page."""

    report_month: date
    release_date: date
    title: str
    url: str
    list_page: int


def fetch_list_page(session: requests.Session, page: int) -> str:
    """Download one news list page and save it under RAW_DIR.

    Args:
        session: Shared HTTP session.
        page: Page number (1 = newest posts).

    Returns:
        The page HTML.

    Raises:
        requests.RequestException: If the page cannot be downloaded after one retry.
        OSError: If the HTML cannot be saved.
    """
    url = LIST_URL.format(page=page)
    for attempt in (1, 2):
        try:
            response = session.get(url, timeout=REQUEST_TIMEOUT_SECONDS)
            response.raise_for_status()
            break
        except requests.RequestException as exc:
            if attempt == 2:
                logger.error("Page %d failed twice: %s", page, exc)
                raise
            logger.warning("Page %d failed (%s); retrying once", page, exc)
            time.sleep(REQUEST_PAUSE_SECONDS * 2)

    response.encoding = response.encoding or "utf-8"
    html = response.text
    try:
        RAW_DIR.mkdir(parents=True, exist_ok=True)
        (RAW_DIR / f"page_{page:03d}.html").write_text(html, encoding="utf-8")
    except OSError as exc:
        logger.error("Could not save page %d: %s", page, exc)
        raise
    return html


def read_cached_page(page: int) -> str | None:
    """Return a previously saved list page, or None if it was never saved."""
    path = RAW_DIR / f"page_{page:03d}.html"
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.error("Could not read cached page %s: %s", path, exc)
        raise


def parse_report_month(title: str) -> date | None:
    """Read the reported year and month from a title like '2026 წლის აგვისტოს თვის ...'."""
    year_match = YEAR_PATTERN.search(title)
    if not year_match:
        return None
    after_year = title[year_match.end():]
    for stem, month_number in MONTH_STEMS.items():
        if stem in after_year:
            return date(int(year_match.group(1)), month_number, 1)
    return None


def find_release_date(anchor: Tag) -> date | None:
    """Find the DD/MM/YYYY date printed in the same post card as the link.

    Walks up from the link through its parent elements and returns the first date
    found, stopping before the container grows to hold more than one post.
    """
    node: Tag | None = anchor
    for _ in range(6):
        if node is None:
            return None
        dates = DATE_PATTERN.findall(node.get_text(" ", strip=True))
        if len(dates) == 1:
            day, month, year = dates[0]
            return date(int(year), int(month), int(day))
        if len(dates) > 1:
            return None  # container spans several posts: ambiguous
        node = node.parent if isinstance(node.parent, Tag) else None
    return None


def parse_list_page(html: str, page: int) -> list[SettlementPost]:
    """Extract every settlement post from one list page.

    Args:
        html: List page HTML.
        page: Page number, recorded for traceability.

    Returns:
        Settlement posts found on the page (may be empty).
    """
    soup = BeautifulSoup(html, "html.parser")
    posts: dict[str, SettlementPost] = {}
    for anchor in soup.find_all("a", href=True):
        href = anchor["href"]
        if POST_PATH_MARKER not in href or "?page=" in href:
            continue
        url = urljoin(BASE_URL, href)
        title = anchor.get_text(" ", strip=True) or anchor.get("title", "").strip()
        if SETTLEMENT_TITLE_MARKER not in title or url in posts:
            continue

        report_month = parse_report_month(title)
        release_date = find_release_date(anchor)
        if report_month is None or release_date is None:
            logger.warning(
                "Page %d: could not read %s from '%s' (%s)",
                page,
                "report month" if report_month is None else "release date",
                title,
                url,
            )
            continue
        posts[url] = SettlementPost(report_month, release_date, title, url, page)
    return list(posts.values())


def build_index(posts: list[SettlementPost]) -> pd.DataFrame:
    """Turn the posts into a sorted table and log coverage checks.

    Args:
        posts: All settlement posts found.

    Returns:
        One row per post with the release lag in days after the reported month ends.
    """
    df = pd.DataFrame([p.__dict__ for p in posts])
    if df.empty:
        logger.error("No settlement posts found")
        return df

    df["report_month"] = pd.to_datetime(df["report_month"])
    df["release_date"] = pd.to_datetime(df["release_date"])
    month_end = df["report_month"] + pd.offsets.MonthEnd(0)
    df["release_lag_days"] = (df["release_date"] - month_end).dt.days
    df["release_day_of_month"] = df["release_date"].dt.day
    df = df.sort_values(["report_month", "release_date"]).reset_index(drop=True)

    duplicates = df[df["report_month"].duplicated(keep=False)]
    if not duplicates.empty:
        logger.warning(
            "Months with more than one post (corrections or reposts): %s",
            sorted(duplicates["report_month"].dt.strftime("%Y-%m").unique()),
        )
    full_range = pd.date_range(df["report_month"].min(), df["report_month"].max(), freq="MS")
    missing = full_range.difference(pd.DatetimeIndex(df["report_month"]))
    if len(missing):
        logger.warning("Months with no post found: %s", missing.strftime("%Y-%m").tolist())

    per_year = df.groupby(df["report_month"].dt.year).size()
    logger.info("Posts per report year: %s", per_year.to_dict())
    logger.info(
        "Release day of month: min %d, median %.0f, max %d",
        df["release_day_of_month"].min(),
        df["release_day_of_month"].median(),
        df["release_day_of_month"].max(),
    )
    return df


def save(df: pd.DataFrame, path: Path) -> None:
    """Write the index with ISO dates."""
    out = df.copy()
    for column in ("report_month", "release_date"):
        out[column] = out[column].dt.strftime("%Y-%m-%d")
    columns = ["report_month", "release_date", "release_lag_days", "release_day_of_month",
               "title", "url", "list_page"]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        out[columns].to_csv(path, index=False, encoding="utf-8")
    except OSError as exc:
        logger.error("Could not write %s: %s", path, exc)
        raise
    logger.info("Saved %d settlement posts to %s", len(out), path)


def main() -> None:
    """Crawl (or re-read) the list pages and write the settlement release index."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--max-pages", type=int, default=DEFAULT_MAX_PAGES)
    parser.add_argument("--from-cache", action="store_true",
                        help="parse saved pages only; make no web requests")
    args = parser.parse_args()

    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    posts: list[SettlementPost] = []

    for page in range(1, args.max_pages + 1):
        if args.from_cache:
            html = read_cached_page(page)
            if html is None:
                logger.warning("Page %d not in cache; stopping", page)
                break
        else:
            html = fetch_list_page(session, page)
            time.sleep(REQUEST_PAUSE_SECONDS)
        found = parse_list_page(html, page)
        posts.extend(found)
        logger.info("Page %d: %d settlement post(s)", page, len(found))

    index = build_index(posts)
    if not index.empty:
        save(index, OUT_PATH)


if __name__ == "__main__":
    main()