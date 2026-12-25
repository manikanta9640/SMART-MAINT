"""Natural Language Planning Assistant backed by SmartMaint SQL Server."""

from __future__ import annotations

import re

import pyodbc

from db_config import get_connection, read_sql_df


def _extract_hours_budget(query: str) -> float | None:
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:hr|hrs|hour|hours)\b", query.lower())
    return float(match.group(1)) if match else None


def _extract_percent(query: str) -> float | None:
    match = re.search(r"(\d+(?:\.\d+)?)\s*%", query)
    return float(match.group(1)) if match else None


def answer_planning_question(
    query: str,
    conn: pyodbc.Connection | None = None,
) -> str:
    """Answer maintenance, inventory, explainability, and scenario queries from SmartMaint."""
    q = query.strip()
    if not q:
        return "Ask a question about maintenance priorities, spare shortages, overstocked parts, or capacity plans."

    ql = q.lower()
    owns_conn = conn is None
    if owns_conn:
        conn = get_connection()

    try:
        priorities_df = read_sql_df(
            """
            SELECT mp.*, a.asset_name, a.production_line, a.criticality_tier, a.downtime_cost_per_hour
            FROM dbo.maintenance_priorities mp
            JOIN dbo.assets a ON mp.asset_id = a.asset_id
            ORDER BY mp.priority_rank ASC
            """,
            conn,
        )
        parts_df = read_sql_df(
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
        aliases_df = read_sql_df(
            """
            SELECT pa.raw_name, sp.part_id, sp.canonical_name, pa.match_confidence
            FROM dbo.part_aliases pa
            JOIN dbo.spare_parts sp ON pa.canonical_part_id = sp.part_id
            """,
            conn,
        )

        # 1. Specific asset or part lookup
        for _, row in priorities_df.iterrows():
            if row["asset_id"].lower() in ql or row["asset_name"].lower() in ql:
                bom = read_sql_df(
                    """
                    SELECT sp.part_id, sp.canonical_name, sp.stock_on_hand, b.qty_per_replacement,
                           dfa.shortage_alert_level, dfa.reorder_urgency
                    FROM dbo.asset_spare_parts b
                    JOIN dbo.spare_parts sp ON b.part_id = sp.part_id
                    LEFT JOIN dbo.demand_forecasts_and_alerts dfa ON sp.part_id = dfa.part_id
                    WHERE b.asset_id = ?
                    """,
                    conn,
                    params=(row["asset_id"],),
                )
                lines = [
                    f"**{row['asset_name']} (`{row['asset_id']}`)** — Priority Rank **#{row['priority_rank']}** "
                    f"(Score: {row['priority_score']}, Failure Risk: {row['failure_risk_score']}%)",
                    f"- **Action:** {row['recommended_action']}",
                    f"- **Parts Readiness:** {row['parts_readiness_status']} | **Est. Labor:** {row['estimated_hours_required']} hrs",
                    f"- **Why:** {row['explanation_text']}",
                    "\n**Mapped Spare Parts (BOM):**",
                ]
                for _, bp in bom.iterrows():
                    lines.append(
                        f"- `{bp['part_id']}` {bp['canonical_name']}: On hand = {bp['stock_on_hand']} "
                        f"(Req/repair = {bp['qty_per_replacement']}), Alert = {bp['shortage_alert_level']} ({bp['reorder_urgency']})"
                    )
                return "\n".join(lines)

        for _, row in parts_df.iterrows():
            if row["part_id"].lower() in ql or row["canonical_name"].lower() in ql:
                return (
                    f"**{row['canonical_name']} (`{row['part_id']}`)** — Urgency: **{row['reorder_urgency']}** "
                    f"(Alert: {row['shortage_alert_level']})\n"
                    f"- **Stock on Hand:** {row['stock_on_hand']} | **Open PO:** {row['open_po_qty']} | "
                    f"**30d Forecast:** {row['total_predicted_demand']} units\n"
                    f"- **Suggested Reorder Qty:** {row['recommended_reorder_qty']} units "
                    f"(Effective Lead Time: {row['effective_lead_time_days']} days)\n"
                    f"- **Explanation:** {row['explanation_text']}"
                )

        # 2. Technician capacity-constrained maintenance schedule
        hours_budget = _extract_hours_budget(ql)
        if hours_budget is not None or any(w in ql for w in ("budget", "capacity", "technician", "schedule")):
            budget = hours_budget if hours_budget is not None else 12.0
            remaining = budget
            selected = []
            for _, row in priorities_df.iterrows():
                hrs = float(row["estimated_hours_required"])
                if hrs <= remaining:
                    selected.append(row)
                    remaining -= hrs
            if not selected:
                return (
                    f"No maintenance jobs fit within a {budget:.1f}-hour budget "
                    f"(minimum job requires {priorities_df['estimated_hours_required'].min():.1f} hrs)."
                )
            lines = [f"**Recommended Maintenance Plan within {budget:.1f} Technician Hours** (used {budget - remaining:.1f} hrs):"]
            for r in selected:
                lines.append(
                    f"- **Rank #{r['priority_rank']} — {r['asset_name']}** ({r['estimated_hours_required']} hrs, "
                    f"Risk {r['failure_risk_score']}%, Parts: {r['parts_readiness_status']}): {r['recommended_action']}"
                )
            return "\n".join(lines)

        # 3. What-if supplier delay or demand shock
        if any(w in ql for w in ("delay", "what if", "what-if", "spike", "vendor", "lead time")):
            pct = _extract_percent(ql) or 30.0
            factor = 1.0 + pct / 100.0
            at_risk = parts_df[parts_df["days_of_supply"] <= parts_df["effective_lead_time_days"] * factor]
            lines = [
                f"**What-If Impact (+{pct:.0f}% Supplier Lead Time / Demand Pressure):**",
                f"- **{len(at_risk)}** spare parts would face stockout risk before replenishment arrives:",
            ]
            for _, r in at_risk.head(6).iterrows():
                new_lt = int(round(r["effective_lead_time_days"] * factor))
                lines.append(
                    f"- `{r['part_id']}` **{r['canonical_name']}**: {r['days_of_supply']}d supply vs. "
                    f"~{new_lt}d delayed lead time (Current stock: {r['stock_on_hand']}, Rec reorder: {r['recommended_reorder_qty']})"
                )
            return "\n".join(lines)

        # 4. Overstocked / Hold / Carrying cost savings
        if any(w in ql for w in ("overstock", "hold", "carrying cost", "excess", "unused")):
            holds = parts_df[parts_df["reorder_urgency"] == "Hold"]
            total_saved = float(holds["estimated_holding_cost_saved"].sum())
            lines = [
                f"**Parts on Hold / Overstocked ({len(holds)} parts, ~${total_saved:,.0f}/yr carrying cost avoided):**"
            ]
            for _, r in holds.iterrows():
                lines.append(
                    f"- `{r['part_id']}` **{r['canonical_name']}** ({r['abc_class']}/{r['ved_class']}): "
                    f"Stock = {r['stock_on_hand']} ({r['days_of_supply']}d supply vs 30d demand {r['total_predicted_demand']})"
                )
            return "\n".join(lines)

        # 5. Alias / duplicate item name lookup
        if any(w in ql for w in ("duplicate", "alias", "clean", "mapping", "name")):
            non_exact = aliases_df[aliases_df["match_confidence"] < 1.0]
            lines = [f"**Cleaned Duplicate Part Names ({len(non_exact)} aliases normalized):**"]
            for _, r in non_exact.head(8).iterrows():
                lines.append(
                    f"- `\"{r['raw_name']}\"` → `{r['part_id']}` **{r['canonical_name']}** (confidence {r['match_confidence']:.2f})"
                )
            return "\n".join(lines)

        # 6. Shortages / Reorder priorities
        if any(w in ql for w in ("shortage", "reorder", "buy", "order", "stockout", "urgent", "critical", "part")):
            urgent = parts_df[parts_df["reorder_urgency"].isin(["Emergency", "Urgent", "Routine"])]
            if urgent.empty:
                return "All spare parts are currently healthy; no immediate reorders required."
            lines = [f"**Prioritized Spare Parts Reorder Queue ({len(urgent)} parts):**"]
            for _, r in urgent.iterrows():
                lines.append(
                    f"- **[{r['reorder_urgency']}]** `{r['part_id']}` **{r['canonical_name']}** — "
                    f"Order **{r['recommended_reorder_qty']}** units (Stock: {r['stock_on_hand']}, "
                    f"30d Demand: {r['total_predicted_demand']}, Supply: {r['days_of_supply']}d)\n"
                    f"  *Reason:* {r['explanation_text']}"
                )
            return "\n".join(lines)

        # 7. Default: Top maintenance priorities summary
        lines = ["**Top Maintenance Priorities Right Now:**"]
        for _, r in priorities_df.head(5).iterrows():
            lines.append(
                f"- **#{r['priority_rank']} {r['asset_name']}** (`{r['production_line']}`) — "
                f"Priority {r['priority_score']} | Risk {r['failure_risk_score']}% | "
                f"Parts: **{r['parts_readiness_status']}**\n"
                f"  *{r['explanation_text']}*"
            )
        return "\n".join(lines)
    finally:
        if owns_conn:
            conn.close()
