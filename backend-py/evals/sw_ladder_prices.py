r"""The SW ladder (app/sw_codex.py) and the auxiliary models (app/aux_models.py) against OpenRouter's catalog: what a typical
call of ours costs on each, and which models with tools and a long context cost less than a rung. A model is only worth moving
to after its quality was checked (verifier_eval.py, microagent_models_eval.py); this shows where to look.

  python evals/sw_ladder_prices.py     (any Python; the catalog is public, no key)"""
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from app import aux_models, sw_codex  # noqa: E402

CALL = {"input": 120_000, "cached": 0.9, "output": 1_000}   # a call of a working tab: long context, mostly from the cache


def cents(model):
    p = model["pricing"]
    price_in, price_out = float(p["prompt"]), float(p["completion"])
    price_cache = float(p.get("input_cache_read") or p["prompt"])
    return 100 * (CALL["input"] * (1 - CALL["cached"]) * price_in + CALL["input"] * CALL["cached"] * price_cache
                  + CALL["output"] * price_out)


def main():
    data = json.load(urllib.request.urlopen("https://openrouter.ai/api/v1/models", timeout=60))["data"]
    catalog = {m["id"]: m for m in data}
    used = [(f"rung {i + 1}", m) for i, m in enumerate(sw_codex.RUNGS)]
    used += [("verifier", sw_codex.VERIFIER), ("narrator", aux_models.NANO)]
    for role, name in used:
        m = catalog.get(name)
        print(f"{role:9} {name:40} {f'{cents(m):6.3f} cents/call' if m else 'NOT IN THE CATALOG'}")
    cheapest = cents(catalog[sw_codex.RUNGS[0]]) if sw_codex.RUNGS[0] in catalog else 1.0
    rows = sorted((cents(m), i) for i, m in catalog.items()
                  if ":" not in i and not i.startswith("~") and "tools" in (m.get("supported_parameters") or [])
                  and (m.get("context_length") or 0) >= 200_000 and float(m["pricing"]["prompt"]) > 0)
    print(f"\ncheaper than the cheapest rung ({cheapest:.3f}), tools and 200k context:")
    for cost, name in [r for r in rows if r[0] < cheapest][:8]:
        print(f"  {name:44} {cost:6.3f}")


main()
