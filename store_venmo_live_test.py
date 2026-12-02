"""One-time owner-only live Venmo connectivity test, separate from merchandise."""
import secrets
from flask import abort, jsonify, request, session, render_template, current_app
from database import get_db
from store_venmo_live import live, api, token, credentials, valid_id, verified_capture
import os

TEST_ID = "stage-starz-live-check-v1"
AMOUNT = "1.00"


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS store_venmo_live_test (
        checkout_id TEXT PRIMARY KEY,
        paypal_order_id TEXT UNIQUE,
        capture_request_id TEXT NOT NULL,
        amount TEXT NOT NULL,
        capture_id TEXT UNIQUE,
        webhook_event_id TEXT,
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    db.commit()


def find(db):
    return db.execute("SELECT * FROM store_venmo_live_test WHERE checkout_id=?",(TEST_ID,)).fetchone()


def protect(post=False):
    if not session.get("admin_logged_in") or session.get("admin_role") != "owner":
        abort(403)
    if not all(credentials()) or not valid_id(os.getenv("PAYPAL_LIVE_WEBHOOK_ID","")):
        abort(503)
    if post:
        expected = session.get("venmo_live_test_csrf","")
        if not expected or not secrets.compare_digest(expected,request.headers.get("X-Test-CSRF","")):
            abort(403)


def persist_capture(order_id, result, event_id=None, event_capture=None):
    db = get_db()
    try:
        setup(db)
        row = db.execute("SELECT * FROM store_venmo_live_test WHERE paypal_order_id=?",(order_id,)).fetchone()
        if not row:
            return False
        cap = verified_capture(result,row)
        if event_id and (not valid_id(event_id) or event_capture != cap):
            raise ValueError("Webhook does not match test capture.")
        db.execute("""UPDATE store_venmo_live_test SET capture_id=?,
            webhook_event_id=COALESCE(webhook_event_id,?) WHERE checkout_id=?""",(cap,event_id,TEST_ID))
        db.commit()
        return True
    finally:
        db.close()


@live.get("/admin/store/venmo-live-test")
def live_test():
    protect()
    if not session.get("venmo_live_test_csrf"):
        session["venmo_live_test_csrf"]=secrets.token_urlsafe(32)
    db=get_db()
    try:
        setup(db)
        row=find(db)
        response=current_app.make_response(render_template("venmo_live_test.html",
            row=dict(row) if row else {},client_id=credentials()[0],csrf=session["venmo_live_test_csrf"]))
        response.headers["Cache-Control"]="no-store"
        return response
    finally:
        db.close()


@live.post("/admin/store/venmo-live-test/create")
def live_test_create():
    protect(True)
    db=get_db()
    try:
        setup(db)
        # A fixed checkout slot prevents a second charge. Keep the same PayPal
        # request ID if the create response is lost; never create a replacement.
        db.execute("""INSERT INTO store_venmo_live_test(checkout_id,capture_request_id,amount)
            VALUES (?,?,?) ON CONFLICT(checkout_id) DO NOTHING""",(TEST_ID,secrets.token_hex(16),AMOUNT))
        db.commit()
        row=find(db)
        if row["capture_id"]:
            return jsonify(error="The one-time test is already paid. Do not pay again."),409
        access=token()
        if row["paypal_order_id"]:
            result=api("/v2/checkout/orders/"+row["paypal_order_id"],token=access)
            if result.get("status") not in ("CREATED","PAYER_ACTION_REQUIRED"):
                return jsonify(error="A test already exists. Check the existing payment status instead."),409
            return jsonify(id=row["paypal_order_id"])
        result=api("/v2/checkout/orders","POST",{
            "intent":"CAPTURE","purchase_units":[{"reference_id":TEST_ID,
                "description":"Stage Starz one-time live payment verification",
                "amount":{"currency_code":"USD","value":AMOUNT}}],
            "payment_source":{"venmo":{"experience_context":{"shipping_preference":"NO_SHIPPING"}}}
        },token=access,request_id=TEST_ID)
        if not valid_id(result.get("id")):
            raise ValueError("Invalid PayPal order.")
        db.execute("UPDATE store_venmo_live_test SET paypal_order_id=? WHERE checkout_id=? AND paypal_order_id IS NULL",(result["id"],TEST_ID))
        db.commit()
        row=find(db)
        if row["paypal_order_id"] != result["id"]:
            raise ValueError("Conflicting order.")
        return jsonify(id=row["paypal_order_id"])
    except Exception:
        return jsonify(error="Unable to prepare the test. Review the existing payment before retrying."),502
    finally:
        db.close()


@live.post("/admin/store/venmo-live-test/capture")
def live_test_capture():
    protect(True)
    payload=request.get_json(silent=True)
    order_id=payload.get("orderId") if isinstance(payload,dict) else None
    if not valid_id(order_id):
        return jsonify(error="Invalid test order."),400
    db=get_db()
    try:
        setup(db)
        row=find(db)
        if not row or row["paypal_order_id"] != order_id:
            return jsonify(error="Unknown test order."),404
        access=token()
        path="/v2/checkout/orders/"+order_id
        result=api(path,token=access)
        if result.get("status")=="APPROVED":
            api(path+"/capture","POST",{},token=access,request_id=row["capture_request_id"])
            result=api(path,token=access)
        if not persist_capture(order_id,result):
            return jsonify(error="Unknown test order."),404
        return jsonify(paid=True)
    except Exception:
        return jsonify(error="Payment not yet verified. Do not pay again; refresh and review PayPal activity."),502
    finally:
        db.close()


@live.get("/admin/store/venmo-balance-check")
def balance_check():
    protect()
    if not session.get("venmo_live_test_csrf"):
        session["venmo_live_test_csrf"]=secrets.token_urlsafe(32)
    response=current_app.make_response(render_template("venmo_balance_check.html",
        client_id=credentials()[0],csrf=session["venmo_live_test_csrf"]))
    response.headers["Cache-Control"]="no-store"
    return response


@live.post("/admin/store/venmo-balance-check/create")
def balance_check_create():
    """Create an approval-only checkout. Deliberately no capture route."""
    protect(True)
    try:
        request_id=secrets.token_hex(16)
        result=api("/v2/checkout/orders","POST",{
            "intent":"CAPTURE",
            "purchase_units":[{"reference_id":"balance-check-"+request_id,
                "description":"Stage Starz payment method preview - do not pay",
                "amount":{"currency_code":"USD","value":AMOUNT}}],
            "payment_source":{"venmo":{"experience_context":{"shipping_preference":"NO_SHIPPING"}}}
        },token=token(),request_id=request_id)
        if not valid_id(result.get("id")):
            raise ValueError("Invalid PayPal order.")
        # Never save this order in either capture-enabled table.
        return jsonify(id=result["id"])
    except Exception:
        return jsonify(error="Could not open payment-method preview."),502
