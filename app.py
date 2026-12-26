"""Interactive Streamlit Dashboard for SmartMaint (Microsoft SQL Server)."""

from __future__ import annotations

import json
import threading

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st
from auth import require_login
from data_entry import render_entry
from db_config import get_connection, read_sql_df
from nl_assistant import answer_planning_question
from planner_engine import run_planner_pipeline
from seed_and_preprocess import seed_smartmaint_database

st.set_page_config(
    page_title="SmartMaint AI Spare Parts & Maintenance Planner",
    page_icon="⚙️",
    layout="wide",
)

ALLOWED_TABLES = [
    "assets",
    "spare_parts",
    "part_aliases",
    "asset_spare_parts",
    "vendors",
    "vendor_parts",
    "production_schedules",
    "work_orders",
    "work_order_parts",
    "equipment_readings",
    "maintenance_priorities",
    "demand_forecasts_and_alerts",
]

@st.cache_resource
def planner_lock():
    """Stops two visitors rewriting the plan tables at the same moment."""
    return threading.Lock()


st.title("AI-Based Spare Parts Demand & Maintenance Prioritization Planner")
st.caption("Forecasts, shortage alerts and maintenance priorities for maintenance and stores teams.")

with st.sidebar:
    st.header("Scenario & Simulation Controls")
    horizon_days = st.slider("Forecast Horizon (Days)", min_value=14, max_value=60, value=30, step=7)
    demand_mult = st.slider("Production Demand Multiplier", min_value=0.7, max_value=1.6, value=1.0, step=0.1)
    lead_time_mult = st.slider("Supplier Delay Multiplier", min_value=0.8, max_value=2.0, value=1.0, step=0.1)

    recalc_clicked = st.button("Recalculate AI Plan", type="primary", width="stretch")
    confirm = st.checkbox("Yes, erase all data and load sample data")
    reseed_clicked = st.button("Load sample data (admin)", disabled=not confirm, width="stretch")

try:
    conn = get_connection()
except Exception as exc:
    print(f"Database connection failed: {exc}")
    st.error("Could not connect to the database. Please contact the administrator.")
    st.stop()

