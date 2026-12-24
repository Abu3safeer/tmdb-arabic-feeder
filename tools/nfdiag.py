import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from concurrent.futures import ThreadPoolExecutor
from sources.netflix import *
c = NetflixClient(); ids = list(json.load(open("state/netflix_catalog.json"))["shows"])
def f(i):
    try: return i, sum((x.get("episodes") or {}).get("totalCount") or 0 for x in season_list(c.seasons(i, "en-US")))
    except Exception as e: return i, -1
with ThreadPoolExecutor(10) as ex: r = list(ex.map(f, ids))
import requests
print("COUNTRY", requests.get("https://ipinfo.io/country", timeout=20).text.strip(), "ok", sum(n > 0 for _, n in r), "none", sum(n == 0 for _, n in r), "err", sum(n < 0 for _, n in r), "episodes", sum(max(n, 0) for _, n in r))
print("MISSING", " ".join(i for i, n in r if n <= 0))
