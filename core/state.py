"""Persistent state: which TMDB episodes were already handled."""
import json
import os
import tempfile
from datetime import datetime, timezone

FINAL = {"filled", "complete", "locked"}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except json.JSONDecodeError:
        bak = path + ".corrupt"
        os.replace(path, bak)
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


class SyncState:
    def __init__(self, path):
        self.path = path
        self.data = load_json(path, {"episodes": {}, "show_cache": {}})
        self.data.setdefault("episodes", {})
        self.data.setdefault("show_cache", {})

    @staticmethod
    def key(tv_id, season, episode, lang):
        return "%s:%s:%s:%s" % (tv_id, season, episode, lang)

    def get(self, key):
        return self.data["episodes"].get(key)

    def is_done(self, key, max_failures=3):
        rec = self.get(key)
        if not rec:
            return False
        if rec.get("status") in FINAL:
            return True
        return rec.get("status") == "failed" and rec.get("failures", 0) >= max_failures

    def record(self, key, status, **extra):
        rec = self.data["episodes"].get(key, {})
        if status == "failed":
            rec["failures"] = rec.get("failures", 0) + 1
        rec.update(extra)
        rec["status"] = status
        rec["updated_at"] = _now()
        self.data["episodes"][key] = rec
        self.save()
        return rec

    def cached_show(self, cr_key):
        return self.data["show_cache"].get(cr_key)

    def cache_show(self, cr_key, tv_id, name=""):
        self.data["show_cache"][cr_key] = {"tmdb_id": tv_id, "name": name, "at": _now()}
        self.save()

    def save(self):
        save_json(self.path, self.data)
