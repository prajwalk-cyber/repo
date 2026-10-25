package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"log"
	"math/rand"
	"net/http"
	"net/url"
	"os"
	"os/signal"
	"regexp"
	"sort"
	"strconv"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/gorilla/websocket"
)

var (
	numUsers    = flag.Int("users", 10000, "Number of concurrent WebSocket users")
	duration    = flag.Duration("duration", 5*time.Minute, "Duration of the test")
	rampRate    = flag.Int("ramp", 250, "Connections to establish per second")
	chatRate    = flag.Int("rate", 8, "Messages sent per second into the chat")
	port        = flag.Int("port", 8000, "Server port")
	outputFile  = flag.String("out", "loadtest_result.json", "Output JSON results file")
	benchRegex  = regexp.MustCompile(`\[bench_ts:(\d+)\]`)
)

type LatencyCollector struct {
	sync.Mutex
	samples []float64
}

func (lc *LatencyCollector) Add(latMs float64) {
	lc.Lock()
	// Reservoir sampling if over 100,000 samples to keep memory minimal
	if len(lc.samples) < 100000 {
		lc.samples = append(lc.samples, latMs)
	} else if rand.Float32() < 0.1 {
		idx := rand.Intn(len(lc.samples))
		lc.samples[idx] = latMs
	}
	lc.Unlock()
}

func (lc *LatencyCollector) Percentiles() (min, p50, p90, p95, p99, max, avg float64) {
	lc.Lock()
	defer lc.Unlock()
	n := len(lc.samples)
	if n == 0 {
		return 0, 0, 0, 0, 0, 0, 0
	}
	sorted := make([]float64, n)
	copy(sorted, lc.samples)
	sort.Float64s(sorted)

	var sum float64
	for _, v := range sorted {
		sum += v
	}
	avg = sum / float64(n)
	min = sorted[0]
	max = sorted[n-1]
	p50 = sorted[int(float64(n)*0.50)]
	p90 = sorted[int(float64(n)*0.90)]
	p95 = sorted[int(float64(n)*0.95)]
	p99 = sorted[int(float64(n)*0.99)]
	return
}

type ClientInfo struct {
	id   int
	conn *websocket.Conn
}

