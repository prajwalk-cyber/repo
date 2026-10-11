package main

import (
	"bytes"
	"compress/gzip"
	"context"
	"encoding/json"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"os/signal"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/gorilla/websocket"
)

func isAllowedOrigin(r *http.Request) bool {
	origin := r.Header.Get("Origin")
	if origin == "" {
		return true
	}
	origLower := strings.ToLower(strings.TrimSpace(origin))
	if origLower == "file://" || strings.HasPrefix(origLower, "file:") ||
		strings.HasPrefix(origLower, "capacitor:") || strings.HasPrefix(origLower, "ionic:") ||
		strings.HasPrefix(origLower, "android-app:") {
		return true
	}

	u, err := url.Parse(origLower)
	if err != nil {
		return false
	}
	h := u.Hostname()
	if h == "" {
		return true
	}

	// 1. Same-host check
	reqHost := strings.ToLower(r.Host)
	if strings.Contains(reqHost, ":") {
		reqHost, _, _ = net.SplitHostPort(reqHost)
	}
	if h == reqHost {
		return true
	}

	// 2. Local loopback / development
	if h == "localhost" || h == "127.0.0.1" || h == "::1" {
		return true
	}

	// 3. Approved domain suffixes
	allowedSuffixes := []string{
		"afterclass.bond",
		"trycloudflare.com",
		"pages.dev",
		"cloudflarepages.com",
	}
	for _, sfx := range allowedSuffixes {
		if h == sfx || strings.HasSuffix(h, "."+sfx) {
			return true
		}
	}

	return false
}

var (
	publicHost     = getEnv("HOST", "127.0.0.1")
	publicPort     = getEnv("PORT", "8000")
	backendURLStr  = getEnv("BACKEND_URL", "http://127.0.0.1:8001")
	baseDir        = getEnv("BASE_DIR", ".")
	backendURL     *url.URL
	reverseProxy   *httputil.ReverseProxy
	upgrader       = websocket.Upgrader{
		ReadBufferSize:  2048,
		WriteBufferSize: 2048,
		CheckOrigin: func(r *http.Request) bool {
			return isAllowedOrigin(r)
		},
	}
	httpClient = &http.Client{
		Timeout: 5 * time.Second,
		Transport: &http.Transport{
			MaxIdleConns:        1000,
			MaxIdleConnsPerHost: 500,
			IdleConnTimeout:     90 * time.Second,
		},
	}
)

func getEnv(key, def string) string {
	if val := os.Getenv(key); val != "" {
		return val
	}
	return def
}

var clientSeq uint64

// Client represents a connected WebSocket user.
type Client struct {
	hub        *Hub
	conn       *websocket.Conn
	send       chan []byte
	ip         string
	sessionID  string
	publicID   string
	anonName   string
	anonAvatar      string
	isHost          bool
	isVIP           bool
	roomID          string
	collegeID       string
	userAgent       string
	deviceToken     string
	authRoomsMu     sync.RWMutex
	authorizedRooms map[string]bool
	shardIdx        int
	closed          int32
	lastPostMu      sync.Mutex
	lastPost        time.Time
	postCount       int
}

func (c *Client) isRoomAuthorized(roomID string) bool {
	if roomID == "" || roomID == "main" || publicRooms[roomID] {
		return true
	}
	c.authRoomsMu.RLock()
	defer c.authRoomsMu.RUnlock()
	if c.authorizedRooms == nil {
		return false
	}
	return c.authorizedRooms[roomID]
}

func (c *Client) addAuthorizedRoom(roomID string) {
	if roomID == "" || roomID == "main" || publicRooms[roomID] {
		return
	}
	c.authRoomsMu.Lock()
	defer c.authRoomsMu.Unlock()
	if c.authorizedRooms == nil {
		c.authorizedRooms = make(map[string]bool)
	}
	c.authorizedRooms[roomID] = true
}

func (c *Client) verifyRoomWithBackend(roomID string) bool {
	if roomID == "" || roomID == "main" || publicRooms[roomID] {
		return true
	}
	reqBody, _ := json.Marshal(map[string]interface{}{
		"room_id":      roomID,
		"device_token": c.deviceToken,
		"public_id":    c.publicID,
		"is_host":      c.isHost,
	})
	resp, err := httpClient.Post(backendURLStr+"/internal/ws_verify_room_auth", "application/json", bytes.NewReader(reqBody))
	if err != nil || resp.StatusCode != http.StatusOK {
		if resp != nil {
			resp.Body.Close()
		}
		return false
	}
	defer resp.Body.Close()
	var res map[string]interface{}
	if err := json.NewDecoder(resp.Body).Decode(&res); err != nil {
		return false
	}
	auth, _ := res["authorized"].(bool)
	return auth
}

func (c *Client) safeSend(data []byte) {
	if atomic.LoadInt32(&c.closed) != 0 {
		return
	}
	defer func() {
		recover()
	}()
	select {
	case c.send <- data:
	default:
	}
}

func (c *Client) close() {
	if atomic.CompareAndSwapInt32(&c.closed, 0, 1) {
		c.conn.Close()
	}
}

// Hub manages connections across sharded pools to prevent lock contention across 12 CPU threads.
const numShards = 32

type Shard struct {
	sync.RWMutex
	clients map[*Client]bool
}

type Hub struct {
	shards          [numShards]*Shard
	totalClients    int64
	broadcastChan   chan *BroadcastEvent
	workerCount     int
	lastCountNotify int64
}

var publicRooms = map[string]bool{
	"":        true,
	"main":    true,
	"cse":     true,
	"ece":     true,
	"mech":    true,
	"civil":   true,
	"faculty": true,
	"hostel":  true,
}

type BroadcastEvent struct {
	Data       []byte
	RoomID     string
	IsHostOnly bool
	PublicData []byte
	CollegeID  string
	MemberPIDs []string
}

