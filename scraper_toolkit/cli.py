"""Command-line interface for the scraper toolkit."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from . import __version__
from .core import FieldSpec, ScrapeConfig, ScrapeError, Scraper, load_config, write_csv, write_json


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scraper.py",
        description="Scrape items from web pages (or saved HTML files) using CSS selectors and export to CSV/JSON.",
    )
    parser.add_argument("-c", "--config", help="JSON config file with selectors and options")
    parser.add_argument("-u", "--url", help="start URL or local HTML file (overrides config)")
    parser.add_argument("-i", "--item", help="CSS selector for each item (overrides config)")
    parser.add_argument(
        "-f", "--field", action="append", metavar="NAME=SELECTOR",
        help="field to extract, e.g. -f title=\"h3 a\" -f link=\"h3 a@href\". Repeat for each field.",
    )
    parser.add_argument("-n", "--next", dest="next_selector", help="CSS selector for the 'next page' link")
    parser.add_argument("--max-pages", type=int, help="stop after this many pages (default 10)")
    parser.add_argument("--delay", type=float, help="minimum seconds between requests (default 1.0)")
    parser.add_argument("--retries", type=int, help="retries for temporary failures (default 3)")
    parser.add_argument("--timeout", type=float, help="request timeout in seconds (default 15)")
    parser.add_argument("--ignore-robots", action="store_true", help="don't check robots.txt before fetching")
    parser.add_argument(
        "--format", choices=["csv", "json", "both"], default="both",
        help="output format (default: both)",
    )
    parser.add_argument("-o", "--output", default="output/results",
                        help="output path without extension (default: output/results)")
    parser.add_argument("-q", "--quiet", action="store_true", help="only show errors")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def parse_field_flag(flag: str) -> tuple[str, FieldSpec]:
    if "=" not in flag:
        raise ScrapeError(f"--field must look like NAME=SELECTOR, got {flag!r}")
    name, selector = flag.split("=", 1)
    name, selector = name.strip(), selector.strip()
    attr = None
    if "@" in selector:
        selector, attr = selector.rsplit("@", 1)
        attr = attr.strip() or None
    if not name:
        raise ScrapeError(f"--field is missing a name: {flag!r}")
    return name, FieldSpec(selector=selector.strip(), attr=attr)


def config_from_args(args: argparse.Namespace) -> ScrapeConfig:
    if args.config:
        config = load_config(args.config)
    else:
        if not (args.url and args.item and args.field):
            raise ScrapeError("Provide --config, or all of --url, --item and at least one --field")
        config = ScrapeConfig(start_url=args.url, item_selector=args.item, fields={})

    if args.url:
        config.start_url = args.url
        config.base_dir = Path.cwd()
    if args.item:
        config.item_selector = args.item
    if args.field:
        config.fields = dict(parse_field_flag(f) for f in args.field)
    if args.next_selector is not None:
        config.next_selector = args.next_selector or None
    for name in ("max_pages", "delay", "retries", "timeout"):
        value = getattr(args, name)
        if value is not None:
            setattr(config, name, value)
    if args.ignore_robots:
        config.respect_robots = False
    config.validate()
    return config


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.WARNING if args.quiet else logging.INFO,
        format="%(levelname)s %(message)s",
    )

    try:
        config = config_from_args(args)
        scraper = Scraper(config)
        rows = scraper.run()
    except ScrapeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return 130

    columns = list(config.fields) + ["source_page"]
    written = []
    if args.format in ("csv", "both"):
        written.append(write_csv(rows, f"{args.output}.csv", columns))
    if args.format in ("json", "both"):
        written.append(write_json(rows, f"{args.output}.json"))

    print(f"Scraped {len(rows)} item(s) from {scraper.pages_fetched} page(s).")
    for path in written:
        print(f"Wrote {path}")
    return 0
