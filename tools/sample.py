"""Small write sample: Netflix + show level, checked against TMDB's change log and the live translations."""
import json, os, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import requests
K = os.environ["TMDB_API_KEY"]
g = lambda p, **q: requests.get("https://api.themoviedb.org/3" + p, params=dict(q, api_key=K, cb=time.time()), timeout=30).json()
def tr(path):
    return {(t["iso_639_1"] + "-" + t["iso_3166_1"], f): t["data"][f] for t in g(path + "/translations").get("translations", []) for f in ("name", "overview") if t["data"].get(f)}
def changes(path):
    cid = "/tv/episode/%s" % g(path)["id"] if "/season" in path else path
    for x in g(cid + "/changes", start_date="2026-12-24", end_date="2026-12-25").get("changes", []):
        for it in x["items"]: print("  LOG", path, x["key"], it.get("action"), it.get("time"), it.get("iso_639_1"), it.get("iso_3166_1"), "NEW=", str(it.get("value"))[:110], "OLD=", str(it.get("original_value"))[:110])
cat = {x["id"]: x for x in json.load(open("data/cr_series_catalog.json"))["series"]}
known = json.load(open("state/plan_build_progress.json"))["series"]
cfg = json.load(open("config/all_languages.json"))
ids = sorted(i for i in cat if (known.get(i) or {}).get("tmdb_tv"))[100:1100:90]
done = 0
for i, sid in enumerate(ids):
    if done >= 3: break
    tv = known[sid]["tmdb_tv"]
    json.dump({"shows": [{"id": "crunchyroll:" + sid, "source": "crunchyroll", "sid": sid, "info": dict(cat[sid], tv=tv), "rec": {}}], "config": cfg}, open("q.json", "w"))
    facts = lambda: {k: v for k, v in g("/tv/%s" % tv, append_to_response="keywords,external_ids,content_ratings", language="en-US").items() if k not in ("popularity", "vote_average", "vote_count")}
    b, tb = facts(), tr("/tv/%s" % tv)
    r = subprocess.run([sys.executable, "tools/showlevel.py", "work", "--queue", "q.json", "--worker", "s%d" % i, "--max-saves", "2"], stderr=subprocess.STDOUT, stdout=subprocess.PIPE, text=True)
    print(r.stdout)
    if "SAVED" in r.stdout or "FAILED" in r.stdout:
        done += 1
        time.sleep(30)
        changes("/tv/%s" % tv)
        a, ta = facts(), tr("/tv/%s" % tv)
        print("COMPARE", tv, "facts changed:", [k for k in b if a.get(k) != b[k]], "translations lost/changed:", [k for k in tb if ta.get(k) != tb[k]], "new:", sorted(set(ta) - set(tb)))
