# Digital Udhaar Register

A simple SaaS web app for Indian electrical material wholesalers who supply
goods to contractors and retailers on credit (udhaar). It replaces the paper
notebook/Excel register with clear tracking of credit sales, partial payments,
outstanding and overdue balances, project-wise amounts, WhatsApp payment
reminders, and customer statements.

**Live preview:** https://digital-udhaar-register.onrender.com
(demo login: `demo@udhaar.in` / `demo12345` — fictional demo data only.
Free hosting sleeps when idle, so the first load may take about a minute.)

## Features

- **Accounts** — wholesaler registration/login/logout, business profile
  (shop, owner, mobile, address, optional GST), change password.
  Each wholesaler's data is fully isolated from other accounts.
- **Dashboard** — total outstanding, total credit sales, payments received,
  overdue amount, active contractors, recent transactions, quick actions.
- **Contractors** — add/edit/search contractors and retailers, with profile
  pages showing totals, transaction history, and associated projects.
- **Credit sales** — invoice/reference number, optional quotation reference,
  project, material description, total amount, initial payment, due date.
  Outstanding is calculated automatically.
- **Partial payments** — record payments against individual invoices
  (Cash / UPI / Bank Transfer / Cheque / Other). Overpayment, zero and
  negative payments are rejected.
- **Projects** — project-wise balances per contractor
  (e.g. Sector 62 Office Wiring vs Noida Apartment Wiring).
- **Outstanding & overdue** — filter by All / Pending / Overdue / Paid,
  contractor, or project; overdue invoices sorted by oldest due date with
  days overdue.
- **WhatsApp reminders** — one click opens WhatsApp with a prefilled reminder
  message (click-to-chat; the wholesaler reviews and sends it manually),
  plus a copy-message option. No paid WhatsApp API.
- **Statements** — printable and PDF customer statements, per contractor or
  per project.
- **Mobile-first design** — large buttons, clear forms, readable amounts;
  works on Android, iPhone, tablet, and desktop.

Example flow: supply ₹25,000 of material, receive ₹10,000 immediately
(outstanding ₹15,000), later receive ₹5,000 (outstanding ₹10,000) — the
invoice, contractor, project, and dashboard totals all update automatically.

## Tech stack

- Python **Flask** + Jinja templates + Bootstrap 5 (CDN)
- **Flask-SQLAlchemy**; SQLite locally, **PostgreSQL** in production via
  `DATABASE_URL`
- Money stored as `Numeric`/`Decimal` — never float
- **ReportLab** for PDF statements; **gunicorn** in production
- Security: hashed passwords, CSRF protection, secure session cookies,
  login rate limiting, server-side tenant isolation on every record

## Run locally

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # set a real SECRET_KEY
python app.py          # http://localhost:5000
```

Tables are created automatically on first start.

## Tests

```bash
pip install pytest
python -m pytest tests/ -q
```

Tests cover the full business workflow (register → contractor → project →
₹25,000 credit sale → partial payments → balances), overdue tracking,
payment validation, cross-tenant access denial, WhatsApp reminder links,
and PDF statements.

## Deployment

Currently deployed free of cost:

- **Web:** Render free web service (Singapore), deployed from this repo —
  see `render.yaml`. Sleeps after ~15 minutes idle.
- **Database:** Neon free PostgreSQL (Singapore), connected via the
  `DATABASE_URL` environment variable. No expiry; 1 GB storage.

Environment variables: `DATABASE_URL`, `SECRET_KEY`, `FLASK_ENV=production`.
Start command: `gunicorn "app:create_app()" --bind 0.0.0.0:$PORT`.

## Roadmap

- Subscription billing (proposed Basic ₹149/month, Pro ₹299/month) — not yet
  implemented; billing is disabled during MVP validation.
- Hindi localisation.
- Alembic/Flask-Migrate before production schema changes.

## Project structure

```
app.py            # models, templates, and all routes (single-file MVP)
tests/            # pytest test suite
requirements.txt  # Python dependencies
render.yaml       # Render deployment blueprint
Procfile          # gunicorn start command
.env.example      # environment variable template
```

## MCP development tools

MCP server configs for GitHub, Neon, Render, and Playwright are included
(`.mcp.json`, `.vscode/mcp.json`, `.cursor/mcp.json`) — see [MCP.md](MCP.md).
