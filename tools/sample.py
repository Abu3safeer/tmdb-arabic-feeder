"""Small write sample with a full before/after comparison of every translation involved."""
import json, os, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import requests
K = os.environ["TMDB_API_KEY"]
g = lambda p, **q: requests.get("https://api.themoviedb.org/3" + p, params=dict(q, api_key=K, cb=time.time()), timeout=30).json()
CASES = [("netflix", "81087762", 88328, c, n, range(1, 17)) for c, n in (("nl-NL", 3), ("no-NO", 2), ("he-IL", 2), ("tl-PH", 2))]
FACTS = ["name", "original_name", "first_air_date", "last_air_date", "status", "type", "languages", "origin_country", "homepage", "number_of_episodes", "networks", "genres", "overview", "created_by"]
def snap(tv, eps):
    out = {}
    for path in ["/tv/%s" % tv] + ["/tv/%s/season/1/episode/%s" % (tv, e) for e in eps]:
        for t in g(path + "/translations").get("translations", []):
            for f in ("name", "overview"):
                v = (t["data"].get(f) or "").strip()
                if v: out[(path, t["iso_639_1"] + "-" + t["iso_3166_1"], f)] = v
        d = g(path, language="en-US")
        for f in FACTS if "/season" not in path else ["name", "overview", "air_date", "runtime", "production_code", "episode_type"]:
            out[(path, "facts", f)] = json.dumps(d.get(f), ensure_ascii=False)
    return out
progress = json.load(open("state/plan_build_progress.json"))["series"]
cat = {s["id"]: s for s in json.load(open("data/cr_series_catalog.json"))["series"]}
nf = json.load(open("state/netflix_catalog.json"))["shows"]
for i, (src, sid, tv, code, n, eps) in enumerate(CASES):
    info = dict(cat[sid], tv=tv or progress[sid]["tmdb_tv"]) if src == "crunchyroll" else nf[sid]
    tv = tv or info["tv"]
    json.dump({"shows": [{"id": src + ":" + sid, "source": src, "sid": sid, "info": info, "rec": {}}], "config": json.load(open("config/all_languages.json"))}, open("q.json", "w"))
    before = snap(tv, eps)
    subprocess.run([sys.executable, "run_all_languages.py", "work", "--queue", "q.json", "--worker", "s%d" % i, "--languages", code, "--max-saves", str(n)])
    time.sleep(20)
    after = snap(tv, eps)
    for path in ["/tv/%s" % tv] + ["/tv/%s/season/1/episode/%s" % (tv, e) for e in list(eps)[:4]]:
        cid = "/tv/episode/%s" % g(path)["id"] if "/season" in path else path
        for x in g(cid + "/changes", start_date="2026-12-24", end_date="2026-12-25").get("changes", []):
            for it in x["items"]: print("  LOG", path, x["key"], it.get("time"), it.get("iso_639_1"), it.get("iso_3166_1"), "NEW=", str(it.get("value"))[:120], "OLD=", str(it.get("original_value"))[:120])
    lost = {k: (v, after.get(k)) for k, v in before.items() if after.get(k) != v}
    new = {k: v for k, v in after.items() if k not in before}
    print("RESULT", src, tv, code, "existing values:", len(before), "changed or lost:", len(lost), "new:", len(new))
    for k, v in lost.items(): print("  CHANGED", k, v)
    for k, v in new.items(): print("  NEW", k, v[:160])
