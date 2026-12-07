"""Public merchandise Venmo checkout. Disabled until explicit production readiness."""
import json
import secrets
from flask import request, session, jsonify, current_app
from database import get_db
from store_checkout_pricing import quote_cart, money, CheckoutError, verify_shop_items, shop_kind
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
            # A shop may close between order creation and buyer approval.
            try:
                verify_shop_items(db,json.loads(row["quote_json"])["items"])
            except CheckoutError as exc:
                return error(str(exc)+" No new capture was requested.",409)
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


@live.get("/admin/store/venmo-launch-check")
def launch_check():
    """Read-only runtime inspection; never displays secrets or customer records."""
    from flask import abort, render_template
    from store_venmo_live import configured
    if not session.get("admin_logged_in") or session.get("admin_role") != "owner":
        abort(403)
    db=get_db()
    try:
        # Only expose shop-related boolean controls, never arbitrary setting values.
        rows=db.execute("SELECT key,value FROM settings ORDER BY key").fetchall()
        flags=[(r["key"],r["value"]) for r in rows
               if any(w in r["key"].lower() for w in ("shop","spirit","everyday","shipping","venmo","store"))
               and str(r["value"]).lower() in {"0","1","true","false","open","closed","on","off"}]
        categories=[dict(r) for r in db.execute("""SELECT category, COUNT(*) AS total,
            SUM(CASE WHEN active=1 THEN 1 ELSE 0 END) AS active
            FROM products GROUP BY category ORDER BY category""").fetchall()]
        checks=[
            ("Production readiness gate",configured()),
            ("Public online Venmo enabled",enabled(db)),
            ("Live payment create and capture routes registered",
             all(route in {r.rule for r in current_app.url_map.iter_rules()}
                 for route in ("/api/store/venmo/create","/api/store/venmo/capture"))),
        ]
        source,_,_=current_app.jinja_env.loader.get_source(current_app.jinja_env,"store.html")
        import hashlib
        digest=hashlib.sha256(source.encode()).hexdigest()[:16]
        columns=[]
        if db.backend=="postgresql":
            columns=[r["column_name"] for r in db.execute("""SELECT column_name FROM information_schema.columns
                WHERE table_schema=current_schema() AND table_name='products' ORDER BY ordinal_position""").fetchall()]
        else:
            columns=[r["name"] for r in db.execute("PRAGMA table_info(products)").fetchall()]
        shop_groups=[]
        if "shop_type" in columns:
            shop_groups=[dict(r) for r in db.execute("""SELECT shop_type, COUNT(*) AS total,
                SUM(CASE WHEN active=1 THEN 1 ELSE 0 END) AS active
                FROM products GROUP BY shop_type ORDER BY shop_type""").fetchall()]
            for group in shop_groups:
                group["recognized"]=shop_kind(group)
        tracked_products=0
        if "track_variants" in columns:
            tracked_products=db.execute("SELECT COUNT(*) AS n FROM products WHERE active=1 AND track_variants=1").fetchone()["n"]
        response=current_app.make_response(render_template("venmo_launch_check.html",checks=checks,flags=flags,
            tracked_products=tracked_products,
            shop_groups=shop_groups,
            categories=categories,columns=columns,template_hash=digest,
            two_shops="Everyday Stage Starz Shop" in source and "Official Spirit Wear" in source,
            live_template='id="liveVenmo"' in source))
        response.headers["Cache-Control"]="no-store"
        return response
    finally:
        db.close()


@live.get("/admin/store/venmo-recovery")
def recovery_page():
    from flask import abort, render_template
    if not session.get("admin_logged_in") or session.get("admin_role")!="owner":
        abort(403)
    if not session.get("venmo_recovery_csrf"):
        session["venmo_recovery_csrf"]=secrets.token_urlsafe(32)
    db=get_db()
    try:
        schema(db)
        rows=db.execute("""SELECT p.paypal_order_id,p.amount,p.status,p.created_at,
            p.capture_id,o.order_number FROM store_venmo_live_payments p
            LEFT JOIN orders o ON o.id=p.order_id WHERE p.paypal_order_id IS NOT NULL
            ORDER BY p.created_at DESC LIMIT 100""").fetchall()
        response=current_app.make_response(render_template("venmo_recovery.html",
            payments=[dict(r) for r in rows],csrf=session["venmo_recovery_csrf"]))
        response.headers["Cache-Control"]="no-store"
        return response
    finally:
        db.close()


@live.post("/admin/store/venmo-recovery")
def recover_payment():
    from flask import abort, flash, redirect
    if not session.get("admin_logged_in") or session.get("admin_role")!="owner":
        abort(403)
    expected=session.get("venmo_recovery_csrf","")
    if not expected or not secrets.compare_digest(expected,request.form.get("csrf","")):
        abort(403)
    order_id=request.form.get("paypal_order_id","")
    if not valid_id(order_id):
        abort(400)
    db=get_db()
    try:
        schema(db)
        row=db.execute("SELECT checkout_id FROM store_venmo_live_payments WHERE paypal_order_id=?",(order_id,)).fetchone()
    finally:
        db.close()
    if not row:
        abort(404)
    try:
        # Read existing PayPal payment only. NEVER send a capture or payment request.
        result=api("/v2/checkout/orders/"+order_id,token=token())
        if result.get("status")!="COMPLETED":
            flash("No completed payment found for this checkout. No charge or order was created.","error")
        else:
            record=reconcile(order_id,result)
            callback=current_app.extensions.get("store_venmo_paid_callback")
            if callback and record.get("new"):
                try:
                    callback(record)
                except Exception:
                    current_app.logger.error("Recovered order CRM sync requires review")
            flash("Verified payment linked to order "+record["order_number"]+". No additional charge.","success")
    except Exception as exc:
        diag=getattr(exc,"diag",None)
        current_app.logger.error("Payment recovery failed: %s table=%s column=%s constraint=%s",
            type(exc).__name__,getattr(diag,"table_name",None),
            getattr(diag,"column_name",None),getattr(diag,"constraint_name",None))
        flash("Unable to verify or restore this order. Check PayPal and contact support; do not charge again.","error")
    return redirect("/admin/store/venmo-recovery")
