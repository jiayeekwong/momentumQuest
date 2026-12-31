import logging
import os
import random
import re
import time
from datetime import datetime, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from webdriver_manager.chrome import ChromeDriverManager

from django.utils import timezone

from scrape_jobs.pagination import (
    BLOCKED, FAILED, FETCH_BLOCKED, FETCH_FAILED, FETCH_OK,
    MAX_PAGES_REACHED, PAGINATION_EXHAUSTED, has_next_page, is_results_page,
)

logger = logging.getLogger(__name__)

# ============================================================
# Settings
# ============================================================

SOURCE_PORTAL = "JobStreet"
BASE_URL = "https://my.jobstreet.com"

JOBSTREET_ICT_URL = (
    "https://my.jobstreet.com/jobs-in-information-communication-technology/in-malaysia"
)

MAX_PAGES = 1
MAX_JOBS_PER_PAGE = 10

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

BOT_INDICATORS = ["access denied", "blocked", "captcha", "cloudflare", "just a moment"]


# ============================================================
# Helper functions
# ============================================================

def clean_text(value):
    if not value:
        return ""
    return " ".join(value.split())


def random_delay(min_seconds=2, max_seconds=5):
    time.sleep(random.uniform(min_seconds, max_seconds))


def build_page_url(base_url, page):
    """Append or replace the ?page= query parameter on the ICT category URL."""
    parsed = urlparse(base_url)
    params = parse_qs(parsed.query)
    params["page"] = [str(page)]
    new_query = urlencode(params, doseq=True)
    return urlunparse((
        parsed.scheme, parsed.netloc, parsed.path,
        parsed.params, new_query, parsed.fragment,
    ))


# salary_min and salary_max mean Ringgit per month. Pay quoted any other way is
# left to salary_text, which says it correctly, rather than stored as a number
# that reads as a monthly wage.
_FOREIGN_CURRENCY = re.compile(
    r"\b(?:usd|sgd|aud|nzd|hkd|cad|eur|gbp|chf|php|idr|inr|thb|cny|jpy|vnd|twd|krw)\b"
    r"|\b(?:us|s|a|hk|nz)\$|[€£¥₹]", re.IGNORECASE)
_NOT_MONTHLY = re.compile(
    r"(?:\bper|/)\s*(?:hour|hr|day|week|fortnight|year|yr|annum)\b"
    r"|\bp\.\s*[ah]\b|\bhourly\b|\bannually\b"
    r"|\b(?:annual|yearly|daily|weekly)\s+(?:salary|pay|wage|rate)", re.IGNORECASE)
# Grouped thousands first ("4,500.50", and "4.000" as some employers write it),
# then a plain number with an optional decimal part.
_SALARY_NUMBER = re.compile(
    r"(\d{1,3}(?:[.,]\d{3})+(?!\d)(?:\.\d{1,2}(?!\d))?|\d+(?:\.\d+)?)\s*(k\b)?",
    re.IGNORECASE)

# Numbers that are not pay: "13th month", "2 months bonus", "13% EPF".
_NOT_AN_AMOUNT = re.compile(
    r"\b\d{1,2}(?:st|nd|rd|th)\b|\b\d{1,2}[\s-]*months?\b|\b\d+(?:\.\d+)?\s*%",
    re.IGNORECASE)
_CEILING_ONLY = re.compile(r"\b(?:up\s*to|max(?:imum)?|sehingga|hingga)\b",
                           re.IGNORECASE)


def _salary_value(number):
    if re.match(r"\d{1,3}(?:[.,]\d{3})+(?!\d)", number):
        grouped = re.match(r"\d{1,3}(?:[.,]\d{3})+", number).group(0)
        return Decimal(re.sub(r"[.,]", "", grouped) + number[len(grouped):])
    return Decimal(number)


