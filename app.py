from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Any
from flask import Flask, jsonify, render_template, request
from storage import save_telemetry, get_latest_telemetry, get_history
from validator import validate_and_normalize
from simulation_engine import run_expanded_simulation

app = Flask(__name__)

# ==============================================================================
# FeederFlex Configuration & Assumptions (Explicitly Stated for Demo)
# ==============================================================================
BATTERY_CAPACITY_WH = 1000.0
BATTERY_MAX_POWER_W = 150.0
BATTERY_RESERVE_PCT = 20.0
BATTERY_MAX_PCT = 95.0
PEAK_GRID_THRESHOLD_W = 250.0
DT_HOURS = 0.25  # 15-minute intervals

TARIFF_NORMAL_INR_PER_KWH = 6.5
TARIFF_PEAK_INR_PER_KWH = 10.5

# Load breakdown (W)
CRITICAL_LOAD_W = 200.0   # Emergency lighting, servers (Never shed)
MEDIUM_LOAD_W = 120.0     # Cooling fans (Can be reduced by 50% if needed)
FLEXIBLE_LOAD_W = 100.0   # Demo / non-essential load (Can be shifted)


@dataclass
class SimulationState:
    scenario: str = "cloud_cover"
    step: int = 0
    tariff_mode: str = "normal"


state = SimulationState()


def generate_scenario_profile(scenario: str) -> List[Dict[str, Any]]:
    """
    Generate a 12-step (3-hour, 15-min interval) profile for each scenario.
    All values are explicitly tagged as 'simulated'.
    """
    steps = []
    base_times = [
        "10:00", "10:15", "10:30", "10:45",
        "11:00", "11:15", "11:30", "11:45",
        "12:00", "12:15", "12:30", "12:45",
    ]

    for i, t in enumerate(base_times):
        # Default moderate profile
        solar = 450.0 + 120.0 * math.sin(math.pi * i / 11.0)
        critical = CRITICAL_LOAD_W
        medium = MEDIUM_LOAD_W
        flexible = FLEXIBLE_LOAD_W if 2 <= i <= 9 else 0.0
        soc_init = 68.0
        fault = False
        tariff = TARIFF_NORMAL_INR_PER_KWH

        if scenario == "cloud_cover":
            # Sudden cloud cover at step 4-7 (11:00 - 11:45)
            if 4 <= i <= 7:
                solar = 140.0
            if i == 5:
                flexible = FLEXIBLE_LOAD_W + 40.0  # Extra flexible request

        elif scenario == "demand_spike":
            if 4 <= i <= 6:
                medium = MEDIUM_LOAD_W + 140.0  # Sudden HVAC/fan spike
                flexible = FLEXIBLE_LOAD_W

        elif scenario == "low_battery":
            soc_init = 22.0  # Near 20% reserve
            solar = 180.0

        elif scenario == "tariff_change":
            if 4 <= i <= 7:
                tariff = TARIFF_PEAK_INR_PER_KWH

        elif scenario == "data_fault":
            if i == 5:
                fault = True
                solar = None  # Missing sensor reading

        steps.append({
            "step": i,
            "time": t,
            "solar_w": round(solar, 1) if solar is not None else None,
            "critical_w": critical,
            "medium_w": medium,
            "flexible_w": flexible,
            "soc_init_pct": soc_init,
            "tariff_inr": tariff,
            "fault": fault,
            "source": "simulated",
        })
    return steps


