from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional, Any


IST = timezone(timedelta(hours=5, minutes=30))


@dataclass
class DCLoad:
    load_id: str
    name: str
    category: str  # "critical" | "medium" | "flexible"
    priority: int  # 1 = highest (critical), 2 = medium, 3 = flexible
    rated_power_w: float
    actual_power_w: float
    status: str = "active"  # "active" | "reduced" | "deferred"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SolarPVPanel:
    rated_peak_w: float = 600.0
    irradiance_w_m2: float = 800.0
    cloud_factor: float = 1.0  # 1.0 = clear sky, 0.25 = heavy cloud
    bus_voltage_v: float = 12.6

    def generate_power_w(self) -> float:
        power = self.rated_peak_w * (self.irradiance_w_m2 / 1000.0) * self.cloud_factor
        return round(max(0.0, power), 2)


@dataclass
class BatteryStorage:
    capacity_wh: float = 1000.0
    soc_pct: float = 68.0
    reserve_pct: float = 20.0
    max_pct: float = 95.0
    max_power_w: float = 150.0
    status: str = "idle"  # "charging" | "discharging" | "idle"
    power_w: float = 0.0

    def step(self, net_power_w: float, dt_hours: float = 0.25) -> Dict[str, float]:
        """
        Positive net_power_w -> surplus solar available to charge.
        Negative net_power_w -> deficit; discharge battery down to reserve_pct.
        """
        bat_chg_w = 0.0
        bat_dis_w = 0.0

        if net_power_w > 0:
            max_chg = min(
                self.max_power_w,
                max(0.0, (self.max_pct - self.soc_pct) / 100.0 * self.capacity_wh / dt_hours),
            )
            bat_chg_w = min(net_power_w, max_chg)
            self.status = "charging" if bat_chg_w > 0 else "idle"
            self.power_w = round(bat_chg_w, 2)
        elif net_power_w < 0:
            needed = -net_power_w
            max_dis = min(
                self.max_power_w,
                max(0.0, (self.soc_pct - self.reserve_pct) / 100.0 * self.capacity_wh / dt_hours),
            )
            bat_dis_w = min(needed, max_dis)
            self.status = "discharging" if bat_dis_w > 0 else "idle"
            self.power_w = round(bat_dis_w, 2)
        else:
            self.status = "idle"
            self.power_w = 0.0

        self.soc_pct += (bat_chg_w - bat_dis_w) * dt_hours / self.capacity_wh * 100.0
        self.soc_pct = round(max(0.0, min(100.0, self.soc_pct)), 2)

        return {
            "bat_chg_w": round(bat_chg_w, 2),
            "bat_dis_w": round(bat_dis_w, 2),
            "soc_pct": self.soc_pct,
            "status": self.status,
        }


@dataclass
class INA219Sensor:
    i2c_address: str = "0x40"
    bus_voltage_v: float = 12.2
    healthy: bool = True

    def read(self, total_load_w: float) -> Optional[Dict[str, Any]]:
        if not self.healthy:
            return None
        current_a = total_load_w / self.bus_voltage_v if self.bus_voltage_v > 0 else 0.0
        return {
            "i2c_address": self.i2c_address,
            "voltage_v": round(self.bus_voltage_v, 2),
            "current_a": round(current_a, 3),
            "power_w": round(total_load_w, 2),
            "healthy": True,
        }


class ESP32Node:
    def __init__(self, device_id: str = "esp32-01"):
        self.device_id = device_id
        self.wifi_connected = True
        self.rssi_dbm = -58
        self.post_interval_sec = 5

    def build_telemetry_payload(
        self,
        ina_reading: Optional[Dict[str, Any]],
        solar_w: Optional[float],
        battery: BatteryStorage,
        loads: List[DCLoad],
    ) -> Dict[str, Any]:
        timestamp = datetime.now(IST).isoformat(timespec="seconds")
        return {
            "timestamp": timestamp,
            "device_id": self.device_id,
            "source": "simulated",
            "voltage_v": ina_reading["voltage_v"] if ina_reading else None,
            "current_a": ina_reading["current_a"] if ina_reading else None,
            "power_w": ina_reading["power_w"] if ina_reading else None,
            "solar_power_w": solar_w,
            "battery_soc_pct": battery.soc_pct,
            "battery_status": battery.status,
            "soc_source": "simulated",
            "loads": [ld.to_dict() for ld in loads],
            "esp32_status": {
                "wifi_connected": self.wifi_connected,
                "rssi_dbm": self.rssi_dbm,
                "i2c_sensor_ok": ina_reading is not None,
                "i2c_address": "0x40",
                "post_interval_sec": self.post_interval_sec,
            },
        }
