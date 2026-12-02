"""Public merchandise Venmo checkout. Disabled until explicit production readiness."""
import json
import secrets
from flask import request, session, jsonify, current_app
from database import get_db
from store_checkout_pricing import quote_cart, money, CheckoutError
from store_venmo_live import live, enabled, schema, api, token, valid_id, reconcile, PaymentError


def buyer():
    key = session.get("store_venmo_buyer")
    if not key:
        key = secrets.token_urlsafe(32)
        session["store_venmo_buyer"] = key
    return key


def authenticated():
    expected = session.get("store_venmo_buyer","")
    return bool(expected and secrets.compare_digest(expected, request.headers.get("X-Store-CSRF","")))


def error(message, status=400):
    return jsonify(error=message),status


@live.post("/api/store/venmo/create")
def public_create():
    if not authenticated():
        return error("Refresh checkout and try again.",403)
    payload=request.get_json(silent=True)
    if not isinstance(payload,dict):
        return error("Invalid checkout.")
    checkout_id=payload.get("checkout_id")
    if not valid_id(checkout_id) or len(checkout_id)!=32:
        return error("Invalid checkout reference.")
    db=get_db()
    try:
        if not enabled(db):
            return error("Online Venmo payments are unavailable. Pay at the studio instead.",503)
        schema(db)
        quote=quote_cart(db,payload)
        amount=quote["totals"]["total"]
        if money(payload.get("displayed_total")) != money(amount):
            return error("Your cart total changed. Refresh and review your cart.",409)
        snapshot=json.dumps(quote,sort_keys=True,separators=(",",":"))
        db.execute("""INSERT INTO store_venmo_live_payments
            (checkout_id,capture_request_id,amount,quote_json,buyer_key)
            VALUES (?,?,?,?,?) ON CONFLICT(checkout_id) DO NOTHING""",
            (checkout_id,secrets.token_hex(16),amount,snapshot,buyer()))
        db.commit()
        row=db.execute("SELECT * FROM store_venmo_live_payments WHERE checkout_id=?",(checkout_id,)).fetchone()
        if row["buyer_key"]!=buyer() or row["quote_json"]!=snapshot:
            return error("Checkout reference does not match this cart.",409)
        if row["order_id"] is not None:
            return error("This checkout was already paid.",409)
        if row["paypal_order_id"]:
            return jsonify(id=row["paypal_order_id"])
        access=token()
        result=api("/v2/checkout/orders","POST",{
            "intent":"CAPTURE","purchase_units":[{"reference_id":checkout_id,
                "description":"Stage Starz merchandise - Studio Pickup",
                "amount":{"currency_code":"USD","value":amount}}],
            "payment_source":{"venmo":{"experience_context":{"shipping_preference":"NO_SHIPPING"}}}
        },token=access,request_id=checkout_id)
        if not valid_id(result.get("id")):
            raise PaymentError("Missing PayPal order reference.")
        db.execute("UPDATE store_venmo_live_payments SET paypal_order_id=? WHERE checkout_id=? AND paypal_order_id IS NULL",(result["id"],checkout_id))
        db.commit()
        row=db.execute("SELECT paypal_order_id FROM store_venmo_live_payments WHERE checkout_id=?",(checkout_id,)).fetchone()
        if row["paypal_order_id"]!=result["id"]:
            raise PaymentError("Conflicting payment reference.")
        return jsonify(id=result["id"])
    except CheckoutError as exc:
        return error(str(exc))
    except Exception:
        db.rollback()
        current_app.logger.error("Unable to prepare merchandise Venmo checkout")
        return error("Unable to open Venmo. No payment was confirmed.",502)
    finally:
        db.close()


@live.post("/api/store/venmo/capture")
def public_capture():
    if not authenticated():
        return error("Checkout session expired. Contact the studio before paying again.",403)
    payload=request.get_json(silent=True)
    order_id=payload.get("orderId") if isinstance(payload,dict) else None
    if not valid_id(order_id):
        return error("Invalid payment reference.")
    db=get_db()
    try:
        schema(db)
        row=db.execute("SELECT * FROM store_venmo_live_payments WHERE paypal_order_id=? AND buyer_key=?",(order_id,buyer())).fetchone()
        if not row:
            return error("Unknown checkout.",404)
        can_capture=enabled(db)
        access=token()
        path="/v2/checkout/orders/"+order_id
        result=api(path,token=access)
        if result.get("status")=="APPROVED":
            if not can_capture:
                return error("Online payments are currently disabled. No new capture was requested.",409)
            api(path+"/capture","POST",{},token=access,request_id=row["capture_request_id"])
            result=api(path,token=access)
        record=reconcile(order_id,result)
        callback=current_app.extensions.get("store_venmo_paid_callback")
        if callback and record.get("new"):
            try:
                callback(record)
            except Exception:
                current_app.logger.error("Paid merchandise order CRM synchronization requires review")
        return jsonify(paid=True,order_number=record["order_number"],amount=record["amount"])
    except Exception:
        current_app.logger.error("Merchandise Venmo payment confirmation requires review")
        return error("Payment confirmation is incomplete. Do not submit another payment. Contact the studio with your PayPal reference.",502)
    finally:
        db.close()
