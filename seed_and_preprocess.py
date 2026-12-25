"""Synthetic data generation, preprocessing, and T-SQL loading for SmartMaint.

Assumes the SmartMaint database and tables were already created using your T-SQL script.
"""

from __future__ import annotations

import difflib
import random
import re
from datetime import datetime, timedelta

import numpy as np
import pyodbc

from db_config import get_connection


def normalize_name(name: str) -> str:
    """Normalize raw spare part strings for duplicate detection."""
    cleaned = name.lower().strip()
    cleaned = re.sub(r"\bhyd\.?\b", "hydraulic", cleaned)
    cleaned = re.sub(r"\bbrg\.?\b", "bearing", cleaned)
    cleaned = re.sub(r"\bsens\.?\b", "sensor", cleaned)
    cleaned = re.sub(r"[^a-z0-9]+", " ", cleaned)
    return " ".join(sorted(cleaned.split()))


def match_raw_part_name(
    raw_name: str, canonical_parts: list[tuple[str, str]]
) -> tuple[str, float]:
    """Match a potentially messy part name to its canonical part_id."""
    norm_raw = normalize_name(raw_name)
    best_id = canonical_parts[0][0]
    best_score = 0.0
    for part_id, canonical_name in canonical_parts:
        score = difflib.SequenceMatcher(
            None, norm_raw, normalize_name(canonical_name)
        ).ratio()
        if score > best_score:
            best_score = score
            best_id = part_id
    return best_id, round(best_score, 3)


def classify_activity_group(notes: str, maintenance_type: str) -> str:
    """Group maintenance activities based on text patterns in maintenance notes."""
    text = notes.lower()
    if any(k in text for k in ["bearing", "spindle", "vibration", "alignment"]):
        return "Spindle & Bearing Service"
    if any(k in text for k in ["seal", "leak", "hydraulic", "valve", "pressure"]):
        return "Hydraulic & Seal Repair"
    if any(k in text for k in ["belt", "drive", "pulley", "tension", "motor"]):
        return "Drive & Motor Service"
    if any(k in text for k in ["temp", "thermal", "sensor", "overheat", "thermocouple"]):
        return "Thermal & Sensor Calibration"
    if maintenance_type == "Preventive":
        return "Filter & Lubrication PM"
    return "General Mechanical Repair"


def _clear_tables(cursor: pyodbc.Cursor) -> None:
    """Clear tables in child-to-parent foreign-key order."""
    tables_in_order = [
        "dbo.demand_forecasts_and_alerts",
        "dbo.maintenance_priorities",
        "dbo.equipment_readings",
        "dbo.work_order_parts",
        "dbo.work_orders",
        "dbo.production_schedules",
        "dbo.vendor_parts",
        "dbo.vendors",
        "dbo.asset_spare_parts",
        "dbo.part_aliases",
        "dbo.spare_parts",
        "dbo.assets",
    ]
    for tbl in tables_in_order:
        cursor.execute(f"DELETE FROM {tbl};")


def _insert_many(cursor: pyodbc.Cursor, sql: str, rows: list[tuple]) -> None:
    if not rows:
        return
    cursor.fast_executemany = True
    cursor.executemany(sql, rows)