def run_simulation(scenario: str) -> Dict[str, Any]:
    """
    Runs both Baseline (no intelligent scheduling) and FeederFlex (priority +
    battery-aware + solar-aware scheduling) on the exact same input profile.
    """
    profile = generate_scenario_profile(scenario)

    baseline_soc = profile[0]["soc_init_pct"]
    opt_soc = profile[0]["soc_init_pct"]

    last_good_solar = 400.0
    deferred_flex_w = 0.0

    results = []
    actual_loads = []
    persistence_preds = []
    ma_preds = []

    for i, row in enumerate(profile):
        # Handle data fault safely
        fault = row["fault"]
        if fault or row["solar_w"] is None:
            solar_w = last_good_solar
        else:
            solar_w = row["solar_w"]
            last_good_solar = solar_w

        raw_load = row["critical_w"] + row["medium_w"] + row["flexible_w"]
        actual_loads.append(raw_load)

        # Forecasting: Persistence vs Moving Average
        if i == 0:
            p_pred = raw_load
            m_pred = raw_load
        else:
            p_pred = actual_loads[i - 1]
            window = actual_loads[max(0, i - 3):i]
            m_pred = sum(window) / len(window)
        persistence_preds.append(p_pred)
        ma_preds.append(m_pred)

        # ------------------------------------------------------------------
        # 1. BASELINE (No smart scheduling, runs everything as requested)
        # ------------------------------------------------------------------
        b_load = raw_load
        b_net = solar_w - b_load
        b_bat_chg = 0.0
        b_bat_dis = 0.0
        b_unused = 0.0
        b_grid = 0.0

        if b_net >= 0:
            max_chg = min(BATTERY_MAX_POWER_W, (BATTERY_MAX_PCT - baseline_soc) / 100.0 * BATTERY_CAPACITY_WH / DT_HOURS)
            b_bat_chg = min(b_net, max(0.0, max_chg))
            b_unused = b_net - b_bat_chg
        else:
            needed = -b_net
            max_dis = min(BATTERY_MAX_POWER_W, (baseline_soc - 10.0) / 100.0 * BATTERY_CAPACITY_WH / DT_HOURS)
            b_bat_dis = min(needed, max(0.0, max_dis))
            b_grid = needed - b_bat_dis

        baseline_soc += (b_bat_chg - b_bat_dis) * DT_HOURS / BATTERY_CAPACITY_WH * 100.0
        baseline_soc = max(0.0, min(100.0, baseline_soc))

        # ------------------------------------------------------------------
        # 2. FEEDERFLEX (Priority + Battery Reserve + Solar-Aware Rules)
        # ------------------------------------------------------------------
        crit_w = row["critical_w"]
        med_w = row["medium_w"]
        flex_w = row["flexible_w"] + deferred_flex_w
        deferred_flex_w = 0.0

        # Check next-step solar forecast (lookahead 1 step)
        next_solar = profile[i + 1]["solar_w"] if i + 1 < len(profile) and profile[i + 1]["solar_w"] is not None else solar_w
        solar_dropping = next_solar < solar_w - 80.0 or solar_w < 220.0
        high_tariff = row["tariff_inr"] > TARIFF_NORMAL_INR_PER_KWH
        low_soc = opt_soc <= BATTERY_RESERVE_PCT + 5.0

        action = "Maintain normal schedule"
        condition = "Solar generation and battery SOC are within normal bounds"
        constraint = "All load classes permitted"
        effect = "Balanced renewable usage and grid import"
        flex_shifted_w = 0.0

        if fault:
            condition = "Sensor reading missing or stale (Data Fault)"
            constraint = "Fail-safe rule: protect critical loads, hold last good solar"
            action = "Use last valid solar reading and defer non-essential flexible load"
            effect = "Zero crash; critical loads remain 100% supplied"
            flex_shifted_w = flex_w
            deferred_flex_w = flex_w
            flex_w = 0.0
        elif low_soc and flex_w > 0:
            condition = f"Battery SOC ({opt_soc:.1f}%) is near reserve ({BATTERY_RESERVE_PCT:.0f}%)"
            constraint = "Battery reserve constraint: forbid discharge for flexible loads"
            action = f"Postpone {flex_w:.0f} W flexible load"
            effect = "Prevents battery reserve violation and protects critical loads"
            flex_shifted_w = flex_w
            deferred_flex_w = flex_w
            flex_w = 0.0
        elif (solar_dropping or high_tariff) and flex_w > 0:
            condition = "Solar output is low/dropping" if solar_dropping else f"Peak tariff active (₹{row['tariff_inr']}/kWh)"
            constraint = "Critical loads protected; flexible load window allows deferral"
            action = f"Shift {flex_w:.0f} W flexible load to higher-solar / lower-tariff window"
            effect = "Reduces peak grid import and electricity cost"
            flex_shifted_w = flex_w
            deferred_flex_w = flex_w
            flex_w = 0.0
        elif med_w > MEDIUM_LOAD_W and (solar_w < crit_w + med_w):
            # Demand spike handling
            reduction = min(60.0, med_w - MEDIUM_LOAD_W)
            med_w -= reduction
            condition = "Sudden demand spike detected"
            constraint = "Peak grid threshold & medium-load reduction limit"
            action = f"Trim medium-priority load by {reduction:.0f} W"
            effect = "Caps peak demand below baseline"

        o_load = crit_w + med_w + flex_w
        o_net = solar_w - o_load
        o_bat_chg = 0.0
        o_bat_dis = 0.0
        o_unused = 0.0
        o_grid = 0.0

        if o_net >= 0:
            max_chg = min(BATTERY_MAX_POWER_W, (BATTERY_MAX_PCT - opt_soc) / 100.0 * BATTERY_CAPACITY_WH / DT_HOURS)
            o_bat_chg = min(o_net, max(0.0, max_chg))
            o_unused = o_net - o_bat_chg
        else:
            needed = -o_net
            # Respect reserve threshold strictly
            max_dis = min(BATTERY_MAX_POWER_W, max(0.0, (opt_soc - BATTERY_RESERVE_PCT) / 100.0 * BATTERY_CAPACITY_WH / DT_HOURS))
            o_bat_dis = min(needed, max_dis)
            o_grid = needed - o_bat_dis

        opt_soc += (o_bat_chg - o_bat_dis) * DT_HOURS / BATTERY_CAPACITY_WH * 100.0
        opt_soc = max(0.0, min(100.0, opt_soc))

        results.append({
            "step": i,
            "time": row["time"],
            "source": "simulated",
            "fault": fault,
            "solar_w": round(solar_w, 1),
            "tariff_inr": row["tariff_inr"],
            "forecast_ma_w": round(m_pred, 1),
            "forecast_persistence_w": round(p_pred, 1),
            "baseline": {
                "load_w": round(b_load, 1),
                "grid_w": round(b_grid, 1),
                "bat_chg_w": round(b_bat_chg, 1),
                "bat_dis_w": round(b_bat_dis, 1),
                "unused_w": round(b_unused, 1),
                "soc_pct": round(baseline_soc, 1),
            },
            "optimized": {
                "load_w": round(o_load, 1),
                "grid_w": round(o_grid, 1),
                "bat_chg_w": round(o_bat_chg, 1),
                "bat_dis_w": round(o_bat_dis, 1),
                "unused_w": round(o_unused, 1),
                "soc_pct": round(opt_soc, 1),
                "flex_shifted_w": round(flex_shifted_w, 1),
            },
            "explanation": {
                "condition": condition,
                "constraint": constraint,
                "action": action,
                "effect": effect,
                "full_text": f"{condition} -> {constraint} -> {action} -> {effect}.",
            },
        })

    # Compute summary metrics
    b_grid_kwh = sum(r["baseline"]["grid_w"] * DT_HOURS / 1000.0 for r in results)
    o_grid_kwh = sum(r["optimized"]["grid_w"] * DT_HOURS / 1000.0 for r in results)
    b_peak_kw = max(r["baseline"]["grid_w"] for r in results) / 1000.0
    o_peak_kw = max(r["optimized"]["grid_w"] for r in results) / 1000.0
    b_cost = sum((r["baseline"]["grid_w"] * DT_HOURS / 1000.0) * r["tariff_inr"] for r in results)
    o_cost = sum((r["optimized"]["grid_w"] * DT_HOURS / 1000.0) * r["tariff_inr"] for r in results)
    shifted_kwh = sum(r["optimized"]["flex_shifted_w"] * DT_HOURS / 1000.0 for r in results)

    # Forecast MAE & RMSE (excluding step 0)
    errors_p = [abs(actual_loads[i] - persistence_preds[i]) for i in range(1, len(actual_loads))]
    errors_m = [abs(actual_loads[i] - ma_preds[i]) for i in range(1, len(actual_loads))]
    mae_p = sum(errors_p) / len(errors_p)
    mae_m = sum(errors_m) / len(errors_m)

    return {
        "scenario": scenario,
        "steps": results,
        "summary": {
            "baseline_grid_kwh": round(b_grid_kwh, 3),
            "optimized_grid_kwh": round(o_grid_kwh, 3),
            "baseline_peak_kw": round(b_peak_kw, 3),
            "optimized_peak_kw": round(o_peak_kw, 3),
            "baseline_cost_inr": round(b_cost, 2),
            "optimized_cost_inr": round(o_cost, 2),
            "flex_shifted_kwh": round(shifted_kwh, 3),
            "forecast_mae_persistence_w": round(mae_p, 1),
            "forecast_mae_ma_w": round(mae_m, 1),
        },
    }


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/simulate", methods=["GET"])
def api_simulate():
    scenario = request.args.get("scenario", state.scenario)
    state.scenario = scenario
    data = run_expanded_simulation(scenario)
    return jsonify(data)


@app.route("/api/telemetry", methods=["POST"])
def api_telemetry():
    payload = request.get_json(silent=True)
    ok, cleaned, errors = validate_and_normalize(payload)
    if not ok:
        return jsonify({"status": "rejected", "errors": errors}), 400
    row_id = save_telemetry(cleaned)
    return jsonify({"status": "accepted", "id": row_id, "fault_flag": cleaned["fault_flag"]}), 201


@app.route("/api/latest", methods=["GET"])
def api_latest():
    latest = get_latest_telemetry()
    if not latest:
        return jsonify({"status": "empty", "data": None}), 200
    return jsonify({"status": "ok", "data": latest}), 200


@app.route("/api/history", methods=["GET"])
def api_history():
    limit = request.args.get("limit", default=50, type=int)
    return jsonify({"status": "ok", "count": len(get_history(limit)), "data": get_history(limit)}), 200


if __name__ == "__main__":
    app.run(debug=True, port=5000)
