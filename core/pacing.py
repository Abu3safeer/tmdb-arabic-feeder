"""Pacing profiles and the evidence-driven rotation between them.

TMDB said its edit limit is not fixed: it reacts to request load and changes with the site's capacity,
so one setting should not be kept forever. Every profile runs for a block of BLOCK stretches (one stretch
= the work between two TMDB cooldowns, about 12 hours, so a block is about 3 days). Then the next profile
is tried. Once every profile has had a block, the profile with the best fields (or saves) per 12 hours is
used, and every EXPLORE_EVERY blocks one block re-tests another profile, because capacity changes.

The rotation state lives in control.json under "pacing_rotation". Nothing here touches cooldowns.
"""

BLOCK = 6            # stretches per block (about 3 days)
EXPLORE_EVERY = 4    # after the first round: 3 blocks of the best profile, then 1 block of another profile
MAX_WORKERS = 19     # 19 workers + the plan/finish job = the 20 jobs of the free plan

PROFILES = {
    # name: workers, delay between saves (seconds, random between min and max), wait after submitting
    "A": {"workers": 19, "min_delay": 3.0, "max_delay": 3.0, "post_submit_wait": 2.5},   # current setting
    "B": {"workers": 19, "min_delay": 6.0, "max_delay": 6.0, "post_submit_wait": 4.0},   # slower saves
    "C": {"workers": 12, "min_delay": 3.0, "max_delay": 3.0, "post_submit_wait": 2.5},   # less load at the same time
    "D": {"workers": 19, "min_delay": 3.0, "max_delay": 8.0, "post_submit_wait": 2.5},   # irregular gaps
}
ORDER = ["A", "B", "C", "D"]
WINDOW = 12 * 3600


def profile(name):
    p = dict(PROFILES.get(name) or PROFILES["A"])
    p["name"] = name if name in PROFILES else "A"
    p["workers"] = max(1, min(MAX_WORKERS, int(p["workers"])))
    return p


def stretch_key(s):
    return "%s|%s" % (s.get("started_at"), (s.get("runs") or [""])[0])


KEEP = 12            # closed stretches kept per profile for the comparison (about 6 days of that profile)


def score(results):
    """{profile: {"per_12h": x, "stretches": n, "unit": "fields"|"saves"}} from pacing_rotation["results"].

    Each stretch counts its work plus the TMDB cooldown that followed it, so a profile is judged by what it
    saves per 12 hours of real time. Fields are used only when every kept stretch recorded them."""
    rows = [(name, r) for name in ORDER for r in (results.get(name) or [])]
    use_fields = bool(rows) and all(r.get("fields") is not None for _, r in rows)
    out = {}
    for name in ORDER:
        mine = results.get(name) or []
        seconds = sum(float(r.get("seconds") or 0) for r in mine)
        if not mine or seconds <= 0:
            continue
        value = sum((r["fields"] if use_fields else r["saved"]) for r in mine)
        out[name] = {"per_12h": round(value * WINDOW / seconds, 1), "stretches": len(mine),
                     "unit": "fields" if use_fields else "saves"}
    return out


def best(results):
    scores = score(results)
    if not scores:
        return "A", scores
    # ties keep the earlier profile in ORDER (A, the current setting, first)
    name = max(ORDER, key=lambda n: (scores.get(n, {}).get("per_12h", -1), -ORDER.index(n)))
    return name, scores


def remember(rot, s):
    """Keep a closed stretch of a profile for the comparison, even after control["stretches"] drops it."""
    name = s.get("profile")
    if name not in PROFILES or not (s.get("saved") or 0) > 0:
        return
    seconds = float(s.get("duration_minutes") or 0) * 60 + float(s.get("retry_after_seconds") or 0)
    if seconds <= 0:
        return
    fields = s.get("fields") if isinstance(s.get("fields"), (int, float)) else None
    rows = rot.setdefault("results", {}).setdefault(name, [])
    rows.append({"saved": int(s["saved"]), "fields": fields, "seconds": round(seconds), "ended_at": s.get("ended_at")})
    del rows[:-KEEP]


def _new_state(stretches):
    return {"profile": "A", "mode": "first_round", "in_block": 0, "blocks_done": 0, "since_explore": 0,
            "counted": [stretch_key(s) for s in stretches if s.get("closed")],
            "last_block": {}, "history": [], "results": {}}


def _next_profile(rot):
    """Called when a block has finished. Returns (profile, mode)."""
    done = rot["blocks_done"]
    for name in ORDER:
        if name not in rot["last_block"]:
            return name, "first_round"
    top, scores = best(rot.get("results") or {})
    rot["scores"] = scores
    rot["best"] = top
    if rot.get("since_explore", 0) >= EXPLORE_EVERY - 1:
        rot["since_explore"] = 0
        others = [n for n in ORDER if n != top]
        pick = min(others, key=lambda n: (rot["last_block"].get(n, 0), ORDER.index(n)))
        return pick, "explore"
    rot["since_explore"] = rot.get("since_explore", 0) + 1
    return top, "exploit"


def choose(control):
    """Pick the profile for the stretch that is starting (or continues). Updates control["pacing_rotation"].

    A stretch that is still open keeps its profile, so one stretch never mixes two profiles."""
    stretches = [s for s in (control.get("stretches") or []) if isinstance(s, dict)]
    rot = control.get("pacing_rotation")
    if not isinstance(rot, dict) or rot.get("profile") not in PROFILES:
        rot = _new_state(stretches)
        control["pacing_rotation"] = rot
    counted = set(rot.get("counted") or [])
    for s in stretches:
        if s.get("closed") and stretch_key(s) not in counted:
            counted.add(stretch_key(s))
            remember(rot, s)
            if s.get("profile") == rot["profile"]:
                rot["in_block"] = rot.get("in_block", 0) + 1
    # only stretches still stored can be counted again, so forget the others
    present = {stretch_key(s) for s in stretches}
    rot["counted"] = sorted(counted & present)
    last = stretches[-1] if stretches else None
    if last is not None and not last.get("closed"):
        # continue the open stretch with the profile it began with
        if last.get("profile") in PROFILES and last.get("profile") != rot["profile"] and rot.get("in_block", 0) == 0:
            rot["profile"] = last["profile"]
        return profile(rot["profile"])
    if rot.get("in_block", 0) >= BLOCK:
        rot["blocks_done"] = rot.get("blocks_done", 0) + 1
        rot["last_block"][rot["profile"]] = rot["blocks_done"]
        rot.setdefault("history", []).append({"profile": rot["profile"], "mode": rot.get("mode"),
                                              "stretches": rot["in_block"], "ended_at": last.get("ended_at") if last else None})
        rot["history"] = rot["history"][-40:]
        rot["profile"], rot["mode"] = _next_profile(rot)
        rot["in_block"] = 0
    return profile(rot["profile"])
