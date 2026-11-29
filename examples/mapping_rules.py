"""Example advanced rules: Python standard library plus injected status/is_missing.

Each named Patient-field function receives a dictionary-like row. Missing column
names behave like empty cells. Per-field functions override map_patient results.
"""

import math


def map_patient(row):
    values = {}
    for field in ("has_known_primary", "has_dist_met", "dist_met_path_confirmed",
                  "slnb_performed_success", "slnb_pos", "deep_penetration", "image_ln_pos"):
        values[field] = row[field]
    return values


def primary_size(row):
    value = row["primary_size"]
    if is_missing(value):
        return status.UNKNOWN
    number = float(value)
    if not math.isfinite(number):
        return status.UNKNOWN
    return number


STATUS_MAPPING = {"true": 1, "false": 0, "missing": -1}
