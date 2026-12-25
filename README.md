SMART-MAINT
A Python and SQL-based smart maintenance and operations assistant featuring natural language querying, automated company alerts, and maintenance planning.
Project Structure
`app.py` – Main application entry point
`nl\_assistant.py` – Natural language query interface
`planner\_engine.py` – Maintenance scheduling and planning engine
`company\_alerts.py` – Alert generation and monitoring
`db\_config.py` – Database configuration
`seed\_and\_preprocess.py` – Data preprocessing and database seeding
`main.sql` / `SQLquery\*.sql` – Database schema and analytical queries
Setup & Installation
Install dependencies:
```bash
   pip install -r requirements.txt
   ```
Configure your database connection in `db\_config.py`.
Run the application:
```bash
   python app.py
   ```
