import unittest
from unittest.mock import patch, Mock
from flask import Flask
from store_venmo_live import live
import store_venmo_checkout as checkout

class PublicCheckoutTests(unittest.TestCase):
    def setUp(self):
        app=Flask(__name__)
        app.secret_key="test"
        app.register_blueprint(live)
        self.client=app.test_client()
        with self.client.session_transaction() as s:
            s["store_venmo_buyer"]="buyer"
        self.headers={"X-Store-CSRF":"buyer"}
        self.payload={"checkout_id":"a"*32,"displayed_total":"1.00"}

    def test_create_requires_session(self):
        with patch.object(checkout,"get_db") as db:
            result=self.client.post("/api/store/venmo/create",json=self.payload)
            self.assertEqual(result.status_code,403)
            db.assert_not_called()

    def test_disabled_create_does_not_call_paypal(self):
        with patch.object(checkout,"get_db",return_value=Mock()), patch.object(checkout,"enabled",return_value=False), patch.object(checkout,"api") as api:
            result=self.client.post("/api/store/venmo/create",json=self.payload,headers=self.headers)
            self.assertEqual(result.status_code,503)
            api.assert_not_called()

    def test_changed_amount_does_not_create_order(self):
        with patch.object(checkout,"get_db",return_value=Mock()), patch.object(checkout,"enabled",return_value=True), patch.object(checkout,"schema"), patch.object(checkout,"quote_cart",return_value={"totals":{"total":"2.00"}}), patch.object(checkout,"api") as api:
            result=self.client.post("/api/store/venmo/create",json=self.payload,headers=self.headers)
            self.assertEqual(result.status_code,409)
            api.assert_not_called()

    def test_unknown_capture_does_not_call_paypal(self):
        db=Mock()
        db.execute.return_value.fetchone.return_value=None
        with patch.object(checkout,"get_db",return_value=db),patch.object(checkout,"schema"),patch.object(checkout,"api") as api:
            result=self.client.post("/api/store/venmo/capture",json={"orderId":"ORDER123"},headers=self.headers)
            self.assertEqual(result.status_code,404)
            api.assert_not_called()

    def test_disabled_approved_capture_does_not_charge(self):
        db=Mock()
        db.execute.return_value.fetchone.return_value={"capture_request_id":"request"}
        with patch.object(checkout,"get_db",return_value=db),patch.object(checkout,"schema"),patch.object(checkout,"enabled",return_value=False),patch.object(checkout,"token",return_value="test"),patch.object(checkout,"api",return_value={"status":"APPROVED"}) as api:
            result=self.client.post("/api/store/venmo/capture",json={"orderId":"ORDER123"},headers=self.headers)
            self.assertEqual(result.status_code,409)
            api.assert_called_once_with("/v2/checkout/orders/ORDER123",token="test")

    def test_closed_shop_before_capture_does_not_charge(self):
        db=Mock()
        db.execute.return_value.fetchone.return_value={"capture_request_id":"request","quote_json":"{\"items\":[{\"id\":1}]}"}
        with patch.object(checkout,"get_db",return_value=db),patch.object(checkout,"schema"),patch.object(checkout,"enabled",return_value=True),patch.object(checkout,"token",return_value="test"),patch.object(checkout,"verify_shop_items",side_effect=checkout.CheckoutError("Shop closed")),patch.object(checkout,"api",return_value={"status":"APPROVED"}) as api:
            result=self.client.post("/api/store/venmo/capture",json={"orderId":"ORDER123"},headers=self.headers)
            self.assertEqual(result.status_code,409)
            api.assert_called_once_with("/v2/checkout/orders/ORDER123",token="test")

if __name__=="__main__":
    unittest.main()
