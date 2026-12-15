"""Engagement lead score (0-100) from activity data.

score = min(100, sum over activity types of min(cap_t, sum_i w_t * 0.5 ** (age_i / half_life)))

* Weight  = strength of buying intent (a demo request is worth 15 web visits).
* Decay   = a half-life, so last week's demo request outranks last year's.
* Cap     = per type, so 40 newsletter opens cannot make anyone sales-ready.
Activities after ``as_of`` or older than ``lookback_days`` are ignored.
"""
from __future__ import annotations

import datetime as dt
from typing import Dict, Iterable, Tuple


def score_activities(activities: Iterable[dict], as_of: dt.date,
                     scoring_cfg: dict) -> Tuple[int, Dict[str, float]]:
    weights = scoring_cfg["weights"]
    caps = scoring_cfg["caps"]
    half_life = float(scoring_cfg["half_life_days"])
    lookback = int(scoring_cfg["lookback_days"])
    per_type: Dict[str, float] = {}
    for a in activities:
        age = (as_of - a["activity_date"]).days
        if age < 0 or age > lookback:
            continue
        t = a["activity_type"]
        per_type[t] = per_type.get(t, 0.0) + weights.get(t, 0) * 0.5 ** (age / half_life)
    breakdown = {t: round(min(v, caps.get(t, v)), 1) for t, v in sorted(per_type.items())}
    total = min(float(scoring_cfg.get("max_score", 100)), sum(breakdown.values()))
    return int(round(total)), breakdown
