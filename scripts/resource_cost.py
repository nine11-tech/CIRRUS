"""Validate CIRRUS resource observations and explicit cost assumptions."""

import argparse
import json
import math
from pathlib import Path


ROLES = {"IaaS", "PaaS", "SaaS"}
UNITS = {"cpu_seconds", "memory_peak_mib", "storage_gib_hours", "requests"}


def report(data):
    if not isinstance(data, dict) or set(data) != {"observations", "assumptions"}:
        raise ValueError("Expected observations and assumptions")
    observations, assumptions = data["observations"], data["assumptions"]
    if not isinstance(observations, list) or not observations:
        raise ValueError("At least one observation is required")
    if not isinstance(assumptions, list):
        raise ValueError("Assumptions must be a list")
    assumption_keys = set()
    seen = set()
    for row in observations:
        if not isinstance(row, dict) or set(row) != {"workload", "component", "service_model", "unit", "value", "source", "source_type"}:
            raise ValueError("Invalid observation fields")
        if not all(isinstance(row[k], str) and row[k].strip() for k in ("workload", "component", "source")):
            raise ValueError("Observation provenance is required")
        if row["service_model"] not in ROLES or row["unit"] not in UNITS:
            raise ValueError("Unknown service model or unit")
        if row["source_type"] not in {"sample", "measured"}:
            raise ValueError("Unknown observation source type")
        value = row["value"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError("Observation must be finite and nonnegative")
        key = (row["workload"], row["component"], row["unit"])
        if key in seen:
            raise ValueError("Duplicate observation")
        seen.add(key)
    for row in assumptions:
        if not isinstance(row, dict) or set(row) != {"component", "unit", "rate", "currency", "basis"}:
            raise ValueError("Invalid assumption fields")
        if not all(isinstance(row[k], str) and row[k].strip() for k in ("component", "currency", "basis")):
            raise ValueError("Assumption provenance is required")
        if row["unit"] not in UNITS or isinstance(row["rate"], bool) or not isinstance(row["rate"], (int, float)) or not math.isfinite(row["rate"]) or row["rate"] < 0:
            raise ValueError("Invalid assumed rate")
        key = (row["component"], row["unit"], row["currency"])
        if key in assumption_keys:
            raise ValueError("Duplicate cost assumption for component, unit and currency")
        assumption_keys.add(key)
    estimates = []
    for observation in observations:
        for assumption in assumptions:
            if observation["component"] == assumption["component"] and observation["unit"] == assumption["unit"]:
                estimate = observation["value"] * assumption["rate"]
                if not math.isfinite(estimate):
                    raise ValueError("Derived cost estimate is not finite")
                estimates.append({"workload": observation["workload"], "component": observation["component"],
                                  "currency": assumption["currency"], "estimate": estimate,
                                  "assumption_basis": assumption["basis"]})
    return {"schema_version": 1, "observed": observations, "cost_assumptions": assumptions,
            "estimated_costs": estimates}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    args = parser.parse_args()
    print(json.dumps(report(json.loads(args.input.read_text())), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
