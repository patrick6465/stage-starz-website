"""Compatibility with existing production merchandise orders and fresh installs."""
from datetime import datetime, timezone
from decimal import Decimal


def columns(connection, table):
    if table not in {"orders", "order_items"}:
        raise ValueError("Invalid table")
    if connection.backend == "postgresql":
        rows = connection.execute("""SELECT column_name FROM information_schema.columns
            WHERE table_schema=current_schema() AND table_name=?""",(table,)).fetchall()
        return {r["column_name"] for r in rows}
    return {r["name"] for r in connection.execute("PRAGMA table_info("+table+")").fetchall()}


def insert(connection, table, values, available, return_id=False):
    # Only fixed application-owned column names are used, never customer input.
    selected = [(key,value) for key,value in values.items() if key in available]
    sql = "INSERT INTO "+table+" ("+",".join(key for key,_ in selected)+") VALUES ("+",".join("?" for _ in selected)+")"
    if return_id and connection.backend == "postgresql":
        sql += " RETURNING id"
    result = connection.execute(sql,tuple(value for _,value in selected))
    if return_id:
        return result.fetchone()["id"] if connection.backend=="postgresql" else result.lastrowid


def write_order(connection, number, customer, totals, items, payment_method, paid=False):
    order_columns = columns(connection,"orders")
    item_columns = columns(connection,"order_items")
    shipping = float(totals.get("shipping_fee") or 0)
    values = dict(order_number=number,customer_name=customer["name"],
        customer_email=customer["email"],customer_phone=customer.get("phone",""),
        payment_method=payment_method,fulfillment_method=customer.get("fulfillment_method","Studio Pickup"),
        notes=customer.get("notes",""),subtotal=float(totals.get("subtotal") or 0),
        name_fees=float(totals.get("name_fees") or 0),
        fulfillment_fees=float(totals.get("fulfillment_fees") or 0),
        shipping_fee=shipping,shipping=shipping,tax=float(totals.get("tax") or 0),
        total=float(totals.get("total") or 0),status="New",
        payment_status="Paid" if paid else "Due",
        created_at=datetime.now(timezone.utc).replace(tzinfo=None),
        address1=customer.get("address1") or "",address2=customer.get("address2") or "",
        city=customer.get("city") or "",state=customer.get("state") or "",
        postal_code=customer.get("postal_code") or "")
    # Preserve the existing production workflow defaults where defined.
    order_id=insert(connection,"orders",values,order_columns,True)
    for item in items:
        price=Decimal(str(item.get("price") or 0))
        name_fee=Decimal(str(item.get("nameFee") or 0))
        fulfillment=Decimal(str(item.get("fulfillmentFee") or 0))
        quantity=int(item.get("quantity") or 1)
        insert(connection,"order_items",dict(order_id=order_id,product_id=item.get("id"),
            product_name=str(item.get("name","")).strip(),size=str(item.get("size","")).strip(),
            color=str(item.get("color","")).strip(),requested_name=str(item.get("requestedName","")).strip(),
            item_price=float(price),unit_price=float(price),name_fee=float(name_fee),
            fulfillment_fee=float(fulfillment),quantity=quantity,
            line_total=float((price+name_fee+fulfillment)*quantity)),item_columns)
    return order_id
