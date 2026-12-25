"""AI engine for SmartMaint (SQL Server): asset risk, maintenance prioritization,
spare parts demand forecasting, shortage alerts, and explainability.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pyodbc

from db_config import get_connection, read_sql_df

WARNING_KEYWORDS = (
    "whine",
    "weep",
    "temporary patch",
    "fluctuating",
    "overheat",
    "seizure",
    "leak",
    "slipping",
)


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, x))))


def _linear_slope(values: np.ndarray) -> float:
    if len(values) < 3:
        return 0.0
    x = np.arange(len(values), dtype=float)
    slope, _ = np.polyfit(x, values, 1)
    return float(slope)


def compute_maintenance_priorities(
    conn: pyodbc.Connection,
    anchor_date: datetime,
    demand_multiplier: float = 1.0,
) -> pd.DataFrame:
    """Score asset health, combine with criticality & part readiness, and persist to SQL Server."""
    assets_df = read_sql_df("SELECT * FROM dbo.assets", conn)
    readings_df = read_sql_df(
        "SELECT * FROM dbo.equipment_readings ORDER BY asset_id, recorded_at", conn
    )
    wo_df = read_sql_df("SELECT * FROM dbo.work_orders", conn)
    sched_df = read_sql_df(
        "SELECT * FROM dbo.production_schedules ORDER BY asset_id, schedule_date", conn
    )
    bom_df = read_sql_df(
        """
        SELECT b.asset_id, b.part_id, b.qty_per_replacement, b.is_critical_for_asset,
               sp.canonical_name, sp.stock_on_hand, sp.open_po_qty, sp.reorder_point,
               COALESCE(vp.avg_lead_time_days * vp.delay_risk_factor, 7) AS eff_lead_days
        FROM dbo.asset_spare_parts b
        JOIN dbo.spare_parts sp ON b.part_id = sp.part_id
        LEFT JOIN dbo.vendor_parts vp ON sp.part_id = vp.part_id AND vp.is_preferred = 1
        """,
        conn,
    )

    rows = []
    for _, asset in assets_df.iterrows():
        aid = asset["asset_id"]
        a_read = readings_df[readings_df["asset_id"] == aid].tail(90)
        baseline = a_read.iloc[: max(1, len(a_read) - 21)]
        recent = a_read.tail(14)

        vib_base = max(0.2, float(baseline["vibration_mm_s"].std() or 0.25))
        temp_base = max(1.0, float(baseline["temperature_c"].std() or 2.0))
        press_base = max(0.15, float(baseline["pressure_bar"].std() or 0.2))

        vib_z = (recent["vibration_mm_s"].mean() - baseline["vibration_mm_s"].mean()) / vib_base
        temp_z = (recent["temperature_c"].mean() - baseline["temperature_c"].mean()) / temp_base
        press_drop_z = (baseline["pressure_bar"].mean() - recent["pressure_bar"].mean()) / press_base

        vib_slope = _linear_slope(recent["vibration_mm_s"].to_numpy(dtype=float))
        temp_slope = _linear_slope(recent["temperature_c"].to_numpy(dtype=float))
        anomaly_rate = float(recent["health_anomaly_flag"].astype(float).mean())

        a_wo = wo_df[(wo_df["asset_id"] == aid) & (wo_df["status"] == "Completed")]
        emergency_cnt = int((a_wo["maintenance_type"] == "Emergency").sum())
        recent_notes = " ".join(a_wo.tail(5)["maintenance_notes"].astype(str)).lower()
        note_hits = [kw for kw in WARNING_KEYWORDS if kw in recent_notes]

        a_sched = sched_df[sched_df["asset_id"] == aid].head(14)
        avg_load = float(a_sched["load_intensity_pct"].mean() if len(a_sched) else 75.0)
        bottleneck_days = int(a_sched["is_bottleneck_shift"].astype(int).sum() if len(a_sched) else 0)
        load_factor = (avg_load * demand_multiplier) / 80.0

        # An asset with few or no readings has no sensor signal yet
        vib_z, temp_z, press_drop_z, anomaly_rate = np.nan_to_num(
            [vib_z, temp_z, press_drop_z, anomaly_rate]).tolist()

        sensor_signal = (
            0.9 * max(0.0, vib_z)
            + 0.7 * max(0.0, temp_z)
            + 0.8 * max(0.0, press_drop_z)
            + 3.5 * max(0.0, vib_slope)
            + 0.5 * max(0.0, temp_slope)
            + 2.2 * anomaly_rate
        )
        history_signal = 0.35 * min(3, emergency_cnt) + 0.65 * min(2, len(note_hits))
        raw_logit = -2.4 + 0.75 * sensor_signal + history_signal + 0.5 * max(0.0, load_factor - 0.9)
        failure_risk = round(100.0 * _sigmoid(raw_logit), 1)

        a_bom = bom_df[bom_df["asset_id"] == aid]
        shortage_parts = []
        at_risk_parts = []
        max_lead_risk = 0.0
        for _, p in a_bom.iterrows():
            avail = int(p["stock_on_hand"]) + int(p["open_po_qty"])
            req = int(p["qty_per_replacement"])
            lead = float(p["eff_lead_days"])
            if avail < req:
                shortage_parts.append(f"{p['canonical_name']} (avail {avail}/{req}, {lead:.0f}d lead)")
                max_lead_risk = max(max_lead_risk, lead)
            elif avail <= int(p["reorder_point"]):
                at_risk_parts.append(f"{p['canonical_name']} (stock {avail}, {lead:.0f}d lead)")
                max_lead_risk = max(max_lead_risk, lead * 0.6)

        if shortage_parts:
            readiness = "Shortage"
        elif at_risk_parts:
            readiness = "At Risk"
        else:
            readiness = "Ready"

        crit_weight = float(asset["criticality_weight"])
        downtime_norm = min(1.0, float(asset["downtime_cost_per_hour"]) / 4500.0)
        lead_urgency = min(1.0, max_lead_risk / 21.0)
        priority_score = round(
            (0.50 * failure_risk)
            + (25.0 * crit_weight)
            + (15.0 * downtime_norm)
            + (10.0 * lead_urgency),
            1,
        )

        if failure_risk >= 70:
            rec_action = "Immediate Preventive Intervention & Expedite Critical Spares"
        elif failure_risk >= 45:
            rec_action = "Schedule Inspection This Week & Stage Required Spares"
        elif readiness != "Ready":
            rec_action = "Verify Spare Parts Availability Before Next PM"
        else:
            rec_action = "Continue Standard PM Schedule"

        reasons = []
        if vib_z > 1.5 or vib_slope > 0.08:
            reasons.append(f"vibration elevated (+{vib_z:.1f}σ, slope +{vib_slope:.2f} mm/s/day)")
        if temp_z > 1.5 or temp_slope > 0.35:
            reasons.append(f"temperature rising (+{temp_z:.1f}σ)")
        if press_drop_z > 1.5:
            reasons.append(f"pressure dropping (-{press_drop_z:.1f}σ)")
        if note_hits:
            reasons.append(f"maintenance notes flag: {', '.join(note_hits)}")
        if bottleneck_days > 0:
            reasons.append(f"{bottleneck_days} upcoming bottleneck shift(s)")
        if shortage_parts:
            reasons.append(f"part shortage: {shortage_parts[0]}")
        elif at_risk_parts:
            reasons.append(f"low spare stock: {at_risk_parts[0]}")
        if not reasons:
            reasons.append("sensor trends and spare readiness within normal operating bounds")

        explanation_text = (
            f"{asset['asset_name']} ({asset['criticality_tier']} criticality, "
            f"${float(asset['downtime_cost_per_hour']):,.0f}/hr downtime): "
            + "; ".join(reasons).capitalize()
            + "."
        )
        factors = {
            "vibration_z": round(float(vib_z), 2),
            "temperature_z": round(float(temp_z), 2),
            "pressure_drop_z": round(float(press_drop_z), 2),
            "anomaly_rate_14d": round(anomaly_rate, 2),
            "emergency_history_count": emergency_cnt,
            "note_keywords": note_hits,
            "upcoming_load_pct": round(avg_load * demand_multiplier, 1),
            "bottleneck_shifts_14d": bottleneck_days,
            "shortage_parts": shortage_parts,
            "at_risk_parts": at_risk_parts,
        }

        est_hours = 6.0 if failure_risk >= 70 else 4.0 if failure_risk >= 45 else 2.0
        rows.append(
            {
                "asset_id": aid,
                "computed_at": anchor_date,
                "failure_risk_score": failure_risk,
                "priority_score": priority_score,
                "estimated_hours_required": est_hours,
                "parts_readiness_status": readiness,
                "recommended_action": rec_action,
                "explanation_text": explanation_text,
                "explanation_factors_json": json.dumps(factors),
            }
        )

    out_df = pd.DataFrame(rows).sort_values("priority_score", ascending=False).reset_index(drop=True)
    out_df["priority_rank"] = np.arange(1, len(out_df) + 1)

    cursor = conn.cursor()
    try:
        cursor.execute("DELETE FROM dbo.maintenance_priorities;")
        cursor.fast_executemany = True
        cursor.executemany(
            """INSERT INTO dbo.maintenance_priorities (
                asset_id, computed_at, failure_risk_score, priority_score, priority_rank,
                estimated_hours_required, parts_readiness_status, recommended_action,
                explanation_text, explanation_factors_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    r["asset_id"], r["computed_at"], float(r["failure_risk_score"]),
                    float(r["priority_score"]), int(r["priority_rank"]),
                    float(r["estimated_hours_required"]), r["parts_readiness_status"],
                    r["recommended_action"], r["explanation_text"],
                    r["explanation_factors_json"],
                )
                for _, r in out_df.iterrows()
            ],
        )
        conn.commit()
    finally:
        cursor.close()
    return out_df


