"""Manual data entry forms. Re-entering an existing ID updates that row."""
from datetime import date, datetime

import pandas as pd
import streamlit as st
from seed_and_preprocess import classify_activity_group

# (column, type) ; a list type is a dropdown ; "ref:table.column" picks an existing ID
FORMS = {
 "1. Assets": ("assets", ["asset_id"], [("asset_id","text"),("asset_name","text"),("asset_type","text"),("production_line","text"),
   ("criticality_tier",["Critical","High","Medium","Low"]),("downtime_cost_per_hour","float"),("install_date","date"),("status",["Operational","Down"])]),
 "2. Spare parts": ("spare_parts", ["part_id"], [("part_id","text"),("canonical_name","text"),("category","text"),("stock_on_hand","int"),("open_po_qty","int"),
   ("reorder_point","int"),("safety_stock","int"),("unit_cost","float"),("carrying_cost_pct","float"),("abc_class",["A","B","C"]),("ved_class",["V","E","D"])]),
 "3. Parts used by asset": ("asset_spare_parts", ["asset_id","part_id"], [("asset_id","ref:assets.asset_id"),("part_id","ref:spare_parts.part_id"),
   ("qty_per_replacement","int"),("is_critical_for_asset","bool")]),
 "4. Vendors": ("vendors", ["vendor_id"], [("vendor_id","text"),("vendor_name","text"),("reliability_score","float")]),
 "5. Vendor lead times": ("vendor_parts", ["vendor_id","part_id"], [("vendor_id","ref:vendors.vendor_id"),("part_id","ref:spare_parts.part_id"),
   ("avg_lead_time_days","int"),("lead_time_std_days","float"),("delay_risk_factor","float"),("unit_price","float"),("is_preferred","bool")]),
 "6. Sensor readings": ("equipment_readings", [], [("asset_id","ref:assets.asset_id"),("recorded_at","date"),("vibration_mm_s","float"),
   ("temperature_c","float"),("pressure_bar","float"),("runtime_hours","float"),("health_anomaly_flag","bool")]),
 "7. Work orders": ("work_orders", ["work_order_id"], [("work_order_id","text"),("asset_id","ref:assets.asset_id"),
   ("maintenance_type",["Preventive","Corrective","Emergency"]),("scheduled_or_completed_at","date"),("status",["Completed","Scheduled","In Progress"]),
   ("downtime_hours","float"),("maintenance_notes","text")]),
 "8. Parts on work order": ("work_order_parts", ["work_order_id","part_id"], [("work_order_id","ref:work_orders.work_order_id"),
   ("part_id","ref:spare_parts.part_id"),("qty_used","int")]),
 "9. Production schedule": ("production_schedules", [], [("asset_id","ref:assets.asset_id"),("schedule_date","date"),
   ("planned_runtime_hours","float"),("load_intensity_pct","float"),("is_bottleneck_shift","bool")]),
}
WEIGHTS = {"Critical": 1.0, "High": 0.8, "Medium": 0.55, "Low": 0.3}
DEFAULTS = {"carrying_cost_pct": 0.2, "reliability_score": 0.9, "delay_risk_factor": 1.0, "load_intensity_pct": 75.0}

def _ids(conn, ref):
    table, col = ref.split(".")
    cur = conn.cursor()
    cur.execute(f"SELECT {col} FROM dbo.{table} ORDER BY {col}")
    return [r[0] for r in cur.fetchall()]

