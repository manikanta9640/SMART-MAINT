# SMART-MAINT
AI-assisted spare parts demand and maintenance prioritization planner (Streamlit).

## Run on your computer
    pip install -r requirements.txt
    streamlit run app.py

With no settings it uses a local SQLite file. To use your SQL Server, run `main.sql` in SSMS, then in PowerShell:

    $env:SMARTMAINT_SERVER="localhost\SQLEXPRESS"
    streamlit run app.py

## Put it online (no Azure)
1. Create a free PostgreSQL database (for example at neon.tech) and copy its connection string.
2. Push these files to GitHub.
3. At share.streamlit.io, create an app from the repository with main file `app.py`.
4. In Advanced settings > Secrets, add:

       DATABASE_URL = "postgresql://...your string..."
       ADMIN_USERNAME = "admin"
       ADMIN_PASSWORD = "choose-a-long-password"

5. Deploy, set the app's sharing to public, and share the link.

Without DATABASE_URL the online app loses its data whenever it restarts.
Visitors sign up as viewers. The admin can make them editors.

## How it meets the problem statement
| Requirement | Where |
|---|---|
| Demand outlook, shortage alerts, reorder priority | `planner_engine.py`, tab 2 |
| Maintenance priority under limited technician hours | tab 1 |
| Explainable recommendations (criticality, availability, risk) | tab 1 and 2 |
| Natural language planning support | `nl_assistant.py`, tab 3 |
| Duplicate name cleaning, activity grouping, synthetic data | `seed_and_preprocess.py`, tab 4 |
| Manual data entry, logins, email alerts (extras) | `data_entry.py`, `auth.py`, `company_alerts.py` |

The risk scores and forecasts are rule-based formulas, not a trained machine learning model.
