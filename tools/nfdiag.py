import sys, os, json, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import http.cookiejar, urllib.request, http.client, requests
from sources.netflix import *
def pay(i): return {"operationName": "PreviewModalEpisodeSelector", "variables": {"seasonCount": 100, "showId": int(i), "locale": "en-US"}, "extensions": {"persistedQuery": {"id": SEASONS_QID, "version": 102}}}
H = {"User-Agent": UA, "Accept": "application/json", "Content-Type": "application/json", "Origin": "https://www.netflix.com", "Referer": "https://www.netflix.com/", "Accept-Language": "en-US", "x-netflix-user-locale": "en-US"}
def ask(s, label):
    for i in ("81087762", "80057281", "80097594"):
        try:
            r = s.post(GRAPHQL, json=pay(i), headers=H, timeout=30); d = r.json(); v = ((d.get("data") or {}).get("videos") or [None])[0]
            print(label, i, r.status_code, len(r.content), "seasons", len(season_list(v)), json.dumps(d)[:260] if not season_list(v) else "")
        except Exception as e: print(label, i, repr(e)[:150])
print(requests.get("https://ipinfo.io/country", timeout=20).text.strip())
s = requests.Session(); ask(s, "nocookie")
for path in ("sa/title/80097594", "title/80097594", "", "robots.txt", "sa-en/browse/genre/83"):
    s = requests.Session(); s.headers["User-Agent"] = UA
    try: r = s.get("https://www.netflix.com/" + path, timeout=40); print("GET", path, r.status_code, r.url, len(r.content), sorted(s.cookies.keys()))
    except Exception as e: print("GET", path, repr(e)[:120], sorted(s.cookies.keys()))
    ask(s, path or "home")
