"""Authoritative merchandise pricing for online checkout.

The browser supplies product IDs, options and quantities, never prices.
The existing store taxes merchandise only. Shipping requires separate review.
"""
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

CENT = Decimal("0.01")


class CheckoutError(ValueError):
    pass


def money(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount > 100000:
            raise CheckoutError("Invalid store price.")
        return amount.quantize(CENT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError):
        raise CheckoutError("Invalid store price.") from None


def field(data, key, limit, required=False):
    value = data.get(key, "")
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise CheckoutError("Invalid " + key + ".")
    value = value.strip()
    if required and not value:
        raise CheckoutError("Please provide " + key + ".")
    return value


def options(value):
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def shop_kind(product):
    """Recognize existing shop labels without changing stored assignments."""
    p=dict(product)
    raw="".join(ch for ch in str(p.get("shop_type") or "").lower() if ch.isalnum())
    if raw in {"spirit","spiritwear","officialspiritwear","officialstage starzspiritwear".replace(" ","")}:
        return "spirit"
    if raw in {"everyday","everydayshop","everydaystage starzshop".replace(" ",""),"everydaystage starz".replace(" ","")}:
        return "everyday"
    return "unknown"


def shop_available(product, settings):
    if "spirit_wear_open" not in settings and "shop_type" not in dict(product):
        return True  # legacy databases without separate shops
    kind=shop_kind(product)
    return kind=="everyday" or (kind=="spirit" and str(settings.get("spirit_wear_open","0"))=="1")


def verify_required_name(product, item):
    if int(dict(product).get("require_name") or 0):
        if not field(item, "requestedName", 30):
            raise CheckoutError("Please enter the name to print on " + str(product["name"]) + ".")


def verify_shop_items(connection, items):
    settings={r["key"]:r["value"] for r in connection.execute("SELECT key,value FROM settings").fetchall()}
    for item in items:
        product_id=item.get("id") if isinstance(item,dict) else None
        if type(product_id) is not int or product_id<=0:
            raise CheckoutError("Invalid product.")
        p=connection.execute("SELECT * FROM products WHERE id=? AND active=1",(product_id,)).fetchone()
        if not p or not shop_available(p,settings):
            raise CheckoutError("A product in your cart is no longer available for ordering. Review your cart.")
        verify_required_name(p,item)
        if int(dict(p).get("track_variants") or 0):
            raise CheckoutError("This item requires studio payment for inventory verification.")
    return settings


def quote_cart(connection, payload):
    if not isinstance(payload, dict):
        raise CheckoutError("Invalid cart.")
    customer = payload.get("customer")
    items = payload.get("items")
    if not isinstance(customer, dict) or not isinstance(items, list) or not 1 <= len(items) <= 100:
        raise CheckoutError("Please provide customer details and a nonempty cart.")
    name = field(customer, "name", 150, True)
    email = field(customer, "email", 254, True)
    if email.count("@") != 1 or any(c.isspace() for c in email) or not all(email.split("@")):
        raise CheckoutError("Please provide a valid email.")
    fulfillment = field(customer, "fulfillment_method", 40, True)
    if fulfillment != "Studio Pickup":
        raise CheckoutError("Online payment testing currently supports Studio Pickup only.")
    customer = {"name":name, "email":email, "phone":field(customer,"phone",40),
                "notes":field(customer,"notes",2000), "fulfillment_method":fulfillment}
    settings = {r["key"]:r["value"] for r in connection.execute("SELECT key,value FROM settings").fetchall()}
    name_price = money(settings.get("name_fee","10"))
    try:
        rate = Decimal(str(settings.get("sales_tax_rate","0")))
        if not rate.is_finite() or not 0 <= rate <= 1:
            raise CheckoutError("Invalid sales tax setting.")
    except InvalidOperation:
        raise CheckoutError("Invalid sales tax setting.") from None
    subtotal = names = fees = Decimal("0.00")
    result = []
    total_qty = 0
    for item in items:
        if not isinstance(item,dict):
            raise CheckoutError("Invalid cart item.")
        product_id = item.get("id")
        qty = item.get("quantity",1)
        if type(product_id) is not int or product_id <= 0 or type(qty) is not int or not 1 <= qty <= 100:
            raise CheckoutError("Invalid product or quantity.")
        total_qty += qty
        if total_qty > 100:
            raise CheckoutError("Maximum of 100 items per online order.")
        p = connection.execute("SELECT * FROM products WHERE id=? AND active=1",(product_id,)).fetchone()
        if not p:
            raise CheckoutError("A product in your cart is no longer available.")
        if not shop_available(p,settings):
            raise CheckoutError("A shop in your cart is currently closed or unavailable. Review your cart.")
        if int(dict(p).get("track_variants") or 0):
            raise CheckoutError("This item requires studio payment for inventory verification.")
        size = field(item,"size",100,True)
        color = field(item,"color",100)
        requested_name = field(item,"requestedName",30)
        verify_required_name(p,item)
        if size not in options(p["sizes"]):
            raise CheckoutError("Please select an available size.")
        if p["show_color"]:
            if color not in options(p["colors"]):
                raise CheckoutError("Please select an available color.")
        elif color:
            raise CheckoutError("This product does not offer color selection.")
        if requested_name and not p["allow_name"]:
            raise CheckoutError("This product does not offer personalization.")
        price = money(p["sale_price"] if p["sale_price"] is not None else p["price"])
        fee = money(p["fulfillment_fee"])
        personalization = name_price if requested_name else Decimal("0.00")
        subtotal += price * qty
        names += personalization * qty
        fees += fee * qty
        result.append({"id":product_id,"name":p["name"],"size":size,"color":color,
                       "requestedName":requested_name,"quantity":qty,"price":str(price),
                       "nameFee":str(personalization),"fulfillmentFee":str(fee)})
    tax = (subtotal * rate).quantize(CENT,rounding=ROUND_HALF_UP)
    total = subtotal + names + fees + tax
    if not 0 < total <= Decimal("100000"):
        raise CheckoutError("Invalid order total.")
    return {"customer":customer,"items":result,"totals":{
        "subtotal":str(subtotal),"name_fees":str(names),"fulfillment_fees":str(fees),
        "shipping_fee":"0.00","tax":str(tax),"total":str(total)}}
