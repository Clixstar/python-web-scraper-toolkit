"""Core scraping logic: fetching, parsing, pagination and export."""

from __future__ import annotations

import csv
import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

log = logging.getLogger("scraper")

DEFAULT_USER_AGENT = "python-web-scraper-toolkit/1.0 (+https://github.com/Clixstar/python-web-scraper-toolkit)"
RETRY_STATUSES = {429, 500, 502, 503, 504}


class ScrapeError(Exception):
    """Raised when a page can't be fetched or the config is invalid."""


@dataclass
class FieldSpec:
    """How to pull one value out of an item.

    selector: CSS selector searched inside the item. Leave empty to use the item itself.
    attr:     read this attribute instead of the text (e.g. "href", "src", "title").
    regex:    optional pattern; the first group (or whole match) is kept.
    default:  value to use when nothing matches.
    """

    selector: str = ""
    attr: str | None = None
    regex: str | None = None
    default: str = ""

    @classmethod
    def from_value(cls, value) -> "FieldSpec":
        if isinstance(value, str):
            return cls(selector=value)
        if isinstance(value, dict):
            unknown = set(value) - {"selector", "attr", "regex", "default"}
            if unknown:
                raise ScrapeError(f"Unknown field option(s): {', '.join(sorted(unknown))}")
            return cls(**value)
        raise ScrapeError(f"Field definition must be a selector string or an object, got {value!r}")


@dataclass
class ScrapeConfig:
    start_url: str
    item_selector: str
    fields: dict[str, FieldSpec]
    next_selector: str | None = None
    max_pages: int = 10
    delay: float = 1.0
    retries: int = 3
    backoff: float = 1.0
    timeout: float = 15.0
    user_agent: str = DEFAULT_USER_AGENT
    respect_robots: bool = True
    base_dir: Path = field(default_factory=Path.cwd)

    def validate(self):
        if not self.item_selector:
            raise ScrapeError("item_selector is required")
        if not self.fields:
            raise ScrapeError("At least one field is required")
        if self.max_pages < 1:
            raise ScrapeError("max_pages must be at least 1")
        if self.delay < 0 or self.retries < 0 or self.backoff < 0:
            raise ScrapeError("delay, retries and backoff can't be negative")


