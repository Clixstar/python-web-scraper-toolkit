"""Tests for the scraper toolkit. Everything runs offline against fixtures or a fake session."""

import csv
import json
from pathlib import Path

import pytest
import requests

from scraper_toolkit import FieldSpec, ScrapeConfig, ScrapeError, Scraper, load_config
from scraper_toolkit.cli import main, parse_field_flag
from scraper_toolkit.core import write_csv, write_json

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
CONFIG = ROOT / "config.example.json"


class FakeClock:
    """A clock that only moves forward when something sleeps."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(round(seconds, 3))
        self.now += seconds


class FakeResponse:
    def __init__(self, status_code=200, text="", encoding="utf-8"):
        self.status_code = status_code
        self.text = text
        self.encoding = encoding
        self.apparent_encoding = "utf-8"


class FakeSession:
    """Returns canned responses in order and records requested URLs."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.headers = {}

    def get(self, url, timeout=None):
        self.calls.append(url)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def page_html(titles, next_href=None):
    items = "\n".join(
        f'<article class="product"><h3><a href="/b/{i}" title="{t}">{t}</a></h3>'
        f'<p class="price">£{10 + i}.00</p></article>'
        for i, t in enumerate(titles)
    )
    nxt = f'<li class="next"><a href="{next_href}">next</a></li>' if next_href else ""
    return f"<html><body>{items}<ul>{nxt}</ul></body></html>"


def make_config(**overrides):
    options = dict(
        start_url="https://example.com/catalog/page-1.html",
        item_selector="article.product",
        fields={"title": FieldSpec(selector="h3 a", attr="title")},
        next_selector="li.next a",
        delay=0,
        backoff=1.0,
    )
    options.update(overrides)
    return ScrapeConfig(**options)


# ------------------------------------------------------------------ config

def test_load_config_reads_fields_and_resolves_relative_paths():
    config = load_config(CONFIG)
    assert config.item_selector == "article.product"
    assert config.fields["title"].attr == "title"
    assert config.fields["stock_count"].default == "0"
    assert config.next_selector == "li.next a"
    scraper = Scraper(config)
    assert scraper.resolve_start() == (FIXTURES / "catalog_page_1.html").as_uri()


def test_load_config_rejects_missing_and_unknown_keys(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"start_url": "x.html", "item_selector": "a"}))
    with pytest.raises(ScrapeError, match="missing 'fields'"):
        load_config(bad)

    bad.write_text(json.dumps({"start_url": "x", "item_selector": "a", "fields": {"t": "h3"}, "colour": "red"}))
    with pytest.raises(ScrapeError, match="Unknown config option"):
        load_config(bad)

    with pytest.raises(ScrapeError, match="not found"):
        load_config(tmp_path / "nope.json")


# ----------------------------------------------------------------- parsing

def test_parses_all_fixture_pages_with_pagination():
    scraper = Scraper(load_config(CONFIG))
    rows = scraper.run()

    assert len(rows) == 11
    assert scraper.pages_fetched == 3
    first = rows[0]
    assert first == {
        "title": "The Lantern Keeper's Daughter",
        "price": "18.50",
        "currency": "£",
        "availability": "In stock (12 available)",
        "stock_count": "12",
        "rating": "Four",
        "url": "books/lantern-keepers-daughter.html",
        "source_page": "1",
    }
    assert [r["source_page"] for r in rows].count("3") == 3


def test_text_is_cleaned_and_entities_decoded():
    rows = Scraper(load_config(CONFIG)).run()
    titles = [r["title"] for r in rows]
    assert "Rivers North: A Field Guide" in titles
    assert "Bread, Salt & Time" in titles


def test_defaults_used_when_selector_or_regex_does_not_match():
    rows = Scraper(load_config(CONFIG)).run()
    out_of_stock = [r for r in rows if r["availability"] == "Out of stock"]
    assert len(out_of_stock) == 2
    assert all(r["stock_count"] == "0" for r in out_of_stock)

    scraper = Scraper(make_config(fields={"missing": FieldSpec(selector=".nope", default="n/a")}))
    assert scraper.parse_items(page_html(["One"])) == [{"missing": "n/a"}]


def test_max_pages_limits_pagination():
    config = load_config(CONFIG)
    config.max_pages = 2
    scraper = Scraper(config)
    rows = scraper.run()
    assert len(rows) == 8
    assert scraper.pages_fetched == 2


def test_pagination_loop_stops(tmp_path):
    loop = tmp_path / "loop.html"
    loop.write_text(page_html(["Loop"], "loop.html"))
    config = make_config(start_url=str(loop), next_selector="li.next a", max_pages=50)
    scraper = Scraper(config)
    rows = scraper.run()
    assert len(rows) == 1


# ---------------------------------------------------------------- fetching

def test_retries_with_exponential_backoff_then_succeeds():
    clock = FakeClock()
    session = FakeSession([
        FakeResponse(404, "no robots", encoding="utf-8"),  # robots.txt missing -> allowed
        FakeResponse(503),
        requests.ConnectionError("temporary"),
        FakeResponse(200, page_html(["Recovered"])),
    ])
    scraper = Scraper(make_config(retries=3), session=session, sleep=clock.sleep, clock=clock)
    rows = scraper.run()

    assert [r["title"] for r in rows] == ["Recovered"]
    assert clock.sleeps == [1.0, 2.0]


