"""Regression tests for verified payment-to-order conversion without live API calls."""
import json
import sqlite3
import unittest
from store_venmo_live import record_verified_order, schema, PaymentError


class Connection:
    backend = "sqlite"
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory=sqlite3.Row
    def execute(self,s,args=()):
        return self.db.execute(s,args)
    def commit(self): self.db.commit()
    def rollback(self): self.db.rollback()


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.c=Connection()
        self.c.execute("""CREATE TABLE orders(id INTEGER PRIMARY KEY, order_number TEXT UNIQUE,
            customer_name TEXT,customer_email TEXT,customer_phone TEXT,payment_method TEXT,
            fulfillment_method TEXT,notes TEXT,subtotal REAL,name_fees REAL,fulfillment_fees REAL,
            shipping_fee REAL,tax REAL,total REAL,status TEXT)""")
        self.c.execute("""CREATE TABLE order_items(order_id INTEGER,product_id INTEGER,product_name TEXT,
            size TEXT,color TEXT,requested_name TEXT,item_price REAL,name_fee REAL,fulfillment_fee REAL,quantity INTEGER)""")
        schema(self.c)
        quote={"customer":{"name":"Test","email":"test@example.com","phone":"","notes":"","fulfillment_method":"Studio Pickup"},
               "totals":{"subtotal":"85.00","name_fees":"0.00","fulfillment_fees":"6.00","shipping_fee":"0.00","tax":"5.10","total":"96.10"},
               "items":[{"id":1,"name":"Hoodie","size":"M","color":"Purple","requestedName":"","price":"85.00","nameFee":"0.00","fulfillmentFee":"6.00","quantity":1}]}
        self.c.execute("""INSERT INTO store_venmo_live_payments(checkout_id,paypal_order_id,capture_request_id,amount,quote_json,buyer_key)
            VALUES (?,?,?,?,?,?)""",("checkout","PAYPAL123","request","96.10",json.dumps(quote),"buyer"))
        self.c.commit()
        self.result={"id":"PAYPAL123","status":"COMPLETED","payment_source":{"venmo":{}},
                     "purchase_units":[{"reference_id":"checkout","payments":{"captures":[{"id":"CAPTURE123","status":"COMPLETED","amount":{"currency_code":"USD","value":"96.10"}}]}}]}
    def tearDown(self): self.c.db.close()
    def record(self):
        try:
            result=record_verified_order(self.c,"PAYPAL123",self.result)
            self.c.commit()
            return result
        except Exception:
            self.c.rollback()
            raise
    def count(self,table): return self.c.execute("SELECT COUNT(*) FROM "+table).fetchone()[0]
    def test_retry_does_not_duplicate_orders(self):
        first=self.record()
        second=self.record()
        self.assertTrue(first["new"])
        self.assertFalse(second["new"])
        self.assertEqual(first["order_id"],second["order_id"])
        self.assertEqual(self.count("orders"),1)
        self.assertEqual(self.count("order_items"),1)
        self.assertEqual(self.c.execute("SELECT status FROM store_venmo_live_payments").fetchone()[0],"Paid")
    def test_wrong_amount_rejected(self):
        self.result["purchase_units"][0]["payments"]["captures"][0]["amount"]["value"]="0.01"
        with self.assertRaises(PaymentError):self.record()
        self.assertEqual(self.count("orders"),0)
    def test_pending_rejected(self):
        self.result["purchase_units"][0]["payments"]["captures"][0]["status"]="PENDING"
        with self.assertRaises(PaymentError):self.record()
        self.assertEqual(self.count("orders"),0)
    def test_wrong_source_rejected(self):
        self.result["payment_source"]={"paypal":{}}
        with self.assertRaises(PaymentError):self.record()
        self.assertEqual(self.count("orders"),0)
    def test_wrong_reference_rejected(self):
        self.result["purchase_units"][0]["reference_id"]="other"
        with self.assertRaises(PaymentError):self.record()
        self.assertEqual(self.count("orders"),0)
    def test_atomic_rollback(self):
        self.c.execute("DROP TABLE order_items")
        self.c.commit()
        with self.assertRaises(sqlite3.OperationalError):self.record()
        self.assertEqual(self.count("orders"),0)
        self.assertEqual(self.c.execute("SELECT status FROM store_venmo_live_payments").fetchone()[0],"Created")
