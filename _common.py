"""Shared helpers for the command-line scripts."""
import logging
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from core.state import load_json  # noqa: E402
from core.tmdb_api import TMDB  # noqa: E402


def setup_logging():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def tmdb_client():
    key = os.environ.get("TMDB_API_KEY", "").strip()
    if not key:
        raise SystemExit("TMDB_API_KEY is not set (GitHub secret / environment variable)")
    return TMDB(key)


def load_canon(path):
    if not path:
        return {}
    p = path if os.path.isabs(path) else os.path.join(ROOT, path)
    return load_json(p, {})
