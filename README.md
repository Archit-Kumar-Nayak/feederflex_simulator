# FeederFlex — AI-Powered Campus Energy Optimization & Management System

> **From Energy Monitoring to Intelligent Energy Decisions.**

**Live Demo:** https://feederflex-sh51.onrender.com  
**Repository:** https://github.com/Archit-Kumar-Nayak/feederflex_simulator

> **Note on Simulation:** The current deployment is a 100% software-simulated low-voltage DC prototype. All sensor, solar, battery, and load values are explicitly tagged as `simulated`.

---

## Overview

FeederFlex is an explainable energy decision-support prototype designed for campus and small-building microgrids. Rather than only displaying current power consumption, it:
1. **Monitors** low-voltage DC power flows (Solar PV, Battery, and categorized DC loads).
2. **Forecasts** short-term demand using a Moving Average model evaluated against a Persistence baseline (MAE & RMSE).
3. **Optimizes** flexible loads using a priority-based, battery-aware scheduler that protects critical loads and respects battery reserve limits.
4. **Explains** every recommendation in plain language (`Condition -> Constraint -> Action -> Expected Effect`).
5. **Visualizes** the hardware-to-software pipeline and an interactive 3D hardware twin in real time.

---

## Architecture

- **`hardware_sim.py`** — Models the low-voltage DC hardware layer: `SolarPVPanel`, `BatteryStorage`, `DCLoad` (`critical`, `medium`, `flexible`), `INA219Sensor` (`0x40`), and `ESP32Node` telemetry payloads.
- **`validator.py`** — Validates incoming JSON telemetry, enforces safe DC bounds (`0–30 V`, `0–50 A`, `0–2000 W`, `0–100% SOC`), and flags missing/stale readings.
- **`storage.py`** — SQLite persistence (`feederflex.db`) for storing and querying historical telemetry.
- **`simulation_engine.py`** — 24-step (6-hour, 15-min interval) energy-balance simulator comparing **Baseline** vs. **FeederFlex** across 6 scenarios:
  - `cloud_cover` (Sudden Cloud Cover)
  - `normal` (Normal Operation)
  - `demand_spike` (Demand Spike)
  - `low_battery` (Low Battery Reserve)
  - `tariff_change` (Peak Tariff Window)
  - `data_fault` (Missing/Stale Sensor Fail-Safe)
- **`app.py`** — Flask REST API (`/`, `/api/simulate`, `/api/telemetry`, `/api/latest`, `/api/history`).
- **`templates/index.html`** — Interactive dashboard with Chart.js, a live Hardware-to-Software Data Flow pipeline, and a Three.js 3D Hardware Twin.

---

## Run Locally

```bash
pip install -r requirements.txt
python app.py
```

Open **http://127.0.0.1:5000** in your browser.
