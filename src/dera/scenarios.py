"""Load synthetic scenario files from data/scenarios."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def load_scenarios(data_dir: Path) -> dict[str, dict[str, Any]]:
    scenarios: dict[str, dict[str, Any]] = {}
    for path in sorted((data_dir / "scenarios").glob("*.json")):
        scenario = json.loads(path.read_text(encoding="utf-8"))
        scenarios[scenario["scenario_id"]] = scenario
    if not scenarios:
        raise FileNotFoundError(f"No scenario files found in {data_dir / 'scenarios'}")
    return scenarios


def next_update(scenario: dict[str, Any], applied: list[str]) -> dict[str, Any] | None:
    for update in scenario.get("updates", []):
        if update["update_id"] not in applied:
            return update
    return None
