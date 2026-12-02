"""Live Venmo API and durable, idempotent merchandise order reconciliation.

Not registered with the public storefront until the activation gate is configured.
Sandbox credentials and records are never used here.
"""
import base64
import json
import os
import re
import secrets
from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from database import get_db

BASE = "https://api-m.paypal.com"


class PaymentError(RuntimeError):
    pass


def credentials():
    return os.getenv("PAYPAL_LIVE_CLIENT_ID", ""), os.getenv("PAYPAL_LIVE_CLIENT_SECRET", "")


def configured():
    return bool(all(credentials()) and os.getenv("PAYPAL_LIVE_WEBHOOK_ID")
                and os.getenv("PAYPAL_LIVE_READY") == "1")


def enabled(connection):
    if not configured():
        return False
    row = connection.execute("SELECT value FROM settings WHERE key=?", ("allow_live_venmo",)).fetchone()
    return bool(row and row["value"] == "1")


def api(path, method="GET", body=None, token=None, request_id=None):
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    else:
        client, secret = credentials()
        if not client or not secret:
            raise PaymentError("Live credentials are missing.")
        headers["Authorization"] = "Basic " + base64.b64encode((client+":"+secret).encode()).decode()
    if isinstance(body, dict):
        body = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    elif body is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if request_id:
        headers["PayPal-Request-Id"] = request_id
    try:
        with urlopen(Request(BASE+path,data=body,headers=headers,method=method),timeout=20) as response:
            return json.load(response)
    except HTTPError as exc:
        raise PaymentError("PayPal returned HTTP "+str(exc.code)) from None


def token():
    return api("/v1/oauth2/token","POST",b"grant_type=client_credentials")["access_token"]