func NewHub(workers int) *Hub {
	h := &Hub{
		broadcastChan: make(chan *BroadcastEvent, 4096),
		workerCount:   workers,
	}
	for i := 0; i < numShards; i++ {
		h.shards[i] = &Shard{
			clients: make(map[*Client]bool),
		}
	}
	// Start broadcast workers across CPU threads
	for i := 0; i < workers; i++ {
		go h.broadcastWorker()
	}
	return h
}

func (h *Hub) Register(c *Client) {
	// 1. Purge & close any stale connection with same sessionID, publicID, or same IP+UserAgent with old identity
	for i := 0; i < numShards; i++ {
		s := h.shards[i]
		s.Lock()
		for oldClient := range s.clients {
			if oldClient == c {
				continue
			}
			isSameSession := c.sessionID != "" && oldClient.sessionID == c.sessionID
			isSamePublicID := c.publicID != "" && oldClient.publicID == c.publicID

			if isSameSession || isSamePublicID {
				delete(s.clients, oldClient)
				atomic.AddInt64(&h.totalClients, -1)
				go oldClient.close()
			}
		}
		s.Unlock()
	}

	// 2. Register current client
	s := h.shards[c.shardIdx]
	s.Lock()
	s.clients[c] = true
	s.Unlock()
	atomic.AddInt64(&h.totalClients, 1)
	h.triggerOnlineCount()
}

func (h *Hub) Unregister(c *Client) {
	s := h.shards[c.shardIdx]
	s.Lock()
	if _, ok := s.clients[c]; ok {
		delete(s.clients, c)
		s.Unlock()
		atomic.AddInt64(&h.totalClients, -1)
		c.close()
		h.triggerOnlineCount()

		// Asynchronously notify Python backend of session disconnection
		go func(sessID, pubID, clientIP string) {
			if sessID != "" || pubID != "" {
				body, _ := json.Marshal(map[string]string{
					"session_id": sessID,
					"public_id":  pubID,
					"ip":         clientIP,
				})
				resp, err := httpClient.Post(backendURLStr+"/internal/ws_disconnect", "application/json", bytes.NewReader(body))
				if err == nil && resp != nil {
					resp.Body.Close()
				}
			}
		}(c.sessionID, c.publicID, c.ip)
	} else {
		s.Unlock()
	}
}

func (h *Hub) KickIP(ip string) int {
	kicked := 0
	bannedMsg, _ := json.Marshal(map[string]interface{}{
		"type":    "error",
		"message": "You have been blocked by the host.",
	})
	for i := 0; i < numShards; i++ {
		s := h.shards[i]
		s.RLock()
		for c := range s.clients {
			if c.ip == ip {
				c.safeSend(bannedMsg)
				target := c
				go func(cl *Client) {
					time.Sleep(100 * time.Millisecond)
					cl.close()
				}(target)
				kicked++
			}
		}
		s.RUnlock()
	}
	return kicked
}

func (h *Hub) KickPublicID(publicID string) int {
	kicked := 0
	bannedMsg, _ := json.Marshal(map[string]interface{}{
		"type":    "error",
		"message": "You have been blocked by the host.",
	})
	for i := 0; i < numShards; i++ {
		s := h.shards[i]
		s.RLock()
		for c := range s.clients {
			if c.publicID == publicID {
				c.safeSend(bannedMsg)
				target := c
				go func(cl *Client) {
					time.Sleep(100 * time.Millisecond)
					cl.close()
				}(target)
				kicked++
			}
		}
		s.RUnlock()
	}
	return kicked
}

func (h *Hub) SendToUser(publicID string, data []byte) bool {
	sent := false
	for i := 0; i < numShards; i++ {
		s := h.shards[i]
		s.RLock()
		for c := range s.clients {
			if c.publicID == publicID {
				c.safeSend(data)
				sent = true
			}
		}
		s.RUnlock()
	}
	return sent
}

func (h *Hub) GetOnlineUsers(collegeID string, isHost bool) []map[string]interface{} {
	seen := make(map[string]map[string]interface{})
	for i := 0; i < numShards; i++ {
		s := h.shards[i]
		s.RLock()
		for c := range s.clients {
			if atomic.LoadInt32(&c.closed) != 0 {
				continue
			}
			if c.publicID != "" {
				if isHost || collegeID == "" || c.collegeID == collegeID {
					if _, exists := seen[c.publicID]; !exists {
						u := map[string]interface{}{
							"public_id":   c.publicID,
							"session_id":  c.sessionID,
							"anon_name":   c.anonName,
							"anon_avatar": c.anonAvatar,
							"college_id":  c.collegeID,
							"room_id":     c.roomID,
							"is_vip":      c.isVIP,
							"ip":          c.ip,
						}
						seen[c.publicID] = u
					}
				}
			}
		}
		s.RUnlock()
	}
	res := make([]map[string]interface{}, 0, len(seen))
	for _, u := range seen {
		res = append(res, u)
	}
	return res
}

func (h *Hub) triggerOnlineCount() {
	now := time.Now().Unix()
	if now-atomic.LoadInt64(&h.lastCountNotify) < 1 {
		return
	}
	atomic.StoreInt64(&h.lastCountNotify, now)

	collegeCounts := make(map[string]int)
	for i := 0; i < numShards; i++ {
		s := h.shards[i]
		s.RLock()
		for c := range s.clients {
			if atomic.LoadInt32(&c.closed) != 0 {
				continue
			}
			cid := c.collegeID
			if cid == "" {
				cid = "mtisep"
			}
			collegeCounts[cid]++
		}
		s.RUnlock()
	}

	for cid, cnt := range collegeCounts {
		users := h.GetOnlineUsers(cid, false)
		msg, _ := json.Marshal(map[string]interface{}{
			"type":       "online_count",
			"count":      cnt,
			"college_id": cid,
			"users":      users,
		})
		h.Broadcast(msg, "", false, nil, cid)
	}
}

