"""A small, configurable web scraper with CSV/JSON export."""

from .core import FieldSpec, ScrapeConfig, Scraper, ScrapeError, load_config

__version__ = "1.0.0"
__all__ = ["FieldSpec", "ScrapeConfig", "Scraper", "ScrapeError", "load_config", "__version__"]