def schema(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS store_venmo_live_payments (
            checkout_id TEXT PRIMARY KEY,
            paypal_order_id TEXT UNIQUE,
            capture_request_id TEXT UNIQUE NOT NULL,
            capture_id TEXT UNIQUE,
            order_id INTEGER UNIQUE REFERENCES orders(id),
            amount TEXT NOT NULL,
            quote_json TEXT NOT NULL,
            buyer_key TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Created',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    connection.commit()


def valid_id(value):
    return isinstance(value,str) and bool(re.fullmatch(r"[A-Za-z0-9-]{1,64}",value))


def verified_capture(result, row):
    """Require PayPal's own order record, not browser claims or webhook amounts."""
    units = result.get("purchase_units",[])
    caps = [c for u in units for c in u.get("payments",{}).get("captures",[])]
    if (result.get("id") != row["paypal_order_id"]
            or result.get("status") != "COMPLETED"
            or "venmo" not in result.get("payment_source",{})
            or len(units) != 1 or len(caps) != 1
            or units[0].get("reference_id") != row["checkout_id"]):
        raise PaymentError("Payment is not a completed, matching Venmo order.")
    cap = caps[0]
    amount = cap.get("amount",{})
    try:
        match = Decimal(amount.get("value","NaN")) == Decimal(row["amount"])
    except (InvalidOperation, TypeError):
        match = False
    if (cap.get("status") != "COMPLETED" or not valid_id(cap.get("id"))
            or amount.get("currency_code") != "USD" or not match):
        raise PaymentError("Payment capture amount or status does not match.")
    return cap["id"]


def record_verified_order(connection, paypal_order_id, result):
    """Caller owns transaction. Payment and order rows commit together or neither does."""
    if connection.backend == "postgresql":
        lock = " FOR UPDATE"
    else:
        connection.execute("BEGIN IMMEDIATE")
        lock = ""
    row = connection.execute(
        "SELECT * FROM store_venmo_live_payments WHERE paypal_order_id=?"+lock,
        (paypal_order_id,)).fetchone()
    if not row:
        raise PaymentError("Unknown live checkout.")
    capture_id = verified_capture(result,row)
    if row["order_id"] is not None:
        if row["capture_id"] != capture_id:
            raise PaymentError("Payment reference mismatch.")
        existing = connection.execute("SELECT order_number FROM orders WHERE id=?",(row["order_id"],)).fetchone()
        return {"order_id":row["order_id"],"order_number":existing["order_number"],"capture_id":capture_id,
                "amount":row["amount"],"new":False}
    quote = json.loads(row["quote_json"])
    c,t = quote["customer"],quote["totals"]
    if Decimal(t["total"]) != Decimal(row["amount"]):
        raise PaymentError("Stored quote mismatch.")
    # Random suffix avoids the existing manual checkout's MAX(id)+1 collision.
    number = "SS-"+date.today().strftime("%Y%m%d")+"-V"+secrets.token_hex(5).upper()
    sql = """INSERT INTO orders(order_number,customer_name,customer_email,customer_phone,
        payment_method,fulfillment_method,notes,subtotal,name_fees,fulfillment_fees,shipping_fee,tax,total,status)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'New')"""
    if connection.backend == "postgresql":
        sql += " RETURNING id"
    cursor = connection.execute(sql,(number,c["name"],c["email"],c["phone"],"Venmo Online",
        c["fulfillment_method"],c["notes"],*[float(t[k]) for k in
        ("subtotal","name_fees","fulfillment_fees","shipping_fee","tax","total")]))
    order_id = cursor.fetchone()["id"] if connection.backend=="postgresql" else cursor.lastrowid
    # Some deployed stores have an independent payment_status field used by packing slips.
    if connection.backend=="postgresql":
        has_payment_status=connection.execute("""SELECT 1 FROM information_schema.columns
            WHERE table_schema=current_schema() AND table_name='orders' AND column_name='payment_status'""").fetchone()
    else:
        has_payment_status=any(r["name"]=="payment_status" for r in connection.execute("PRAGMA table_info(orders)").fetchall())
    if has_payment_status:
        connection.execute("UPDATE orders SET payment_status='Paid' WHERE id=?",(order_id,))
    for i in quote["items"]:
        connection.execute("""INSERT INTO order_items(order_id,product_id,product_name,size,color,
            requested_name,item_price,name_fee,fulfillment_fee,quantity) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (order_id,i["id"],i["name"],i["size"],i["color"],i["requestedName"],float(i["price"]),
            float(i["nameFee"]),float(i["fulfillmentFee"]),i["quantity"]))
    connection.execute("""UPDATE store_venmo_live_payments SET capture_id=?,order_id=?,status='Paid'
        WHERE checkout_id=?""",(capture_id,order_id,row["checkout_id"]))
    return {"order_id":order_id,"order_number":number,"capture_id":capture_id,"amount":row["amount"],
            "email":c["email"],"new":True}


def reconcile(paypal_order_id, result):
    connection = get_db()
    try:
        schema(connection)
        record = record_verified_order(connection,paypal_order_id,result)
        connection.commit()
        return record
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def verify_webhook(event, headers, access_token):
    webhook_id = os.getenv("PAYPAL_LIVE_WEBHOOK_ID")
    if not webhook_id:
        return False
    data = {"webhook_id":webhook_id,"webhook_event":event}
    for key,header in (("auth_algo","PAYPAL-AUTH-ALGO"),("cert_url","PAYPAL-CERT-URL"),
                       ("transmission_id","PAYPAL-TRANSMISSION-ID"),("transmission_sig","PAYPAL-TRANSMISSION-SIG"),
                       ("transmission_time","PAYPAL-TRANSMISSION-TIME")):
        data[key] = headers.get(header,"")
        if not data[key]:
            return False
    response = api("/v1/notifications/verify-webhook-signature","POST",data,token=access_token)
    return response.get("verification_status") == "SUCCESS"


# This endpoint is safe to register before live checkout is available.
from flask import Blueprint, request, jsonify, current_app

live = Blueprint("store_venmo_live", __name__)


@live.post("/api/paypal/live/webhook")
def webhook():
    event = request.get_json(silent=True)
    if not isinstance(event, dict):
        return jsonify(error="Invalid event."),400
    if not os.getenv("PAYPAL_LIVE_WEBHOOK_ID") or not all(credentials()):
        return jsonify(error="Webhook is not configured."),503
    try:
        access = token()
        if not verify_webhook(event,request.headers,access):
            return jsonify(error="Invalid signature."),403
        if event.get("event_type") != "PAYMENT.CAPTURE.COMPLETED":
            return jsonify(received=True)
        resource = event.get("resource",{})
        order_id = resource.get("supplementary_data",{}).get("related_ids",{}).get("order_id")
        if not valid_id(order_id):
            return jsonify(error="Missing order ID."),400
        connection = get_db()
        try:
            schema(connection)
            row = connection.execute("SELECT checkout_id FROM store_venmo_live_payments WHERE paypal_order_id=?",(order_id,)).fetchone()
        finally:
            connection.close()
        if not row:
            from store_venmo_live_test import setup, find, persist_capture
            db = get_db()
            try:
                setup(db)
                test = find(db)
                known = bool(test and test["paypal_order_id"] == order_id)
            finally:
                db.close()
            if known:
                result = api("/v2/checkout/orders/"+order_id,token=access)
                if not valid_id(event.get("id")) or not valid_id(resource.get("id")):
                    return jsonify(error="Invalid event reference."),400
                persist_capture(order_id,result,event.get("id"),resource.get("id"))
            return jsonify(received=True)
        result = api("/v2/checkout/orders/"+order_id,token=access)
        record = reconcile(order_id,result)
        # CRM synchronization is secondary; the payment and order are already durable.
        callback = current_app.extensions.get("store_venmo_paid_callback")
        if callback and record.get("new"):
            try:
                callback(record)
            except Exception:
                current_app.logger.exception("Venmo CRM synchronization needs review")
        return jsonify(received=True)
    except Exception:
        current_app.logger.exception("Live Venmo webhook requires retry")
        return jsonify(error="Unable to verify or record event."),503


@live.get("/admin/store/venmo-connection")
def connection_check():
    from flask import session, abort, render_template_string
    if not session.get("admin_logged_in") or session.get("admin_role") != "owner":
        abort(403)
    checks = []
    webhook_id = os.getenv("PAYPAL_LIVE_WEBHOOK_ID","")
    checks.append(("Live credentials configured", bool(all(credentials()))))
    checks.append(("Webhook ID configured", valid_id(webhook_id)))
    if all(ok for _,ok in checks):
        try:
            access = token()
            checks.append(("PayPal live authentication", True))
            hook = api("/v1/notifications/webhooks/"+webhook_id,token=access)
            checks.append(("Webhook matches Stage Starz endpoint", hook.get("id")==webhook_id and hook.get("url")=="https://www.stagestarzdance.com/api/paypal/live/webhook"))
            checks.append(("Completed payment event subscribed", any(e.get("name")=="PAYMENT.CAPTURE.COMPLETED" for e in hook.get("event_types",[]))))
        except Exception:
            checks.append(("PayPal connection or webhook lookup failed", False))
    response = current_app.make_response(render_template_string("""
    <!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Venmo Connection Check</title>
    <style>body{font:16px system-ui;background:#17102a;color:white;padding:24px}main{max-width:640px;margin:auto}a{color:#75e1e0}li{padding:10px}.ok{color:#a8f0c3}.bad{color:#ffcc94}</style></head>
    <body><main><a href="/admin/store">Return to Store Manager</a><h1>Live Venmo connection check</h1><p>Read-only checks. No orders or payments are created.</p>
    <ul>{% for label,ok in checks %}<li class="{{ 'ok' if ok else 'bad' }}">{{ 'PASS' if ok else 'CHECK' }} — {{ label }}</li>{% endfor %}</ul>
    <h2>Live browser eligibility</h2>
    <p id="venmoEligibility" role="status">Checking availability with PayPal…</p>
    <p>This does not open a payment session or create an order. Actual webhook delivery still requires a completed live payment test. Live checkout remains unavailable.</p>
    <script>
    async function checkVenmoEligibility(){
      const output = document.getElementById("venmoEligibility");
      try {
        const sdk = await window.paypal.createInstance({
          clientId: {{ client_id|tojson }},
          components: ["venmo-payments"],
          pageType: "checkout"
        });
        const methods = await sdk.findEligibleMethods({currencyCode:"USD"});
        output.textContent = methods.isEligible("venmo") ? "PASS — Venmo available in this live browser session." : "CHECK — Venmo not eligible in this browser session.";
        output.className = methods.isEligible("venmo") ? "ok" : "bad";
      } catch (_) { output.textContent = "CHECK — Unable to initialize live Venmo eligibility."; output.className="bad"; }
    }
    </script>
    {% if client_id %}<script async src="https://www.paypal.com/web-sdk/v6/core" onload="checkVenmoEligibility()" onerror="document.getElementById('venmoEligibility').textContent='CHECK — PayPal SDK could not load.'"></script>{% else %}<script>document.getElementById('venmoEligibility').textContent='CHECK — Live Client ID missing.';</script>{% endif %}
    </main></body></html>
    """,checks=checks,client_id=credentials()[0]))
    response.headers["Cache-Control"] = "no-store"
    return response