func (h *Hub) Broadcast(data []byte, roomID string, isHostOnly bool, publicData []byte, collegeID string, memberPIDs ...[]string) {
	var pids []string
	if len(memberPIDs) > 0 {
		pids = memberPIDs[0]
	}
	h.broadcastChan <- &BroadcastEvent{
		Data:       data,
		RoomID:     roomID,
		IsHostOnly: isHostOnly,
		PublicData: publicData,
		CollegeID:  collegeID,
		MemberPIDs: pids,
	}
}

func (h *Hub) broadcastWorker() {
	for ev := range h.broadcastChan {
		isSystemBroadcast := bytes.Contains(ev.Data, []byte(`"system_broadcast"`))
		isPublic := isSystemBroadcast || ev.RoomID == "" || publicRooms[ev.RoomID]
		for i := 0; i < numShards; i++ {
			s := h.shards[i]
			s.RLock()
			for c := range s.clients {
				if ev.IsHostOnly && !c.isHost {
					continue
				}

				// System broadcasts reach all users globally
				if !isSystemBroadcast {
					// College isolation:
					if ev.CollegeID != "" && c.collegeID != "" && c.collegeID != ev.CollegeID {
						continue
					}

					// Room filtering:
					if !isPublic {
						if len(ev.MemberPIDs) > 0 {
							isMember := false
							for _, pid := range ev.MemberPIDs {
								if pid == c.publicID {
									isMember = true
									break
								}
							}
							if !isMember {
								continue
							}
						} else if !c.isRoomAuthorized(ev.RoomID) {
							continue
						}
						if c.roomID != ev.RoomID {
							continue
						}
					}
				}

				payload := ev.Data
				if !c.isHost && ev.PublicData != nil {
					payload = ev.PublicData
				}

				c.safeSend(payload)
			}
			s.RUnlock()
		}
	}
}

var hub *Hub

// Read pump: reads incoming frames from client
func (c *Client) readPump() {
	defer func() {
		c.hub.Unregister(c)
	}()

	c.conn.SetReadLimit(65536)
	c.conn.SetReadDeadline(time.Now().Add(35 * time.Second))
	c.conn.SetPongHandler(func(string) error {
		c.conn.SetReadDeadline(time.Now().Add(35 * time.Second))
		return nil
	})

	for {
		_, message, err := c.conn.ReadMessage()
		if err != nil {
			break
		}

		var payload map[string]interface{}
		if err := json.Unmarshal(message, &payload); err != nil {
			continue
		}

		action, _ := payload["action"].(string)

		switch action {
		case "ping":
			resp, _ := json.Marshal(map[string]interface{}{
				"type": "pong",
				"time": payload["time"],
			})
			c.safeSend(resp)

		case "join_room":
			newRoom, _ := payload["room_id"].(string)
			if newRoom == "" {
				newRoom, _ = payload["room"].(string)
			}
			if newRoom != "" {
				if publicRooms[newRoom] || c.isRoomAuthorized(newRoom) {
					c.roomID = newRoom
				} else if c.verifyRoomWithBackend(newRoom) {
					c.addAuthorizedRoom(newRoom)
					c.roomID = newRoom
				} else {
					errBytes, _ := json.Marshal(map[string]interface{}{
						"type":    "error",
						"message": "Not authorized to join this private room",
					})
					c.safeSend(errBytes)
				}
			}

		case "typing":
			// Fast path in Go: broadcast typing to room in < 0.1ms without touching Python
			if publicRooms[c.roomID] || c.isRoomAuthorized(c.roomID) {
				typeMsg, _ := json.Marshal(map[string]interface{}{
					"type":        "typing",
					"animal_name": c.anonName,
					"room_id":     c.roomID,
					"college_id":  c.collegeID,
				})
				c.hub.Broadcast(typeMsg, c.roomID, false, nil, c.collegeID)
			}

		case "react":
			// Forward reaction to backend
			go c.forwardAction("ws_react", payload)

		case "request_private_chat", "respond_private_chat", "find_someone":
			go c.forwardAction("ws_private", payload)

		case "create_group", "create_premium_group", "join_group", "leave_room", "add_user_to_room", "delete_group":
			go c.forwardAction("ws_room", payload)

		case "admin_overview":
			go c.forwardAction("ws_overview", payload)

		default:
			// Normal chat message post with rate limit (max 3 messages/sec)
			now := time.Now()
			c.lastPostMu.Lock()
			if now.Sub(c.lastPost) < time.Second {
				c.postCount++
				if c.postCount > 3 {
					c.lastPostMu.Unlock()
					warn, _ := json.Marshal(map[string]interface{}{
						"type":    "error",
						"message": "You are sending messages too quickly. Please slow down.",
					})
					c.safeSend(warn)
					continue
				}
			} else {
				c.lastPost = now
				c.postCount = 1
			}
			c.lastPostMu.Unlock()

			go c.forwardPost(payload)
		}
	}
}

// Write pump: writes queued frames to client socket
func (c *Client) writePump() {
	ticker := time.NewTicker(15 * time.Second)
	defer func() {
		ticker.Stop()
		c.conn.Close()
	}()

	for {
		select {
		case message, ok := <-c.send:
			c.conn.SetWriteDeadline(time.Now().Add(5 * time.Second))
			if !ok {
				c.conn.WriteMessage(websocket.CloseMessage, []byte{})
				return
			}
			if err := c.conn.WriteMessage(websocket.TextMessage, message); err != nil {
				return
			}

		case <-ticker.C:
			c.conn.SetWriteDeadline(time.Now().Add(5 * time.Second))
			if err := c.conn.WriteMessage(websocket.PingMessage, nil); err != nil {
				return
			}
		}
	}
}