def parse_salary(salary_text):
    """(min, max) in Ringgit per month, or (None, None) when it is not that."""
    if (not salary_text or _FOREIGN_CURRENCY.search(salary_text)
            or _NOT_MONTHLY.search(salary_text)):
        return None, None
    found = _SALARY_NUMBER.findall(_NOT_AN_AMOUNT.sub(" ", salary_text))
    if not found:
        return None, None
    in_thousands = any(k for _number, k in found)
    values = []
    for number, k in found:
        value = _salary_value(number)
        # "RM 5 - 7K" abbreviates both ends.
        if k or (in_thousands and value < 1000):
            value *= 1000
        values.append(value)
    if len(values) == 1:
        if _CEILING_ONLY.search(salary_text):
            return None, values[0]
        return values[0], None
    return min(values), max(values)


def _days_ago(days):
    return (datetime.today() - timedelta(days=days)).date()


def parse_posted_date(posted_text):
    if not posted_text:
        return None
    t = posted_text.lower().strip()

    # Machine-readable: "2026-12-20" or "2026-12-20T10:00:00Z". A timestamp
    # with a zone is read as the local date, which is what the page shows.
    if re.match(r"\d{4}-\d{2}-\d{2}", t):
        try:
            stamp = datetime.fromisoformat(posted_text.strip())
        except ValueError:
            return None
        if stamp.tzinfo is not None:
            return timezone.localtime(stamp).date()
        return stamp.date()

    # "Just posted", "Today", "Baru sahaja"
    if any(w in t for w in ["just", "today", "baru", "tadi"]):
        return _days_ago(0)

    # Before the day formats: "yesterday" contains "day".
    if re.search(r"\b(?:yesterday|semalam)\b", t):
        return _days_ago(1)

    # Hours and minutes: "5h ago", "2 hours ago", "30m ago", "5 minit"
    if re.search(r"\d+\s*[hm]\b|\b(?:hours?|jam|min(?:ute)?s?|minit)\b", t):
        return _days_ago(0)

    # Days, weeks and months: "2d ago", "30d+ ago", "2 weeks ago", "a month
    # ago", "3 hari". A month is counted as 30 days.
    for unit, days in ((r"d|days?|hari", 1), (r"w|weeks?|minggu", 7),
                       (r"mo|months?|bulan", 30)):
        m = re.search(r"\b(?:(\d+)\s*(\+)?|an?\s)\s*(?:%s)\b(\+)?" % unit, t)
        if m:
            count = int(m.group(1) or 1) * days
            return _days_ago(count + (1 if m.group(2) or m.group(3) else 0))
    if re.search(r"\bhari ini\b", t):
        return _days_ago(0)

    # Readable date: "27 May 2026", "May 27, 2026"
    for fmt in ("%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(posted_text.strip(), fmt).date()
        except ValueError:
            pass

    return None


def is_blocked(page_source, page_title=""):
    combined = (page_source[:5000] + page_title).lower()
    return any(indicator in combined for indicator in BOT_INDICATORS)


def is_job_advert(page_source):
    """True when the page carries a real advert: a title and a description.

    Asked before is_blocked on a detail page, because an advert may name one of
    the BOT_INDICATORS legitimately. "Resident Security Engineer (Cloudflare /
    WAF / CDN)" was refused on every attempt for its own job title. A bot wall
    has neither element, so it still falls through to the indicator check.
    """
    soup = BeautifulSoup(page_source, "html.parser")
    return all(
        tag is not None and clean_text(tag.get_text())
        for tag in (
            soup.select_one('h1[data-automation="job-detail-title"]'),
            soup.select_one('div[data-automation="jobAdDetails"]'),
        )
    )


# ============================================================
# Selenium setup — anti-detection flags
# ============================================================

def create_driver():
    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--window-size=1920,1080")
    options.add_argument("--disable-gpu")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-extensions")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument(f"--user-agent={USER_AGENT}")
    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    options.add_experimental_option("useAutomationExtension", False)

    # Where Chromium and its driver live.
    #
    # In a container both are installed by the image, at a known path, and
    # pinned to each other -- so ChromeDriverManager must not be the way they
    # are found. It reaches out to googlechromelabs.github.io on every call and
    # raises if it cannot, which means a transient network blip fails a scrape
    # that had a perfectly good driver cached. That happened during release
    # validation: the run reported "Could not reach host. Are you offline?"
    # having never contacted the job board at all.
    #
    # Unset, the behaviour is exactly as before, so a local clone needs no
    # configuration.
    chrome_binary = os.getenv("CHROME_BINARY", "").strip()
    driver_path = os.getenv("CHROMEDRIVER_PATH", "").strip()

    if chrome_binary:
        options.binary_location = chrome_binary

    service = Service(driver_path) if driver_path else Service(
        ChromeDriverManager().install())
    driver = webdriver.Chrome(service=service, options=options)

    # Hide navigator.webdriver from JavaScript detection
    driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
        "source": "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
    })

    driver.implicitly_wait(10)
    return driver