def load_config(path: str | Path) -> ScrapeConfig:
    """Read a JSON config file. Relative local paths are resolved against the config file."""
    path = Path(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ScrapeError(f"Config file not found: {path}") from None
    except json.JSONDecodeError as exc:
        raise ScrapeError(f"Config file is not valid JSON: {exc}") from None

    for key in ("start_url", "item_selector", "fields"):
        if key not in raw:
            raise ScrapeError(f"Config is missing '{key}'")

    fields = {name: FieldSpec.from_value(spec) for name, spec in raw["fields"].items()}
    known = set(ScrapeConfig.__dataclass_fields__) - {"base_dir"}
    unknown = set(raw) - known
    if unknown:
        raise ScrapeError(f"Unknown config option(s): {', '.join(sorted(unknown))}")

    options = {k: v for k, v in raw.items() if k in known and k != "fields"}
    config = ScrapeConfig(fields=fields, base_dir=path.resolve().parent, **options)
    config.validate()
    return config


def clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def is_web_url(url: str) -> bool:
    return urlparse(url).scheme in ("http", "https")


class Scraper:
    def __init__(
        self,
        config: ScrapeConfig,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.config = config
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", config.user_agent)
        self.sleep = sleep
        self.clock = clock
        self._last_request: float | None = None
        self._robots: dict[str, RobotFileParser | None] = {}
        self.pages_fetched = 0

    # ---------------------------------------------------------------- URLs

    def resolve_start(self) -> str:
        url = self.config.start_url
        if is_web_url(url) or urlparse(url).scheme == "file":
            return url
        return (self.config.base_dir / url).resolve().as_uri()

    def _local_path(self, url: str) -> Path:
        parsed = urlparse(url)
        return Path(requests.utils.unquote(parsed.path))

    # ------------------------------------------------------------- robots

    def allowed_by_robots(self, url: str) -> bool:
        if not self.config.respect_robots or not is_web_url(url):
            return True
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin not in self._robots:
            rp = RobotFileParser()
            try:
                resp = self.session.get(urljoin(origin, "/robots.txt"), timeout=self.config.timeout)
                if resp.status_code >= 400:
                    rp = None  # no robots.txt means everything is allowed
                else:
                    rp.parse(resp.text.splitlines())
            except requests.RequestException:
                rp = None
            self._robots[origin] = rp
        rp = self._robots[origin]
        return True if rp is None else rp.can_fetch(self.config.user_agent, url)

    # ------------------------------------------------------------ fetching

    def _throttle(self):
        if self._last_request is not None and self.config.delay > 0:
            wait = self.config.delay - (self.clock() - self._last_request)
            if wait > 0:
                self.sleep(wait)
        self._last_request = self.clock()

    def fetch(self, url: str) -> str:
        """Return the HTML for a URL or local file, retrying temporary failures."""
        if not is_web_url(url):
            path = self._local_path(url)
            try:
                return path.read_text(encoding="utf-8")
            except OSError as exc:
                raise ScrapeError(f"Could not read {path}: {exc}") from None

        if not self.allowed_by_robots(url):
            raise ScrapeError(f"robots.txt disallows fetching {url}")

        attempts = self.config.retries + 1
        last_error = ""
        for attempt in range(1, attempts + 1):
            self._throttle()
            try:
                resp = self.session.get(url, timeout=self.config.timeout)
                if resp.status_code in RETRY_STATUSES:
                    last_error = f"HTTP {resp.status_code}"
                elif resp.status_code >= 400:
                    raise ScrapeError(f"HTTP {resp.status_code} for {url}")
                else:
                    self.pages_fetched += 1
                    if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
                        resp.encoding = resp.apparent_encoding
                    return resp.text
            except requests.RequestException as exc:
                last_error = f"{type(exc).__name__}: {exc}"

            if attempt < attempts:
                wait = self.config.backoff * (2 ** (attempt - 1))
                log.warning("Attempt %d/%d for %s failed (%s); retrying in %.1fs",
                            attempt, attempts, url, last_error, wait)
                self.sleep(wait)

        raise ScrapeError(f"Giving up on {url} after {attempts} attempt(s): {last_error}")

    # ------------------------------------------------------------- parsing

    def parse_items(self, html: str) -> list[dict[str, str]]:
        soup = BeautifulSoup(html, "html.parser")
        rows = []
        for item in soup.select(self.config.item_selector):
            row = {}
            for name, spec in self.config.fields.items():
                row[name] = self._extract(item, spec)
            rows.append(row)
        return rows

    @staticmethod
    def _extract(item, spec: FieldSpec) -> str:
        node = item.select_one(spec.selector) if spec.selector else item
        if node is None:
            return spec.default
        if spec.attr:
            value = node.get(spec.attr, spec.default)
            if isinstance(value, list):  # class and similar multi-valued attributes
                value = " ".join(value)
        else:
            value = node.get_text(" ")
        value = clean_text(str(value))
        if spec.regex:
            match = re.search(spec.regex, value)
            if not match:
                return spec.default
            value = match.group(1) if match.groups() else match.group(0)
        return value

    def find_next(self, html: str, current_url: str) -> str | None:
        if not self.config.next_selector:
            return None
        soup = BeautifulSoup(html, "html.parser")
        link = soup.select_one(self.config.next_selector)
        if link is None:
            return None
        href = link.get("href")
        if not href:
            return None
        return urljoin(current_url, href)

    # ---------------------------------------------------------------- run

    def run(self) -> list[dict[str, str]]:
        url = self.resolve_start()
        visited: set[str] = set()
        results: list[dict[str, str]] = []
        page = 0

        while url and page < self.config.max_pages:
            if url in visited:
                log.warning("Pagination loop detected at %s; stopping", url)
                break
            visited.add(url)
            page += 1

            html = self.fetch(url)
            if not is_web_url(url):
                self.pages_fetched += 1
            rows = self.parse_items(html)
            log.info("Page %d: %d item(s) from %s", page, len(rows), url)
            for row in rows:
                row["source_page"] = str(page)
            results.extend(rows)
            url = self.find_next(html, url)

        return results


# ------------------------------------------------------------------ export

def write_csv(rows: Iterable[dict[str, str]], path: str | Path, columns: list[str] | None = None) -> Path:
    rows = list(rows)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if columns is None:
        columns = list(rows[0].keys()) if rows else []
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return path


def write_json(rows: Iterable[dict[str, str]], path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(list(rows), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path