def save(conn, table, keys, row, commit=True):
    cur = conn.cursor()
    where = " AND ".join(f"{k} = ?" for k in keys)
    exists = False
    if keys:
        cur.execute(f"SELECT COUNT(*) FROM dbo.{table} WHERE {where}", [row[k] for k in keys])
        exists = cur.fetchone()[0] > 0
    if exists:
        row.pop("created_at", None)
        cols = [c for c in row if c not in keys]
        cur.execute(f"UPDATE dbo.{table} SET {', '.join(c + ' = ?' for c in cols)} WHERE {where}",
                    [row[c] for c in cols] + [row[k] for k in keys])
    else:
        cur.execute(f"INSERT INTO dbo.{table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    if commit:
        conn.commit()
    return "updated" if exists else "added"

# Stops a repeated upload from duplicating rows in tables without an ID of their own
CSV_KEYS = {"equipment_readings": ["asset_id", "recorded_at"], "production_schedules": ["asset_id", "schedule_date"]}
MAX_ROWS = 3000


def derive(table, row):
    """Fill the columns the app calculates itself."""
    if table == "assets":
        row["criticality_weight"] = WEIGHTS[row["criticality_tier"]]
    if table == "work_orders":
        row["activity_group"] = classify_activity_group(row["maintenance_notes"], row["maintenance_type"])
        row["created_at"] = datetime.now()


def _convert(col, kind, text):
    if isinstance(kind, list):
        for option in kind:
            if option.lower() == text.lower():
                return option
        raise ValueError(f"must be one of {', '.join(kind)}")
    if kind in ("int", "float"):
        number = float(text.replace(",", ""))
        if not 0 <= number < float("inf") or (kind == "int" and not number.is_integer()):
            raise ValueError("must be a whole number, 0 or more" if kind == "int" else "must be 0 or more")
        return int(number) if kind == "int" else number
    if kind == "bool":
        if text.lower() in ("1", "yes", "true"):
            return True
        if text.lower() in ("0", "no", "false"):
            return False
        raise ValueError("must be yes or no")
    if kind == "date":
        try:
            stamp = datetime.fromisoformat(text)
        except ValueError:  # Excel in India usually writes day first
            stamp = pd.to_datetime(text.replace("/", "-"), dayfirst=True).to_pydatetime()
        return stamp if col in ("recorded_at", "scheduled_or_completed_at") else stamp.date()
    return text


def parse_csv(conn, fields, data):
    """Check every row first. Returns (rows, errors)."""
    data.columns = [str(c).strip().lower().replace(" ", "_") for c in data.columns]
    missing = [col for col, _ in fields if col not in data.columns]
    if missing:
        return [], [f"Missing column(s): {', '.join(missing)}"]
    refs = {col: {str(i) for i in _ids(conn, kind[4:])} for col, kind in fields
            if isinstance(kind, str) and kind.startswith("ref:")}
    rows, errors = [], []
    for line, record in enumerate(data.to_dict("records"), start=2):
        if not any(str(v).strip() for v in record.values()):
            continue
        row = {}
        for col, kind in fields:
            text = str(record[col]).strip()
            try:
                if not text:
                    raise ValueError("is empty")
                if col in refs and text not in refs[col]:
                    raise ValueError(f"'{text}' does not exist yet. Upload it first")
                row[col] = _convert(col, kind, text)
            except (ValueError, OverflowError) as exc:
                errors.append(f"Line {line}, {col}: {exc}")
        rows.append(row)
    return rows, errors


def import_rows(conn, table, keys, rows, progress=None):
    """Save all rows, or none if any of them fails."""
    keys = CSV_KEYS.get(table, keys)
    counts = {"added": 0, "updated": 0}
    try:
        for i, row in enumerate(rows, start=1):
            derive(table, row)
            counts[save(conn, table, keys, row, commit=False)] += 1
            if progress:
                progress.progress(i / len(rows))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return counts


def render_csv(conn):
    choice = st.selectbox("Which data is in your file?", list(FORMS), key="csv_choice")
    table, keys, fields = FORMS[choice]
    columns = [col for col, _ in fields]
    st.download_button("Download empty template", ",".join(columns) + "\n", f"{table}.csv", "text/csv")
    hints = {col: " / ".join(kind) for col, kind in fields if isinstance(kind, list)}
    hints.update({col: "yes / no" for col, kind in fields if kind == "bool"})
    hints.update({col: "YYYY-MM-DD" for col, kind in fields if kind == "date"})
    if hints:
        st.caption("Allowed values: " + "; ".join(f"**{c}**: {h}" for c, h in hints.items()))
    upload = st.file_uploader("Upload CSV file", type="csv", key=f"file_{table}")
    if upload is None:
        return
    try:
        try:
            data = pd.read_csv(upload, dtype=str, keep_default_na=False, encoding="utf-8-sig")
        except UnicodeDecodeError:
            upload.seek(0)
            data = pd.read_csv(upload, dtype=str, keep_default_na=False, encoding="cp1252")
    except Exception as exc:
        st.error(f"Could not read the file: {exc}")
        return
    if data.empty or len(data) > MAX_ROWS:
        st.error(f"The file needs between 1 and {MAX_ROWS} data rows.")
        return
    st.dataframe(data.head(10), hide_index=True)
    st.caption(f"{len(data)} rows. Rows that already exist are overwritten.")
    if st.button("Import", type="primary"):
        rows, errors = parse_csv(conn, fields, data)
        if errors:
            st.error("Nothing was saved. Fix these and upload again:\n\n" + "\n\n".join(errors[:10]))
            return
        try:
            counts = import_rows(conn, table, keys, rows, st.progress(0.0))
            st.success(f"Added {counts['added']} and updated {counts['updated']} rows.")
        except Exception as exc:
            st.error(f"Nothing was saved: {exc}")


def render_entry(conn):
    st.subheader("Enter data")
    if st.radio("How?", ["Upload CSV files", "Type into a form"], horizontal=True) == "Upload CSV files":
        st.caption("Upload in the order of the list: assets and spare parts first.")
        render_csv(conn)
        return
    st.caption("Fill in 1 and 2 first, because the other forms pick from them. An existing ID is overwritten with the form values.")
    choice = st.selectbox("What are you adding?", list(FORMS))
    table, keys, fields = FORMS[choice]
    with st.form(table, clear_on_submit=False):
        row = {}
        for col, kind in fields:
            label = col.replace("_", " ").capitalize()
            if isinstance(kind, list):
                row[col] = st.selectbox(label, kind)
            elif kind.startswith("ref:"):
                row[col] = st.selectbox(label, _ids(conn, kind[4:]), index=None)
            elif kind == "int":
                row[col] = int(st.number_input(label, min_value=0, step=1))
            elif kind == "float":
                row[col] = float(st.number_input(label, min_value=0.0, value=DEFAULTS.get(col, 0.0)))
            elif kind == "date":
                row[col] = st.date_input(label, value=date.today())
            elif kind == "bool":
                row[col] = st.checkbox(label)
            else:
                row[col] = st.text_input(label).strip()
        submitted = st.form_submit_button("Save", type="primary")
    if not submitted:
        return
    if any(v is None or v == "" for v in row.values()):
        st.error("Please fill in every field.")
        return
    derive(table, row)
    try:
        st.success(f"Row {save(conn, table, keys, row)}.")
    except Exception as exc:
        conn.rollback()
        st.error(f"Not saved: {exc}")