# ============================================================
# Page loading
# ============================================================

def safe_get_page(driver, url, retries=3, delay=5):
    """Load a page. Returns (html, outcome) -- one of the pagination FETCH_* values.

    The outcome exists because "" is not a diagnosis. A page that came back
    empty because the source refused it and a page that came back empty because
    the search ran out of results are the same string, and only one of them
    means the crawl is finished. Giving up is recorded as BLOCKED when any
    attempt was turned away and FAILED when the attempts simply did not
    complete.
    """
    blocked_seen = False

    for attempt in range(1, retries + 1):
        try:
            driver.get(url)
            random_delay(3, 6)

            # Gradual 3-step scroll — looks human
            for i in range(1, 4):
                driver.execute_script(
                    f"window.scrollTo(0, document.body.scrollHeight * {i / 3});"
                )
                random_delay(0.5, 1.5)

            page_source = driver.page_source

            if is_blocked(page_source, driver.title):
                blocked_seen = True
                logger.warning("Bot detection on attempt %d for %s", attempt, url)
                time.sleep(delay * attempt)
                continue

            return page_source, FETCH_OK

        except Exception as error:
            logger.warning("Attempt %d/%d failed for %s: %s", attempt, retries, url, error)
            if attempt < retries:
                time.sleep(delay)

    logger.error("All %d attempts failed for %s", retries, url)
    return "", (FETCH_BLOCKED if blocked_seen else FETCH_FAILED)


# ============================================================
# Search page extraction
# ============================================================

def extract_job_cards(search_page_html):
    soup = BeautifulSoup(search_page_html, "html.parser")
    job_cards = soup.find_all("article", {"data-automation": "normalJob"})

    jobs = []
    for card in job_cards:
        title_tag = card.find("a", {"data-automation": "jobTitle"})
        if not title_tag:
            continue

        job_title = clean_text(title_tag.get_text())
        href = title_tag.get("href", "")
        if not job_title or not href:
            continue

        job_url = href if href.startswith("http") else f"{BASE_URL}{href}"

        posted_tag = card.select_one('[data-automation="jobListingDate"]')
        posted_text = clean_text(posted_tag.get_text()) if posted_tag else ""

        jobs.append({
            "job_title": job_title,
            "source_url": job_url,
            "posted_date": parse_posted_date(posted_text),
            "source_portal": SOURCE_PORTAL,
        })

    # Deduplicate by URL
    seen = {}
    for job in jobs:
        seen[job["source_url"]] = job
    return list(seen.values())


# ============================================================
# Detail page extraction
# ============================================================