def seed_smartmaint_database(
    conn: pyodbc.Connection | None = None,
    seed: int = 42,
    demand_multiplier: float = 1.0,
    supplier_delay_shock: float = 1.0,
) -> None:
    """Populate SmartMaint SQL Server tables with preprocessed synthetic manufacturing data."""
    owns_conn = conn is None
    if owns_conn:
        conn = get_connection()

    rng = random.Random(seed)
    np_rng = np.random.default_rng(seed)
    anchor_date = datetime(2026, 12, 17, 8, 0, 0)

    cursor = conn.cursor()
    try:
        _clear_tables(cursor)

        # 1. Assets
        assets = [
            ("AST-CNC-01", "5-Axis CNC Mill #1", "CNC Mill", "Line A - Machining", "Critical", 1.00, 4200.00, datetime(2021, 3, 15).date(), "Operational"),
            ("AST-CNC-02", "CNC Lathe #2", "CNC Lathe", "Line A - Machining", "High", 0.80, 2600.00, datetime(2022, 1, 10).date(), "Operational"),
            ("AST-PRS-01", "Hydraulic Press 250T", "Hydraulic Press", "Line A - Machining", "Critical", 0.95, 3800.00, datetime(2020, 7, 22).date(), "Operational"),
            ("AST-ROB-01", "Welding Robot Arm A", "Robotic Welder", "Line B - Assembly", "High", 0.85, 2900.00, datetime(2023, 2, 5).date(), "Operational"),
            ("AST-CNV-01", "Main Assembly Conveyor", "Conveyor", "Line B - Assembly", "Medium", 0.55, 1200.00, datetime(2019, 11, 18).date(), "Operational"),
            ("AST-CMP-01", "Rotary Screw Compressor", "Compressor", "Utilities", "High", 0.78, 2400.00, datetime(2021, 8, 30).date(), "Operational"),
            ("AST-PKG-01", "Auto Palletizer #1", "Palletizer", "Line C - Packaging", "Medium", 0.50, 950.00, datetime(2022, 9, 12).date(), "Operational"),
            ("AST-PKG-02", "Shrink Wrap Tunnel", "Wrapper", "Line C - Packaging", "Low", 0.30, 450.00, datetime(2020, 5, 1).date(), "Operational"),
        ]
        _insert_many(
            cursor,
            """INSERT INTO dbo.assets (
                asset_id, asset_name, asset_type, production_line,
                criticality_tier, criticality_weight, downtime_cost_per_hour,
                install_date, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            assets,
        )

        # 2. Canonical Spare Parts
        spare_parts = [
            ("PRT-101", "Spindle Bearing 6205-ZZ", "Bearings", 3, 0, 4, 2, 185.00, 0.22, "B", "V"),
            ("PRT-102", "Hydraulic Seal Kit HS-40", "Seals", 2, 0, 5, 3, 140.00, 0.20, "B", "V"),
            ("PRT-103", "Servo Drive Module SD-9", "Electronics", 1, 1, 2, 1, 1450.00, 0.25, "A", "V"),
            ("PRT-104", "Proximity Sensor Inductive M12", "Sensors", 6, 0, 4, 2, 75.00, 0.18, "C", "E"),
            ("PRT-105", "High-Temp Thermocouple K-Type", "Sensors", 2, 0, 4, 2, 95.00, 0.18, "C", "V"),
            ("PRT-106", "V-Belt Heavy Duty B68", "Belts", 14, 0, 6, 3, 42.00, 0.20, "C", "E"),
            ("PRT-107", "Proportional Valve PV-12", "Valves", 1, 0, 2, 1, 680.00, 0.22, "A", "V"),
            ("PRT-108", "Compressor Air Filter AF-200", "Filters", 18, 0, 8, 4, 55.00, 0.20, "C", "E"),
            ("PRT-109", "Hydraulic Oil Filter HF-80", "Filters", 12, 0, 6, 3, 48.00, 0.20, "C", "E"),
            ("PRT-110", "Conveyor Roller Bearing RB-18", "Bearings", 9, 0, 5, 2, 65.00, 0.20, "B", "E"),
            ("PRT-111", "Cabinet Cooling Fan 24V", "Cooling", 28, 0, 5, 2, 32.00, 0.24, "C", "D"),
            ("PRT-112", "Shrink Film Teflon Strip", "Consumables", 34, 0, 6, 3, 22.00, 0.24, "C", "D"),
        ]
        _insert_many(
            cursor,
            """INSERT INTO dbo.spare_parts (
                part_id, canonical_name, category, stock_on_hand, open_po_qty,
                reorder_point, safety_stock, unit_cost, carrying_cost_pct, abc_class, ved_class
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            spare_parts,
        )

        # 3. Duplicate Item Name Normalization
        canonical_lookup = [(p[0], p[1]) for p in spare_parts]
        messy_raw_names = [
            "6205-ZZ Spindle Brg",
            "Bearing 6205 ZZ",
            "Hyd Seal Kit HS40",
            "Hydraulic Seal Kit #HS-40",
            "Servo Drive SD9",
            "Inductive Prox Sens M12",
            "Thermocouple Type K High Temp",
            "Heavy Duty V Belt B68",
            "Prop Valve PV12",
            "Air Filter AF200 Compressor",
            "Hyd Oil Filter HF80",
            "Roller Brg RB18 Conveyor",
            "24V Cooling Fan Cabinet",
            "Teflon Strip Shrink Film",
        ]
        alias_rows = []
        seen_raw = set()
        for raw_name in messy_raw_names:
            matched_id, conf = match_raw_part_name(raw_name, canonical_lookup)
            if raw_name not in seen_raw:
                seen_raw.add(raw_name)
                alias_rows.append((raw_name, matched_id, conf))
        for part_id, canonical_name in canonical_lookup:
            if canonical_name not in seen_raw:
                seen_raw.add(canonical_name)
                alias_rows.append((canonical_name, part_id, 1.0))

        _insert_many(
            cursor,
            """INSERT INTO dbo.part_aliases (raw_name, canonical_part_id, match_confidence)
               VALUES (?, ?, ?)""",
            alias_rows,
        )

        # 4. Asset-to-Spare-Part Mapping (BOM)
        bom_mappings = [
            ("AST-CNC-01", "PRT-101", 2, 1),
            ("AST-CNC-01", "PRT-103", 1, 1),
            ("AST-CNC-01", "PRT-104", 2, 0),
            ("AST-CNC-01", "PRT-105", 1, 1),
            ("AST-CNC-01", "PRT-111", 1, 0),
            ("AST-CNC-02", "PRT-101", 2, 1),
            ("AST-CNC-02", "PRT-104", 1, 0),
            ("AST-CNC-02", "PRT-109", 1, 0),
            ("AST-PRS-01", "PRT-102", 1, 1),
            ("AST-PRS-01", "PRT-107", 1, 1),
            ("AST-PRS-01", "PRT-109", 2, 1),
            ("AST-ROB-01", "PRT-103", 1, 1),
            ("AST-ROB-01", "PRT-104", 2, 1),
            ("AST-ROB-01", "PRT-111", 1, 0),
            ("AST-CNV-01", "PRT-106", 2, 1),
            ("AST-CNV-01", "PRT-110", 3, 1),
            ("AST-CMP-01", "PRT-106", 2, 1),
            ("AST-CMP-01", "PRT-108", 2, 1),
            ("AST-CMP-01", "PRT-105", 1, 1),
            ("AST-PKG-01", "PRT-104", 1, 0),
            ("AST-PKG-01", "PRT-110", 2, 1),
            ("AST-PKG-02", "PRT-105", 1, 0),
            ("AST-PKG-02", "PRT-112", 2, 0),
        ]
        _insert_many(
            cursor,
            """INSERT INTO dbo.asset_spare_parts (asset_id, part_id, qty_per_replacement, is_critical_for_asset)
               VALUES (?, ?, ?, ?)""",
            bom_mappings,
        )

        # 5. Vendors & Lead Times
        vendors = [
            ("VND-01", "Apex Precision Motion", 0.72),
            ("VND-02", "FluidPower Industrial", 0.65),
            ("VND-03", "ElectroMech Supply Co.", 0.88),
            ("VND-04", "PlantOps General Spares", 0.94),
        ]
        _insert_many(
            cursor,
            "INSERT INTO dbo.vendors (vendor_id, vendor_name, reliability_score) VALUES (?, ?, ?)",
            vendors,
        )

        vendor_parts = [
            ("VND-01", "PRT-101", 12, 4.5, 1.35 * supplier_delay_shock, 182.00, 1),
            ("VND-02", "PRT-102", 14, 5.0, 1.45 * supplier_delay_shock, 138.00, 1),
            ("VND-03", "PRT-103", 18, 4.0, 1.25 * supplier_delay_shock, 1440.00, 1),
            ("VND-03", "PRT-104", 5, 1.0, 1.05 * supplier_delay_shock, 74.00, 1),
            ("VND-03", "PRT-105", 10, 3.0, 1.30 * supplier_delay_shock, 94.00, 1),
            ("VND-04", "PRT-106", 4, 1.0, 1.00 * supplier_delay_shock, 41.00, 1),
            ("VND-02", "PRT-107", 21, 6.0, 1.40 * supplier_delay_shock, 675.00, 1),
            ("VND-04", "PRT-108", 3, 0.5, 1.00 * supplier_delay_shock, 54.00, 1),
            ("VND-04", "PRT-109", 4, 1.0, 1.05 * supplier_delay_shock, 47.00, 1),
            ("VND-01", "PRT-110", 7, 2.0, 1.15 * supplier_delay_shock, 64.00, 1),
            ("VND-04", "PRT-111", 3, 0.5, 1.00 * supplier_delay_shock, 31.00, 1),
            ("VND-04", "PRT-112", 2, 0.5, 1.00 * supplier_delay_shock, 21.00, 1),
        ]
        _insert_many(
            cursor,
            """INSERT INTO dbo.vendor_parts (
                vendor_id, part_id, avg_lead_time_days, lead_time_std_days,
                delay_risk_factor, unit_price, is_preferred
            ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            vendor_parts,
        )

        # 6. Production Schedules (Next 30 Days)
        schedule_rows = []
        for day_offset in range(0, 30):
            sched_date = (anchor_date + timedelta(days=day_offset)).date()
            is_peak_week = 5 <= day_offset <= 16
            for asset_id, *_rest, crit_tier, _, _, _, _ in assets:
                base_hours = 18.0 if crit_tier in ("Critical", "High") else 12.0
                intensity = 88.0 if is_peak_week else 72.0
                intensity = min(100.0, intensity * demand_multiplier + rng.uniform(-5, 6))
                planned_hours = round(min(24.0, base_hours * (intensity / 80.0)), 1)
                bottleneck = 1 if (crit_tier == "Critical" and is_peak_week) else 0
                schedule_rows.append((asset_id, sched_date, planned_hours, round(intensity, 1), bottleneck))
        _insert_many(
            cursor,
            """INSERT INTO dbo.production_schedules (
                asset_id, schedule_date, planned_runtime_hours, load_intensity_pct, is_bottleneck_shift
            ) VALUES (?, ?, ?, ?, ?)""",
            schedule_rows,
        )

        # 7. Time-Series Equipment Readings (90 Days)
        reading_rows = []
        for asset_id, *_ in assets:
            cumulative_hours = rng.uniform(3000, 9500)
            for day_back in range(89, -1, -1):
                ts = anchor_date - timedelta(days=day_back)
                daily_run = rng.uniform(12.0, 20.0)
                cumulative_hours += daily_run

                vib = float(np_rng.normal(2.2, 0.25))
                temp = float(np_rng.normal(58.0, 2.0))
                press = float(np_rng.normal(6.5, 0.2))
                anomaly = 0

                if asset_id == "AST-CNC-01" and day_back < 21:
                    ramp = (21 - day_back) / 21.0
                    vib += 2.6 * (ramp ** 1.3) + float(np_rng.normal(0, 0.2))
                    temp += 14.0 * ramp
                    if ramp > 0.45:
                        anomaly = 1
                elif asset_id == "AST-PRS-01" and day_back < 18:
                    ramp = (18 - day_back) / 18.0
                    press -= 1.6 * ramp
                    temp += 16.5 * ramp
                    vib += 1.1 * ramp
                    if ramp > 0.4:
                        anomaly = 1
                elif asset_id == "AST-CMP-01" and day_back < 12:
                    ramp = (12 - day_back) / 12.0
                    temp += 10.5 * ramp
                    vib += 0.8 * ramp
                    if ramp > 0.65:
                        anomaly = 1

                reading_rows.append((
                    asset_id, ts, round(max(0.5, vib), 2), round(temp, 1),
                    round(max(1.5, press), 2), round(cumulative_hours, 1), anomaly
                ))
        _insert_many(
            cursor,
            """INSERT INTO dbo.equipment_readings (
                asset_id, recorded_at, vibration_mm_s, temperature_c,
                pressure_bar, runtime_hours, health_anomaly_flag
            ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            reading_rows,
        )

        # 8. Work Orders & Parts Consumption
        asset_bom: dict[str, list[tuple[str, int, int]]] = {}
        for a_id, p_id, qty, crit in bom_mappings:
            asset_bom.setdefault(a_id, []).append((p_id, qty, crit))

        note_templates = {
            "Preventive": [
                "Routine filter and lubrication PM completed; check belt tension.",
                "Scheduled spindle bearing inspection and alignment check.",
                "Periodic thermal sensor calibration and cooling fan cleanout.",
            ],
            "Corrective": [
                "Operator noted elevated spindle vibration; replaced worn bearing.",
                "Minor hydraulic oil leak near main seal; temporary patch applied, seal kit queued.",
                "Intermittent proximity sensor fault during shift change; replaced sensor.",
                "Drive belt slipping under heavy load; adjusted pulley tension and replaced belt.",
            ],
            "Emergency": [
                "Unplanned breakdown: sudden hydraulic pressure loss from blown seal and valve stick.",
                "Emergency stoppage: spindle overheat and severe bearing seizure on bottleneck run.",
                "Servo drive fault triggered line halt; replaced drive module under rush order.",
            ],
        }

        work_orders_rows = []
        wo_parts_rows = []
        wo_counter = 1

        for _ in range(95):
            asset_id = rng.choice([a[0] for a in assets])
            if asset_id in ("AST-CNC-01", "AST-PRS-01"):
                m_type = rng.choices(["Preventive", "Corrective", "Emergency"], weights=[0.4, 0.4, 0.2])[0]
            else:
                m_type = rng.choices(["Preventive", "Corrective", "Emergency"], weights=[0.65, 0.28, 0.07])[0]

            days_ago = rng.randint(2, 180)
            created = anchor_date - timedelta(days=days_ago)
            downtime = (
                round(rng.uniform(0.5, 2.5), 1)
                if m_type == "Preventive"
                else round(rng.uniform(2.0, 6.0), 1)
                if m_type == "Corrective"
                else round(rng.uniform(6.0, 18.0), 1)
            )
            note = rng.choice(note_templates[m_type])
            group = classify_activity_group(note, m_type)
            is_synth_bd = 1 if m_type == "Emergency" else 0
            wo_id = f"WO-{wo_counter:04d}"
            wo_counter += 1

            work_orders_rows.append((
                wo_id, asset_id, m_type, group, created, created, "Completed",
                downtime, note, is_synth_bd
            ))

            candidates = asset_bom.get(asset_id, [])
            if candidates:
                chosen = rng.sample(candidates, k=min(len(candidates), rng.randint(1, 2)))
                for p_id, qty, _ in chosen:
                    wo_parts_rows.append((wo_id, p_id, max(1, int(round(qty * demand_multiplier)))))

        recent_notes = [
            ("AST-CNC-01", "Corrective", 3, "Technician heard spindle bearing whine during bottleneck cut; monitor vibration closely."),
            ("AST-PRS-01", "Corrective", 2, "Minor hydraulic seal weep observed on cylinder rod; pressure fluctuating under peak load."),
        ]
        for asset_id, m_type, days_ago, note in recent_notes:
            wo_id = f"WO-{wo_counter:04d}"
            wo_counter += 1
            created = anchor_date - timedelta(days=days_ago)
            work_orders_rows.append((
                wo_id, asset_id, m_type, classify_activity_group(note, m_type),
                created, created, "Completed", 1.5, note, 0
            ))

        scheduled_pms = [
            ("AST-CNC-01", 6, "Scheduled 1000-hr spindle bearing & thermocouple PM.", [("PRT-101", 2), ("PRT-105", 1)]),
            ("AST-PRS-01", 8, "Scheduled hydraulic seal & oil filter preventive overhaul.", [("PRT-102", 1), ("PRT-109", 2)]),
            ("AST-CMP-01", 10, "Scheduled compressor air filter and drive belt PM.", [("PRT-108", 2), ("PRT-106", 2)]),
            ("AST-ROB-01", 14, "Scheduled proximity sensor & servo cooling check.", [("PRT-104", 2), ("PRT-111", 1)]),
            ("AST-CNV-01", 18, "Scheduled conveyor roller bearing & belt replacement.", [("PRT-110", 3), ("PRT-106", 2)]),
            ("AST-CNC-02", 21, "Scheduled lathe bearing & oil filter PM.", [("PRT-101", 2), ("PRT-109", 1)]),
        ]
        for asset_id, days_ahead, note, req_parts in scheduled_pms:
            wo_id = f"WO-{wo_counter:04d}"
            wo_counter += 1
            sched_dt = anchor_date + timedelta(days=days_ahead, hours=1)
            work_orders_rows.append((
                wo_id, asset_id, "Preventive", classify_activity_group(note, "Preventive"),
                anchor_date, sched_dt, "Scheduled", 0.0, note, 0
            ))
            for p_id, qty in req_parts:
                wo_parts_rows.append((wo_id, p_id, qty))

        _insert_many(
            cursor,
            """INSERT INTO dbo.work_orders (
                work_order_id, asset_id, maintenance_type, activity_group,
                created_at, scheduled_or_completed_at, status, downtime_hours,
                maintenance_notes, is_synthetic_breakdown
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            work_orders_rows,
        )
        _insert_many(
            cursor,
            "INSERT INTO dbo.work_order_parts (work_order_id, part_id, qty_used) VALUES (?, ?, ?)",
            wo_parts_rows,
        )

        # 9. Recompute ABC Classification from historical consumption spend
        cursor.execute(
            """
            SELECT sp.part_id, COALESCE(SUM(wop.qty_used), 0) * CAST(sp.unit_cost AS FLOAT) AS annual_spend
            FROM dbo.spare_parts sp
            LEFT JOIN dbo.work_order_parts wop ON sp.part_id = wop.part_id
            LEFT JOIN dbo.work_orders wo ON wop.work_order_id = wo.work_order_id AND wo.status = 'Completed'
            GROUP BY sp.part_id, sp.unit_cost
            ORDER BY annual_spend DESC
            """
        )
        usage_rows = cursor.fetchall()
        total_spend = sum(float(r[1]) for r in usage_rows) or 1.0
        cum_pct = 0.0
        abc_updates = []
        for part_id, spend in usage_rows:
            cum_pct += float(spend) / total_spend
            abc = "A" if cum_pct <= 0.70 else "B" if cum_pct <= 0.90 else "C"
            abc_updates.append((abc, part_id))

        _insert_many(
            cursor,
            "UPDATE dbo.spare_parts SET abc_class = ? WHERE part_id = ?",
            abc_updates,
        )

        conn.commit()
    finally:
        cursor.close()
        if owns_conn:
            conn.close()


if __name__ == "__main__":
    seed_smartmaint_database()
    print("SmartMaint SQL Server database seeded successfully.")
