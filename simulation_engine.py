from __future__ import annotations

import math
from typing import Any, Dict, List

BATTERY_CAPACITY_WH = 1000.0
BATTERY_MAX_POWER_W = 150.0
BATTERY_RESERVE_PCT = 20.0
BATTERY_MAX_PCT = 95.0
DT_HOURS = 0.25  # 15-minute intervals

TARIFF_NORMAL_INR_PER_KWH = 6.5
TARIFF_PEAK_INR_PER_KWH = 10.5

CRITICAL_LOAD_W = 200.0
MEDIUM_LOAD_W = 120.0
FLEXIBLE_LOAD_W = 100.0


def generate_24step_profile(scenario: str) -> List[Dict[str, Any]]:
    """
    Generate a 24-step (6-hour, 08:00-13:45, 15-min interval) realistic profile.
    All values are explicitly tagged as 'simulated'.
    """
    steps: List[Dict[str, Any]] = []
    for i in range(24):
        hour = 8 + (i * 15) // 60
        minute = (i * 15) % 60
        t_str = f"{hour:02d}:{minute:02d}"

        # Realistic midday solar bell curve (peaking around 11:30-12:30)
        solar = 180.0 + 420.0 * math.sin(math.pi * i / 23.0)
        critical = CRITICAL_LOAD_W
        medium = MEDIUM_LOAD_W + (20.0 if 10 <= i <= 18 else 0.0)
        flexible = FLEXIBLE_LOAD_W if 6 <= i <= 19 else 0.0
        soc_init = 68.0
        fault = False
        tariff = TARIFF_NORMAL_INR_PER_KWH

        if scenario == "cloud_cover":
            if 10 <= i <= 14:
                solar = 135.0
            if i == 12:
                flexible = FLEXIBLE_LOAD_W + 40.0

        elif scenario == "demand_spike":
            if 10 <= i <= 13:
                medium = MEDIUM_LOAD_W + 150.0
                flexible = FLEXIBLE_LOAD_W

        elif scenario == "low_battery":
            soc_init = 22.0
            solar = 170.0 + 60.0 * math.sin(math.pi * i / 23.0)

        elif scenario == "tariff_change":
            if 10 <= i <= 15:
                tariff = TARIFF_PEAK_INR_PER_KWH

        elif scenario == "data_fault":
            if i in (11, 12):
                fault = True
                solar = None

        steps.append({
            "step": i,
            "time": t_str,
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


def run_expanded_simulation(scenario: str) -> Dict[str, Any]:
    profile = generate_24step_profile(scenario)
    baseline_soc = profile[0]["soc_init_pct"]
    opt_soc = profile[0]["soc_init_pct"]

    last_good_solar = 350.0
    deferred_flex_w = 0.0

    results: List[Dict[str, Any]] = []
    alerts: List[Dict[str, str]] = []
    actual_loads: List[float] = []
    persistence_preds: List[float] = []
    ma_preds: List[float] = []

    for i, row in enumerate(profile):
        fault = row["fault"]
        if fault or row["solar_w"] is None:
            solar_w = last_good_solar
            alerts.append({"time": row["time"], "level": "warning", "message": "INA219/PV sensor reading missing; holding last valid value."})
        else:
            solar_w = row["solar_w"]
            last_good_solar = solar_w

        raw_load = row["critical_w"] + row["medium_w"] + row["flexible_w"]
        actual_loads.append(raw_load)

        if i == 0:
            p_pred = raw_load
            m_pred = raw_load
        else:
            p_pred = actual_loads[i - 1]
            window = actual_loads[max(0, i - 3):i]
            m_pred = sum(window) / len(window)
        persistence_preds.append(p_pred)
        ma_preds.append(m_pred)

        # Baseline
        b_load = raw_load
        b_net = solar_w - b_load
        b_bat_chg = b_bat_dis = b_unused = b_grid = 0.0
        if b_net >= 0:
            max_chg = min(BATTERY_MAX_POWER_W, (BATTERY_MAX_PCT - baseline_soc) / 100.0 * BATTERY_CAPACITY_WH / DT_HOURS)
            b_bat_chg = min(b_net, max(0.0, max_chg))
            b_unused = b_net - b_bat_chg
        else:
            needed = -b_net
            max_dis = min(BATTERY_MAX_POWER_W, (baseline_soc - 10.0) / 100.0 * BATTERY_CAPACITY_WH / DT_HOURS)
            b_bat_dis = min(needed, max(0.0, max_dis))
            b_grid = needed - b_bat_dis
        baseline_soc = max(0.0, min(100.0, baseline_soc + (b_bat_chg - b_bat_dis) * DT_HOURS / BATTERY_CAPACITY_WH * 100.0))

        # FeederFlex
        crit_w = row["critical_w"]
        med_w = row["medium_w"]
        flex_w = row["flexible_w"] + deferred_flex_w
        deferred_flex_w = 0.0

        next_solar = profile[i + 1]["solar_w"] if i + 1 < len(profile) and profile[i + 1]["solar_w"] is not None else solar_w
        solar_dropping = next_solar < solar_w - 80.0 or solar_w < 220.0
        high_tariff = row["tariff_inr"] > TARIFF_NORMAL_INR_PER_KWH
        low_soc = opt_soc <= BATTERY_RESERVE_PCT + 5.0

        action = "Maintain normal schedule"
        condition = "Solar generation and battery SOC are within normal bounds"
        constraint = "All load classes permitted"
        effect = "Balanced renewable usage and grid import"
        flex_shifted_w = 0.0
        flex_status = "active" if flex_w > 0 else "idle"
        med_status = "active"

        if fault:
            condition = "Sensor reading missing or stale (Data Fault)"
            constraint = "Fail-safe rule: protect critical loads, hold last good solar"
            action = "Use last valid solar reading and defer non-essential flexible load"
            effect = "Zero crash; critical loads remain 100% supplied"
            flex_shifted_w = flex_w
            deferred_flex_w = flex_w
            flex_w = 0.0
            flex_status = "deferred"
        elif low_soc and flex_w > 0:
            condition = f"Battery SOC ({opt_soc:.1f}%) is near reserve ({BATTERY_RESERVE_PCT:.0f}%)"
            constraint = "Battery reserve constraint: forbid discharge for flexible loads"
            action = f"Postpone {flex_w:.0f} W flexible load"
            effect = "Prevents battery reserve violation and protects critical loads"
            flex_shifted_w = flex_w
            deferred_flex_w = flex_w
            flex_w = 0.0
            flex_status = "deferred"
            alerts.append({"time": row["time"], "level": "info", "message": f"Battery near reserve ({opt_soc:.1f}%); flexible load deferred."})
        elif (solar_dropping or high_tariff) and flex_w > 0:
            condition = "Solar output is low/dropping" if solar_dropping else f"Peak tariff active (₹{row['tariff_inr']}/kWh)"
            constraint = "Critical loads protected; flexible load window allows deferral"
            action = f"Shift {flex_w:.0f} W flexible load to higher-solar / lower-tariff window"
            effect = "Reduces peak grid import and electricity cost"
            flex_shifted_w = flex_w
            deferred_flex_w = flex_w
            flex_w = 0.0
            flex_status = "deferred"
        elif med_w > MEDIUM_LOAD_W + 20.0 and (solar_w < crit_w + med_w):
            reduction = min(60.0, med_w - MEDIUM_LOAD_W)
            med_w -= reduction
            med_status = "reduced"
            condition = "Sudden demand spike detected"
            constraint = "Peak grid threshold & medium-load reduction limit"
            action = f"Trim medium-priority load by {reduction:.0f} W"
            effect = "Caps peak demand below baseline"

        o_load = crit_w + med_w + flex_w
        o_net = solar_w - o_load
        o_bat_chg = o_bat_dis = o_unused = o_grid = 0.0
        if o_net >= 0:
            max_chg = min(BATTERY_MAX_POWER_W, (BATTERY_MAX_PCT - opt_soc) / 100.0 * BATTERY_CAPACITY_WH / DT_HOURS)
            o_bat_chg = min(o_net, max(0.0, max_chg))
            o_unused = o_net - o_bat_chg
        else:
            needed = -o_net
            max_dis = min(BATTERY_MAX_POWER_W, max(0.0, (opt_soc - BATTERY_RESERVE_PCT) / 100.0 * BATTERY_CAPACITY_WH / DT_HOURS))
            o_bat_dis = min(needed, max_dis)
            o_grid = needed - o_bat_dis

        opt_soc = max(0.0, min(100.0, opt_soc + (o_bat_chg - o_bat_dis) * DT_HOURS / BATTERY_CAPACITY_WH * 100.0))
        bus_v = 12.4 if o_bat_chg > 0 else (12.0 if o_bat_dis > 0 else 12.2)
        bus_i = o_load / bus_v

        results.append({
            "step": i,
            "time": row["time"],
            "source": "simulated",
            "fault": fault,
            "solar_w": round(solar_w, 1),
            "tariff_inr": row["tariff_inr"],
            "forecast_ma_w": round(m_pred, 1),
            "forecast_persistence_w": round(p_pred, 1),
            "hardware": {
                "bus_voltage_v": bus_v,
                "bus_current_a": round(bus_i, 2),
                "ina219_addr": "0x40",
                "esp32_rssi_dbm": -58,
                "loads": {
                    "critical": {"w": crit_w, "status": "active"},
                    "medium": {"w": med_w, "status": med_status},
                    "flexible": {"w": flex_w, "status": flex_status},
                },
            },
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

    b_grid_kwh = sum(r["baseline"]["grid_w"] * DT_HOURS / 1000.0 for r in results)
    o_grid_kwh = sum(r["optimized"]["grid_w"] * DT_HOURS / 1000.0 for r in results)
    b_peak_kw = max(r["baseline"]["grid_w"] for r in results) / 1000.0
    o_peak_kw = max(r["optimized"]["grid_w"] for r in results) / 1000.0
    b_cost = sum((r["baseline"]["grid_w"] * DT_HOURS / 1000.0) * r["tariff_inr"] for r in results)
    o_cost = sum((r["optimized"]["grid_w"] * DT_HOURS / 1000.0) * r["tariff_inr"] for r in results)
    shifted_kwh = sum(r["optimized"]["flex_shifted_w"] * DT_HOURS / 1000.0 for r in results)

    err_p = [actual_loads[i] - persistence_preds[i] for i in range(1, len(actual_loads))]
    err_m = [actual_loads[i] - ma_preds[i] for i in range(1, len(actual_loads))]
    mae_p = sum(abs(e) for e in err_p) / len(err_p)
    mae_m = sum(abs(e) for e in err_m) / len(err_m)
    rmse_p = math.sqrt(sum(e * e for e in err_p) / len(err_p))
    rmse_m = math.sqrt(sum(e * e for e in err_m) / len(err_m))

    return {
        "scenario": scenario,
        "steps": results,
        "alerts": alerts,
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
            "forecast_rmse_persistence_w": round(rmse_p, 1),
            "forecast_rmse_ma_w": round(rmse_m, 1),
        },
    }
