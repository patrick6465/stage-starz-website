"""Private shopping-cart sandbox. Test payments stay outside real store orders."""
import json
import re
import secrets
from flask import Blueprint, abort, jsonify, request, session, render_template
from database import get_db
from store_checkout_pricing import quote_cart, CheckoutError
from venmo_sandbox import api, access_token, credentials

checkout = Blueprint("store_venmo_preview", __name__)


@checkout.before_request
def protect():
    if not session.get("admin_logged_in") or session.get("admin_role") != "owner":
        abort(403)
    if not all(credentials()):
        abort(503)
    if request.method == "POST":
        expected = session.get("store_test_csrf","")
        if not expected or not secrets.compare_digest(expected, request.headers.get("X-Store-CSRF","")):
            abort(403)


@checkout.after_request
def no_cache(response):
    response.headers["Cache-Control"] = "no-store"
    return response


def test_table(connection):
    connection.execute("""
      CREATE TABLE IF NOT EXISTS store_venmo_sandbox_payments (
        checkout_id TEXT PRIMARY KEY,
        paypal_order_id TEXT UNIQUE NOT NULL,
        capture_request_id TEXT UNIQUE NOT NULL,
        capture_id TEXT UNIQUE,
        amount TEXT NOT NULL,
        quote_json TEXT NOT NULL,
        owner_id TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'Created',
        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
      )
    """)
    connection.commit()


@checkout.get("/admin/venmo-store-preview")
def preview():
    if not session.get("store_test_csrf"):
        session["store_test_csrf"] = secrets.token_urlsafe(32)
    return render_template("store.html", venmo_preview=True,
                           venmo_client_id=credentials()[0], venmo_csrf=session["store_test_csrf"])


@checkout.post("/admin/venmo-store-preview/create")
def create():
    payload = request.get_json(silent=True)
    connection = get_db()
    try:
        quote = quote_cart(connection, payload)
        if payload.get("displayed_total") != quote["totals"]["total"]:
            return jsonify(error="The cart total changed. Refresh the shop and review the price before paying."),409
        test_table(connection)
        checkout_id = secrets.token_hex(16)
        paypal = api("/v2/checkout/orders","POST",{
            "intent":"CAPTURE",
            "purchase_units":[{"reference_id":checkout_id,
                "description":"Stage Starz merchandise SANDBOX only",
                "amount":{"currency_code":"USD","value":quote["totals"]["total"]}}],
            "payment_source":{"venmo":{"experience_context":{"shipping_preference":"NO_SHIPPING"}}}
        },token=access_token(),request_id=checkout_id)
        connection.execute("""INSERT INTO store_venmo_sandbox_payments
            (checkout_id,paypal_order_id,capture_request_id,amount,quote_json,owner_id)
            VALUES (?,?,?,?,?,?)""",
            (checkout_id,paypal["id"],secrets.token_hex(16),quote["totals"]["total"],
             json.dumps(quote),str(session.get("admin_user_id",""))))
        connection.commit()
        return jsonify(id=paypal["id"],amount=quote["totals"]["total"])
    except CheckoutError as exc:
        return jsonify(error=str(exc)),400
    except Exception:
        return jsonify(error="Sandbox order creation failed. No merchandise order was placed."),502
    finally:
        connection.close()


@checkout.post("/admin/venmo-store-preview/capture")
def capture():
    payload = request.get_json(silent=True)
    order_id = payload.get("orderId") if isinstance(payload,dict) else None
    if not isinstance(order_id,str) or not re.fullmatch(r"[A-Za-z0-9-]{1,64}",order_id):
        return jsonify(error="Unknown sandbox order."),400
    connection = get_db()
    try:
        test_table(connection)
        row = connection.execute(
            "SELECT * FROM store_venmo_sandbox_payments WHERE paypal_order_id=? AND owner_id=?",
            (order_id,str(session.get("admin_user_id","")))).fetchone()
        if not row:
            return jsonify(error="Unknown sandbox order."),404
        if row["status"]=="Paid":
            return jsonify(status="COMPLETED",capture_id=row["capture_id"],amount=row["amount"],test=True)
        token = access_token()
        path = "/v2/checkout/orders/"+order_id
        result = api(path,token=token)
        if result.get("status")=="APPROVED":
            result=api(path+"/capture","POST",{},token=token,request_id=row["capture_request_id"])
        # Fetch authoritative order details again if capture response is sparse.
        result=api(path,token=token)
        units=result.get("purchase_units",[])
        captures=[c for u in units for c in u.get("payments",{}).get("captures",[])]
        if (result.get("status")!="COMPLETED" or len(units)!=1 or len(captures)!=1
                or units[0].get("reference_id")!=row["checkout_id"]
                or "venmo" not in result.get("payment_source",{})):
            return jsonify(error="Payment not verified. Do not start another payment until reviewed."),409
        cap=captures[0]
        amount=cap.get("amount",{})
        if cap.get("status")!="COMPLETED" or amount.get("currency_code")!="USD" or amount.get("value")!=row["amount"]:
            return jsonify(error="Payment amount or status does not match."),409
        connection.execute("UPDATE store_venmo_sandbox_payments SET status='Paid',capture_id=? WHERE checkout_id=?",
                           (cap["id"],row["checkout_id"]))
        connection.commit()
        return jsonify(status="COMPLETED",capture_id=cap["id"],amount=row["amount"],test=True)
    except Exception:
        return jsonify(error="Sandbox verification failed. Do not make a second payment; review existing transaction."),502
    finally:
        connection.close()


@checkout.get("/admin/venmo-store-preview/orders")
def test_orders():
    connection = get_db()
    try:
        test_table(connection)
        rows = connection.execute(
            """SELECT checkout_id,paypal_order_id,capture_id,amount,quote_json,status,created_at
            FROM store_venmo_sandbox_payments ORDER BY created_at DESC,checkout_id DESC LIMIT 100"""
        ).fetchall()
        orders = []
        for row in rows:
            record = dict(row)
            record["quote"] = json.loads(record.pop("quote_json"))
            orders.append(record)
        return render_template("venmo_test_orders.html", orders=orders)
    finally:
        connection.close()
