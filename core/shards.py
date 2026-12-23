"""Sharded parallel workers (Dec 23, 2026 speed experiment).

Each platform (crunchyroll / netflix) can run N workers. Worker K of N owns the shows whose TMDB tv id
satisfies  tv % N == K, so the workers of one platform never touch the same show or episode.

State layout (no two writers ever write the same file):
  * the historical state/synced.json (Crunchyroll) and state/netflix_synced.json (Netflix) stay as they
    are and are only READ by shard workers (never rewritten, nothing dropped);
  * worker K of N writes ONLY state/shards/<platform>/w<K>of<N>_synced.json (+ its own status file);
  * every worker decides what is already done from the UNION of the base file and ALL shard files of
    its platform (any N), so changing N later, or going back to the single queue, never re-writes an
    episode that a shard already filled.
"""
import copy
import glob
import os

from .state import FINAL, load_json, save_json

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLATFORMS = ("crunchyroll", "netflix")
BASE = {"crunchyroll": "state/synced.json", "netflix": "state/netflix_synced.json"}


def shard_dir(platform):
    return os.path.join(ROOT, "state", "shards", platform)


def part_suffix(part):
    return "p%d" % part if part else ""  # part 0 keeps the original file names


def shard_synced_rel(platform, k, n, part=0):
    return "state/shards/%s/w%dof%d%s_synced.json" % (platform, k, n, part_suffix(part))


def shard_status_rel(platform, k, n, part=0):
    return "state/shards/%s/w%dof%d%s_status.json" % (platform, k, n, part_suffix(part))


def owns(tv, k, n):
    return n <= 1 or int(tv) % n == k


def _rank(rec):
    st = rec.get("status")
    if st in FINAL:
        return 3
    if st == "failed" and rec.get("failures", 0) >= 3:
        return 2
    return 1


def merge_record(a, b):
    """Keep the more final record; never let a weaker record hide a filled/complete one."""
    if a is None:
        return b
    if b is None:
        return a
    ra, rb = _rank(a), _rank(b)
    if rb > ra:
        return b
    if ra > rb:
        return a
    if rb == ra == 1 and b.get("failures", 0) > a.get("failures", 0):
        return b
    if (b.get("updated_at") or "") > (a.get("updated_at") or "") and rb == ra == 3:
        return b
    return a


def shard_files(platform):
    return sorted(glob.glob(os.path.join(shard_dir(platform), "w*of*_synced.json")))


def shard_episodes(platform):
    """Union of all shard files of a platform (merged safely)."""
    out = {}
    for f in shard_files(platform):
        for key, rec in (load_json(f, {}) or {}).get("episodes", {}).items():
            out[key] = merge_record(out.get(key), rec)
    return out


def load_merged(platform):
    """Base state + every shard file. Returns a dict like the base state file."""
    base = load_json(os.path.join(ROOT, BASE[platform]), {"episodes": {}}) or {"episodes": {}}
    merged = copy.deepcopy(base)
    merged.setdefault("episodes", {})
    for key, rec in shard_episodes(platform).items():
        merged["episodes"][key] = merge_record(merged["episodes"].get(key), rec)
    return merged


class ShardWriter:
    """Persists only the records this worker changed, into this worker's own shard file."""

    def __init__(self, platform, k, n, part=0):
        self.path = os.path.join(ROOT, shard_synced_rel(platform, k, n, part))
        own = load_json(self.path, {"episodes": {}}) or {"episodes": {}}
        self.data = {"worker": "%d/%d%s" % (k, n, part_suffix(part)), "platform": platform, "episodes": dict(own.get("episodes", {}))}
        self.seen = {}  # key -> record object at load time (detect changes by identity/content)

    def snapshot(self, merged):
        self.seen = {k: copy.deepcopy(v) for k, v in merged["episodes"].items()}

    def __call__(self, synced):
        changed = False
        for key, rec in synced["episodes"].items():
            if key not in self.seen or self.seen[key] != rec:
                self.data["episodes"][key] = rec
                self.seen[key] = copy.deepcopy(rec)
                changed = True
        if changed or not os.path.exists(self.path):
            save_json(self.path, self.data)
