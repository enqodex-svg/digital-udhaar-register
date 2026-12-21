# Digital Udhaar Register

A simple SaaS web app for Indian electrical material wholesalers to track
credit (udhaar) given to contractors and retailers: credit sales, partial
payments, project-wise balances, overdue tracking, WhatsApp payment
reminders (click-to-chat), and printable/PDF customer statements.

## Stack
- Python Flask + Jinja templates + Bootstrap 5 (CDN), mobile-first
- Flask-SQLAlchemy; SQLite locally, PostgreSQL in production via `DATABASE_URL`
- Money stored as `Numeric`/`Decimal` (never float)
- ReportLab for PDF statements; gunicorn in production

## Run locally
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # set a real SECRET_KEY
python app.py          # http://localhost:5000
```
Tables are created automatically on first start (`db.create_all()` — fine for
the MVP; add Flask-Migrate/Alembic before evolving the schema in production).

## Tests
```bash
pip install pytest
python -m pytest tests/ -q
```

## Deploy (Render)
`render.yaml` defines a free web service + free PostgreSQL database.
Push this repo to GitHub, then in Render: **New → Blueprint**, select the
repo. Render sets `DATABASE_URL` and generates `SECRET_KEY`; `FLASK_ENV=production`
enables secure session cookies and HTTPS is provided by Render.
Note: Render's free web service sleeps when idle and its free Postgres has
size/expiry limits — review current limits before relying on it for real
business records; a small paid database is recommended for production data.
Any other host works too: set `DATABASE_URL` (PostgreSQL), `SECRET_KEY`,
`FLASK_ENV=production`, and run the `Procfile` command with gunicorn.

## Features
- Registration/login/logout, business profile, change password
- Dashboard: outstanding, credit sales, payments received, overdue, contractors
- Contractors with search, profile totals, history, projects
- Credit sales with invoice/quotation refs, initial payment, due dates
- Partial payments (Cash/UPI/Bank Transfer/Cheque/Other); overpayment rejected
- Project-wise balances; outstanding page with Pending/Overdue/Paid filters
- WhatsApp click-to-chat reminders + copy-message (wholesaler reviews & sends)
- Contractor/project statements: printable HTML and PDF download

## Security
Hashed passwords (Werkzeug), CSRF tokens on all forms, login rate limiting,
secure cookie flags in production, env-based secrets, and strict tenant
isolation — every query is scoped to the logged-in wholesaler and other
tenants' records return 404.

## Not yet included (by design)
Subscription billing (planned Basic ₹149/mo, Pro ₹299/mo), advance payments,
Hindi localisation, paid WhatsApp API.
