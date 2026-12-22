# Python Web Scraper Toolkit

A small command-line scraper that pulls structured data out of web pages using CSS selectors and saves it to CSV and JSON. Point it at a listing page, tell it which elements you want, and it follows the "next page" links for you.

It's built for the usual freelance jobs: product catalogues, directories, event listings, job boards and similar pages where the data sits in repeating HTML blocks.

## Features

- **Configurable CSS selectors** in a JSON config file or straight from the command line
- Read element **text or any attribute** (`href`, `src`, `title`, `class`...)
- Optional **regex** per field to pull out just the part you need, like a price or stock count
- **Pagination** by following a "next" link, with a page limit and loop protection
- **Polite rate limiting** with a minimum delay between requests
- **Automatic retries with exponential backoff** on timeouts, connection errors, HTTP 429 and 5xx responses
- Checks **robots.txt** before fetching (can be turned off with `--ignore-robots`)
- Works on live URLs and on **saved HTML files**, which is handy for testing selectors
- Exports **CSV and JSON**
- Test suite that runs offline against local sample pages

## Setup

Requires Python 3.10 or newer.

```bash
git clone https://github.com/Clixstar/python-web-scraper-toolkit.git
cd python-web-scraper-toolkit
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## Quick start

The repo includes three sample catalogue pages from a made-up bookshop, "Maple & Main Books", in `fixtures/`. Run the example config against them:

```bash
python scraper.py --config config.example.json --output output/books
```

```
INFO Page 1: 4 item(s) from file:///.../fixtures/catalog_page_1.html
INFO Page 2: 4 item(s) from file:///.../fixtures/catalog_page_2.html
INFO Page 3: 3 item(s) from file:///.../fixtures/catalog_page_3.html
Scraped 11 item(s) from 3 page(s).
Wrote output/books.csv
Wrote output/books.json
```

`output/books.csv`:

```csv
title,price,currency,availability,stock_count,rating,url,source_page
The Lantern Keeper's Daughter,18.50,£,In stock (12 available),12,Four,books/lantern-keepers-daughter.html,1
Winter on King Street,9.99,£,In stock (3 available),3,Three,books/winter-on-king-street.html,1
A Short History of Maple Syrup,22.00,£,Out of stock,0,Five,books/short-history-maple-syrup.html,1
...
```

You can also skip the config file and pass selectors as flags:

```bash
python scraper.py \
  --url fixtures/catalog_page_1.html \
  --item "article.product" \
  --field "title=h3 a@title" \
  --field "link=h3 a@href" \
  --field "price=p.price" \
  --next "li.next a" \
  --format csv \
  --output output/simple
```

Add `@attribute` after a selector to read an attribute instead of the text.

## Config file

```json
{
  "start_url": "fixtures/catalog_page_1.html",
  "item_selector": "article.product",
  "fields": {
    "title": { "selector": "h3 a", "attr": "title" },
    "price": { "selector": "p.price", "regex": "([0-9]+\\.[0-9]{2})" },
    "stock_count": { "selector": "p.availability", "regex": "(\\d+) available", "default": "0" },
    "rating": { "selector": "p.star-rating", "attr": "class", "regex": "star-rating (\\w+)" },
    "url": { "selector": "h3 a", "attr": "href" }
  },
  "next_selector": "li.next a",
  "max_pages": 10,
  "delay": 1.0,
  "retries": 3
}
```

| Option | Description |
| --- | --- |
| `start_url` | First page to scrape. A URL, or a path to a local HTML file (relative to the config file). |
| `item_selector` | CSS selector matching each item on the page. |
| `fields` | Output columns. A field can be a selector string, or an object with `selector`, `attr`, `regex` and `default`. |
| `next_selector` | CSS selector for the link to the next page. Leave it out for single pages. |
| `max_pages` | Safety limit on the number of pages (default 10). |
| `delay` | Minimum seconds between requests (default 1.0). |
| `retries` | How many times to retry a temporary failure (default 3). Waits 1x, 2x, 4x... the `backoff` value. |
| `backoff` | Base seconds for retry backoff (default 1.0). |
| `timeout` | Request timeout in seconds (default 15). |
| `user_agent` | Custom User-Agent string. |
| `respect_robots` | Check robots.txt first (default true). |

For a `regex`, the first capture group is kept if there is one, otherwise the whole match. If nothing matches, `default` is used.

## Command-line options

```
-c, --config CONFIG     JSON config file with selectors and options
-u, --url URL           start URL or local HTML file (overrides config)
-i, --item ITEM         CSS selector for each item (overrides config)
-f, --field NAME=SEL    field to extract, e.g. -f title="h3 a" -f link="h3 a@href"
-n, --next SELECTOR     CSS selector for the 'next page' link
    --max-pages N       stop after this many pages (default 10)
    --delay SECONDS     minimum seconds between requests (default 1.0)
    --retries N         retries for temporary failures (default 3)
    --timeout SECONDS   request timeout in seconds (default 15)
    --ignore-robots     don't check robots.txt before fetching
    --format {csv,json,both}
-o, --output PATH       output path without extension (default: output/results)
-q, --quiet             only show errors
    --version
```

Flags override values from the config file, so you can keep selectors in a file and change `--max-pages` or `--delay` per run.

## Using it from Python

```python
from scraper_toolkit import Scraper, load_config, write_csv

config = load_config("config.example.json")
rows = Scraper(config).run()
write_csv(rows, "books.csv")
```

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -v
```

The tests use the local fixtures and a fake HTTP session, so they don't need an internet connection and give the same result every time. They cover parsing, attribute and regex extraction, defaults, pagination, page limits, loop detection, retries and backoff, rate limiting, robots.txt, CSV/JSON export and the command-line options.

## A note on scraping politely

Check a site's terms of use and robots.txt before scraping it, keep the delay reasonable, and don't collect personal data you don't need.

## Project layout

```
scraper.py               Command-line entry point
scraper_toolkit/
  core.py                Fetching, parsing, pagination and export
  cli.py                 Argument parsing
config.example.json      Example selectors for the sample pages
fixtures/                Three sample catalogue pages
tests/test_scraper.py    Test suite
```

## License

MIT. See [LICENSE](LICENSE).
