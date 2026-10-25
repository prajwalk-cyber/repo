import unittest
import uuid
from starlette.testclient import TestClient
import app
import database

class TestPremiumFeaturesAndMetaMask(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app.app)

    def test_web3_config_endpoint(self):
        res = self.client.get("/api/web3/config")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data.get("status"), "ok")
        self.assertIn("token_contract_address", data)
        self.assertIn("treasury_address", data)
        self.assertEqual(data.get("chain_id_dec"), 11155111)

    def test_premium_registration_and_login_flow(self):
        username = f"vip_{uuid.uuid4().hex[:8]}"
        password = "strongpassword123"

        # 1. Test username availability check
        res_check = self.client.get(f"/api/premium/check_username?username={username}")
        self.assertEqual(res_check.status_code, 200)
        self.assertTrue(res_check.json().get("available"))

        # 2. Registration without payment must be blocked (HTTP 402)
        unpaid_payload = {
            "username": username,
            "password": password,
            "animal_name": "VIP Leopard",
            "avatar": "https://api.dicebear.com/7.x/bottts/svg?seed=VIPLeopard"
        }
        res_unpaid = self.client.post("/api/premium/register", json=unpaid_payload)
        self.assertEqual(res_unpaid.status_code, 402)

        # 3. Register a new premium account with valid payment proof (tx_hash)
        test_tx = "0x9999" + uuid.uuid4().hex + uuid.uuid4().hex[:28]
        reg_payload = {
            "username": username,
            "password": password,
            "animal_name": "VIP Leopard",
            "avatar": "https://api.dicebear.com/7.x/bottts/svg?seed=VIPLeopard",
            "feature_id": 4,
            "tx_hash": test_tx,
            "wallet_address": "0x1111111111111111111111111111111111111111"
        }
        res_reg = self.client.post("/api/premium/register", json=reg_payload)
        self.assertEqual(res_reg.status_code, 200)
        reg_data = res_reg.json()
        self.assertEqual(reg_data.get("status"), "ok")
        self.assertIn("token", reg_data)
        vip_token = reg_data["token"]

        # 4. Check replay protection: cannot reuse the same tx_hash
        reuse_payload = {
            "username": f"vip_{uuid.uuid4().hex[:8]}",
            "password": password,
            "feature_id": 4,
            "tx_hash": test_tx
        }
        res_reuse = self.client.post("/api/premium/register", json=reuse_payload)
        self.assertEqual(res_reuse.status_code, 400)
        self.assertIn("already been used", res_reuse.json().get("message", ""))

        # 5. Check /api/premium/me with token cookie
        self.client.cookies.set("vip_session_token", vip_token)
        res_me = self.client.get("/api/premium/me")
        self.assertEqual(res_me.status_code, 200)
        me_data = res_me.json()
        self.assertTrue(me_data.get("is_vip"))
        self.assertEqual(me_data["account"]["username"], username)
        self.assertEqual(me_data["account"]["reserved_handle"], username)
        self.assertEqual(me_data["account"]["reserved_animal_name"], "VIP Leopard")

        # Simulate login from another IP / network
        client2 = TestClient(app.app)
        login_payload = {
            "username": username,
            "password": password
        }
        res_login = client2.post("/api/premium/login", json=login_payload)
        self.assertEqual(res_login.status_code, 200)
        login_data = res_login.json()
        self.assertEqual(login_data.get("status"), "ok")
        new_vip_token = login_data["token"]

        # Verify identity persists with new token on second client
        client2.cookies.set("vip_session_token", new_vip_token)
        res_me2 = client2.get("/api/premium/me")
        self.assertEqual(res_me2.status_code, 200)
        self.assertTrue(res_me2.json().get("is_vip"))
        self.assertEqual(res_me2.json()["account"]["reserved_handle"], username)
        self.assertEqual(res_me2.json()["account"]["reserved_animal_name"], "VIP Leopard")

        # Logout
        res_logout = client2.post("/api/premium/logout")
        self.assertEqual(res_logout.status_code, 200)
        self.assertEqual(res_logout.json().get("status"), "ok")

        # Verify token is now invalid
        client2.cookies.set("vip_session_token", new_vip_token)
        res_me_invalid = client2.get("/api/premium/me")
        self.assertEqual(res_me_invalid.status_code, 200)
        self.assertFalse(res_me_invalid.json().get("is_vip", False))

if __name__ == "__main__":
    unittest.main()
