"""Digital Udhaar Register — credit (udhaar) tracking for electrical wholesalers.

Simple Flask + SQLAlchemy app. SQLite locally, PostgreSQL in production
via DATABASE_URL. Money is always Decimal/Numeric, never float.
"""
import os
import re
import secrets
import time
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import wraps
from io import BytesIO
from urllib.parse import quote

from flask import (Flask, abort, flash, g, redirect, render_template_string,
                   request, send_file, session, url_for)
from flask_sqlalchemy import SQLAlchemy
from jinja2 import DictLoader
from sqlalchemy import func
from werkzeug.security import check_password_hash, generate_password_hash

db = SQLAlchemy()
PAYMENT_METHODS = ["Cash", "UPI", "Bank Transfer", "Cheque", "Other"]
ZERO = Decimal("0.00")

# ---------------------------------------------------------------- models
class User(db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    shop_name = db.Column(db.String(200), nullable=False)
    owner_name = db.Column(db.String(200), nullable=False)
    mobile = db.Column(db.String(20), nullable=False)
    address = db.Column(db.Text, default="")
    gst_number = db.Column(db.String(20), default="")
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

class Contractor(db.Model):
    __tablename__ = "contractors"
    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    name = db.Column(db.String(200), nullable=False)
    mobile = db.Column(db.String(20), nullable=False)
    company_name = db.Column(db.String(200), default="")
    address = db.Column(db.Text, default="")
    gst_number = db.Column(db.String(20), default="")
    notes = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    projects = db.relationship("Project", backref="contractor", lazy="dynamic")
    sales = db.relationship("CreditSale", backref="contractor", lazy="dynamic")

class Project(db.Model):
    __tablename__ = "projects"
    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    contractor_id = db.Column(db.Integer, db.ForeignKey("contractors.id"), nullable=False, index=True)
    name = db.Column(db.String(200), nullable=False)
    location = db.Column(db.String(200), default="")
    description = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    sales = db.relationship("CreditSale", backref="project", lazy="dynamic")

class CreditSale(db.Model):
    __tablename__ = "credit_sales"
    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    contractor_id = db.Column(db.Integer, db.ForeignKey("contractors.id"), nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=True, index=True)
    sale_date = db.Column(db.Date, nullable=False, default=date.today)
    invoice_number = db.Column(db.String(60), nullable=False)
    quotation_ref = db.Column(db.String(60), default="")
    description = db.Column(db.Text, default="")
    total_amount = db.Column(db.Numeric(14, 2), nullable=False)
    due_date = db.Column(db.Date, nullable=True)
    notes = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    payments = db.relationship("Payment", backref="sale", lazy="dynamic",
                               order_by="Payment.payment_date, Payment.id")

    @property
    def amount_received(self):
        total = db.session.query(func.coalesce(func.sum(Payment.amount), 0)).filter(
            Payment.credit_sale_id == self.id).scalar()
        return Decimal(str(total)).quantize(Decimal("0.01"))

    @property
    def outstanding(self):
        return (Decimal(str(self.total_amount)) - self.amount_received).quantize(Decimal("0.01"))

    @property
    def status(self):
        if self.outstanding <= ZERO:
            return "Paid"
        if self.due_date and self.due_date < date.today():
            return "Overdue"
        return "Pending"

    @property
    def days_overdue(self):
        if self.status == "Overdue":
            return (date.today() - self.due_date).days
        return 0

class Payment(db.Model):
    __tablename__ = "payments"
    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    credit_sale_id = db.Column(db.Integer, db.ForeignKey("credit_sales.id"), nullable=False, index=True)
    payment_date = db.Column(db.Date, nullable=False, default=date.today)
    amount = db.Column(db.Numeric(14, 2), nullable=False)
    method = db.Column(db.String(30), nullable=False, default="Cash")
    reference = db.Column(db.String(100), default="")
    notes = db.Column(db.Text, default="")
    is_initial = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

# ---------------------------------------------------------------- helpers
def parse_money(value, field="Amount", allow_zero=False):
    try:
        amount = Decimal(str(value).strip().replace(",", ""))
    except (InvalidOperation, AttributeError):
        raise ValueError(f"{field} must be a valid number.")
    if amount < 0 or (amount == 0 and not allow_zero):
        raise ValueError(f"{field} must be greater than zero.")
    return amount.quantize(Decimal("0.01"))

def parse_date(value, field="Date", required=True):
    value = (value or "").strip()
    if not value:
        if required:
            raise ValueError(f"{field} is required.")
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError(f"{field} is not a valid date.")

def inr(amount):
    amount = Decimal(str(amount or 0))
    sign = "-" if amount < 0 else ""
    whole, _, frac = f"{abs(amount):.2f}".partition(".")
    # Indian digit grouping
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:]); head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return f"{sign}₹{whole}.{frac}"

def whatsapp_link(user, sale):
    digits = re.sub(r"\D", "", sale.contractor.mobile or "")
    if len(digits) == 10:
        digits = "91" + digits
    due = sale.due_date.strftime("%d %B %Y") if sale.due_date else "—"
    message = (
        f"Namaste {sale.contractor.name} Ji,\n\n"
        "This is a friendly reminder regarding the outstanding payment for "
        "electrical materials supplied.\n\n"
        f"Invoice: {sale.invoice_number}\n"
        f"Outstanding Amount: {inr(sale.outstanding)}\n"
        f"Due Date: {due}\n\n"
        "Kindly arrange the payment at your convenience.\n\n"
        f"Thank you, {user.shop_name}"
    )
    return f"https://wa.me/{digits}?text={quote(message)}", message

def sale_totals(sales):
    sales = list(sales)
    credit = sum((Decimal(str(s.total_amount)) for s in sales), ZERO)
    received = sum((s.amount_received for s in sales), ZERO)
    outstanding = credit - received
    overdue = sum((s.outstanding for s in sales if s.status == "Overdue"), ZERO)
    return {"credit": credit, "received": received,
            "outstanding": outstanding, "overdue": overdue}