def extract_job_detail(driver, job, retries=2):
    """
    Returns (job_data_dict, is_blocked).
    Returns (None, True) if blocked, (None, False) if failed for other reasons.
    """
    for attempt in range(1, retries + 1):
        try:
            driver.get(job["source_url"])
            WebDriverWait(driver, 10).until(
                EC.presence_of_element_located(
                    (By.CSS_SELECTOR, 'h1[data-automation="job-detail-title"]')
                )
            )
            random_delay(2, 3)

            if (is_blocked(driver.page_source, driver.title)
                    and not is_job_advert(driver.page_source)):
                logger.warning("Blocked on detail page attempt %d: %s", attempt, job["source_url"])
                if attempt < retries:
                    random_delay(8, 12)
                    continue
                return None, True

            soup = BeautifulSoup(driver.page_source, "html.parser")

            def get_text(selector):
                tag = soup.select_one(selector)
                return clean_text(tag.get_text()) if tag else ""

            title       = get_text('h1[data-automation="job-detail-title"]') or job["job_title"]
            company     = get_text('span[data-automation="advertiser-name"]')
            location    = get_text('span[data-automation="job-detail-location"]')
            salary_text = get_text('span[data-automation="job-detail-salary"]')
            job_type    = get_text('span[data-automation="job-detail-work-type"]')

            desc_tag    = soup.select_one('div[data-automation="jobAdDetails"]')
            description = clean_text(desc_tag.get_text(separator=" ")) if desc_tag else ""

            salary_min, salary_max = parse_salary(salary_text)

            # Try to get posted date from detail page; fall back to listing card value
            detail_date = None
            for selector in [
                '[data-automation="job-detail-date"]',
                '[data-automation="jobCreatedAt"]',
                'time[datetime]',
                '[data-automation="job-posted-date"]',
            ]:
                tag = soup.select_one(selector)
                if tag:
                    date_text = tag.get("datetime") or clean_text(tag.get_text())
                    detail_date = parse_posted_date(date_text)
                    if detail_date:
                        break

            posted_date = detail_date or job.get("posted_date")

            return {
                "job_title":    title,
                "company_name": company,
                "location":     location,
                "salary_text":  salary_text,
                "salary_min":   salary_min,
                "salary_max":   salary_max,
                "description":  description,
                "job_type":     job_type,
                "posted_date":  posted_date,
                "source_portal": SOURCE_PORTAL,
                "source_url":   job["source_url"],
            }, False

        except Exception as error:
            logger.warning(
                "Detail page attempt %d failed for %s: %s",
                attempt, job.get("source_url"), error,
            )
            if attempt < retries:
                random_delay(3, 6)

    return None, False


# ============================================================
# Main scraper — called by management command
# ============================================================

