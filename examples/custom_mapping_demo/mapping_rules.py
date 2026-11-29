"""Demo rules for patients.csv in this directory.

Set tumor_size to Text so values such as '18 mm' reach the script unchanged.
Unlabelled numeric values are assumed to be in centimetres in this example.
The app supplies status, is_missing, is_int, is_number, is_text and is_bool.
"""

import re


def size_in_cm(value):
    """Custom helper accepting numeric values or text with mm/cm units."""
    if is_number(value):
        return float(value)
    if not is_text(value):
        return status.UNKNOWN

    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(mm|cm)", str(value).strip(), re.IGNORECASE)
    if not match:
        return status.UNKNOWN

    number = float(match.group(1))
    return number / 10 if match.group(2).lower() == "mm" else number


def map_patient(row):
    """Map multiple Patient fields together, including differently named columns."""
    columns = {
        "has_known_primary": "known_primary",
        "has_dist_met": "distant_met",
    }
    return {field: row[column] for field, column in columns.items()}


def primary_size(row):
    """A named field function computes this Patient field independently."""
    return size_in_cm(row["tumor_size"])


STATUS_MAPPING = {"true": 1, "false": 0, "missing": -1}