func (c *Client) forwardPost(payload map[string]interface{}) {
	reqBody, _ := json.Marshal(map[string]interface{}{
		"session_id":   c.sessionID,
		"public_id":    c.publicID,
		"device_token": c.deviceToken,
		"ip":           c.ip,
		"anon_name":    c.anonName,
		"avatar_url":   c.anonAvatar,
		"is_host":      c.isHost,
		"is_vip":       c.isVIP,
		"user_agent":   c.userAgent,
		"college_id":   c.collegeID,
		"payload":      payload,
	})

	resp, err := httpClient.Post(backendURLStr+"/internal/ws_post", "application/json", bytes.NewReader(reqBody))
	if err != nil || resp.StatusCode != http.StatusOK {
		if resp != nil {
			resp.Body.Close()
		}
		return
	}
	defer resp.Body.Close()

	var result map[string]interface{}
	if err := json.NewDecoder(resp.Body).Decode(&result); err != nil {
		return
	}

	// If backend returns the inserted message, broadcast it immediately!
	if msg, ok := result["message"].(map[string]interface{}); ok {
		roomID, _ := msg["room_id"].(string)
		if roomID == "" {
			roomID = "main"
		}

		// Prepare full host JSON and sanitized public JSON
		hostData, _ := json.Marshal(map[string]interface{}{
			"type":    "new_message",
			"message": msg,
		})

		pubMsg := make(map[string]interface{})
		for k, v := range msg {
			if k != "session_id" && k != "ip" && k != "hostname" && k != "mac" &&
				k != "user_agent" && k != "device_summary" && k != "real_name" &&
				k != "notes" && k != "is_banned" {
				pubMsg[k] = v
			}
		}
		pubData, _ := json.Marshal(map[string]interface{}{
			"type":    "new_message",
			"message": pubMsg,
		})

		var memberPIDs []string
		if rawPids, ok := result["member_pids"].([]interface{}); ok {
			for _, p := range rawPids {
				if ps, ok := p.(string); ok && ps != "" {
					memberPIDs = append(memberPIDs, ps)
				}
			}
		}

		msgCollege, _ := msg["college_id"].(string)
		if msgCollege == "" {
			msgCollege = c.collegeID
		}

		c.hub.Broadcast(hostData, roomID, false, pubData, msgCollege, memberPIDs)
	}
}

func (c *Client) forwardAction(endpoint string, payload map[string]interface{}) {
	reqBody, _ := json.Marshal(map[string]interface{}{
		"session_id":   c.sessionID,
		"public_id":    c.publicID,
		"device_token": c.deviceToken,
		"ip":           c.ip,
		"college_id":   c.collegeID,
		"anon_name":    c.anonName,
		"avatar_url":   c.anonAvatar,
		"is_host":      c.isHost,
		"payload":      payload,
	})

	resp, err := httpClient.Post(backendURLStr+"/internal/"+endpoint, "application/json", bytes.NewReader(reqBody))
	if err != nil {
		return
	}
	defer resp.Body.Close()

	var result map[string]interface{}
	if err := json.NewDecoder(resp.Body).Decode(&result); err != nil {
		return
	}

	// 1. Send self event to caller
	if selfEv, ok := result["self_event"].(map[string]interface{}); ok {
		if evType, _ := selfEv["type"].(string); evType == "room_joined" {
			if rObj, ok := selfEv["room"].(map[string]interface{}); ok {
				if rID, ok := rObj["room_id"].(string); ok && rID != "" {
					c.addAuthorizedRoom(rID)
				}
			}
		}
		sBytes, _ := json.Marshal(selfEv)
		c.safeSend(sBytes)
	}

	// 2. Send private event to target user
	if privTarget, ok := result["target_public_id"].(string); ok && privTarget != "" {
		if privData, ok := result["private_event"].(map[string]interface{}); ok {
			pBytes, _ := json.Marshal(privData)
			c.hub.SendToUser(privTarget, pBytes)
		}
	}

	// 3. Broadcast to room or members
	if bCast, ok := result["broadcast"].(map[string]interface{}); ok {
		bData, _ := json.Marshal(bCast)
		room, _ := result["room_id"].(string)
		bCollege, _ := result["college_id"].(string)
		if bCollege == "" {
			bCollege = c.collegeID
		}
		var memberPIDs []string
		if rawPids, ok := result["member_pids"].([]interface{}); ok {
			for _, p := range rawPids {
				if ps, ok := p.(string); ok && ps != "" {
					memberPIDs = append(memberPIDs, ps)
				}
			}
		}
		c.hub.Broadcast(bData, room, false, nil, bCollege, memberPIDs)
	}

	// 4. Host broadcast
	if hostEv, ok := result["host_broadcast"].(map[string]interface{}); ok {
		hData, _ := json.Marshal(hostEv)
		bCollege, _ := result["college_id"].(string)
		if bCollege == "" {
			bCollege = c.collegeID
		}
		c.hub.Broadcast(hData, "", true, nil, bCollege)
	}

	// 5. Global / College-wide broadcast to all users (for room_created / room_deleted)
	if allCast, ok := result["all_broadcast"].(map[string]interface{}); ok {
		aData, _ := json.Marshal(allCast)
		bCollege, _ := result["college_id"].(string)
		if bCollege == "" {
			bCollege = c.collegeID
		}
		c.hub.Broadcast(aData, "", false, nil, bCollege)
	}
}

