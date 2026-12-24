import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import run_all_languages as ral
orig = ral.ml.missing_items
def only_show(*a, **k):
    out, n = orig(*a, **k)
    return {c: [p for p in v if p.get("show")] for c, v in out.items() if any(p.get("show") for p in v)}, n
ral.ml.missing_items = only_show
ral.main()