def test_gives_up_after_retries():
    clock = FakeClock()
    session = FakeSession([FakeResponse(404)] + [FakeResponse(500)] * 3)
    scraper = Scraper(make_config(retries=2), session=session, sleep=clock.sleep, clock=clock)
    with pytest.raises(ScrapeError, match="after 3 attempt"):
        scraper.run()
    assert clock.sleeps == [1.0, 2.0]


def test_client_errors_are_not_retried():
    session = FakeSession([FakeResponse(404), FakeResponse(404)])
    scraper = Scraper(make_config(), session=session, sleep=lambda s: None)
    with pytest.raises(ScrapeError, match="HTTP 404"):
        scraper.run()
    assert len(session.calls) == 2  # robots.txt + the page, no retries


def test_rate_limit_waits_between_requests():
    clock = FakeClock()
    session = FakeSession([
        FakeResponse(404),  # robots.txt
        FakeResponse(200, page_html(["A"], "page-2.html")),
        FakeResponse(200, page_html(["B"])),
    ])
    scraper = Scraper(make_config(delay=1.5), session=session, sleep=clock.sleep, clock=clock)
    rows = scraper.run()
    assert [r["title"] for r in rows] == ["A", "B"]
    # Only page requests are throttled; the second page waits 1.5s after the first.
    assert clock.sleeps == [1.5]


def test_relative_next_links_resolve_against_current_url():
    session = FakeSession([
        FakeResponse(404),
        FakeResponse(200, page_html(["A"], "../catalog/page-2.html")),
        FakeResponse(200, page_html(["B"])),
    ])
    scraper = Scraper(make_config(), session=session, sleep=lambda s: None)
    scraper.run()
    assert session.calls[-1] == "https://example.com/catalog/page-2.html"


def test_robots_txt_is_respected():
    robots = "User-agent: *\nDisallow: /catalog/\n"
    session = FakeSession([FakeResponse(200, robots)])
    scraper = Scraper(make_config(), session=session, sleep=lambda s: None)
    with pytest.raises(ScrapeError, match="robots.txt disallows"):
        scraper.run()

    session = FakeSession([FakeResponse(200, page_html(["A"]))])
    scraper = Scraper(make_config(respect_robots=False), session=session, sleep=lambda s: None)
    assert len(scraper.run()) == 1


def test_missing_local_file_raises_clear_error(tmp_path):
    scraper = Scraper(make_config(start_url=str(tmp_path / "missing.html")))
    with pytest.raises(ScrapeError, match="Could not read"):
        scraper.run()


# ------------------------------------------------------------------ export

def test_csv_and_json_export(tmp_path):
    rows = Scraper(load_config(CONFIG)).run()
    csv_path = write_csv(rows, tmp_path / "out" / "books.csv", list(load_config(CONFIG).fields) + ["source_page"])
    json_path = write_json(rows, tmp_path / "out" / "books.json")

    with csv_path.open(newline="", encoding="utf-8") as fh:
        csv_rows = list(csv.DictReader(fh))
    json_rows = json.loads(json_path.read_text(encoding="utf-8"))

    assert len(csv_rows) == len(json_rows) == 11
    assert csv_rows == json_rows
    assert list(csv_rows[0]) == ["title", "price", "currency", "availability", "stock_count", "rating", "url", "source_page"]


# --------------------------------------------------------------------- CLI

def test_cli_with_config(tmp_path, capsys):
    out = tmp_path / "books"
    code = main(["-c", str(CONFIG), "-o", str(out), "-q"])
    assert code == 0
    assert (tmp_path / "books.csv").exists()
    assert (tmp_path / "books.json").exists()
    assert "Scraped 11 item(s) from 3 page(s)." in capsys.readouterr().out


def test_cli_with_flags_only(tmp_path):
    out = tmp_path / "flags"
    code = main([
        "-u", str(FIXTURES / "catalog_page_1.html"),
        "-i", "article.product",
        "-f", "title=h3 a@title",
        "-f", "link=h3 a@href",
        "-f", "price=p.price",
        "-n", "li.next a",
        "--max-pages", "1",
        "--format", "csv",
        "-o", str(out),
        "-q",
    ])
    assert code == 0
    assert not (tmp_path / "flags.json").exists()
    with (tmp_path / "flags.csv").open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 4
    assert rows[0]["link"] == "books/lantern-keepers-daughter.html"
    assert rows[0]["price"] == "£18.50"


def test_cli_reports_errors(tmp_path, capsys):
    assert main(["-c", str(tmp_path / "missing.json")]) == 1
    assert "Error: Config file not found" in capsys.readouterr().err
    assert main([]) == 1
    assert "Provide --config" in capsys.readouterr().err


def test_parse_field_flag():
    name, spec = parse_field_flag("link=h3 a@href")
    assert name == "link" and spec.selector == "h3 a" and spec.attr == "href"
    with pytest.raises(ScrapeError):
        parse_field_flag("noseparator")