# ---------------------------------------------------------------- templates
BASE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ title or 'Digital Udhaar Register' }}</title>
<link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css" rel="stylesheet">
<style>
body{background:#f4f6f9}.navbar{background:#0b2a5b}.navbar a{color:#fff!important}
.card{border:0;box-shadow:0 1px 4px rgba(0,0,0,.08);border-radius:14px}
.stat{font-size:1.5rem;font-weight:700}.money{font-variant-numeric:tabular-nums;white-space:nowrap}
.text-overdue{color:#c0392b;font-weight:700}.text-paid{color:#1e8449;font-weight:700}
.btn{min-height:44px}.nav-scroll{overflow-x:auto;white-space:nowrap}
@media print{.no-print{display:none!important}body{background:#fff}}
</style></head><body>
{% if g.user %}<nav class="navbar navbar-expand-lg no-print"><div class="container-fluid">
<a class="navbar-brand fw-bold" href="{{ url_for('dashboard') }}">Digital Udhaar Register</a>
<button class="navbar-toggler navbar-dark" type="button" data-bs-toggle="collapse" data-bs-target="#nav"><span class="navbar-toggler-icon"></span></button>
<div class="collapse navbar-collapse" id="nav"><ul class="navbar-nav me-auto">
{% for endpoint,label in [('dashboard','Dashboard'),('contractors','Contractors'),('sales','Credit Sales'),('payments','Payments'),('projects','Projects'),('outstanding','Outstanding'),('statements','Statements'),('settings','Settings')] %}
<li class="nav-item"><a class="nav-link" href="{{ url_for(endpoint) }}">{{ label }}</a></li>{% endfor %}
</ul><span class="text-white me-3">{{ g.user.shop_name }}</span>
<form method="post" action="{{ url_for('logout') }}"><input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
<button class="btn btn-outline-light btn-sm">Logout</button></form></div></div></nav>{% endif %}
<main class="container py-4" style="max-width:1100px">
{% with messages=get_flashed_messages(with_categories=true) %}{% for cat,msg in messages %}
<div class="alert alert-{{ cat }} no-print">{{ msg }}</div>{% endfor %}{% endwith %}
{% block content %}{% endblock %}</main>
<script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js"></script>
</body></html>"""

def page(body):
    return '{% extends "base" %}{% block content %}' + body + '{% endblock %}'

CSRF = '<input type="hidden" name="csrf_token" value="{{ csrf_token() }}">'

TEMPLATES = {
"base": BASE,
"auth": page("""
<div class="row justify-content-center"><div class="col-md-6 col-lg-5">
<div class="text-center mb-4"><h1 class="h3 fw-bold" style="color:#0b2a5b">Digital Udhaar Register</h1>
<p class="text-muted">Credit register for electrical wholesalers</p></div>
<div class="card p-4"><h2 class="h5 mb-3">{{ heading }}</h2>
<form method="post">""" + CSRF + """
{% if mode=='register' %}
<div class="mb-3"><label class="form-label">Shop name *</label><input class="form-control" name="shop_name" required value="{{ form.get('shop_name','') }}"></div>
<div class="mb-3"><label class="form-label">Owner name *</label><input class="form-control" name="owner_name" required value="{{ form.get('owner_name','') }}"></div>
<div class="mb-3"><label class="form-label">Mobile number *</label><input class="form-control" name="mobile" required inputmode="tel" value="{{ form.get('mobile','') }}"></div>
<div class="mb-3"><label class="form-label">Business address</label><textarea class="form-control" name="address">{{ form.get('address','') }}</textarea></div>
<div class="mb-3"><label class="form-label">GST number (optional)</label><input class="form-control" name="gst_number" value="{{ form.get('gst_number','') }}"></div>
{% endif %}
<div class="mb-3"><label class="form-label">Email *</label><input class="form-control" type="email" name="email" required value="{{ form.get('email','') }}"></div>
<div class="mb-3"><label class="form-label">Password *</label><input class="form-control" type="password" name="password" required minlength="8"></div>
<button class="btn btn-primary w-100">{{ heading }}</button></form>
<p class="text-center mt-3 mb-0">{% if mode=='register' %}Already registered? <a href="{{ url_for('login') }}">Login</a>
{% else %}New here? <a href="{{ url_for('register') }}">Create account</a>{% endif %}</p>
</div></div></div>"""),
"dashboard": page("""
<h1 class="h4 mb-3">Dashboard</h1>
<div class="row g-3 mb-4">
{% for label,value,cls in [('Total Outstanding',totals.outstanding,''),('Total Credit Sales',totals.credit,''),('Payments Received',totals.received,'text-paid'),('Overdue Amount',totals.overdue,'text-overdue')] %}
<div class="col-6 col-lg-3"><div class="card p-3"><div class="text-muted small">{{ label }}</div>
<div class="stat money {{ cls }}">{{ value|inr }}</div></div></div>{% endfor %}
<div class="col-6 col-lg-3"><div class="card p-3"><div class="text-muted small">Active Contractors</div>
<div class="stat">{{ contractor_count }}</div></div></div></div>
<div class="card p-3 mb-4"><h2 class="h6">Quick actions</h2><div class="d-flex flex-wrap gap-2">
<a class="btn btn-primary" href="{{ url_for('contractor_new') }}">Add Contractor</a>
<a class="btn btn-primary" href="{{ url_for('sale_new') }}">Record Credit Sale</a>
<a class="btn btn-success" href="{{ url_for('payment_new') }}">Record Payment</a>
<a class="btn btn-outline-primary" href="{{ url_for('outstanding') }}">View Outstanding</a>
<a class="btn btn-outline-primary" href="{{ url_for('statements') }}">Download Statement</a></div></div>
<div class="card p-3"><h2 class="h6">Recent transactions</h2>
{% if recent %}<div class="table-responsive"><table class="table table-sm align-middle">
<tr><th>Date</th><th>Contractor</th><th>Invoice</th><th class="text-end">Total</th><th class="text-end">Outstanding</th><th>Status</th></tr>
{% for s in recent %}<tr><td>{{ s.sale_date }}</td><td><a href="{{ url_for('contractor_detail',id=s.contractor_id) }}">{{ s.contractor.name }}</a></td>
<td><a href="{{ url_for('sale_detail',id=s.id) }}">{{ s.invoice_number }}</a></td>
<td class="text-end money">{{ s.total_amount|inr }}</td><td class="text-end money">{{ s.outstanding|inr }}</td>
<td class="{% if s.status=='Overdue' %}text-overdue{% elif s.status=='Paid' %}text-paid{% endif %}">{{ s.status }}</td></tr>{% endfor %}
</table></div>{% else %}<p class="text-muted mb-0">No transactions yet. Add a contractor and record your first credit sale.</p>{% endif %}</div>"""),
}

TEMPLATES.update({
"contractors": page("""
<div class="d-flex justify-content-between align-items-center mb-3"><h1 class="h4 mb-0">Contractors</h1>
<a class="btn btn-primary" href="{{ url_for('contractor_new') }}">Add Contractor</a></div>
<form class="mb-3" method="get"><div class="input-group">
<input class="form-control" name="q" value="{{ q }}" placeholder="Search name, mobile or company">
<button class="btn btn-outline-primary">Search</button></div></form>
<div class="card p-3">{% if rows %}<div class="table-responsive"><table class="table align-middle">
<tr><th>Name</th><th>Mobile</th><th class="text-end">Outstanding</th><th class="text-end">Overdue</th></tr>
{% for c,t in rows %}<tr><td><a href="{{ url_for('contractor_detail',id=c.id) }}">{{ c.name }}</a>
{% if c.company_name %}<div class="text-muted small">{{ c.company_name }}</div>{% endif %}</td>
<td>{{ c.mobile }}</td><td class="text-end money">{{ t.outstanding|inr }}</td>
<td class="text-end money text-overdue">{{ t.overdue|inr }}</td></tr>{% endfor %}</table></div>
{% else %}<p class="text-muted mb-0">No contractors found.</p>{% endif %}</div>"""),
"contractor_form": page("""
<h1 class="h4 mb-3">{{ heading }}</h1><div class="card p-4"><form method="post">""" + CSRF + """
<div class="row g-3">
<div class="col-md-6"><label class="form-label">Contractor name *</label><input class="form-control" name="name" required value="{{ c.name if c else '' }}"></div>
<div class="col-md-6"><label class="form-label">Mobile number *</label><input class="form-control" name="mobile" required inputmode="tel" value="{{ c.mobile if c else '' }}"></div>
<div class="col-md-6"><label class="form-label">Company name</label><input class="form-control" name="company_name" value="{{ c.company_name if c else '' }}"></div>
<div class="col-md-6"><label class="form-label">GST number</label><input class="form-control" name="gst_number" value="{{ c.gst_number if c else '' }}"></div>
<div class="col-12"><label class="form-label">Address</label><textarea class="form-control" name="address">{{ c.address if c else '' }}</textarea></div>
<div class="col-12"><label class="form-label">Notes</label><textarea class="form-control" name="notes">{{ c.notes if c else '' }}</textarea></div>
</div><button class="btn btn-primary mt-3">Save Contractor</button></form></div>"""),
"contractor_detail": page("""
<div class="d-flex flex-wrap justify-content-between gap-2 mb-3"><div><h1 class="h4 mb-0">{{ c.name }}</h1>
<div class="text-muted">{{ c.company_name }} · {{ c.mobile }}{% if c.gst_number %} · GST {{ c.gst_number }}{% endif %}</div>
{% if c.address %}<div class="text-muted">{{ c.address }}</div>{% endif %}</div>
<div class="d-flex gap-2"><a class="btn btn-outline-primary" href="{{ url_for('contractor_edit',id=c.id) }}">Edit</a>
<a class="btn btn-outline-primary" href="{{ url_for('statement_contractor',id=c.id) }}">Statement</a>
<a class="btn btn-primary" href="{{ url_for('sale_new',contractor_id=c.id) }}">Record Credit Sale</a></div></div>
<div class="row g-3 mb-4">
{% for label,value,cls in [('Total Credit Sales',totals.credit,''),('Payments Received',totals.received,'text-paid'),('Current Outstanding',totals.outstanding,''),('Overdue',totals.overdue,'text-overdue')] %}
<div class="col-6 col-lg-3"><div class="card p-3"><div class="text-muted small">{{ label }}</div>
<div class="stat money {{ cls }}">{{ value|inr }}</div></div></div>{% endfor %}</div>
<div class="card p-3 mb-4"><h2 class="h6">Projects</h2>
{% if project_rows %}<div class="table-responsive"><table class="table table-sm">
<tr><th>Project</th><th>Location</th><th class="text-end">Outstanding</th></tr>
{% for p,t in project_rows %}<tr><td><a href="{{ url_for('project_detail',id=p.id) }}">{{ p.name }}</a></td>
<td>{{ p.location }}</td><td class="text-end money">{{ t.outstanding|inr }}</td></tr>{% endfor %}</table></div>
{% else %}<p class="text-muted">No projects yet.</p>{% endif %}
<a class="btn btn-outline-primary btn-sm" href="{{ url_for('project_new',contractor_id=c.id) }}">Add Project</a></div>
<div class="card p-3"><h2 class="h6">Transaction history</h2>
{% if sales %}<div class="table-responsive"><table class="table table-sm align-middle">
<tr><th>Date</th><th>Invoice</th><th>Project</th><th class="text-end">Total</th><th class="text-end">Received</th><th class="text-end">Outstanding</th><th>Status</th></tr>
{% for s in sales %}<tr><td>{{ s.sale_date }}</td><td><a href="{{ url_for('sale_detail',id=s.id) }}">{{ s.invoice_number }}</a></td>
<td>{{ s.project.name if s.project else '—' }}</td><td class="text-end money">{{ s.total_amount|inr }}</td>
<td class="text-end money text-paid">{{ s.amount_received|inr }}</td><td class="text-end money">{{ s.outstanding|inr }}</td>
<td class="{% if s.status=='Overdue' %}text-overdue{% elif s.status=='Paid' %}text-paid{% endif %}">{{ s.status }}</td></tr>{% endfor %}
</table></div>{% else %}<p class="text-muted mb-0">No credit sales yet.</p>{% endif %}</div>
<form method="post" action="{{ url_for('contractor_delete',id=c.id) }}" class="mt-3"
 onsubmit="return confirm('Delete this contractor? Only possible if there are no transactions.')">""" + CSRF + """
<button class="btn btn-outline-danger btn-sm">Delete Contractor</button></form>"""),
"projects": page("""
<div class="d-flex justify-content-between align-items-center mb-3"><h1 class="h4 mb-0">Projects</h1>
<a class="btn btn-primary" href="{{ url_for('project_new') }}">Add Project</a></div>
<div class="card p-3">{% if rows %}<div class="table-responsive"><table class="table align-middle">
<tr><th>Project</th><th>Contractor</th><th>Location</th><th class="text-end">Credit</th><th class="text-end">Outstanding</th></tr>
{% for p,t in rows %}<tr><td><a href="{{ url_for('project_detail',id=p.id) }}">{{ p.name }}</a></td>
<td>{{ p.contractor.name }}</td><td>{{ p.location }}</td>
<td class="text-end money">{{ t.credit|inr }}</td><td class="text-end money">{{ t.outstanding|inr }}</td></tr>{% endfor %}
</table></div>{% else %}<p class="text-muted mb-0">No projects yet.</p>{% endif %}</div>"""),
"project_form": page("""
<h1 class="h4 mb-3">{{ heading }}</h1><div class="card p-4"><form method="post">""" + CSRF + """
<div class="mb-3"><label class="form-label">Contractor *</label><select class="form-select" name="contractor_id" required>
<option value="">Select contractor</option>
{% for c in contractors %}<option value="{{ c.id }}" {% if selected==c.id %}selected{% endif %}>{{ c.name }}</option>{% endfor %}</select></div>
<div class="mb-3"><label class="form-label">Project name *</label><input class="form-control" name="name" required value="{{ p.name if p else '' }}"></div>
<div class="mb-3"><label class="form-label">Project location</label><input class="form-control" name="location" value="{{ p.location if p else '' }}"></div>
<div class="mb-3"><label class="form-label">Description</label><textarea class="form-control" name="description">{{ p.description if p else '' }}</textarea></div>
<button class="btn btn-primary">Save Project</button></form></div>"""),
"project_detail": page("""
<div class="d-flex flex-wrap justify-content-between gap-2 mb-3"><div><h1 class="h4 mb-0">{{ p.name }}</h1>
<div class="text-muted">{{ p.contractor.name }}{% if p.location %} · {{ p.location }}{% endif %}</div></div>
<div class="d-flex gap-2"><a class="btn btn-outline-primary" href="{{ url_for('project_edit',id=p.id) }}">Edit</a>
<a class="btn btn-outline-primary" href="{{ url_for('statement_project',id=p.id) }}">Statement</a></div></div>
<div class="row g-3 mb-4">
{% for label,value in [('Total Credit',totals.credit),('Received',totals.received),('Outstanding',totals.outstanding),('Overdue',totals.overdue)] %}
<div class="col-6 col-lg-3"><div class="card p-3"><div class="text-muted small">{{ label }}</div>
<div class="stat money">{{ value|inr }}</div></div></div>{% endfor %}</div>
<div class="card p-3"><h2 class="h6">Credit sales</h2>
{% if sales %}<div class="table-responsive"><table class="table table-sm">
<tr><th>Date</th><th>Invoice</th><th class="text-end">Total</th><th class="text-end">Outstanding</th><th>Status</th></tr>
{% for s in sales %}<tr><td>{{ s.sale_date }}</td><td><a href="{{ url_for('sale_detail',id=s.id) }}">{{ s.invoice_number }}</a></td>
<td class="text-end money">{{ s.total_amount|inr }}</td><td class="text-end money">{{ s.outstanding|inr }}</td><td>{{ s.status }}</td></tr>{% endfor %}
</table></div>{% else %}<p class="text-muted mb-0">No credit sales for this project yet.</p>{% endif %}</div>"""),
"sales": page("""
<div class="d-flex justify-content-between align-items-center mb-3"><h1 class="h4 mb-0">Credit Sales</h1>
<a class="btn btn-primary" href="{{ url_for('sale_new') }}">Record Credit Sale</a></div>
<div class="card p-3">{% if sales %}<div class="table-responsive"><table class="table align-middle">
<tr><th>Date</th><th>Contractor</th><th>Invoice</th><th>Project</th><th class="text-end">Total</th><th class="text-end">Outstanding</th><th>Due</th><th>Status</th></tr>
{% for s in sales %}<tr><td>{{ s.sale_date }}</td><td>{{ s.contractor.name }}</td>
<td><a href="{{ url_for('sale_detail',id=s.id) }}">{{ s.invoice_number }}</a></td>
<td>{{ s.project.name if s.project else '—' }}</td><td class="text-end money">{{ s.total_amount|inr }}</td>
<td class="text-end money">{{ s.outstanding|inr }}</td><td>{{ s.due_date or '—' }}</td>
<td class="{% if s.status=='Overdue' %}text-overdue{% elif s.status=='Paid' %}text-paid{% endif %}">{{ s.status }}</td></tr>{% endfor %}
</table></div>{% else %}<p class="text-muted mb-0">No credit sales yet.</p>{% endif %}</div>"""),
"sale_form": page("""
<h1 class="h4 mb-3">Record Credit Sale</h1><div class="card p-4"><form method="post">""" + CSRF + """
<div class="row g-3">
<div class="col-md-6"><label class="form-label">Contractor *</label><select class="form-select" name="contractor_id" required id="contractorSelect">
<option value="">Select contractor</option>
{% for c in contractors %}<option value="{{ c.id }}" {% if selected_contractor==c.id %}selected{% endif %}>{{ c.name }}</option>{% endfor %}</select></div>
<div class="col-md-6"><label class="form-label">Project (optional)</label><select class="form-select" name="project_id" id="projectSelect">
<option value="">No project</option>
{% for p in projects %}<option value="{{ p.id }}" data-contractor="{{ p.contractor_id }}">{{ p.name }} ({{ p.contractor.name }})</option>{% endfor %}</select></div>
<div class="col-md-4"><label class="form-label">Transaction date *</label><input class="form-control" type="date" name="sale_date" required value="{{ today }}"></div>
<div class="col-md-4"><label class="form-label">Invoice / reference no. *</label><input class="form-control" name="invoice_number" required></div>
<div class="col-md-4"><label class="form-label">Quotation reference</label><input class="form-control" name="quotation_ref"></div>
<div class="col-12"><label class="form-label">Material description</label><textarea class="form-control" name="description"></textarea></div>
<div class="col-md-4"><label class="form-label">Total amount (₹) *</label><input class="form-control" name="total_amount" required inputmode="decimal"></div>
<div class="col-md-4"><label class="form-label">Initial payment (₹)</label><input class="form-control" name="initial_payment" value="0" inputmode="decimal"></div>
<div class="col-md-4"><label class="form-label">Due date</label><input class="form-control" type="date" name="due_date"></div>
<div class="col-md-6"><label class="form-label">Initial payment method</label><select class="form-select" name="initial_method">
{% for m in methods %}<option>{{ m }}</option>{% endfor %}</select></div>
<div class="col-md-6"><label class="form-label">Notes</label><input class="form-control" name="notes"></div>
</div><button class="btn btn-primary mt-3">Save Credit Sale</button></form></div>
<script>
const cs=document.getElementById('contractorSelect'),ps=document.getElementById('projectSelect');
function filterProjects(){[...ps.options].forEach(o=>{if(o.value)o.hidden=cs.value&&o.dataset.contractor!==cs.value;});
 if(ps.selectedOptions[0]&&ps.selectedOptions[0].hidden)ps.value='';}
cs.addEventListener('change',filterProjects);filterProjects();
</script>"""),
"sale_detail": page("""
<h1 class="h4 mb-1">Invoice {{ s.invoice_number }}</h1>
<p class="text-muted">{{ s.contractor.name }}{% if s.project %} · {{ s.project.name }}{% endif %} · {{ s.sale_date }}
{% if s.quotation_ref %} · Quotation {{ s.quotation_ref }}{% endif %}</p>
{% if s.description %}<p>{{ s.description }}</p>{% endif %}
<div class="row g-3 mb-4">
{% for label,value,cls in [('Total Amount',s.total_amount,''),('Received',s.amount_received,'text-paid'),('Outstanding',s.outstanding,''),('Due Date',s.due_date or '—','')] %}
<div class="col-6 col-lg-3"><div class="card p-3"><div class="text-muted small">{{ label }}</div>
<div class="stat money {{ cls }}">{% if value is string or value.__class__.__name__=='date' %}{{ value }}{% else %}{{ value|inr }}{% endif %}</div></div></div>{% endfor %}</div>
<p>Status: <span class="{% if s.status=='Overdue' %}text-overdue{% elif s.status=='Paid' %}text-paid{% endif %}">{{ s.status }}</span>
{% if s.days_overdue %} ({{ s.days_overdue }} days overdue){% endif %}</p>
{% if s.outstanding > 0 %}<div class="d-flex flex-wrap gap-2 mb-4">
<a class="btn btn-success" target="_blank" rel="noopener" href="{{ wa_link }}">Send WhatsApp Reminder</a>
<button class="btn btn-outline-secondary" type="button" onclick="navigator.clipboard.writeText(document.getElementById('waMsg').value);this.textContent='Copied!'">Copy Reminder Message</button>
<a class="btn btn-primary" href="{{ url_for('payment_new',sale_id=s.id) }}">Record Payment</a></div>
<textarea id="waMsg" class="d-none">{{ wa_message }}</textarea>{% endif %}
<div class="card p-3"><h2 class="h6">Payments</h2>
{% if payments %}<div class="table-responsive"><table class="table table-sm">
<tr><th>Date</th><th class="text-end">Amount</th><th>Method</th><th>Reference</th><th>Notes</th></tr>
{% for p in payments %}<tr><td>{{ p.payment_date }}</td><td class="text-end money text-paid">{{ p.amount|inr }}</td>
<td>{{ p.method }}{% if p.is_initial %} (initial){% endif %}</td><td>{{ p.reference }}</td><td>{{ p.notes }}</td></tr>{% endfor %}
</table></div>{% else %}<p class="text-muted mb-0">No payments recorded.</p>{% endif %}</div>"""),
"payments": page("""
<div class="d-flex justify-content-between align-items-center mb-3"><h1 class="h4 mb-0">Payments</h1>
<a class="btn btn-success" href="{{ url_for('payment_new') }}">Record Payment</a></div>
<div class="card p-3">{% if payments %}<div class="table-responsive"><table class="table align-middle">
<tr><th>Date</th><th>Contractor</th><th>Invoice</th><th class="text-end">Amount</th><th>Method</th><th>Reference</th></tr>
{% for p in payments %}<tr><td>{{ p.payment_date }}</td><td>{{ p.sale.contractor.name }}</td>
<td><a href="{{ url_for('sale_detail',id=p.credit_sale_id) }}">{{ p.sale.invoice_number }}</a></td>
<td class="text-end money text-paid">{{ p.amount|inr }}</td><td>{{ p.method }}</td><td>{{ p.reference }}</td></tr>{% endfor %}
</table></div>{% else %}<p class="text-muted mb-0">No payments yet.</p>{% endif %}</div>"""),
"payment_form": page("""
<h1 class="h4 mb-3">Record Payment</h1><div class="card p-4"><form method="post">""" + CSRF + """
<div class="mb-3"><label class="form-label">Invoice (contractor) *</label>
<select class="form-select" name="credit_sale_id" required><option value="">Select invoice with outstanding balance</option>
{% for s in sales %}<option value="{{ s.id }}" {% if selected_sale==s.id %}selected{% endif %}>
{{ s.invoice_number }} — {{ s.contractor.name }} — Outstanding {{ s.outstanding|inr }}</option>{% endfor %}</select></div>
<div class="row g-3">
<div class="col-md-4"><label class="form-label">Payment date *</label><input class="form-control" type="date" name="payment_date" required value="{{ today }}"></div>
<div class="col-md-4"><label class="form-label">Amount received (₹) *</label><input class="form-control" name="amount" required inputmode="decimal"></div>
<div class="col-md-4"><label class="form-label">Payment method *</label><select class="form-select" name="method">
{% for m in methods %}<option>{{ m }}</option>{% endfor %}</select></div>
<div class="col-md-6"><label class="form-label">Payment reference</label><input class="form-control" name="reference"></div>
<div class="col-md-6"><label class="form-label">Notes</label><input class="form-control" name="notes"></div>
</div><button class="btn btn-success mt-3">Save Payment</button></form></div>"""),
"outstanding": page("""
<h1 class="h4 mb-3">Outstanding Payments</h1>
<form method="get" class="card p-3 mb-3"><div class="row g-2">
<div class="col-md-3"><select class="form-select" name="status">
{% for st in ['All','Pending','Overdue','Paid'] %}<option {% if status==st %}selected{% endif %}>{{ st }}</option>{% endfor %}</select></div>
<div class="col-md-4"><select class="form-select" name="contractor_id"><option value="">All contractors</option>
{% for c in contractors %}<option value="{{ c.id }}" {% if contractor_id==c.id %}selected{% endif %}>{{ c.name }}</option>{% endfor %}</select></div>
<div class="col-md-3"><select class="form-select" name="project_id"><option value="">All projects</option>
{% for p in projects %}<option value="{{ p.id }}" {% if project_id==p.id %}selected{% endif %}>{{ p.name }}</option>{% endfor %}</select></div>
<div class="col-md-2"><button class="btn btn-primary w-100">Filter</button></div></div></form>
<div class="card p-3">{% if sales %}<div class="table-responsive"><table class="table align-middle">
<tr><th>Contractor</th><th>Invoice</th><th>Project</th><th class="text-end">Original</th><th class="text-end">Received</th>
<th class="text-end">Outstanding</th><th>Due Date</th><th>Days Overdue</th><th>Status</th><th></th></tr>
{% for s in sales %}<tr><td>{{ s.contractor.name }}</td>
<td><a href="{{ url_for('sale_detail',id=s.id) }}">{{ s.invoice_number }}</a></td>
<td>{{ s.project.name if s.project else '—' }}</td><td class="text-end money">{{ s.total_amount|inr }}</td>
<td class="text-end money text-paid">{{ s.amount_received|inr }}</td><td class="text-end money">{{ s.outstanding|inr }}</td>
<td>{{ s.due_date or '—' }}</td><td class="text-overdue">{{ s.days_overdue or '' }}</td>
<td class="{% if s.status=='Overdue' %}text-overdue{% elif s.status=='Paid' %}text-paid{% endif %}">{{ s.status }}</td>
<td>{% if s.outstanding>0 %}<a class="btn btn-success btn-sm" target="_blank" rel="noopener" href="{{ wa_links[s.id] }}">WhatsApp</a>{% endif %}</td></tr>{% endfor %}
</table></div><p class="fw-bold mb-0">Total outstanding shown: <span class="money">{{ total_outstanding|inr }}</span></p>
{% else %}<p class="text-muted mb-0">No invoices match these filters.</p>{% endif %}</div>"""),
"statements": page("""
<h1 class="h4 mb-3">Statements</h1><div class="row g-3">
<div class="col-md-6"><div class="card p-3"><h2 class="h6">Contractor statement</h2>
{% for c in contractors %}<div class="d-flex justify-content-between py-1 border-bottom"><span>{{ c.name }}</span>
<span><a href="{{ url_for('statement_contractor',id=c.id) }}">View / Print</a> ·
<a href="{{ url_for('statement_contractor_pdf',id=c.id) }}">PDF</a></span></div>
{% else %}<p class="text-muted mb-0">No contractors yet.</p>{% endfor %}</div></div>
<div class="col-md-6"><div class="card p-3"><h2 class="h6">Project statement</h2>
{% for p in projects %}<div class="d-flex justify-content-between py-1 border-bottom">
<span>{{ p.name }} <span class="text-muted">({{ p.contractor.name }})</span></span>
<span><a href="{{ url_for('statement_project',id=p.id) }}">View / Print</a> ·
<a href="{{ url_for('statement_project_pdf',id=p.id) }}">PDF</a></span></div>
{% else %}<p class="text-muted mb-0">No projects yet.</p>{% endfor %}</div></div></div>"""),
"statement": page("""
<div class="card p-4"><div class="d-flex justify-content-between no-print mb-3">
<a class="btn btn-outline-secondary" href="{{ url_for('statements') }}">Back</a>
<span><button class="btn btn-outline-primary" onclick="window.print()">Print</button>
<a class="btn btn-primary" href="{{ pdf_url }}">Download PDF</a></span></div>
<h1 class="h4">{{ g.user.shop_name }}</h1>
<p class="text-muted mb-1">{{ g.user.address }}{% if g.user.gst_number %} · GST {{ g.user.gst_number }}{% endif %} · {{ g.user.mobile }}</p>
<hr><h2 class="h5">Statement — {{ title_name }}</h2>
<p>Contractor: <strong>{{ contractor.name }}</strong> ({{ contractor.mobile }})<br>
Statement period: {{ period }} · Generated {{ today }}</p>
<div class="table-responsive"><table class="table table-sm">
<tr><th>Date</th><th>Invoice</th><th>Details</th><th class="text-end">Credit Sale</th><th class="text-end">Payment</th><th class="text-end">Balance</th></tr>
{% for row in rows %}<tr><td>{{ row.date }}</td><td>{{ row.invoice }}</td><td>{{ row.details }}</td>
<td class="text-end money">{{ row.credit|inr if row.credit else '' }}</td>
<td class="text-end money text-paid">{{ row.payment|inr if row.payment else '' }}</td>
<td class="text-end money">{{ row.balance|inr }}</td></tr>{% endfor %}
</table></div>
<p class="fw-bold text-end">Total Credit: {{ totals.credit|inr }} · Total Received: {{ totals.received|inr }} ·
Outstanding Balance: {{ totals.outstanding|inr }}</p></div>"""),
"settings": page("""
<h1 class="h4 mb-3">Settings</h1><div class="row g-3">
<div class="col-md-6"><div class="card p-4"><h2 class="h6">Business profile</h2>
<form method="post" action="{{ url_for('settings_profile') }}">""" + CSRF + """
<div class="mb-3"><label class="form-label">Shop name *</label><input class="form-control" name="shop_name" required value="{{ g.user.shop_name }}"></div>
<div class="mb-3"><label class="form-label">Owner name *</label><input class="form-control" name="owner_name" required value="{{ g.user.owner_name }}"></div>
<div class="mb-3"><label class="form-label">Mobile number *</label><input class="form-control" name="mobile" required value="{{ g.user.mobile }}"></div>
<div class="mb-3"><label class="form-label">Business address</label><textarea class="form-control" name="address">{{ g.user.address }}</textarea></div>
<div class="mb-3"><label class="form-label">GST number</label><input class="form-control" name="gst_number" value="{{ g.user.gst_number }}"></div>
<button class="btn btn-primary">Save Profile</button></form></div></div>
<div class="col-md-6"><div class="card p-4"><h2 class="h6">Change password</h2>
<form method="post" action="{{ url_for('settings_password') }}">""" + CSRF + """
<div class="mb-3"><label class="form-label">Current password *</label><input class="form-control" type="password" name="current_password" required></div>
<div class="mb-3"><label class="form-label">New password * (min 8 characters)</label><input class="form-control" type="password" name="new_password" required minlength="8"></div>
<button class="btn btn-primary">Change Password</button></form>
<p class="text-muted mt-3 mb-0">Account email: {{ g.user.email }}</p></div></div></div>"""),
})

# ---------------------------------------------------------------- app
_login_attempts = defaultdict(list)

def create_app(test_config=None):
    app = Flask(__name__)
    app.jinja_loader = DictLoader(TEMPLATES)
    app.jinja_env.filters["inr"] = inr
    production = os.environ.get("FLASK_ENV") == "production"
    database_url = os.environ.get("DATABASE_URL", "sqlite:///app.db")
    if database_url.startswith("postgres://"):
        database_url = database_url.replace("postgres://", "postgresql+psycopg://", 1)
    elif database_url.startswith("postgresql://"):
        database_url = database_url.replace("postgresql://", "postgresql+psycopg://", 1)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY", "dev-only-change-me"),
        SQLALCHEMY_DATABASE_URI=database_url,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=production,
        MAX_CONTENT_LENGTH=2 * 1024 * 1024,
    )
    if database_url.startswith("postgresql"):
        # Neon scales to zero and drops idle connections; verify/recycle
        # pooled connections so a stale one never 500s a request.
        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
            "pool_pre_ping": True, "pool_recycle": 280,
            "pool_size": 5, "max_overflow": 5, "pool_timeout": 30,
        }
    if test_config:
        app.config.update(test_config)
    db.init_app(app)
    with app.app_context():
        os.makedirs(app.instance_path, exist_ok=True)
        db.create_all()

    # ----- request guards: current user, CSRF
    @app.before_request
    def load_user_and_csrf():
        g.user = db.session.get(User, session["user_id"]) if session.get("user_id") else None
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_urlsafe(32)
        if request.method == "POST":
            sent = request.form.get("csrf_token", "")
            if not secrets.compare_digest(sent, session.get("csrf_token", "")):
                abort(400, "Invalid CSRF token. Please go back and try again.")

    @app.context_processor
    def inject():
        return {"csrf_token": lambda: session.get("csrf_token", "")}

    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not g.user:
                return redirect(url_for("login", next=request.path))
            return view(*args, **kwargs)
        return wrapped

    # ----- tenant-scoped lookups (404 for other tenants' records)
    def owned(model, id):
        obj = model.query.filter_by(id=id, owner_id=g.user.id).first()
        if obj is None:
            abort(404)
        return obj

    def my_contractors():
        return Contractor.query.filter_by(owner_id=g.user.id).order_by(Contractor.name).all()

    def my_projects():
        return Project.query.filter_by(owner_id=g.user.id).order_by(Project.name).all()

    def my_sales():
        return (CreditSale.query.filter_by(owner_id=g.user.id)
                .order_by(CreditSale.sale_date.desc(), CreditSale.id.desc()).all())

    # ----- auth
    @app.route("/")
    def index():
        return redirect(url_for("dashboard" if session.get("user_id") else "login"))

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if request.method == "POST":
            f = request.form
            email = f.get("email", "").strip().lower()
            required = ["shop_name", "owner_name", "mobile", "email", "password"]
            if any(not f.get(k, "").strip() for k in required):
                flash("Please fill all required fields.", "danger")
            elif len(f["password"]) < 8:
                flash("Password must be at least 8 characters.", "danger")
            elif User.query.filter_by(email=email).first():
                flash("An account with this email already exists. Please login.", "warning")
            else:
                user = User(email=email,
                            password_hash=generate_password_hash(f["password"]),
                            shop_name=f["shop_name"].strip(),
                            owner_name=f["owner_name"].strip(),
                            mobile=f["mobile"].strip(),
                            address=f.get("address", "").strip(),
                            gst_number=f.get("gst_number", "").strip())
                db.session.add(user); db.session.commit()
                session["user_id"] = user.id
                flash("Welcome! Your account is ready.", "success")
                return redirect(url_for("dashboard"))
            return render_template_string(TEMPLATES["auth"], mode="register",
                                          heading="Create account", form=f)
        return render_template_string(TEMPLATES["auth"], mode="register",
                                      heading="Create account", form={})

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            key = f"{request.remote_addr}:{email}"
            now = time.time()
            _login_attempts[key] = [t for t in _login_attempts[key] if now - t < 900]
            if len(_login_attempts[key]) >= 10:
                flash("Too many failed login attempts. Please try again in 15 minutes.", "danger")
                return render_template_string(TEMPLATES["auth"], mode="login",
                                              heading="Login", form=request.form), 429
            user = User.query.filter_by(email=email).first()
            if user and check_password_hash(user.password_hash, request.form.get("password", "")):
                _login_attempts.pop(key, None)
                session.clear()
                session["user_id"] = user.id
                session["csrf_token"] = secrets.token_urlsafe(32)
                nxt = request.args.get("next", "")
                return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//")
                                else url_for("dashboard"))
            _login_attempts[key].append(now)
            flash("Invalid email or password.", "danger")
            return render_template_string(TEMPLATES["auth"], mode="login",
                                          heading="Login", form=request.form)
        return render_template_string(TEMPLATES["auth"], mode="login",
                                      heading="Login", form={})

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        flash("You have been logged out.", "success")
        return redirect(url_for("login"))

    # ----- dashboard
    @app.route("/dashboard")
    @login_required
    def dashboard():
        sales = my_sales()
        return render_template_string(
            TEMPLATES["dashboard"], totals=sale_totals(sales),
            contractor_count=Contractor.query.filter_by(owner_id=g.user.id).count(),
            recent=sales[:10])

    # ----- contractors
    @app.route("/contractors")
    @login_required
    def contractors():
        q = request.args.get("q", "").strip()
        query = Contractor.query.filter_by(owner_id=g.user.id)
        if q:
            like = f"%{q}%"
            query = query.filter(db.or_(Contractor.name.ilike(like),
                                        Contractor.mobile.ilike(like),
                                        Contractor.company_name.ilike(like)))
        rows = [(c, sale_totals(c.sales.all()))
                for c in query.order_by(Contractor.name).all()]
        return render_template_string(TEMPLATES["contractors"], rows=rows, q=q)

    def contractor_from_form(c=None):
        f = request.form
        if not f.get("name", "").strip() or not f.get("mobile", "").strip():
            raise ValueError("Contractor name and mobile number are required.")
        c = c or Contractor(owner_id=g.user.id)
        c.name = f["name"].strip(); c.mobile = f["mobile"].strip()
        c.company_name = f.get("company_name", "").strip()
        c.address = f.get("address", "").strip()
        c.gst_number = f.get("gst_number", "").strip()
        c.notes = f.get("notes", "").strip()
        return c

    @app.route("/contractors/new", methods=["GET", "POST"])
    @login_required
    def contractor_new():
        if request.method == "POST":
            try:
                c = contractor_from_form()
            except ValueError as e:
                flash(str(e), "danger")
            else:
                db.session.add(c); db.session.commit()
                flash("Contractor added.", "success")
                return redirect(url_for("contractor_detail", id=c.id))
        return render_template_string(TEMPLATES["contractor_form"],
                                      heading="Add Contractor", c=None)

    @app.route("/contractors/<int:id>")
    @login_required
    def contractor_detail(id):
        c = owned(Contractor, id)
        sales = c.sales.order_by(CreditSale.sale_date.desc()).all()
        project_rows = [(p, sale_totals(p.sales.all())) for p in c.projects.all()]
        return render_template_string(TEMPLATES["contractor_detail"], c=c, sales=sales,
                                      totals=sale_totals(sales), project_rows=project_rows)

    @app.route("/contractors/<int:id>/edit", methods=["GET", "POST"])
    @login_required
    def contractor_edit(id):
        c = owned(Contractor, id)
        if request.method == "POST":
            try:
                contractor_from_form(c)
            except ValueError as e:
                flash(str(e), "danger")
            else:
                db.session.commit(); flash("Contractor updated.", "success")
                return redirect(url_for("contractor_detail", id=c.id))
        return render_template_string(TEMPLATES["contractor_form"],
                                      heading="Edit Contractor", c=c)

    @app.route("/contractors/<int:id>/delete", methods=["POST"])
    @login_required
    def contractor_delete(id):
        c = owned(Contractor, id)
        if c.sales.count() or c.projects.count():
            flash("Cannot delete: this contractor has transactions/projects. "
                  "Financial history is preserved.", "warning")
            return redirect(url_for("contractor_detail", id=c.id))
        db.session.delete(c); db.session.commit()
        flash("Contractor deleted.", "success")
        return redirect(url_for("contractors"))

    # ----- projects
    @app.route("/projects")
    @login_required
    def projects():
        rows = [(p, sale_totals(p.sales.all())) for p in my_projects()]
        return render_template_string(TEMPLATES["projects"], rows=rows)

    def project_from_form(p=None):
        f = request.form
        contractor = owned(Contractor, int(f.get("contractor_id") or 0))
        if not f.get("name", "").strip():
            raise ValueError("Project name is required.")
        p = p or Project(owner_id=g.user.id)
        p.contractor_id = contractor.id
        p.name = f["name"].strip()
        p.location = f.get("location", "").strip()
        p.description = f.get("description", "").strip()
        return p

    @app.route("/projects/new", methods=["GET", "POST"])
    @login_required
    def project_new():
        if request.method == "POST":
            try:
                p = project_from_form()
            except (ValueError, TypeError) as e:
                flash(str(e) or "Invalid project details.", "danger")
            else:
                db.session.add(p); db.session.commit()
                flash("Project added.", "success")
                return redirect(url_for("project_detail", id=p.id))
        selected = request.args.get("contractor_id", type=int)
        return render_template_string(TEMPLATES["project_form"], heading="Add Project",
                                      p=None, contractors=my_contractors(), selected=selected)

    @app.route("/projects/<int:id>")
    @login_required
    def project_detail(id):
        p = owned(Project, id)
        sales = p.sales.order_by(CreditSale.sale_date.desc()).all()
        return render_template_string(TEMPLATES["project_detail"], p=p, sales=sales,
                                      totals=sale_totals(sales))

    @app.route("/projects/<int:id>/edit", methods=["GET", "POST"])
    @login_required
    def project_edit(id):
        p = owned(Project, id)
        if request.method == "POST":
            try:
                project_from_form(p)
            except (ValueError, TypeError) as e:
                flash(str(e) or "Invalid project details.", "danger")
            else:
                db.session.commit(); flash("Project updated.", "success")
                return redirect(url_for("project_detail", id=p.id))
        return render_template_string(TEMPLATES["project_form"], heading="Edit Project",
                                      p=p, contractors=my_contractors(),
                                      selected=p.contractor_id)

    # ----- credit sales
    @app.route("/sales")
    @login_required
    def sales():
        return render_template_string(TEMPLATES["sales"], sales=my_sales())

    @app.route("/sales/new", methods=["GET", "POST"])
    @login_required
    def sale_new():
        if request.method == "POST":
            f = request.form
            try:
                contractor = owned(Contractor, int(f.get("contractor_id") or 0))
                project = None
                if f.get("project_id"):
                    project = owned(Project, int(f["project_id"]))
                    if project.contractor_id != contractor.id:
                        raise ValueError("Selected project belongs to a different contractor.")
                if not f.get("invoice_number", "").strip():
                    raise ValueError("Invoice / reference number is required.")
                total = parse_money(f.get("total_amount"), "Total amount")
                initial = parse_money(f.get("initial_payment") or "0",
                                      "Initial payment", allow_zero=True)
                if initial > total:
                    raise ValueError("Initial payment cannot exceed the total amount.")
                sale = CreditSale(
                    owner_id=g.user.id, contractor_id=contractor.id,
                    project_id=project.id if project else None,
                    sale_date=parse_date(f.get("sale_date"), "Transaction date"),
                    invoice_number=f["invoice_number"].strip(),
                    quotation_ref=f.get("quotation_ref", "").strip(),
                    description=f.get("description", "").strip(),
                    total_amount=total,
                    due_date=parse_date(f.get("due_date"), "Due date", required=False),
                    notes=f.get("notes", "").strip())
                db.session.add(sale); db.session.flush()
                if initial > ZERO:
                    method = f.get("initial_method", "Cash")
                    if method not in PAYMENT_METHODS:
                        method = "Cash"
                    db.session.add(Payment(owner_id=g.user.id, credit_sale_id=sale.id,
                                           payment_date=sale.sale_date, amount=initial,
                                           method=method, is_initial=True,
                                           notes="Initial payment"))
                db.session.commit()
                flash(f"Credit sale saved. Outstanding: {inr(sale.outstanding)}", "success")
                return redirect(url_for("sale_detail", id=sale.id))
            except (ValueError, TypeError) as e:
                db.session.rollback()
                flash(str(e) or "Invalid credit sale details.", "danger")
        return render_template_string(
            TEMPLATES["sale_form"], contractors=my_contractors(), projects=my_projects(),
            methods=PAYMENT_METHODS, today=date.today().isoformat(),
            selected_contractor=request.args.get("contractor_id", type=int))

    @app.route("/sales/<int:id>")
    @login_required
    def sale_detail(id):
        s = owned(CreditSale, id)
        wa_link, wa_message = whatsapp_link(g.user, s)
        return render_template_string(TEMPLATES["sale_detail"], s=s,
                                      payments=s.payments.all(),
                                      wa_link=wa_link, wa_message=wa_message)

    # ----- payments
    @app.route("/payments")
    @login_required
    def payments():
        rows = (Payment.query.filter_by(owner_id=g.user.id)
                .order_by(Payment.payment_date.desc(), Payment.id.desc()).all())
        return render_template_string(TEMPLATES["payments"], payments=rows)

    @app.route("/payments/new", methods=["GET", "POST"])
    @login_required
    def payment_new():
        open_sales = [s for s in my_sales() if s.outstanding > ZERO]
        if request.method == "POST":
            f = request.form
            try:
                sale = owned(CreditSale, int(f.get("credit_sale_id") or 0))
                amount = parse_money(f.get("amount"), "Payment amount")
                if amount > sale.outstanding:
                    raise ValueError(
                        f"Payment {inr(amount)} exceeds outstanding "
                        f"{inr(sale.outstanding)} for invoice {sale.invoice_number}.")
                method = f.get("method", "Cash")
                if method not in PAYMENT_METHODS:
                    raise ValueError("Invalid payment method.")
                db.session.add(Payment(
                    owner_id=g.user.id, credit_sale_id=sale.id,
                    payment_date=parse_date(f.get("payment_date"), "Payment date"),
                    amount=amount, method=method,
                    reference=f.get("reference", "").strip(),
                    notes=f.get("notes", "").strip()))
                db.session.commit()
                flash(f"Payment recorded. Remaining outstanding: {inr(sale.outstanding)}",
                      "success")
                return redirect(url_for("sale_detail", id=sale.id))
            except (ValueError, TypeError) as e:
                db.session.rollback()
                flash(str(e) or "Invalid payment details.", "danger")
        return render_template_string(
            TEMPLATES["payment_form"], sales=open_sales, methods=PAYMENT_METHODS,
            today=date.today().isoformat(),
            selected_sale=request.args.get("sale_id", type=int))

    # ----- outstanding
    @app.route("/outstanding")
    @login_required
    def outstanding():
        status = request.args.get("status", "All")
        contractor_id = request.args.get("contractor_id", type=int)
        project_id = request.args.get("project_id", type=int)
        rows = my_sales()
        if contractor_id:
            rows = [s for s in rows if s.contractor_id == contractor_id]
        if project_id:
            rows = [s for s in rows if s.project_id == project_id]
        if status in ("Pending", "Overdue", "Paid"):
            rows = [s for s in rows if s.status == status]
        # Overdue first, oldest due date first; then pending by due date; paid last
        def sort_key(s):
            rank = {"Overdue": 0, "Pending": 1, "Paid": 2}[s.status]
            return (rank, s.due_date or date.max, s.sale_date)
        rows.sort(key=sort_key)
        wa_links = {s.id: whatsapp_link(g.user, s)[0] for s in rows if s.outstanding > ZERO}
        return render_template_string(
            TEMPLATES["outstanding"], sales=rows, status=status,
            contractors=my_contractors(), projects=my_projects(),
            contractor_id=contractor_id, project_id=project_id, wa_links=wa_links,
            total_outstanding=sum((s.outstanding for s in rows), ZERO))

    # ----- statements
    def statement_rows(sales):
        events = []
        for s in sales:
            events.append((s.sale_date, s.id, 0, {
                "date": s.sale_date, "invoice": s.invoice_number,
                "details": (s.description or "Credit sale") +
                           (f" · {s.project.name}" if s.project else ""),
                "credit": Decimal(str(s.total_amount)), "payment": None}))
            for p in s.payments.all():
                events.append((p.payment_date, s.id, 1, {
                    "date": p.payment_date, "invoice": s.invoice_number,
                    "details": f"Payment ({p.method})" +
                               (f" · {p.reference}" if p.reference else ""),
                    "credit": None, "payment": Decimal(str(p.amount))}))
        events.sort(key=lambda e: (e[0], e[1], e[2]))
        rows, balance = [], ZERO
        for _, _, _, row in events:
            balance += (row["credit"] or ZERO) - (row["payment"] or ZERO)
            row["balance"] = balance
            rows.append(row)
        if rows:
            period = f"{rows[0]['date']} to {rows[-1]['date']}"
        else:
            period = "No transactions"
        return rows, period

    def statement_pdf(title_name, contractor, sales):
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import (Paragraph, SimpleDocTemplate, Spacer,
                                        Table, TableStyle)
        rows, period = statement_rows(sales)
        totals = sale_totals(sales)
        buf = BytesIO()
        doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=15*mm, bottomMargin=15*mm)
        styles = getSampleStyleSheet()
        story = [Paragraph(g.user.shop_name, styles["Title"]),
                 Paragraph(f"{g.user.address} · {g.user.mobile}" +
                           (f" · GST {g.user.gst_number}" if g.user.gst_number else ""),
                           styles["Normal"]),
                 Spacer(1, 6),
                 Paragraph(f"Statement — {title_name}", styles["Heading2"]),
                 Paragraph(f"Contractor: {contractor.name} ({contractor.mobile})<br/>"
                           f"Statement period: {period} · Generated {date.today()}",
                           styles["Normal"]),
                 Spacer(1, 8)]
        data = [["Date", "Invoice", "Details", "Credit Sale", "Payment", "Balance"]]
        for r in rows:
            data.append([str(r["date"]), r["invoice"], r["details"],
                         inr(r["credit"]) if r["credit"] else "",
                         inr(r["payment"]) if r["payment"] else "",
                         inr(r["balance"])])
        table = Table(data, repeatRows=1,
                      colWidths=[62, 70, 170, 75, 75, 75])
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0b2a5b")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cccccc")),
            ("ALIGN", (3, 0), (-1, -1), "RIGHT"),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        story += [table, Spacer(1, 10),
                  Paragraph(f"<b>Total Credit: {inr(totals['credit'])} · "
                            f"Total Received: {inr(totals['received'])} · "
                            f"Outstanding Balance: {inr(totals['outstanding'])}</b>",
                            styles["Normal"])]
        doc.build(story)
        buf.seek(0)
        return buf

    @app.route("/statements")
    @login_required
    def statements():
        return render_template_string(TEMPLATES["statements"],
                                      contractors=my_contractors(), projects=my_projects())

    @app.route("/statements/contractor/<int:id>")
    @login_required
    def statement_contractor(id):
        c = owned(Contractor, id)
        sales = c.sales.order_by(CreditSale.sale_date).all()
        rows, period = statement_rows(sales)
        return render_template_string(
            TEMPLATES["statement"], title_name=c.name, contractor=c, rows=rows,
            period=period, totals=sale_totals(sales), today=date.today(),
            pdf_url=url_for("statement_contractor_pdf", id=c.id))

    @app.route("/statements/contractor/<int:id>.pdf")
    @login_required
    def statement_contractor_pdf(id):
        c = owned(Contractor, id)
        sales = c.sales.order_by(CreditSale.sale_date).all()
        return send_file(statement_pdf(c.name, c, sales), mimetype="application/pdf",
                         as_attachment=True,
                         download_name=f"statement-{c.name.replace(' ', '-')}.pdf")

    @app.route("/statements/project/<int:id>")
    @login_required
    def statement_project(id):
        p = owned(Project, id)
        sales = p.sales.order_by(CreditSale.sale_date).all()
        rows, period = statement_rows(sales)
        return render_template_string(
            TEMPLATES["statement"], title_name=p.name, contractor=p.contractor,
            rows=rows, period=period, totals=sale_totals(sales), today=date.today(),
            pdf_url=url_for("statement_project_pdf", id=p.id))

    @app.route("/statements/project/<int:id>.pdf")
    @login_required
    def statement_project_pdf(id):
        p = owned(Project, id)
        sales = p.sales.order_by(CreditSale.sale_date).all()
        return send_file(statement_pdf(p.name, p.contractor, sales),
                         mimetype="application/pdf", as_attachment=True,
                         download_name=f"statement-{p.name.replace(' ', '-')}.pdf")

    # ----- settings
    @app.route("/settings")
    @login_required
    def settings():
        return render_template_string(TEMPLATES["settings"])

    @app.route("/settings/profile", methods=["POST"])
    @login_required
    def settings_profile():
        f = request.form
        if any(not f.get(k, "").strip() for k in ("shop_name", "owner_name", "mobile")):
            flash("Shop name, owner name and mobile are required.", "danger")
        else:
            g.user.shop_name = f["shop_name"].strip()
            g.user.owner_name = f["owner_name"].strip()
            g.user.mobile = f["mobile"].strip()
            g.user.address = f.get("address", "").strip()
            g.user.gst_number = f.get("gst_number", "").strip()
            db.session.commit()
            flash("Business profile updated.", "success")
        return redirect(url_for("settings"))

    @app.route("/settings/password", methods=["POST"])
    @login_required
    def settings_password():
        if not check_password_hash(g.user.password_hash,
                                   request.form.get("current_password", "")):
            flash("Current password is incorrect.", "danger")
        elif len(request.form.get("new_password", "")) < 8:
            flash("New password must be at least 8 characters.", "danger")
        else:
            g.user.password_hash = generate_password_hash(request.form["new_password"])
            db.session.commit()
            flash("Password changed.", "success")
        return redirect(url_for("settings"))

    @app.errorhandler(404)
    def not_found(e):
        return render_template_string(page(
            '<div class="card p-4 text-center"><h1 class="h4">Not found</h1>'
            '<p class="text-muted">This record does not exist or does not belong to your account.</p>'
            '<a class="btn btn-primary" href="/">Go to Dashboard</a></div>')), 404

    return app

if __name__ == "__main__":
    create_app().run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
