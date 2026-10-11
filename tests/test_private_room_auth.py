import asyncio
import httpx
import websockets
import json
import sys

BASE_URL = "http://127.0.0.1:8000"
INTERNAL_URL = "http://127.0.0.1:8001"
WS_URL = "ws://127.0.0.1:8000/ws"

def make_client(base_url=BASE_URL):
    return httpx.AsyncClient(base_url=base_url, timeout=30.0)

async def test_all():
    print("==================================================")
    print("Starting AnonChat Private-Room Security Test Suite")
    print("==================================================")
    
    # -----------------------------------------------------------------
    # Test 1: Identity Rotation on Refresh
    # -----------------------------------------------------------------
    print("\n[Test 1] Testing Identity Rotation on Refresh...")
    async with make_client(BASE_URL) as client:
        r1 = await client.get("/")
        assert r1.status_code == 200
        cookies1 = r1.cookies
        auth_token_1 = cookies1.get("anon_auth_token")
        sess_1 = cookies1.get("session_id")
        assert auth_token_1, "anon_auth_token cookie missing from initial response!"
        assert sess_1, "session_id missing from initial response!"

        # Simulate refresh: Client sends the persistent anon_auth_token but NO session_id
        r2 = await client.get("/", cookies={"anon_auth_token": auth_token_1})
        assert r2.status_code == 200
        cookies2 = r2.cookies
        auth_token_2 = cookies2.get("anon_auth_token") or auth_token_1
        sess_2 = cookies2.get("session_id")
        assert sess_2 != sess_1, f"session_id did not rotate on refresh! ({sess_1} == {sess_2})"
        assert auth_token_2 == auth_token_1, "Persistent anon_auth_token was unexpectedly changed!"
        print("  ✓ Identity rotated (new session_id generated)")
        print("  ✓ High-entropy anon_auth_token persisted across refresh")

    # -----------------------------------------------------------------
    # Test 2: User A Creates a Private Room & Posts Message
    # -----------------------------------------------------------------
    print("\n[Test 2] User A creates private room and posts message...")
    async with make_client(BASE_URL) as client_a:
        r_init = await client_a.get("/")
        token_a = client_a.cookies.get("anon_auth_token")
        sess_a = client_a.cookies.get("session_id")

        # Create private group via public API
        create_resp = await client_a.post("/api/rooms/create", json={
            "name": "Secret Group A",
            "type": "private",
            "college": "mtisep"
        })
        assert create_resp.status_code == 200, f"Failed to create room: {create_resp.text}"
        room_data = create_resp.json()
        assert room_data.get("status") in ("ok", "success")
        private_room_id = room_data["room"].get("room_id") or room_data["room"].get("id")
        print(f"  ✓ Private room created: {private_room_id}")

        # Post a message via internal_ws_post (simulating gateway forwarding on behalf of User A)
        async with make_client(INTERNAL_URL) as int_client:
            post_resp = await int_client.post("/internal/ws_post", json={
                "room_id": private_room_id,
                "session_id": sess_a,
                "text": "Hello secret room members only!",
                "device_token": token_a
            })
            assert post_resp.status_code == 200, f"Post message failed: {post_resp.text}"
            print("  ✓ Message posted to private room by authorized device token")

        # Fetch messages as User A via public API
        msgs_resp = await client_a.get(f"/api/messages?room_id={private_room_id}")
        assert msgs_resp.status_code == 200, f"Creator failed to get messages: {msgs_resp.status_code}"
        msgs = msgs_resp.json()
        assert len(msgs.get("messages", [])) > 0, "Expected at least 1 message in private room"
        print("  ✓ Creator successfully fetched message history (200 OK)")

    # -----------------------------------------------------------------
    # Test 3: User A Refreshes Browser & Re-accesses Private Room
    # -----------------------------------------------------------------
    print("\n[Test 3] User A refreshes browser and accesses private room...")
    async with make_client(BASE_URL) as client_a_refreshed:
        # Simulate browser reload: only persistent cookies are sent, new session created
        client_a_refreshed.cookies.set("anon_auth_token", token_a)
        r_reload = await client_a_refreshed.get("/")
        new_sess_a = client_a_refreshed.cookies.get("session_id")
        assert new_sess_a != sess_a

        # Fetch rooms list: must contain private_room_id without passing ?rooms=
        rooms_resp = await client_a_refreshed.get("/api/rooms")
        assert rooms_resp.status_code == 200
        rooms_payload = rooms_resp.json()
        rooms = rooms_payload.get("rooms", rooms_payload) if isinstance(rooms_payload, dict) else rooms_payload
        room_ids = [r.get("room_id") or r.get("id") for r in rooms]
        assert private_room_id in room_ids, f"Private room not found in authorized rooms: {room_ids}"
        print(f"  ✓ Private room {private_room_id} automatically discovered via persistent token without client query param")

        # Fetch message history
        msgs_reload_resp = await client_a_refreshed.get(f"/api/messages?room_id={private_room_id}")
        assert msgs_reload_resp.status_code == 200, f"Reloaded user failed to get messages: {msgs_reload_resp.status_code}"
        print("  ✓ Creator successfully fetched messages after full session refresh (200 OK)")

    # -----------------------------------------------------------------
    # Test 4: Attacker B Attempts to Access Private Room (Negative Tests)
    # -----------------------------------------------------------------
    print("\n[Test 4] Attacker B tries to access User A's private room (Negative Tests)...")
    async with make_client(BASE_URL) as client_b, make_client(INTERNAL_URL) as int_client:
        r_init_b = await client_b.get("/")
        token_b = client_b.cookies.get("anon_auth_token")
        sess_b = client_b.cookies.get("session_id")
        assert token_b != token_a

        # 4a: Attacker supplies ?rooms=private_room_id to /api/rooms
        spoof_rooms_resp = await client_b.get(f"/api/rooms?rooms={private_room_id}")
        assert spoof_rooms_resp.status_code == 200
        b_payload = spoof_rooms_resp.json()
        b_list = b_payload.get("rooms", b_payload) if isinstance(b_payload, dict) else b_payload
        b_rooms = [r.get("room_id") or r.get("id") for r in b_list]
        assert private_room_id not in b_rooms, "VULNERABILITY DETECTED: Attacker was granted room via ?rooms= query param!"
        print("  ✓ Attacker cannot enroll in private room via ?rooms= parameter")

        # 4b: Attacker calls /api/messages for private_room_id
        unauth_msg_resp = await client_b.get(f"/api/messages?room_id={private_room_id}")
        assert unauth_msg_resp.status_code == 403, f"Expected 403 Forbidden, got {unauth_msg_resp.status_code}: {unauth_msg_resp.text}"
        print("  ✓ Attacker rejected from /api/messages (403 Forbidden)")

        # 4c: Attacker calls /api/rooms/join for private_room_id
        unauth_join_resp = await client_b.post("/api/rooms/join", json={"room_id": private_room_id})
        assert unauth_join_resp.status_code == 403, f"Expected 403 Forbidden for /api/rooms/join, got {unauth_join_resp.status_code}"
        print("  ✓ Attacker rejected from /api/rooms/join (403 Forbidden)")

        # 4d: Attacker tries calling internal endpoint through Go Gateway (Defense in Depth)
        gw_int_resp = await client_b.post("/internal/ws_post", json={
            "room_id": private_room_id,
            "session_id": sess_b,
            "text": "Intrusion attempt via gateway!",
            "device_token": token_b
        })
        assert gw_int_resp.status_code == 403, "Go Gateway allowed external call to /internal/*!"
        print("  ✓ External access to /internal routes blocked by Go Gateway (403 Forbidden)")

        # 4e: Attacker attempts to post to private_room_id via internal backend with unauthorized token
        unauth_post_resp = await int_client.post("/internal/ws_post", json={
            "room_id": private_room_id,
            "session_id": sess_b,
            "text": "Attacker intrusion attempt!",
            "device_token": token_b
        })
        assert unauth_post_resp.status_code == 403, f"Expected 403 Forbidden for unauthorized post, got {unauth_post_resp.status_code}"
        print("  ✓ Attacker rejected from posting messages by backend auth check (403 Forbidden)")

        # 4f: Verify internal verification endpoint
        verify_resp = await int_client.post("/internal/ws_verify_room_auth", json={
            "room_id": private_room_id,
            "device_token": token_b
        })
        assert verify_resp.status_code == 200
        assert verify_resp.json().get("authorized") is False, "Attacker was incorrectly verified as authorized!"
        print("  ✓ /internal/ws_verify_room_auth returns authorized: false for attacker")

    # -----------------------------------------------------------------
    # Test 5: WebSocket Subscription Enforcement (Negative & Positive)
    # -----------------------------------------------------------------
    print("\n[Test 5] WebSocket Subscription & Authorization Enforcement...")
    
    # 5a: Attacker B tries to join private room via WebSocket
    headers_b = {"Cookie": f"anon_auth_token={token_b}; session_id={sess_b}"}
    async with websockets.connect(WS_URL, additional_headers=headers_b) as ws_b:
        await asyncio.sleep(0.1)
        # Try joining private room
        await ws_b.send(json.dumps({"action": "join_room", "room": private_room_id}))
        
        # Wait for response
        got_error = False
        for _ in range(5):
            msg_raw = await asyncio.wait_for(ws_b.recv(), timeout=2.0)
            msg_data = json.loads(msg_raw)
            if msg_data.get("type") == "error" and "Not authorized" in msg_data.get("message", ""):
                got_error = True
                break
        assert got_error, "Attacker B did not receive error when joining unauthorized private room via WebSocket!"
        print("  ✓ Attacker WebSocket join_room rejected with error: Not authorized")

    # 5b: Authorized User A connects to WebSocket and joins private room
    headers_a = {"Cookie": f"anon_auth_token={token_a}; session_id={sess_a}"}
    async with websockets.connect(WS_URL, additional_headers=headers_a) as ws_a:
        await asyncio.sleep(0.1)
        await ws_a.send(json.dumps({"action": "join_room", "room": private_room_id}))
        # User A should NOT get "Not authorized" error
        got_error = False
        try:
            while True:
                msg_raw = await asyncio.wait_for(ws_a.recv(), timeout=0.5)
                msg_data = json.loads(msg_raw)
                if msg_data.get("type") == "error" and "Not authorized" in msg_data.get("message", ""):
                    got_error = True
        except asyncio.TimeoutError:
            pass
        assert not got_error, "Legitimate User A was unexpectedly rejected from private room WebSocket!"
        print("  ✓ Authorized User A successfully joined private room via WebSocket")

    # -----------------------------------------------------------------
    # Test 6: Direct Message (DM) Authorization Flow
    # -----------------------------------------------------------------
    print("\n[Test 6] 1-on-1 Private DM Authorization & Refresh Flow...")
    async with make_client(BASE_URL) as client_user1, make_client(BASE_URL) as client_user2, make_client(BASE_URL) as client_attacker, make_client(INTERNAL_URL) as int_client:
        await client_user1.get("/")
        await client_user2.get("/")
        await client_attacker.get("/")

        t1 = client_user1.cookies.get("anon_auth_token")
        s1 = client_user1.cookies.get("session_id")
        t2 = client_user2.cookies.get("anon_auth_token")
        s2 = client_user2.cookies.get("session_id")
        t_att = client_attacker.cookies.get("anon_auth_token")

        # Get public profiles
        ws_conn1 = await int_client.post("/internal/ws_connect", json={"session_id": s1, "device_token": t1})
        p1 = ws_conn1.json()["public_id"]

        ws_conn2 = await int_client.post("/internal/ws_connect", json={"session_id": s2, "device_token": t2})
        p2 = ws_conn2.json()["public_id"]

        # User 1 sends DM request to User 2
        req_resp = await int_client.post("/internal/ws_private", json={
            "action": "request_private_chat",
            "session_id": s1,
            "public_id": p1,
            "target_public_id": p2,
            "device_token": t1
        })
        assert req_resp.status_code == 200, f"DM request failed: {req_resp.text}"
        req_data = req_resp.json()
        assert req_data.get("status") in ("ok", "success")
        invite_id = req_data.get("invite_id") or req_data.get("private_event", {}).get("invite_id")
        assert invite_id, f"invite_id not found in response: {req_data}"

        # User 2 accepts DM request
        accept_resp = await int_client.post("/internal/ws_private", json={
            "action": "respond_private_chat",
            "session_id": s2,
            "public_id": p2,
            "invite_id": invite_id,
            "accepted": True,
            "device_token": t2
        })
        assert accept_resp.status_code == 200, f"DM accept failed: {accept_resp.text}"
        accept_data = accept_resp.json()
        assert accept_data.get("status") in ("ok", "success")
        dm_room_id = accept_data.get("room_id")
        assert dm_room_id.startswith("dm_"), f"Unexpected DM room id format: {dm_room_id}"
        print(f"  ✓ DM room established: {dm_room_id}")

        # Both User 1 and User 2 post and fetch messages
        p_resp = await int_client.post("/internal/ws_post", json={
            "room_id": dm_room_id,
            "session_id": s1,
            "text": "Private message between user 1 and user 2",
            "device_token": t1
        })
        assert p_resp.status_code == 200

        m1 = await client_user1.get(f"/api/messages?room_id={dm_room_id}")
        assert m1.status_code == 200
        m2 = await client_user2.get(f"/api/messages?room_id={dm_room_id}")
        assert m2.status_code == 200
        print("  ✓ Both participants can access DM message history")

        # Both users simulate browser refresh (new session, keep anon_auth_token)
        async with make_client(BASE_URL) as c1_ref, make_client(BASE_URL) as c2_ref:
            c1_ref.cookies.set("anon_auth_token", t1)
            c2_ref.cookies.set("anon_auth_token", t2)
            await c1_ref.get("/")
            await c2_ref.get("/")

            dm_check1 = await c1_ref.get(f"/api/messages?room_id={dm_room_id}")
            assert dm_check1.status_code == 200, f"User 1 lost DM access after refresh: {dm_check1.status_code}"

            dm_check2 = await c2_ref.get(f"/api/messages?room_id={dm_room_id}")
            assert dm_check2.status_code == 200, f"User 2 lost DM access after refresh: {dm_check2.status_code}"
            print("  ✓ Both participants retain access to DM after full refresh")

        # Attacker tries to access DM room
        att_dm_resp = await client_attacker.get(f"/api/messages?room_id={dm_room_id}")
        assert att_dm_resp.status_code == 403, f"Attacker should receive 403 for DM room, got {att_dm_resp.status_code}"
        print("  ✓ Attacker blocked from accessing private DM (403 Forbidden)")

    # -----------------------------------------------------------------
    # Test 7: Public Rooms Functionality Unchanged
    # -----------------------------------------------------------------
    print("\n[Test 7] Verifying Public Rooms remain open and accessible...")
    async with make_client(BASE_URL) as pub_client:
        for pub_room in ["main", "cse", "ece", "mech", "civil", "faculty", "hostel"]:
            resp = await pub_client.get(f"/api/messages?room_id={pub_room}")
            assert resp.status_code == 200, f"Public room {pub_room} returned status {resp.status_code}"
        print("  ✓ All public boards ('main', 'cse', etc.) remain freely accessible (200 OK)")

    print("\n==================================================")
    print("ALL SECURITY TESTS PASSED SUCCESSFULLY! (7/7)")
    print("==================================================")

if __name__ == "__main__":
    asyncio.run(test_all())
