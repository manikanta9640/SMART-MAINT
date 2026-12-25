"""Run beside db_config.py. No inventory changes or automatic seeding."""
import argparse
import os
import smtplib
import sqlite3
import ssl
import time
from contextlib import closing
from datetime import datetime
from email.message import EmailMessage
from email.headerregistry import Address
from pathlib import Path
import pandas as pd

SQL = """
                SELECT p.part_id, p.canonical_name, p.stock_on_hand, p.reorder_point,
                       p.safety_stock, p.open_po_qty, f.days_of_supply,
                       f.shortage_alert_level, f.recommended_reorder_qty, f.computed_at
                FROM dbo.spare_parts AS p
                LEFT JOIN dbo.demand_forecasts_and_alerts AS f ON f.part_id = p.part_id
            """

def stock_alerts(data, days):
    """One alert per part, with actual shortages taking priority."""
    df = data.copy()
    for key in ("stock_on_hand", "reorder_point", "safety_stock", "days_of_supply"):
        df[key] = pd.to_numeric(df[key], errors="coerce")
    qty = df["stock_on_hand"]
    remaining = df["days_of_supply"]
    df["Alert"] = ""
    df["order"] = 99
    rules = [
        (qty <= 0, "Out of stock"),
        (qty <= df["safety_stock"], "At or below safety stock"),
        (qty <= df["reorder_point"], "Reorder point reached"),
        (remaining.between(0, days), "Running low soon"),
        (df["shortage_alert_level"].isin(["Critical", "Warning"]), "Forecast shortage"),
        (qty.isna() | df["reorder_point"].isna() | df["safety_stock"].isna(), "Check inventory data"),
    ]
    for rank, (condition, label) in enumerate(rules):
        mask = condition.fillna(False) & df["Alert"].eq("")
        df.loc[mask, "Alert"] = label
        df.loc[mask, "order"] = rank
    return df[df["order"] < 99].sort_values(["order", "days_of_supply", "stock_on_hand"])


def describe(row):
    def value(key):
        v = row[key]
        return "unknown" if pd.isna(v) else str(v)
    return (f"{row['canonical_name']} ({row['part_id']}) — {row['Alert']}\n"
            f"Available: {value('stock_on_hand')} | Reorder point: {value('reorder_point')} | "
            f"Safety stock: {value('safety_stock')}\n"
            f"On order: {value('open_po_qty')} | Suggested order: {value('recommended_reorder_qty')}\n"
            f"Estimated days left: {value('days_of_supply')} | Forecast date: {value('computed_at')}")


def send(cfg, subject, body):
    msg = EmailMessage()
    msg['From'], msg['To'], msg['Subject'] = cfg.sender, cfg.to, subject
    msg.set_content(body)
    ctx = ssl.create_default_context()
    if cfg.port == 465:
        client = smtplib.SMTP_SSL(cfg.host, cfg.port, timeout=25, context=ctx)
    else:
        client = smtplib.SMTP(cfg.host, cfg.port, timeout=25)
    with client:
        if cfg.port != 465:
            client.starttls(context=ctx)
        client.login(cfg.user, cfg.password)
        client.send_message(msg)


def notify(alerts, state, scope, deliver):
    # Serialize simultaneous checks and save state only after SMTP acceptance.
    with closing(sqlite3.connect(state, timeout=60)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS sent(scope TEXT, part TEXT, severity INTEGER, PRIMARY KEY(scope,part))")
        db.execute("BEGIN IMMEDIATE")
        old = dict(db.execute("SELECT part,severity FROM sent WHERE scope=?", (scope,)))
        current, lines = {}, []
        for row in alerts.to_dict("records"):
            part, rank = str(row["part_id"]), int(row["order"])
            current[part] = rank
            if rank < old.get(part, 99):
                lines.append(describe(row))
        if lines:
            deliver(f"SmartMaint | {len(lines)} new or worsening stock alerts",
                    f"Inventory check {datetime.now().astimezone():%Y-%m-%d %H:%M %Z}\n\n"
                    + "\n\n".join(lines) + "\n\nCheck outstanding orders before purchasing.")
        db.execute("DELETE FROM sent WHERE scope=?", (scope,))
        db.executemany("INSERT INTO sent VALUES (?,?,?)", [(scope,k,v) for k,v in current.items()])
        return len(lines)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["preview","test","once","watch"], nargs="?", default="preview")
    p.add_argument("--server", default=os.getenv("SMARTMAINT_SERVER", r".\SQLEXPRESS"))
    p.add_argument("--database", default=os.getenv("SMARTMAINT_DB","SmartMaint"))
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--seconds", type=int, default=60)
    cfg = p.parse_args()
    if not 1 <= cfg.days <= 60 or cfg.seconds < 30:
        p.error("Use 1–60 days and an interval of at least 30 seconds.")
    if cfg.mode != "preview":
        cfg.to = input("Company recipient email: ").strip()
        cfg.sender = input("Sender email: ").strip()
        for addr in (cfg.to, cfg.sender):
            if not Address(addr_spec=addr).domain:
                p.error("Enter a single complete email address.")
        cfg.host = input("Approved SMTP hostname: ").strip()
        cfg.port = int(input("SMTP port [587 STARTTLS or 465 SSL]: ") or 587)
        cfg.user = input("SMTP username [Enter for sender email]: ").strip() or cfg.sender
        if not cfg.host or cfg.port not in (465,587):
            p.error("Supply a host and port 587 or 465.")
        print(f"Mode {cfg.mode} | From {cfg.sender} to {cfg.to} via {cfg.host}")
        if cfg.mode != "test":
            print(f"Inventory from {cfg.server} / {cfg.database}. Verify this is approved company data.")
        if input("Type SEND to confirm: ").strip() != "SEND":
            return
        cfg.password = input("SMTP app password (visible): ").replace(" ", "")
        if cfg.mode == "test":
            send(cfg, "SmartMaint email test", "Test only. No inventory information is included.")
            print("Test accepted by the mail server. Check the recipient inbox.")
            return
    from db_config import get_connection, read_sql_df
    state = Path.home() / ".smartmaint_mail.sqlite3"
    while True:
        try:
            with closing(get_connection(server=cfg.server, database=cfg.database,
                        username="", password="", trusted_connection=True)) as conn:
                data = read_sql_df(SQL, conn)
            if not isinstance(data, pd.DataFrame) or data.empty:
                raise ValueError("Inventory unavailable or empty. Previous alert state preserved.")
            alerts = stock_alerts(data, cfg.days)
            if cfg.mode == "preview":
                print("\n\n".join(map(describe,alerts.to_dict("records"))) or "No stock alerts.")
                return
            scope = repr((cfg.server,cfg.database,cfg.to))
            n = notify(alerts, state, scope, lambda subject,body: send(cfg,subject,body))
            print(f"{datetime.now():%H:%M:%S} | {len(alerts)} active | {n} emailed", flush=True)
        except smtplib.SMTPAuthenticationError:
            raise SystemExit("SMTP login rejected. Check the sender account and approved SMTP settings.")
        except Exception as exc:
            print(f"Check failed: {type(exc).__name__}: {exc}", flush=True)
            if cfg.mode != "watch":
                raise SystemExit(1)
        if cfg.mode != "watch":
            return
        time.sleep(cfg.seconds)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Stopped.")
