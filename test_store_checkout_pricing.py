"""Run with python -m unittest test_store_checkout_pricing."""
import unittest
import sqlite3
from store_checkout_pricing import quote_cart, CheckoutError, verify_shop_items


class PricingTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.db.row_factory=sqlite3.Row
        self.db.execute("CREATE TABLE settings(key TEXT,value TEXT)")
        self.db.executemany("INSERT INTO settings VALUES (?,?)",[("name_fee","10"),("sales_tax_rate","0.06")])
        self.db.execute("""CREATE TABLE products(id INTEGER,active INTEGER,name TEXT,price REAL,sale_price REAL,
            fulfillment_fee REAL,sizes TEXT,colors TEXT,show_color INTEGER,allow_name INTEGER)""")
        self.db.execute("INSERT INTO products VALUES (1,1,'Shirt',30,25,3,'S,M','Purple,Black',1,1)")
        self.payload={"customer":{"name":"Sandbox Buyer","email":"buyer@example.com","fulfillment_method":"Studio Pickup"},
                      "items":[{"id":1,"size":"M","color":"Purple","requestedName":"Test","quantity":2,"price":0.01}],
                      "totals":{"total":0.01}}
    def tearDown(self):
        self.db.close()
    def test_database_prices_override_browser_prices(self):
        result=quote_cart(self.db,self.payload)
        self.assertEqual(result["totals"],{"subtotal":"50.00","name_fees":"20.00","fulfillment_fees":"6.00","shipping_fee":"0.00","tax":"3.00","total":"79.00"})
    def test_reject_invalid_quantity(self):
        self.payload["items"][0]["quantity"]=-1
        with self.assertRaises(CheckoutError):quote_cart(self.db,self.payload)
    def test_reject_invalid_size(self):
        self.payload["items"][0]["size"]="Unavailable"
        with self.assertRaises(CheckoutError):quote_cart(self.db,self.payload)
    def test_reject_inactive_product(self):
        self.db.execute("UPDATE products SET active=0")
        with self.assertRaises(CheckoutError):quote_cart(self.db,self.payload)
    def test_reject_shipping_until_reviewed(self):
        self.payload["customer"]["fulfillment_method"]="Customer Shipping"
        with self.assertRaises(CheckoutError):quote_cart(self.db,self.payload)
    def test_reject_unavailable_personalization(self):
        self.db.execute("UPDATE products SET allow_name=0")
        with self.assertRaises(CheckoutError):quote_cart(self.db,self.payload)
    def test_closed_spirit_wear_is_rejected(self):
        self.db.execute("ALTER TABLE products ADD COLUMN shop_type TEXT DEFAULT 'spirit_wear'")
        self.db.execute("INSERT INTO settings VALUES ('spirit_wear_open','0')")
        with self.assertRaises(CheckoutError):quote_cart(self.db,self.payload)
        self.db.execute("UPDATE settings SET value='1' WHERE key='spirit_wear_open'")
        self.assertEqual(quote_cart(self.db,self.payload)["totals"]["total"],"79.00")
    def test_everyday_remains_available_when_spirit_closed(self):
        self.db.execute("ALTER TABLE products ADD COLUMN shop_type TEXT DEFAULT 'everyday'")
        self.db.execute("INSERT INTO settings VALUES ('spirit_wear_open','0')")
        self.assertEqual(quote_cart(self.db,self.payload)["totals"]["total"],"79.00")
    def test_unknown_shop_assignment_is_rejected(self):
        self.db.execute("ALTER TABLE products ADD COLUMN shop_type TEXT DEFAULT 'unknown'")
        self.db.execute("INSERT INTO settings VALUES ('spirit_wear_open','1')")
        with self.assertRaises(CheckoutError):quote_cart(self.db,self.payload)
    def test_optional_name_remains_optional(self):
        self.payload["items"][0]["requestedName"]=""
        self.assertEqual(quote_cart(self.db,self.payload)["totals"]["name_fees"],"0.00")
    def test_required_name_enforced_at_quote_and_capture(self):
        self.db.execute("ALTER TABLE products ADD COLUMN require_name INTEGER DEFAULT 1")
        for value in ("", "   ", None):
            self.payload["items"][0]["requestedName"]=value
            with self.assertRaises(CheckoutError):
                quote_cart(self.db,self.payload)
            with self.assertRaises(CheckoutError):
                verify_shop_items(self.db,self.payload["items"])
        self.payload["items"][0]["requestedName"]="  Alex  "
        result=quote_cart(self.db,self.payload)
        self.assertEqual(result["items"][0]["requestedName"],"Alex")
        self.assertEqual(result["totals"]["name_fees"],"20.00")
        verify_shop_items(self.db,self.payload["items"])
    def test_tax_rounding(self):
        self.db.execute("UPDATE products SET sale_price=1.25")
        self.payload["items"][0]["quantity"]=1
        self.assertEqual(quote_cart(self.db,self.payload)["totals"]["tax"],"0.08")


if __name__=="__main__":
    unittest.main()
