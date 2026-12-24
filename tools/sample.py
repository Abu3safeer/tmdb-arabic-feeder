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
print("== earlier sample")
for tv, code, eps in ((73223, "it-IT", (1, 3)), (215615, "es-MX", (1, 2))):
    for e in eps:
        p = "/tv/%s/season/1/episode/%s" % (tv, e); t = tr(p)
        print("EARLIER", p, code, t.get((code, "name")), "|", str(t.get((code, "overview")))[:80], "| languages", len({k[0] for k in t})); changes(p)
nf = json.load(open("state/netflix_catalog.json"))["shows"]
cfg = json.load(open("config/all_languages.json"))
print("== read only")
for sid in ("80057281", "80097594", "81406669", "80242531", "70143836", "80025678", "80002479", "81040344", "70264888", "80192098", "80117540", "81231974", "80100172"):
    subprocess.run([sys.executable, "run_all_languages.py", "look", "--only", "netflix:" + sid])
print("== write")
for i, sid in enumerate(("80242531", "81406669", "80097594")):
    json.dump({"shows": [{"id": "netflix:" + sid, "source": "netflix", "sid": sid, "info": nf[sid], "rec": {}}], "config": cfg}, open("q.json", "w"))
    r = subprocess.run([sys.executable, "run_all_languages.py", "work", "--queue", "q.json", "--worker", "s%d" % i, "--max-saves", "3"], stderr=subprocess.STDOUT, stdout=subprocess.PIPE, text=True)
    print(r.stdout)
    time.sleep(30)
    for l in r.stdout.splitlines():
        if " SAMPLE " in l:
            k = json.loads(l.split(" SAMPLE ")[1])["key"].split(":") if l.rstrip().endswith("}}") else None
            if k: changes("/tv/" + k[0] if k[1] == "show" else "/tv/%s/season/%s/episode/%s" % tuple(k[:3]))