// wsHandler handles WebSocket connections
func wsHandler(w http.ResponseWriter, r *http.Request) {
	clientIP := extractClientIP(r)

	// Session ID from query or cookie
	sessionID := r.URL.Query().Get("session_id")
	if sessionID == "" {
		if cookie, err := r.Cookie("session_id"); err == nil {
			sessionID = cookie.Value
		}
	}

	// College extraction from query, cookie, or Host header
	collegeID := r.URL.Query().Get("college")
	if collegeID == "" {
		if cookie, err := r.Cookie("campus_id"); err == nil {
			collegeID = cookie.Value
		}
	}
	if collegeID == "" {
		hostLower := strings.ToLower(r.Host)
		if strings.HasPrefix(hostLower, "jnnce.") {
			collegeID = "jnnce"
		} else if strings.HasPrefix(hostLower, "mtisep.") {
			collegeID = "mtisep"
		}
	}
	if collegeID != "jnnce" && collegeID != "mtisep" {
		collegeID = "mtisep"
	}

	// Extract public_id and wallet_address from query, cookie, or header
	publicID := r.URL.Query().Get("public_id")
	if publicID == "" {
		if cookie, err := r.Cookie("anon_pid"); err == nil {
			publicID = cookie.Value
		}
	}
	walletAddress := r.URL.Query().Get("wallet_address")
	if walletAddress == "" {
		if cookie, err := r.Cookie("anon_wallet"); err == nil {
			walletAddress = cookie.Value
		}
	}

	deviceToken := ""
	if cookie, err := r.Cookie("anon_auth_token"); err == nil {
		deviceToken = cookie.Value
	}
	if deviceToken == "" {
		deviceToken = r.Header.Get("X-Device-Token")
	}

	// Contact Python backend to resolve identity, bans, VIP status, and animal avatar
	authReq, _ := json.Marshal(map[string]interface{}{
		"ip":             clientIP,
		"session_id":     sessionID,
		"public_id":      publicID,
		"device_token":   deviceToken,
		"wallet_address": walletAddress,
		"user_agent":     r.UserAgent(),
		"college_id":     collegeID,
		"host":           r.Host,
		"headers":        flattenHeaders(r.Header),
		"cookies":        flattenCookies(r.Cookies()),
	})

	resp, err := httpClient.Post(backendURLStr+"/internal/ws_connect", "application/json", bytes.NewReader(authReq))
	if err != nil || resp.StatusCode != http.StatusOK {
		http.Error(w, "Backend connecting error", http.StatusServiceUnavailable)
		if resp != nil {
			resp.Body.Close()
		}
		return
	}
	defer resp.Body.Close()

	var authData map[string]interface{}
	if err := json.NewDecoder(resp.Body).Decode(&authData); err != nil {
		http.Error(w, "Invalid auth response", http.StatusInternalServerError)
		return
	}

	if status, _ := authData["status"].(string); status == "banned" {
		http.Error(w, "You are blocked by host", http.StatusForbidden)
		return
	}

	if cid, ok := authData["college_id"].(string); ok && cid != "" {
		collegeID = cid
	}

	conn, err := upgrader.Upgrade(w, r, nil)
	if err != nil {
		log.Printf("Upgrade error: %v", err)
		return
	}

	isHost, _ := authData["is_host"].(bool)
	isVIP, _ := authData["is_vip"].(bool)
	publicID, _ = authData["public_id"].(string)
	anonName, _ := authData["anon_name"].(string)
	avatarURL, _ := authData["avatar_url"].(string)
	if dt, ok := authData["device_token"].(string); ok && dt != "" {
		deviceToken = dt
	}
	authRoomsMap := make(map[string]bool)
	if rawRooms, ok := authData["authorized_rooms"].([]interface{}); ok {
		for _, rawR := range rawRooms {
			if rStr, ok := rawR.(string); ok && rStr != "" {
				authRoomsMap[rStr] = true
			}
		}
	}

	shardIdx := int(atomic.AddUint64(&clientSeq, 1) % numShards)

	client := &Client{
		hub:             hub,
		conn:            conn,
		send:            make(chan []byte, 128),
		ip:              clientIP,
		sessionID:       sessionID,
		publicID:        publicID,
		anonName:        anonName,
		anonAvatar:      avatarURL,
		isHost:          isHost,
		isVIP:           isVIP,
		roomID:          "main",
		collegeID:       collegeID,
		userAgent:       r.UserAgent(),
		deviceToken:     deviceToken,
		authorizedRooms: authRoomsMap,
		shardIdx:        shardIdx,
	}

	hub.Register(client)

	// Send assigned animal identity to client
	idMsg, _ := json.Marshal(authData["identity_event"])
	client.safeSend(idMsg)

	// Send current online count and live users list directly to this client immediately on connect
	onlineUsers := hub.GetOnlineUsers(collegeID, false)
	countMsg, _ := json.Marshal(map[string]interface{}{
		"type":       "online_count",
		"count":      len(onlineUsers),
		"college_id": collegeID,
		"users":      onlineUsers,
	})
	client.safeSend(countMsg)

	go client.writePump()
	go client.readPump()
}

func extractClientIP(r *http.Request) string {
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		host = r.RemoteAddr
	}
	// Only trust reverse proxy headers if the direct TCP connection is from local loopback (Cloudflare tunnel)
	if host == "127.0.0.1" || host == "::1" {
		if cfIP := r.Header.Get("CF-Connecting-IP"); cfIP != "" {
			return strings.TrimSpace(cfIP)
		}
		if xff := r.Header.Get("X-Forwarded-For"); xff != "" {
			parts := strings.Split(xff, ",")
			return strings.TrimSpace(parts[0])
		}
		if xrip := r.Header.Get("X-Real-IP"); xrip != "" {
			return strings.TrimSpace(xrip)
		}
	}
	return host
}

func flattenHeaders(h http.Header) map[string]string {
	res := make(map[string]string)
	for k, v := range h {
		if len(v) > 0 {
			res[strings.ToLower(k)] = v[0]
		}
	}
	return res
}

func flattenCookies(cookies []*http.Cookie) map[string]string {
	res := make(map[string]string)
	for _, c := range cookies {
		res[c.Name] = c.Value
	}
	return res
}

