import re
from datetime import date, timedelta

import pytest

from app import create_app, db


@pytest.fixture()
def app(tmp_path):
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "test-secret",
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path}/test.db",
    })
    yield app


@pytest.fixture()
def client(app):
    return app.test_client()


def csrf(client):
    with client.session_transaction() as sess:
        return sess.get("csrf_token", "")


def get_csrf(client, path="/login"):
    client.get(path)
    return csrf(client)


def register(client, email="owner@abc.example", shop="ABC Electrical Traders"):
    token = get_csrf(client, "/register")
    return client.post("/register", data={
        "csrf_token": token, "shop_name": shop, "owner_name": "Test Owner",
        "mobile": "9876543210", "address": "Greater Noida", "gst_number": "",
        "email": email, "password": "password123",
    }, follow_redirects=True)


def post(client, path, data):
    data = dict(data)
    data["csrf_token"] = csrf(client)
    return client.post(path, data=data, follow_redirects=True)


def make_contractor_project_sale(client, due=None):
    post(client, "/contractors/new", {
        "name": "Sharma Electrical Contractors", "mobile": "9812345678",
        "company_name": "Sharma Electricals", "address": "Noida",
        "gst_number": "", "notes": ""})
    post(client, "/projects/new", {
        "contractor_id": "1", "name": "Sector 62 Office Wiring",
        "location": "Sector 62", "description": ""})
    due = due or (date.today() + timedelta(days=30)).isoformat()
    return post(client, "/sales/new", {
        "contractor_id": "1", "project_id": "1",
        "sale_date": date.today().isoformat(), "invoice_number": "INV-1001",
        "quotation_ref": "QT-1", "description": "Cables and switches",
        "total_amount": "25000", "initial_payment": "10000",
        "initial_method": "UPI", "due_date": due, "notes": ""})


def test_full_scenario(client):
    r = register(client)
    assert b"Dashboard" in r.data
    r = make_contractor_project_sale(client)
    assert "₹15,000.00" in r.data.decode()          # 25000 - 10000 initial
    assert b"wa.me/919812345678" in r.data           # WhatsApp reminder link
    assert b"Send WhatsApp Reminder" in r.data

    r = post(client, "/payments/new", {
        "credit_sale_id": "1", "payment_date": date.today().isoformat(),
        "amount": "5000", "method": "Cash", "reference": "", "notes": ""})
    assert "₹10,000.00" in r.data.decode()           # remaining outstanding

    dash = client.get("/dashboard").data.decode()
    assert "₹10,000.00" in dash                      # total outstanding
    assert "₹25,000.00" in dash                      # credit sales
    assert "₹15,000.00" in dash                      # payments received

    contractor = client.get("/contractors/1").data.decode()
    assert "₹10,000.00" in contractor
    assert "Sector 62 Office Wiring" in contractor

    project = client.get("/projects/1").data.decode()
    assert "₹10,000.00" in project                   # project balance

    # PDF + printable statement
    pdf = client.get("/statements/contractor/1.pdf")
    assert pdf.status_code == 200
    assert pdf.data[:4] == b"%PDF"
    stmt = client.get("/statements/contractor/1").data.decode()
    assert "INV-1001" in stmt and "₹10,000.00" in stmt
    assert client.get("/statements/project/1.pdf").data[:4] == b"%PDF"

    # logout / login persistence
    post(client, "/logout", {})
    assert client.get("/dashboard").status_code == 302
    token = get_csrf(client, "/login")
    r = client.post("/login", data={"csrf_token": token,
                                    "email": "owner@abc.example",
                                    "password": "password123"},
                    follow_redirects=True)
    assert "₹10,000.00" in r.data.decode()


def test_overdue_and_filters(client):
    register(client)
    past = (date.today() - timedelta(days=10)).isoformat()
    make_contractor_project_sale(client, due=past)
    page = client.get("/outstanding?status=Overdue").data.decode()
    assert "INV-1001" in page and "Overdue" in page
    assert ">10<" in page or "10" in page            # days overdue
    paid = client.get("/outstanding?status=Paid").data.decode()
    assert "INV-1001" not in paid
    dash = client.get("/dashboard").data.decode()
    assert "₹15,000.00" in dash                      # overdue amount


def test_payment_validation(client):
    register(client)
    make_contractor_project_sale(client)              # outstanding 15000
    for bad in ["15000.01", "0", "-500", "abc"]:
        r = post(client, "/payments/new", {
            "credit_sale_id": "1", "payment_date": date.today().isoformat(),
            "amount": bad, "method": "Cash", "reference": "", "notes": ""})
        assert "₹15,000.00" in client.get("/sales/1").data.decode(), bad
    # initial payment exceeding total rejected
    r = post(client, "/sales/new", {
        "contractor_id": "1", "project_id": "", "sale_date": date.today().isoformat(),
        "invoice_number": "INV-BAD", "total_amount": "1000",
        "initial_payment": "2000", "due_date": "", "initial_method": "Cash"})
    assert b"cannot exceed" in r.data


def test_tenant_isolation(client):
    register(client)
    make_contractor_project_sale(client)
    post(client, "/logout", {})
    register(client, email="other@xyz.example", shop="Other Traders")
    for path in ["/contractors/1", "/projects/1", "/sales/1",
                 "/statements/contractor/1", "/statements/contractor/1.pdf",
                 "/statements/project/1"]:
        assert client.get(path).status_code == 404, path
    dash = client.get("/dashboard").data.decode()
    assert "₹25,000.00" not in dash
    # cannot record payment against another tenant's invoice
    r = post(client, "/payments/new", {
        "credit_sale_id": "1", "payment_date": date.today().isoformat(),
        "amount": "100", "method": "Cash"})
    assert r.status_code == 404


def test_auth_and_csrf(client):
    assert client.get("/contractors").status_code == 302   # login required
    register(client)
    # POST without CSRF token rejected
    r = client.post("/contractors/new", data={"name": "X", "mobile": "1"})
    assert r.status_code == 400
    # wrong password
    post(client, "/logout", {})
    token = get_csrf(client, "/login")
    r = client.post("/login", data={"csrf_token": token,
                                    "email": "owner@abc.example",
                                    "password": "wrong-password"})
    assert b"Invalid email or password" in r.data


def test_search_and_settings(client):
    register(client)
    make_contractor_project_sale(client)
    assert b"Sharma" in client.get("/contractors?q=sharma").data
    assert b"Sharma" not in client.get("/contractors?q=nomatch").data
    r = post(client, "/settings/profile", {
        "shop_name": "ABC Electricals Updated", "owner_name": "Test Owner",
        "mobile": "9876543210", "address": "", "gst_number": "09ABCDE1234F1Z5"})
    assert b"updated" in r.data.lower()
    r = post(client, "/settings/password", {
        "current_password": "password123", "new_password": "newpassword456"})
    assert b"Password changed" in r.data