def compute_demand_forecasts_and_alerts(
    conn: pyodbc.Connection,
    anchor_date: datetime,
    priorities_df: pd.DataFrame,
    horizon_days: int = 30,
    demand_multiplier: float = 1.0,
    lead_time_multiplier: float = 1.0,
) -> pd.DataFrame:
    """Forecast scheduled + risk-driven demand and persist shortage alerts to SQL Server."""
    parts_df = read_sql_df(
        """
        SELECT sp.*, vp.avg_lead_time_days, vp.lead_time_std_days,
               vp.delay_risk_factor, v.vendor_name, v.reliability_score
        FROM dbo.spare_parts sp
        LEFT JOIN dbo.vendor_parts vp ON sp.part_id = vp.part_id AND vp.is_preferred = 1
        LEFT JOIN dbo.vendors v ON vp.vendor_id = v.vendor_id
        """,
        conn,
    )
    parts_df = parts_df.fillna({"avg_lead_time_days": 7, "lead_time_std_days": 1.0,
                                "delay_risk_factor": 1.0, "vendor_name": "no vendor"})
    bom_df = read_sql_df(
        """
        SELECT b.*, a.asset_name, a.criticality_tier, a.criticality_weight
        FROM dbo.asset_spare_parts b
        JOIN dbo.assets a ON b.asset_id = a.asset_id
        """,
        conn,
    )
    hist_usage_df = read_sql_df(
        """
        SELECT wop.part_id, COALESCE(SUM(wop.qty_used), 0) AS qty_180d
        FROM dbo.work_order_parts wop
        JOIN dbo.work_orders wo ON wop.work_order_id = wo.work_order_id
        WHERE wo.status = 'Completed'
        GROUP BY wop.part_id
        """,
        conn,
    )
    sched_wo_df = read_sql_df(
        """
        SELECT wop.part_id, COALESCE(SUM(wop.qty_used), 0) AS scheduled_qty
        FROM dbo.work_order_parts wop
        JOIN dbo.work_orders wo ON wop.work_order_id = wo.work_order_id
        WHERE wo.status = 'Scheduled'
        GROUP BY wop.part_id
        """,
        conn,
    )

    risk_map = dict(zip(priorities_df["asset_id"], priorities_df["failure_risk_score"]))
    hist_map = dict(zip(hist_usage_df["part_id"], hist_usage_df["qty_180d"]))
    sched_map = dict(zip(sched_wo_df["part_id"], sched_wo_df["scheduled_qty"]))

    rows = []
    for _, part in parts_df.iterrows():
        pid = part["part_id"]
        scheduled_qty = float(sched_map.get(pid, 0.0))
        hist_30d = (float(hist_map.get(pid, 0.0)) / 6.0) * demand_multiplier

        linked_assets = bom_df[bom_df["part_id"] == pid]
        risk_driven_qty = 0.0
        driving_assets = []
        for _, link in linked_assets.iterrows():
            a_risk = float(risk_map.get(link["asset_id"], 15.0)) / 100.0
            is_crit = bool(link["is_critical_for_asset"])
            expected_qty = a_risk * float(link["qty_per_replacement"]) * (1.2 if is_crit else 0.7)
            risk_driven_qty += expected_qty
            if a_risk >= 0.45:
                driving_assets.append(f"{link['asset_name']} ({a_risk * 100:.0f}% risk)")

        predicted_unscheduled = round(0.45 * hist_30d + 0.85 * risk_driven_qty, 2)
        total_demand = round(scheduled_qty + predicted_unscheduled, 2)

        base_lead = float(part["avg_lead_time_days"] or 7)
        delay_factor = float(part["delay_risk_factor"] or 1.0) * lead_time_multiplier
        lead_std = float(part["lead_time_std_days"] or 1.0)
        ved = str(part["ved_class"]).strip()
        safety_lead_buffer = (1.28 * lead_std) if ved == "V" else (0.65 * lead_std) if ved == "E" else 0.0
        eff_lead_days = max(1, int(round(base_lead * delay_factor + safety_lead_buffer)))

        net_available = int(part["stock_on_hand"]) + int(part["open_po_qty"])
        daily_demand = max(0.01, total_demand / float(horizon_days))
        days_of_supply = round(net_available / daily_demand, 1)

        if days_of_supply < horizon_days:
            stockout_dt = (anchor_date + timedelta(days=int(round(days_of_supply)))).date()
        else:
            stockout_dt = None

        demand_during_lead = daily_demand * eff_lead_days
        target_buffer = demand_during_lead + float(part["safety_stock"]) * (
            1.25 if ved == "V" else 0.8 if ved == "E" else 0.4
        )

        if net_available < scheduled_qty or (days_of_supply <= eff_lead_days and ved in ("V", "E")):
            shortage_level = "Critical"
            urgency = "Emergency"
        elif net_available < total_demand or net_available < target_buffer:
            shortage_level = "Warning"
            urgency = "Urgent" if ved == "V" else "Routine"
        elif days_of_supply < eff_lead_days + 10 and ved == "V":
            shortage_level = "Watch"
            urgency = "Routine"
        else:
            shortage_level = "Healthy"
            urgency = "Hold"

        if urgency == "Hold":
            rec_qty = 0
            excess_units = max(0, net_available - int(math.ceil(total_demand + float(part["safety_stock"]))))
            holding_saved = round(excess_units * float(part["unit_cost"]) * float(part["carrying_cost_pct"]), 2)
        else:
            rec_qty = max(1, int(math.ceil(total_demand + target_buffer - net_available)))
            holding_saved = 0.0

        reasons = [
            f"Stock={int(part['stock_on_hand'])} (Open PO={int(part['open_po_qty'])})",
            f"{horizon_days}d Outlook={total_demand:.1f} units (PM={scheduled_qty:.0f}, Risk/Usage={predicted_unscheduled:.1f})",
            f"Effective Lead Time={eff_lead_days}d via {part['vendor_name']}",
            f"Criticality={part['abc_class']}/{ved}",
        ]
        if driving_assets:
            reasons.append(f"Driven by high-risk assets: {', '.join(driving_assets)}")
        if urgency == "Hold" and holding_saved > 0:
            reasons.append(f"Sufficient cover ({days_of_supply:.0f}d); holding avoids ~${holding_saved:,.0f}/yr carrying cost")
        elif stockout_dt:
            reasons.append(f"Projected stockout around {stockout_dt.isoformat()}")

        explanation_text = "; ".join(reasons) + "."
        factors = {
            "stock_on_hand": int(part["stock_on_hand"]),
            "open_po_qty": int(part["open_po_qty"]),
            "scheduled_pm_qty": scheduled_qty,
            "historical_baseline_30d": round(hist_30d, 2),
            "risk_driven_qty": round(risk_driven_qty, 2),
            "effective_lead_time_days": eff_lead_days,
            "days_of_supply": days_of_supply,
            "abc_ved": f"{part['abc_class']}/{ved}",
            "driving_assets": driving_assets,
        }

        rows.append(
            {
                "part_id": pid,
                "computed_at": anchor_date,
                "horizon_days": horizon_days,
                "scheduled_demand_qty": scheduled_qty,
                "predicted_unscheduled_qty": predicted_unscheduled,
                "total_predicted_demand": total_demand,
                "effective_lead_time_days": eff_lead_days,
                "days_of_supply": days_of_supply,
                "projected_stockout_date": stockout_dt,
                "shortage_alert_level": shortage_level,
                "recommended_reorder_qty": rec_qty,
                "reorder_urgency": urgency,
                "estimated_holding_cost_saved": holding_saved,
                "explanation_text": explanation_text,
                "explanation_factors_json": json.dumps(factors),
            }
        )

    out_df = pd.DataFrame(rows)
    urgency_order = {"Emergency": 0, "Urgent": 1, "Routine": 2, "Hold": 3}
    out_df["_sort"] = out_df["reorder_urgency"].map(urgency_order)
    out_df = out_df.sort_values(["_sort", "days_of_supply"]).drop(columns=["_sort"]).reset_index(drop=True)

    cursor = conn.cursor()
    try:
        cursor.execute("DELETE FROM dbo.demand_forecasts_and_alerts;")
        cursor.fast_executemany = True
        cursor.executemany(
            """INSERT INTO dbo.demand_forecasts_and_alerts (
                part_id, computed_at, horizon_days, scheduled_demand_qty,
                predicted_unscheduled_qty, total_predicted_demand, effective_lead_time_days,
                days_of_supply, projected_stockout_date, shortage_alert_level,
                recommended_reorder_qty, reorder_urgency, estimated_holding_cost_saved,
                explanation_text, explanation_factors_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    r["part_id"], r["computed_at"], int(r["horizon_days"]),
                    float(r["scheduled_demand_qty"]), float(r["predicted_unscheduled_qty"]),
                    float(r["total_predicted_demand"]), int(r["effective_lead_time_days"]),
                    float(r["days_of_supply"]), r["projected_stockout_date"],
                    r["shortage_alert_level"], int(r["recommended_reorder_qty"]),
                    r["reorder_urgency"], float(r["estimated_holding_cost_saved"]),
                    r["explanation_text"], r["explanation_factors_json"],
                )
                for _, r in out_df.iterrows()
            ],
        )
        conn.commit()
    finally:
        cursor.close()
    return out_df


def run_planner_pipeline(
    conn: pyodbc.Connection | None = None,
    horizon_days: int = 30,
    demand_multiplier: float = 1.0,
    lead_time_multiplier: float = 1.0,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Run full prioritization and spare-parts demand pipeline against SmartMaint SQL Server."""
    owns_conn = conn is None
    if owns_conn:
        conn = get_connection()
    anchor_date = datetime.now().replace(microsecond=0)
    try:
        priorities = compute_maintenance_priorities(
            conn, anchor_date=anchor_date, demand_multiplier=demand_multiplier
        )
        forecasts = compute_demand_forecasts_and_alerts(
            conn,
            anchor_date=anchor_date,
            priorities_df=priorities,
            horizon_days=horizon_days,
            demand_multiplier=demand_multiplier,
            lead_time_multiplier=lead_time_multiplier,
        )
        return priorities, forecasts
    finally:
        if owns_conn:
            conn.close()


if __name__ == "__main__":
    p_df, f_df = run_planner_pipeline()
    print("Top Maintenance Priorities:")
    print(p_df[["priority_rank", "asset_id", "failure_risk_score", "priority_score", "parts_readiness_status"]].to_string(index=False))
    print("\nTop Spare Parts Alerts:")
    print(f_df[["part_id", "total_predicted_demand", "days_of_supply", "shortage_alert_level", "reorder_urgency", "recommended_reorder_qty"]].to_string(index=False))