// Internal broadcast API endpoint
func internalBroadcastHandler(w http.ResponseWriter, r *http.Request) {
	// Only accept connections from direct localhost (never proxied through Cloudflare / reverse proxy)
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil || (host != "127.0.0.1" && host != "::1") {
		http.Error(w, "Forbidden: Internal API restricted to localhost", http.StatusForbidden)
		return
	}
	if r.Header.Get("CF-Ray") != "" || r.Header.Get("CF-Connecting-IP") != "" || r.Header.Get("X-Forwarded-For") != "" {
		http.Error(w, "Forbidden: Internal API restricted to localhost", http.StatusForbidden)
		return
	}

	if r.Method != http.MethodPost {
		http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
		return
	}

	body, err := io.ReadAll(r.Body)
	if err != nil {
		http.Error(w, "Failed to read body", http.StatusBadRequest)
		return
	}
	defer r.Body.Close()

	var payload map[string]interface{}
	if err := json.Unmarshal(body, &payload); err != nil {
		http.Error(w, "Invalid JSON", http.StatusBadRequest)
		return
	}

	// Action dispatch
	actionType, _ := payload["type"].(string)
	if actionType == "kick_ip" {
		ip, _ := payload["ip"].(string)
		kicked := hub.KickIP(ip)
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(map[string]interface{}{"status": "ok", "kicked": kicked})
		return
	}
	if actionType == "kick_public_id" {
		pid, _ := payload["public_id"].(string)
		kicked := hub.KickPublicID(pid)
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(map[string]interface{}{"status": "ok", "kicked": kicked})
		return
	}

	roomID, _ := payload["room_id"].(string)
	isHostOnly, _ := payload["is_host_only"].(bool)

	var memberPIDs []string
	if rawPids, ok := payload["member_pids"].([]interface{}); ok {
		for _, p := range rawPids {
			if ps, ok := p.(string); ok && ps != "" {
				memberPIDs = append(memberPIDs, ps)
			}
		}
	}

	var pubBytes []byte
	if pubPayload, ok := payload["public_message"].(map[string]interface{}); ok {
		msgType := actionType
		if msgType == "" {
			msgType = "new_message"
		}
		pubWrap := map[string]interface{}{
			"type":    msgType,
			"message": pubPayload,
		}
		pubBytes, _ = json.Marshal(pubWrap)
	}

	collegeID, _ := payload["college_id"].(string)
	hub.Broadcast(body, roomID, isHostOnly, pubBytes, collegeID, memberPIDs)

	w.Header().Set("Content-Type", "application/json")
	w.Write([]byte(`{"status":"ok"}`))
}

// Internal stats API endpoint
func internalStatsHandler(w http.ResponseWriter, r *http.Request) {
	// Only accept connections from direct localhost (never proxied through Cloudflare / reverse proxy)
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil || (host != "127.0.0.1" && host != "::1") {
		http.Error(w, "Forbidden: Internal API restricted to localhost", http.StatusForbidden)
		return
	}
	if r.Header.Get("CF-Ray") != "" || r.Header.Get("CF-Connecting-IP") != "" || r.Header.Get("X-Forwarded-For") != "" {
		http.Error(w, "Forbidden: Internal API restricted to localhost", http.StatusForbidden)
		return
	}

	var m runtime.MemStats
	runtime.ReadMemStats(&m)

	w.Header().Set("Content-Type", "application/json")
	json.NewEncoder(w).Encode(map[string]interface{}{
		"active_websockets": atomic.LoadInt64(&hub.totalClients),
		"cpu_threads":       runtime.NumCPU(),
		"goroutines":        runtime.NumGoroutine(),
		"alloc_mb":          m.Alloc / 1024 / 1024,
		"sys_mb":            m.Sys / 1024 / 1024,
		"gc_cycles":         m.NumGC,
	})
}

// Public API endpoint for online users
func onlineUsersHandler(w http.ResponseWriter, r *http.Request) {
	origin := r.Header.Get("Origin")
	if origin != "" {
		w.Header().Set("Access-Control-Allow-Origin", origin)
		w.Header().Set("Access-Control-Allow-Credentials", "true")
		w.Header().Set("Vary", "Origin")
	} else {
		w.Header().Set("Access-Control-Allow-Origin", "*")
	}

	if r.Method == http.MethodOptions {
		w.Header().Set("Access-Control-Allow-Methods", "GET, OPTIONS")
		w.Header().Set("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Requested-With")
		w.WriteHeader(http.StatusOK)
		return
	}

	collegeID := r.URL.Query().Get("college")
	if collegeID == "" {
		if cookie, err := r.Cookie("campus_id"); err == nil {
			collegeID = cookie.Value
		}
	}
	if collegeID == "" {
		hostLower := strings.ToLower(r.Host)
		if strings.HasPrefix(hostLower, "jnnce.") {
			collegeID = "jnnce"
		} else if strings.HasPrefix(hostLower, "mtisep.") {
			collegeID = "mtisep"
		}
	}

	isHost := false
	if authCookie, err := r.Cookie("host_token"); err == nil && authCookie.Value != "" {
		isHost = true
	}

	users := hub.GetOnlineUsers(collegeID, isHost)

	w.Header().Set("Content-Type", "application/json")
	json.NewEncoder(w).Encode(map[string]interface{}{
		"status": "ok",
		"users":  users,
	})
}

// Gzip compression middleware for static files
type gzipResponseWriter struct {
	io.Writer
	http.ResponseWriter
}

func (w gzipResponseWriter) Write(b []byte) (int, error) {
	return w.Writer.Write(b)
}

func gzipMiddleware(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !strings.Contains(r.Header.Get("Accept-Encoding"), "gzip") {
			next.ServeHTTP(w, r)
			return
		}
		// Skip compression for images and video
		path := r.URL.Path
		if strings.HasSuffix(path, ".jpg") || strings.HasSuffix(path, ".jpeg") ||
			strings.HasSuffix(path, ".png") || strings.HasSuffix(path, ".webp") ||
			strings.HasSuffix(path, ".gif") {
			next.ServeHTTP(w, r)
			return
		}

		w.Header().Set("Content-Encoding", "gzip")
		gz := gzip.NewWriter(w)
		defer gz.Close()
		next.ServeHTTP(gzipResponseWriter{Writer: gz, ResponseWriter: w}, r)
	})
}