def scrape_jobs(source_url=None, max_pages=MAX_PAGES,
                max_jobs_per_page=MAX_JOBS_PER_PAGE, start_page=1, on_page=None):
    """
    Scrape the JobStreet Malaysia ICT category.

    ``on_page`` is what makes a long crawl survivable. Called as
    ``on_page(page, jobs)`` the moment a page's adverts are in hand, it lets the
    caller persist them before the next page is fetched. Without it a crawl is
    all or nothing: a full traversal of this search takes around four hours and
    used to hold every advert in memory until the last page, so stopping it --
    or a browser dying at page 130 -- threw away the lot.

    ``start_page`` resumes. ``max_pages`` stays a ceiling on the page *number*
    rather than a count, so a resumed run passes the same ceiling as the run it
    continues and means the same thing by it.

    Args:
        source_url:        Category URL to scrape (defaults to JOBSTREET_ICT_URL).
        max_pages:         Highest page number to crawl. A ceiling, not a count.
        max_jobs_per_page: Max job detail pages to fetch per listing page.
        start_page:        Page to begin at. 1 unless resuming.
        on_page:           Optional callback, on_page(page, jobs), per page.

    Returns:
        {
            "jobs":             [list of job dicts],
            "status":           "SUCCESS" | "BLOCKED" | "PARTIAL" | "FAILED",
            "blocked_count":    int,
            "pages_attempted":  int,
            "source_url":       str,
        }
    """
    if source_url is None:
        source_url = JOBSTREET_ICT_URL

    driver = create_driver()
    scraped_jobs = []
    # Counted apart, because they mean very different things. A refused search
    # page costs a whole page of adverts and ends the crawl; a refused detail
    # page costs one advert and the crawl carries on. Adding them together made
    # "2 blocked" out of two missed adverts in three thousand, and that number
    # was then read as a failed acquisition.
    blocked_count = 0
    blocked_adverts = 0
    pages_attempted = 0
    pages_with_results = 0
    pages_truncated = 0

    # Only the for-else below may leave this in place: falling off the end of
    # the range is what "stopped at the ceiling" means.
    stop_reason = MAX_PAGES_REACHED

    try:
        for page in range(start_page, max_pages + 1):
            pages_attempted += 1
            url = build_page_url(source_url, page)
            logger.info("Scraping page %d: %s", page, url)

            search_html, outcome = safe_get_page(driver, url)

            if outcome == FETCH_BLOCKED:
                logger.warning("Search page %d blocked.", page)
                blocked_count += 1
                stop_reason = BLOCKED
                break

            if outcome == FETCH_FAILED:
                logger.error("Search page %d did not load.", page)
                stop_reason = FAILED
                break

            # Loaded, but is it the page we think it is? Everything below reads
            # an empty page as the end of the results, and that reading is only
            # safe once this has passed. A bot wall, an error page and a markup
            # change all arrive here looking like a search with no matches.
            if not is_results_page(search_html):
                logger.error(
                    "Page %d loaded but is not a JobStreet results page; "
                    "refusing to read it as the end of pagination.", page)
                stop_reason = FAILED
                break

            job_cards = extract_job_cards(search_html)

            if not job_cards:
                # A confirmed results page with nothing on it. This is the end.
                logger.info("Page %d is a results page with no adverts — "
                            "pagination exhausted.", page)
                stop_reason = PAGINATION_EXHAUSTED
                break

            pages_with_results += 1

            available = len(job_cards)
            job_cards = job_cards[:max_jobs_per_page]
            if available > len(job_cards):
                pages_truncated += 1
                logger.warning(
                    "Page %d: took %d of %d adverts (--max-jobs). This page was "
                    "not read in full.", page, len(job_cards), available)
            logger.info("Page %d: %d job cards found.", page, available)

            page_jobs = []
            for job in job_cards:
                try:
                    detailed_job, was_blocked = extract_job_detail(driver, job)

                    if was_blocked:
                        blocked_adverts += 1
                        logger.warning("Blocked scraping detail: %s", job["source_url"])
                        continue

                    if detailed_job:
                        page_jobs.append(detailed_job)
                        scraped_jobs.append(detailed_job)
                        logger.info(
                            "  Scraped: %s @ %s",
                            detailed_job["job_title"],
                            detailed_job.get("company_name", "Unknown"),
                        )

                except Exception as error:
                    logger.error("Unexpected error on job detail: %s", error)

            # Hand this page over before fetching the next one. Anything after
            # this point -- the next fetch, an interrupt, a dead browser -- can
            # no longer cost the caller this page.
            if on_page is not None and page_jobs:
                on_page(page, page_jobs)

            # Signal A, and the one worth trusting: the source's own pagination
            # control saying there is nothing after this page.
            if has_next_page(search_html, current_page=page) is False:
                logger.info("Page %d offers no next page — pagination exhausted.",
                            page)
                stop_reason = PAGINATION_EXHAUSTED
                break

            random_delay(2, 4)
        else:
            # The range ran out before the results did, so how many pages the
            # search actually has is simply unknown.
            stop_reason = MAX_PAGES_REACHED
            logger.info("Stopped at the --max-pages ceiling of %d. There may be "
                        "more pages; none were requested.", max_pages)

    finally:
        driver.quit()

    # Final deduplication by source URL
    seen = {}
    for job in scraped_jobs:
        seen[job["source_url"]] = job
    final_jobs = list(seen.values())

    any_blocking = blocked_count > 0 or blocked_adverts > 0
    if blocked_count > 0 and len(final_jobs) == 0:
        status = "BLOCKED"
    elif any_blocking and len(final_jobs) > 0:
        status = "PARTIAL"
    elif len(final_jobs) == 0:
        status = "FAILED"
    else:
        status = "SUCCESS"

    # Exhaustion is a property of the stop reason alone. A run can acquire
    # thousands of adverts, report SUCCESS, and still have seen a fraction of
    # the search -- which is exactly the claim this flag exists to withhold.
    pagination_exhausted = stop_reason == PAGINATION_EXHAUSTED

    logger.info(
        "Scrape complete. Status=%s  Jobs=%d  Blocked=%d  Stop=%s  Exhausted=%s",
        status, len(final_jobs), blocked_count, stop_reason, pagination_exhausted,
    )

    return {
        "jobs":                 final_jobs,
        "status":               status,
        "blocked_count":        blocked_count,
        "blocked_adverts":      blocked_adverts,
        "pages_attempted":      pages_attempted,
        "pages_with_results":   pages_with_results,
        "pages_truncated":      pages_truncated,
        "stop_reason":          stop_reason,
        "pagination_exhausted": pagination_exhausted,
        "source_url":           source_url,
    }
