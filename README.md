# SMART-MAINT

A Python and SQL-based smart maintenance and operations assistant featuring natural language querying, automated company alerts, and maintenance planning.

## Project Structure
- `app.py` – Main application entry point
- `nl_assistant.py` – Natural language query interface
- `planner_engine.py` – Maintenance scheduling and planning engine
- `company_alerts.py` – Alert generation and monitoring
- `db_config.py` – Database configuration
- `seed_and_preprocess.py` – Data preprocessing and database seeding
- `main.sql` / `SQLquery*.sql` – Database schema and analytical queries

## Setup & Installation
1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. Configure your database connection in `db_config.py`.
3. Run the application:
   ```bash
   python app.py
   ```