try:
    user = require_login(conn)
    page = st.sidebar.radio("Page", ["Dashboard", "Enter data"] if user["role"] != "viewer" else ["Dashboard"])
    if page == "Enter data":
        render_entry(conn)
        st.stop()

    def count(table):
        return int(read_sql_df(f"SELECT COUNT(*) AS cnt FROM dbo.{table}", conn).iloc[0]["cnt"])

    if reseed_clicked and user["role"] == "admin":
        seed_smartmaint_database(conn)
    if not count("assets") or not count("spare_parts"):
        st.info("No data yet. Open 'Enter data' and add at least one asset and one spare part.")
        st.stop()
    # Always recompute so newly entered data shows up
    with planner_lock():
        run_planner_pipeline(conn, horizon_days=horizon_days, demand_multiplier=demand_mult,
                             lead_time_multiplier=lead_time_mult)

    priorities_df = read_sql_df(
        """
        SELECT mp.*, a.asset_name, a.production_line, a.criticality_tier, a.downtime_cost_per_hour
        FROM dbo.maintenance_priorities mp
        JOIN dbo.assets a ON mp.asset_id = a.asset_id
        ORDER BY mp.priority_rank ASC
        """,
        conn,
    )
    forecasts_df = read_sql_df(
        """
        SELECT dfa.*, sp.canonical_name, sp.category, sp.stock_on_hand, sp.open_po_qty,
               sp.unit_cost, sp.abc_class, sp.ved_class
        FROM dbo.demand_forecasts_and_alerts dfa
        JOIN dbo.spare_parts sp ON dfa.part_id = sp.part_id
        ORDER BY CASE dfa.reorder_urgency
            WHEN 'Emergency' THEN 0
            WHEN 'Urgent' THEN 1
            WHEN 'Routine' THEN 2
            ELSE 3
        END, dfa.days_of_supply ASC
        """,
        conn,
    )

    high_risk_cnt = int((priorities_df["failure_risk_score"] >= 50).sum())
    critical_shortages = int((forecasts_df["shortage_alert_level"].isin(["Critical", "Warning"])).sum())
    reorder_spend = float((forecasts_df["recommended_reorder_qty"] * forecasts_df["unit_cost"]).sum())
    holding_saved = float(forecasts_df["estimated_holding_cost_saved"].sum())

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("High-Risk Assets (>=50%)", high_risk_cnt, f"of {len(priorities_df)} monitored")
    c2.metric("Shortage Alerts (Crit/Warn)", critical_shortages, "parts needing action")
    c3.metric("Recommended Reorder Spend", f"${reorder_spend:,.0f}", "targeted urgent & routine")
    c4.metric("Carrying Cost Avoided", f"${holding_saved:,.0f}/yr", "via Hold recommendations")

    tab1, tab2, tab3, tab4 = st.tabs([
        "1. Maintenance Priorities",
        "2. Spare Parts Demand & Reorders",
        "3. Natural Language Assistant",
        "4. Data Preprocessing & Explorer",
    ])

    with tab1:
        st.subheader("Asset Maintenance Priority Queue")
        tech_budget = st.slider("Available Technician Hours (Capacity Filter)", 4.0, 32.0, 12.0, 2.0)

        cum_hrs = 0.0
        in_budget = []
        for _, r in priorities_df.iterrows():
            if cum_hrs + float(r["estimated_hours_required"]) <= tech_budget:
                cum_hrs += float(r["estimated_hours_required"])
                in_budget.append("Yes")
            else:
                in_budget.append("Deferred")
        display_prio = priorities_df.copy()
        display_prio["fits_budget"] = in_budget

        st.dataframe(
            display_prio[
                [
                    "priority_rank", "asset_id", "asset_name", "production_line",
                    "criticality_tier", "failure_risk_score", "priority_score",
                    "estimated_hours_required", "parts_readiness_status", "fits_budget",
                    "recommended_action",
                ]
            ],
            width="stretch",
            hide_index=True,
        )

        col_left, col_right = st.columns([1.2, 1.0])
        with col_left:
            selected_asset = st.selectbox(
                "Inspect Asset Health & Sensor Signals",
                priorities_df["asset_id"].tolist(),
                format_func=lambda x: f"{x} — {priorities_df.loc[priorities_df['asset_id'] == x, 'asset_name'].iloc[0]}",
            )
            readings = read_sql_df(
                "SELECT recorded_at, vibration_mm_s, temperature_c, pressure_bar FROM dbo.equipment_readings WHERE asset_id = ? ORDER BY recorded_at",
                conn,
                params=(selected_asset,),
            )
            fig = go.Figure()
            fig.add_trace(go.Scatter(x=readings["recorded_at"], y=readings["vibration_mm_s"], name="Vibration (mm/s)"))
            fig.add_trace(go.Scatter(x=readings["recorded_at"], y=readings["temperature_c"], name="Temperature (°C)", yaxis="y2"))
            fig.update_layout(
                title=f"90-Day Health Signals: {selected_asset}",
                yaxis=dict(title="Vibration (mm/s)"),
                yaxis2=dict(title="Temp (°C)", overlaying="y", side="right"),
                height=340,
                margin=dict(l=20, r=20, t=40, b=20),
            )
            st.plotly_chart(fig, width="stretch")

        with col_right:
            sel_row = priorities_df[priorities_df["asset_id"] == selected_asset].iloc[0]
            st.markdown("#### Explainable Recommendation")
            st.info(sel_row["explanation_text"])
            st.json(json.loads(sel_row["explanation_factors_json"]))

    with tab2:
        st.subheader("Spare Parts Demand Outlook & Reorder Priorities")
        fig_demand = px.bar(
            forecasts_df,
            x="canonical_name",
            y=["stock_on_hand", "total_predicted_demand"],
            barmode="group",
            title="Current Stock vs. Predicted Demand (Next Horizon)",
            labels={"value": "Units", "canonical_name": "Spare Part", "variable": "Metric"},
        )
        fig_demand.update_layout(height=360, xaxis_tickangle=-30)
        st.plotly_chart(fig_demand, width="stretch")

        st.dataframe(
            forecasts_df[
                [
                    "part_id", "canonical_name", "abc_class", "ved_class",
                    "stock_on_hand", "open_po_qty", "scheduled_demand_qty",
                    "predicted_unscheduled_qty", "total_predicted_demand",
                    "effective_lead_time_days", "days_of_supply",
                    "shortage_alert_level", "reorder_urgency", "recommended_reorder_qty",
                    "explanation_text",
                ]
            ],
            width="stretch",
            hide_index=True,
        )

    with tab3:
        st.subheader("Natural Language Planning Support")
        st.caption("Ask about maintenance priorities, capacity budgets, part shortages, duplicate names, or supplier delays.")

        sample_qs = [
            "Which parts have critical shortages right now?",
            "Plan maintenance within 12 hours of technician capacity",
            "Why is AST-CNC-01 top priority?",
            "What if supplier lead times increase by 40%?",
            "Which parts are overstocked or on hold?",
            "Show cleaned duplicate part names",
        ]
        cols = st.columns(3)
        for i, sq in enumerate(sample_qs):
            if cols[i % 3].button(sq, width="stretch"):
                st.session_state["nl_query"] = sq

        user_query = st.text_input(
            "Ask the Planner Assistant",
            value=st.session_state.get("nl_query", ""),
            placeholder="e.g., Plan maintenance within 12 hours or Why reorder PRT-101?",
        )
        if user_query:
            response_md = answer_planning_question(user_query, conn=conn)
            st.markdown(response_md)

    with tab4:
        st.subheader("Preprocessed Data & SmartMaint Database Explorer")
        c_a, c_b = st.columns(2)
        with c_a:
            st.markdown("**Cleaned Duplicate Item Names (`dbo.part_aliases`)**")
            aliases = read_sql_df(
                """
                SELECT pa.raw_name, pa.canonical_part_id, sp.canonical_name, pa.match_confidence
                FROM dbo.part_aliases pa
                JOIN dbo.spare_parts sp ON pa.canonical_part_id = sp.part_id
                WHERE pa.match_confidence < 1.0
                ORDER BY pa.match_confidence DESC
                """,
                conn,
            )
            st.dataframe(aliases, width="stretch", hide_index=True)

        with c_b:
            st.markdown("**Grouped Maintenance Activities (`dbo.work_orders`)**")
            groups = read_sql_df(
                """
                SELECT activity_group, maintenance_type, COUNT(*) AS work_orders,
                       ROUND(CAST(AVG(downtime_hours) AS NUMERIC), 1) AS avg_downtime_hrs
                FROM dbo.work_orders
                GROUP BY activity_group, maintenance_type
                ORDER BY work_orders DESC
                """,
                conn,
            )
            st.dataframe(groups, width="stretch", hide_index=True)

        table_choice = st.selectbox("Browse Any SmartMaint Table", ALLOWED_TABLES)
        if table_choice in ALLOWED_TABLES:
            preview_df = read_sql_df(f"SELECT TOP 100 * FROM dbo.{table_choice}", conn)
            st.dataframe(preview_df, width="stretch", hide_index=True)
finally:
    conn.close()