func main() {
	flag.Parse()

	log.Printf("=================================================================")
	log.Printf("🚀 AnonChat Master Architecture C10K Load Test")
	log.Printf("=================================================================")
	log.Printf("  Target Concurrent Users: %d", *numUsers)
	log.Printf("  Test Duration:           %s", *duration)
	log.Printf("  Connection Ramp Rate:    %d conn/sec", *rampRate)
	log.Printf("  Chat Injection Rate:     %d msgs/sec", *chatRate)
	log.Printf("  Target Server:           0.0.0.0:%d", *port)
	log.Printf("=================================================================\n")

	ctx, cancel := context.WithTimeout(context.Background(), *duration)
	defer cancel()

	// Capture interrupt signals
	sigChan := make(chan os.Signal, 1)
	signal.Notify(sigChan, syscall.SIGINT, syscall.SIGTERM)
	go func() {
		<-sigChan
		log.Println("\n🛑 Test interrupted by user! Initiating graceful shutdown...")
		cancel()
	}()

	var (
		connectedCount   int64
		failedConnects   int64
		messagesSent     int64
		framesReceived   int64
		connectionDrops  int64
		latencies        LatencyCollector
		activeClientsMu  sync.RWMutex
		activeClients    = make([]*ClientInfo, 0, *numUsers)
	)

	// Dialers with distinct loopback IPs (127.0.0.1 to 127.0.0.8) to distribute ephemeral ports
	numIPs := 8
	dialers := make([]*websocket.Dialer, numIPs)
	for i := 0; i < numIPs; i++ {
		dialers[i] = &websocket.Dialer{
			HandshakeTimeout: 10 * time.Second,
			ReadBufferSize:   1024,
			WriteBufferSize:  1024,
		}
	}

	startTime := time.Now()

	// 1. Connection Spawner with Rate Limiter
	log.Printf("[*] Spawning %d concurrent WebSocket clients at %d/sec...", *numUsers, *rampRate)
	rampTicker := time.NewTicker(time.Second / time.Duration(*rampRate))
	defer rampTicker.Stop()

	go func() {
		for i := 1; i <= *numUsers; i++ {
			select {
			case <-ctx.Done():
				return
			case <-rampTicker.C:
				userID := i
				targetIP := fmt.Sprintf("127.0.0.%d", (userID%numIPs)+1)
				dialer := dialers[userID%numIPs]

				go func(id int, ip string, d *websocket.Dialer) {
					u := url.URL{
						Scheme: "ws",
						Host:   fmt.Sprintf("%s:%d", ip, *port),
						Path:   "/ws",
						RawQuery: fmt.Sprintf("session_id=stress_user_%06d", id),
					}

					header := make(http.Header)
					header.Set("User-Agent", fmt.Sprintf("AnonChat-StressBot/%d.0", id))

					conn, _, err := d.Dial(u.String(), header)
					if err != nil {
						atomic.AddInt64(&failedConnects, 1)
						return
					}

					atomic.AddInt64(&connectedCount, 1)
					client := &ClientInfo{id: id, conn: conn}

					activeClientsMu.Lock()
					activeClients = append(activeClients, client)
					activeClientsMu.Unlock()

					// Read pump
					for {
						select {
						case <-ctx.Done():
							conn.Close()
							return
						default:
							conn.SetReadDeadline(time.Now().Add(60 * time.Second))
							_, msg, err := conn.ReadMessage()
							if err != nil {
								atomic.AddInt64(&connectionDrops, 1)
								atomic.AddInt64(&connectedCount, -1)
								conn.Close()
								return
							}

							atomic.AddInt64(&framesReceived, 1)

							// Check for benchmark latency tag
							if matches := benchRegex.FindSubmatch(msg); len(matches) > 1 {
								if sendTs, err := strconv.ParseInt(string(matches[1]), 10, 64); err == nil {
									now := time.Now().UnixNano()
									latMs := float64(now-sendTs) / 1e6
									if latMs >= 0 && latMs < 30000 {
										latencies.Add(latMs)
									}
								}
							}
						}
					}
				}(userID, targetIP, dialer)
			}
		}
	}()

	// 2. Chat Injection Producer
	chatTicker := time.NewTicker(time.Second / time.Duration(*chatRate))
	defer chatTicker.Stop()

	// Wait 2 seconds for initial connections to start
	time.Sleep(2 * time.Second)

	go func() {
		samplePhrases := []string{
			"Hey everyone, checking in from hostel!",
			"Anyone up for canteen chai?",
			"Exam preparation going on, chill vibes only",
			"Testing real-time Go WebSocket pipeline",
			"AnonChat master engine running super smooth!",
			"Attendance percentage check anyone?",
			"Bunk class or attend lab today?",
			"Awesome performance, butter smooth zero lag!",
		}

		for {
			select {
			case <-ctx.Done():
				return
			case <-chatTicker.C:
				activeClientsMu.RLock()
				numActive := len(activeClients)
				var sender *ClientInfo
				if numActive > 0 {
					sender = activeClients[rand.Intn(numActive)]
				}
				activeClientsMu.RUnlock()

				if sender != nil {
					phrase := samplePhrases[rand.Intn(len(samplePhrases))]
					nowNs := time.Now().UnixNano()
					postPayload := map[string]interface{}{
						"content": fmt.Sprintf("%s [bench_ts:%d]", phrase, nowNs),
						"room_id": "main",
					}
					data, _ := json.Marshal(postPayload)

					sender.conn.SetWriteDeadline(time.Now().Add(3 * time.Second))
					if err := sender.conn.WriteMessage(websocket.TextMessage, data); err == nil {
						atomic.AddInt64(&messagesSent, 1)
					}
				}
			}
		}
	}()

	// 3. Periodic Status Logger
	reportTicker := time.NewTicker(10 * time.Second)
	defer reportTicker.Stop()

	var lastFrames int64
	var lastReportTime = time.Now()

	for {
		select {
		case <-ctx.Done():
			goto Done
		case now := <-reportTicker.C:
			elapsed := now.Sub(startTime).Round(time.Second)
			active := atomic.LoadInt64(&connectedCount)
			failed := atomic.LoadInt64(&failedConnects)
			drops := atomic.LoadInt64(&connectionDrops)
			sent := atomic.LoadInt64(&messagesSent)
			totalFrames := atomic.LoadInt64(&framesReceived)

			dt := now.Sub(lastReportTime).Seconds()
			framesPerSec := float64(totalFrames-lastFrames) / dt
			lastFrames = totalFrames
			lastReportTime = now

			min, p50, _, p95, p99, _, avg := latencies.Percentiles()

			log.Printf("[%s] Active: %d | Sent: %d msgs | Recv: %d frames (%.0f frames/sec) | Latency: p50=%.1fms, p95=%.1fms, p99=%.1fms (min=%.1fms, avg=%.1fms) | Drops: %d, Fail: %d",
				elapsed, active, sent, totalFrames, framesPerSec, p50, p95, p99, min, avg, drops, failed)
		}
	}

Done:
	totalElapsed := time.Since(startTime)
	finalActive := atomic.LoadInt64(&connectedCount)
	finalSent := atomic.LoadInt64(&messagesSent)
	finalFrames := atomic.LoadInt64(&framesReceived)
	finalDrops := atomic.LoadInt64(&connectionDrops)
	finalFailed := atomic.LoadInt64(&failedConnects)
	min, p50, p90, p95, p99, max, avg := latencies.Percentiles()

	log.Printf("\n=================================================================")
	log.Printf("🏁 BENCHMARK COMPLETED (%s)", totalElapsed.Round(time.Second))
	log.Printf("=================================================================")
	log.Printf("  Peak Connected Clients:    %d", finalActive)
	log.Printf("  Connection Failures:       %d", finalFailed)
	log.Printf("  Disconnections / Drops:    %d", finalDrops)
	log.Printf("  Total Chat Messages Sent:  %d", finalSent)
	log.Printf("  Total Frames Received:     %d", finalFrames)
	log.Printf("  Average Delivery Rate:     %.1f frames/second", float64(finalFrames)/totalElapsed.Seconds())
	log.Printf("  Message Latency:")
	log.Printf("    - Min:                   %.2f ms", min)
	log.Printf("    - Median (p50):          %.2f ms", p50)
	log.Printf("    - 90th percentile (p90): %.2f ms", p90)
	log.Printf("    - 95th percentile (p95): %.2f ms", p95)
	log.Printf("    - 99th percentile (p99): %.2f ms", p99)
	log.Printf("    - Max:                   %.2f ms", max)
	log.Printf("    - Mean:                  %.2f ms", avg)
	log.Printf("=================================================================\n")

	// Export JSON
	resultData := map[string]interface{}{
		"target_users":          *numUsers,
		"duration_seconds":      totalElapsed.Seconds(),
		"peak_active_users":     finalActive,
		"connection_failures":   finalFailed,
		"connection_drops":      finalDrops,
		"messages_sent":         finalSent,
		"frames_received":       finalFrames,
		"frames_per_second_avg": float64(finalFrames) / totalElapsed.Seconds(),
		"latency_ms": map[string]float64{
			"min": min,
			"p50": p50,
			"p90": p90,
			"p95": p95,
			"p99": p99,
			"max": max,
			"avg": avg,
		},
	}

	if f, err := os.Create(*outputFile); err == nil {
		enc := json.NewEncoder(f)
		enc.SetIndent("", "  ")
		enc.Encode(resultData)
		f.Close()
		log.Printf("[*] Results successfully saved to %s", *outputFile)
	}
}
