from __future__ import annotations

from typing import Any, Dict, List, Tuple


def validate_and_normalize(payload: Dict[str, Any]) -> Tuple[bool, Dict[str, Any], List[str]]:
    """
    Validates incoming ESP32 / simulated telemetry against DC bounds and
    enforces the FeederFlex non-negative sign convention.
    """
    errors: List[str] = []
    if not isinstance(payload, dict):
        return False, {}, ["Payload must be a JSON object"]

    for req in ("timestamp", "device_id", "source"):
        if not payload.get(req):
            errors.append(f"Missing required field: {req}")

    if errors:
        return False, {}, errors

    cleaned = dict(payload)
    fault_flag = False

    def check_bound(key: str, low: float, high: float) -> None:
        nonlocal fault_flag
        val = cleaned.get(key)
        if val is None:
            fault_flag = True
            return
        try:
            num = float(val)
            if num < low or num > high:
                errors.append(f"{key}={num} out of bounds [{low}, {high}]")
            else:
                cleaned[key] = round(num, 3)
        except (TypeError, ValueError):
            errors.append(f"{key} must be numeric")

    check_bound("voltage_v", 0.0, 30.0)
    check_bound("current_a", 0.0, 50.0)
    check_bound("power_w", 0.0, 2000.0)
    if cleaned.get("solar_power_w") is not None:
        check_bound("solar_power_w", 0.0, 2000.0)
    if cleaned.get("battery_soc_pct") is not None:
        check_bound("battery_soc_pct", 0.0, 100.0)

    if errors:
        return False, {}, errors

    cleaned["fault_flag"] = fault_flag
    return True, cleaned, []
