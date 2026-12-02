"""Owner-only PayPal sandbox test; does not write merchandise orders."""
import base64
import json
import os
import re
import secrets
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from flask import Blueprint, abort, jsonify, request, session, render_template_string

sandbox = Blueprint("venmo_sandbox", __name__)
BASE = "https://api-m.sandbox.paypal.com"
AMOUNT = "1.00"

def credentials():
    return os.getenv("PAYPAL_SANDBOX_CLIENT_ID",""), os.getenv("PAYPAL_SANDBOX_CLIENT_SECRET","")

def api(path, method="GET", body=None, token=None, request_id=None):
    headers = {"Accept":"application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    else:
        client, secret = credentials()
        if not client or not secret:
            raise RuntimeError("Sandbox credentials missing")
        headers["Authorization"] = "Basic " + base64.b64encode((client+":"+secret).encode()).decode()
    if isinstance(body, dict):
        body = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    elif body is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if request_id:
        headers["PayPal-Request-Id"] = request_id
    try:
        with urlopen(Request(BASE+path, data=body, headers=headers, method=method), timeout=20) as response:
            return json.load(response)
    except HTTPError as exc:
        raise RuntimeError("PayPal sandbox HTTP "+str(exc.code)) from None

def access_token():
    return api("/v1/oauth2/token","POST",b"grant_type=client_credentials")["access_token"]

@sandbox.before_request
def protect():
    if not session.get("admin_logged_in") or session.get("admin_role") != "owner":
        abort(403)
    if not all(credentials()):
        abort(503)
    if request.method == "POST":
        expected = session.get("venmo_test_csrf","")
        if not expected or not secrets.compare_digest(expected,request.headers.get("X-Sandbox-CSRF","")):
            abort(403)

@sandbox.after_request
def no_cache(response):
    response.headers["Cache-Control"]="no-store"
    return response

@sandbox.get("/admin/venmo-sandbox")
def test_page():
    if not session.get("venmo_test_csrf"):
        session["venmo_test_csrf"]=secrets.token_urlsafe(32)
    return render_template_string(PAGE,client_id=credentials()[0],csrf=session["venmo_test_csrf"])

@sandbox.post("/admin/venmo-sandbox/create")
def create_test():
    try:
        result=api("/v2/checkout/orders","POST",{
            "intent":"CAPTURE","purchase_units":[{"description":"Stage Starz sandbox test only",
            "amount":{"currency_code":"USD","value":AMOUNT}}]
        },token=access_token(),request_id=secrets.token_hex(16))
        session["venmo_test_order"]=result["id"]
        session["venmo_test_capture_request"]=secrets.token_hex(16)
        return jsonify(id=result["id"])
    except Exception:
        return jsonify(error="Sandbox order creation failed. Check PayPal credentials and eligibility."),502

@sandbox.post("/admin/venmo-sandbox/capture")
def capture_test():
    data=request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify(error="Invalid sandbox request."),400
    order_id=data.get("orderId","")
    if not isinstance(order_id,str) or not re.fullmatch(r"[A-Za-z0-9-]{1,64}",order_id) or order_id != session.get("venmo_test_order"):
        return jsonify(error="Unknown sandbox order."),400
    try:
        token=access_token()
        path="/v2/checkout/orders/"+order_id
        result=api(path,token=token)
        if result.get("status")!="COMPLETED":
            result=api(path+"/capture","POST",{},token=token,request_id=session["venmo_test_capture_request"])
        captures=[c for u in result.get("purchase_units",[]) for c in u.get("payments",{}).get("captures",[])]
        if len(captures)!=1 or result.get("status")!="COMPLETED":
            return jsonify(error="Sandbox payment not complete."),409
        capture=captures[0]
        amount=capture.get("amount",{})
        if capture.get("status")!="COMPLETED" or amount.get("currency_code")!="USD" or amount.get("value")!=AMOUNT:
            return jsonify(error="Sandbox amount or payment status did not match."),409
        return jsonify(status="COMPLETED",capture_id=capture["id"],amount=AMOUNT,venmo_confirmed="venmo" in result.get("payment_source",{}))
    except Exception:
        return jsonify(error="Sandbox capture failed. Check PayPal sandbox events before retrying."),502

PAGE="""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Stage Starz Venmo Sandbox</title>
<style>body{font:16px Arial,sans-serif;background:#f7f4fb;color:#262139;padding:24px}main{max-width:520px;margin:30px auto;background:#fff;padding:24px;border-radius:16px}#status{overflow-wrap:anywhere}venmo-button{margin:16px 0}</style></head>
<body><main><a href="/admin/store">Return to Store Manager</a><h1>Venmo sandbox test</h1>
<p>Owner only. Test amount: 1.00 USD. No real money or merchandise orders.</p>
<venmo-button id="venmo" type="pay" hidden></venmo-button>
<p id="status" role="status">Checking availability…</p>
<script>
const clientId={{ client_id|tojson }},csrf={{ csrf|tojson }};
const statusEl=document.getElementById("status"),button=document.getElementById("venmo");
async function post(path,body={}){
 const r=await fetch("/admin/venmo-sandbox/"+path,{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json","X-Sandbox-CSRF":csrf},body:JSON.stringify(body)});
 const d=await r.json();if(!r.ok)throw Error(d.error||"Sandbox request failed");return d;
}
async function init(){
 try{
 const sdk=await window.paypal.createInstance({clientId,components:["venmo-payments"],pageType:"checkout"});
 const methods=await sdk.findEligibleMethods({currencyCode:"USD"});
 if(!methods.isEligible("venmo")){statusEl.textContent="Venmo is not eligible in this sandbox browser session.";return;}
 const payment=sdk.createVenmoOneTimePaymentSession({
 async onApprove(data){try{const r=await post("capture",{orderId:data.orderId});statusEl.textContent="Sandbox capture completed. Reference: "+r.capture_id+(r.venmo_confirmed?" — Venmo confirmed.":" — Verify funding source in PayPal logs.");}catch(e){statusEl.textContent=e.message;}},
 onCancel(){statusEl.textContent="Test canceled. No merchandise order was created.";},
 onError(){statusEl.textContent="Venmo reported a sandbox error.";}
 });
 button.removeAttribute("hidden");statusEl.textContent="Ready for sandbox test. Use only sandbox buyer credentials."
 let busy=false;
 button.addEventListener("click",async()=>{if(busy)return;busy=true;try{await payment.start({presentationMode:"auto"},post("create").then(d=>({orderId:d.id})));}catch(e){statusEl.textContent=e.message||"Sandbox test failed";}finally{busy=false;}});
 }catch(e){statusEl.textContent="SDK could not initialize. Check sandbox configuration.";}
}
</script><script async src="https://www.sandbox.paypal.com/web-sdk/v6/core" onload="init()" onerror="document.getElementById('status').textContent='SDK could not load.'"></script>
</main></body></html>"""