// Neutered file system to prevent directory listing of static and upload directories
type neuteredFileSystem struct {
	fs http.FileSystem
}

func (nfs neuteredFileSystem) Open(path string) (http.File, error) {
	f, err := nfs.fs.Open(path)
	if err != nil {
		return nil, err
	}
	s, err := f.Stat()
	if err != nil {
		f.Close()
		return nil, err
	}
	if s.IsDir() {
		index := filepath.Join(path, "index.html")
		if _, err := nfs.fs.Open(index); err != nil {
			f.Close()
			return nil, os.ErrNotExist
		}
	}
	return f, nil
}

func main() {
	// Automatically engage all 12 CPU threads (4 P-cores + 4 E-cores)
	numCPU := runtime.NumCPU()
	runtime.GOMAXPROCS(numCPU)
	log.Printf("🚀 Starting AnonChat Go Master Accelerator on %d CPU threads", numCPU)

	var err error
	backendURL, err = url.Parse(backendURLStr)
	if err != nil {
		log.Fatalf("Invalid BACKEND_URL: %v", err)
	}

	hub = NewHub(numCPU)

	// Set up reverse proxy for all dynamic routes (/api/..., /, /admin, etc.)
	reverseProxy = httputil.NewSingleHostReverseProxy(backendURL)
	origDirector := reverseProxy.Director
	reverseProxy.Director = func(req *http.Request) {
		origDirector(req)
		req.Header.Set("X-Forwarded-Host", req.Host)
	}
	reverseProxy.ErrorHandler = func(w http.ResponseWriter, r *http.Request, e error) {
		log.Printf("ReverseProxy error: %v", e)
		if strings.HasPrefix(r.URL.Path, "/api/") {
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusBadGateway)
			w.Write([]byte(`{"status":"error","error":"Server is Offline"}`))
			return
		}
		offlinePath := filepath.Join(baseDir, "static", "offline.html")
		if data, err := os.ReadFile(offlinePath); err == nil {
			w.Header().Set("Content-Type", "text/html; charset=utf-8")
			w.WriteHeader(http.StatusBadGateway)
			w.Write(data)
			return
		}
		http.Error(w, "Server is Offline. Visit https://fun.afterclass.bond", http.StatusBadGateway)
	}

	mux := http.NewServeMux()

	// 1. High-Speed WebSocket Gateway & Online Presence API
	mux.HandleFunc("/ws", wsHandler)
	mux.HandleFunc("/api/online_users", onlineUsersHandler)
	mux.HandleFunc("/offline", func(w http.ResponseWriter, r *http.Request) {
		http.ServeFile(w, r, filepath.Join(baseDir, "static", "offline.html"))
	})
	mux.HandleFunc("/offline.html", func(w http.ResponseWriter, r *http.Request) {
		http.ServeFile(w, r, filepath.Join(baseDir, "static", "offline.html"))
	})

	// 2. High-Speed Zero-Copy NVMe Static File Servers (Directory listings disabled)
	staticDir := filepath.Join(baseDir, "static")

	staticFS := http.FileServer(neuteredFileSystem{http.Dir(staticDir)})
	mux.Handle("/static/", gzipMiddleware(http.StripPrefix("/static/", http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "public, max-age=86400")
		w.Header().Set("X-Content-Type-Options", "nosniff")
		staticFS.ServeHTTP(w, r)
	}))))

	uploadsCleanDir := filepath.Join(baseDir, "uploads", "clean")
	uploadsRawDir := filepath.Join(baseDir, "uploads")

	mux.HandleFunc("/uploads/", func(w http.ResponseWriter, r *http.Request) {
		relPath := strings.TrimPrefix(r.URL.Path, "/uploads/")
		cleanRel := filepath.Clean(relPath)
		if strings.HasPrefix(cleanRel, "..") || strings.HasPrefix(cleanRel, "/") || strings.HasPrefix(cleanRel, "\\") ||
			cleanRel == "violation" || strings.HasPrefix(cleanRel, "violation/") || strings.HasPrefix(cleanRel, "violation\\") {
			http.Error(w, "Forbidden", http.StatusForbidden)
			return
		}

		// 1. Try uploads/clean/<cleanRel> first (where all new uploads and thumbnails live)
		cleanTarget := filepath.Join(uploadsCleanDir, cleanRel)
		fi, err := os.Stat(cleanTarget)
		if err == nil && !fi.IsDir() {
			w.Header().Set("Cache-Control", "public, max-age=604800")
			w.Header().Set("X-Content-Type-Options", "nosniff")
			w.Header().Set("Content-Disposition", "inline")
			http.ServeFile(w, r, cleanTarget)
			return
		}

		// 2. Try uploads/<cleanRel> next (legacy uploads)
		rawTarget := filepath.Join(uploadsRawDir, cleanRel)
		fi, err = os.Stat(rawTarget)
		if err == nil && !fi.IsDir() {
			w.Header().Set("Cache-Control", "public, max-age=604800")
			w.Header().Set("X-Content-Type-Options", "nosniff")
			w.Header().Set("Content-Disposition", "inline")
			http.ServeFile(w, r, rawTarget)
			return
		}

		http.NotFound(w, r)
	})

	// Direct shortcuts for root static files
	staticFiles := []string{
		"favicon.ico",
		"apple-touch-icon.png",
		"favicon-16x16.png",
		"favicon-32x32.png",
		"favicon-48x48.png",
		"favicon-96x96.png",
		"favicon-144x144.png",
		"favicon-192x192.png",
		"favicon-512x512.png",
		"favicon.svg",
		"android-chrome-192x192.png",
		"android-chrome-512x512.png",
		"afterclass-logo.png",
		"afterclass-logo.svg",
		"site.webmanifest",
	}
	for _, sf := range staticFiles {
		fname := sf
		mux.HandleFunc("/"+fname, func(w http.ResponseWriter, r *http.Request) {
			w.Header().Set("Cache-Control", "public, max-age=604800")
			if strings.HasSuffix(fname, ".webmanifest") {
				w.Header().Set("Content-Type", "application/manifest+json")
			}
			http.ServeFile(w, r, filepath.Join(staticDir, fname))
		})
	}
	mux.HandleFunc("/robots.txt", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "public, max-age=86400")
		http.ServeFile(w, r, filepath.Join(staticDir, "robots.txt"))
	})
	mux.HandleFunc("/sitemap.xml", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "public, max-age=86400")
		http.ServeFile(w, r, filepath.Join(staticDir, "sitemap.xml"))
	})
	mux.HandleFunc("/config.js", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/javascript")
		w.Header().Set("Cache-Control", "public, max-age=3600")
		http.ServeFile(w, r, filepath.Join(staticDir, "config.js"))
	})

	// Direct shortcuts for App Updates & APK delivery
	updatesDir := filepath.Join(baseDir, "updates")
	mux.HandleFunc("/updates/", func(w http.ResponseWriter, r *http.Request) {
		cleanRel := filepath.Clean(strings.TrimPrefix(r.URL.Path, "/updates/"))
		if strings.HasPrefix(cleanRel, "..") {
			http.Error(w, "Forbidden", http.StatusForbidden)
			return
		}
		target := filepath.Join(updatesDir, cleanRel)
		fi, err := os.Stat(target)
		if err == nil && !fi.IsDir() {
			w.Header().Set("Access-Control-Allow-Origin", "*")
			if strings.HasSuffix(cleanRel, ".apk") {
				w.Header().Set("Content-Type", "application/vnd.android.package-archive")
				w.Header().Set("Content-Disposition", `attachment; filename="AfterClass.apk"`)
				w.Header().Set("Cache-Control", "no-cache, no-store, must-revalidate")
			} else if strings.HasSuffix(cleanRel, ".json") {
				w.Header().Set("Content-Type", "application/json; charset=utf-8")
				w.Header().Set("Cache-Control", "no-cache, no-store, must-revalidate")
			}
			http.ServeFile(w, r, target)
			return
		}
		http.NotFound(w, r)
	})
	mux.HandleFunc("/release_apk/", func(w http.ResponseWriter, r *http.Request) {
		cleanRel := filepath.Clean(strings.TrimPrefix(r.URL.Path, "/release_apk/"))
		if strings.HasPrefix(cleanRel, "..") {
			http.Error(w, "Forbidden", http.StatusForbidden)
			return
		}
		target := filepath.Join(baseDir, "release_apk", cleanRel)
		fi, err := os.Stat(target)
		if err == nil && !fi.IsDir() {
			w.Header().Set("Access-Control-Allow-Origin", "*")
			if strings.HasSuffix(cleanRel, ".apk") {
				w.Header().Set("Content-Type", "application/vnd.android.package-archive")
				w.Header().Set("Content-Disposition", `attachment; filename="AfterClass.apk"`)
				w.Header().Set("Cache-Control", "no-cache, no-store, must-revalidate")
			}
			http.ServeFile(w, r, target)
			return
		}
		http.NotFound(w, r)
	})
	mux.HandleFunc("/api/app/version", func(w http.ResponseWriter, r *http.Request) {
		target := filepath.Join(updatesDir, "version.json")
		data, err := os.ReadFile(target)
		if err == nil {
			w.Header().Set("Content-Type", "application/json; charset=utf-8")
			w.Header().Set("Cache-Control", "no-cache, no-store, must-revalidate")
			w.Header().Set("Access-Control-Allow-Origin", "*")
			w.Write(data)
			return
		}
		reverseProxy.ServeHTTP(w, r)
	})

	// 3. Internal Engine Control APIs
	mux.HandleFunc("/internal/broadcast", internalBroadcastHandler)
	mux.HandleFunc("/internal/stats", internalStatsHandler)

	// 4. Default Reverse Proxy (Transparently proxies all HTML pages, REST APIs to Python FastAPI)
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		// NEVER allow external clients to invoke internal endpoints through the proxy!
		if strings.HasPrefix(r.URL.Path, "/internal/") {
			http.Error(w, "Forbidden: Access to internal routes is not permitted", http.StatusForbidden)
			return
		}

		remoteHost, _, _ := net.SplitHostPort(r.RemoteAddr)
		if remoteHost != "127.0.0.1" && remoteHost != "::1" {
			r.Header.Del("CF-Connecting-IP")
			r.Header.Del("CF-Ray")
		}

		clientIP := extractClientIP(r)
		r.Header.Set("X-Forwarded-For", clientIP)
		r.Header.Set("X-Real-IP", clientIP)
		r.Header.Set("X-Forwarded-Proto", r.URL.Scheme)
		if r.URL.Scheme == "" {
			r.Header.Set("X-Forwarded-Proto", "http")
		}
		reverseProxy.ServeHTTP(w, r)
	})

	listenAddr := net.JoinHostPort(publicHost, publicPort)
	server := &http.Server{
		Addr:           listenAddr,
		Handler:        mux,
		ReadTimeout:    30 * time.Second,
		WriteTimeout:   30 * time.Second,
		IdleTimeout:    120 * time.Second,
		MaxHeaderBytes: 1 << 20,
	}

	go func() {
		log.Printf("⚡ Go Master Gateway listening on %s (Proxying backend to %s)", listenAddr, backendURLStr)
		if err := server.ListenAndServe(); err != nil && err != http.ErrServerClosed {
			log.Fatalf("Server error: %v", err)
		}
	}()

	quit := make(chan os.Signal, 1)
	signal.Notify(quit, syscall.SIGINT, syscall.SIGTERM)
	<-quit

	log.Println("🛑 Shutting down Go Master Gateway...")
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	server.Shutdown(ctx)
}
