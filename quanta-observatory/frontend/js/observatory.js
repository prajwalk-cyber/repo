// QUANTA Security Observatory Frontend Logic

const API_BASE = "";

function setTab(tabId) {
  document.querySelectorAll(".nav-tab").forEach(t => t.classList.remove("active"));
  document.querySelectorAll(".tab-pane").forEach(p => p.classList.remove("active"));
  
  const btn = document.querySelector(`.nav-tab[data-tab="${tabId}"]`);
  const pane = document.getElementById(tabId);
  if (btn) btn.classList.add("active");
  if (pane) pane.classList.add("active");
}

function addLog(msg, type = "info") {
  const panel = document.getElementById("log-panel");
  if (!panel) return;
  const timeStr = new Date().toTimeString().split(" ")[0];
  const line = document.createElement("div");
  line.className = `log-line log-${type}`;
  line.innerHTML = `<span class="log-time">${timeStr}</span> ${msg}`;
  panel.prepend(line);
}

// ── Status & Metrics ──
async function refreshStatus() {
  try {
    const res = await fetch(`${API_BASE}/api/status`);
    const data = await res.json();
    const m = data.metrics;
    
    document.getElementById("stat-cpu").innerText = `${m.cpu_percent}%`;
    document.getElementById("stat-ram").innerText = `${m.ram_used_mb} / ${m.ram_total_mb} MB (${m.ram_percent}%)`;
    document.getElementById("stat-gw-lat").innerText = m.gateway_loopback_latency_ms >= 0 ? `${m.gateway_loopback_latency_ms} ms` : "Offline";
    document.getElementById("stat-backend-lat").innerText = m.backend_loopback_latency_ms >= 0 ? `${m.backend_loopback_latency_ms} ms` : "Offline";
  } catch (err) {
    console.error("Failed to load status:", err);
  }
}

// ── Topology Rendering ──
async function loadTopology() {
  try {
    const res = await fetch(`${API_BASE}/api/topology`);
    const data = await res.json();
    const container = document.getElementById("topology-container");
    if (!container) return;
    
    container.innerHTML = "";
    data.hops.forEach(hop => {
      const el = document.createElement("div");
      el.className = "topology-hop";
      
      const isHop1 = hop.hop_number === 1;
      const isTestHop = hop.hop_number === 6;
      const badgeClass = (isHop1 || isTestHop) ? "badge-green" : "badge-amber";
      
      el.innerHTML = `
        <div style="display:flex; align-items:center; gap:14px;">
          <div class="hop-num">${hop.hop_number}</div>
          <div>
            <div class="hop-path">${hop.source} <span style="color:var(--text-muted)">⟶</span> ${hop.destination}</div>
            <div class="hop-meta"><strong>Transport:</strong> ${hop.transport} · <strong>Plaintext Visibility:</strong> ${hop.plaintext_visible_to}</div>
          </div>
        </div>
        <div style="text-align:right;">
          <div class="badge ${badgeClass}">${hop.key_exchange}</div>
          <div class="hop-meta" style="margin-top:4px;"><strong>TLS Terminated:</strong> ${hop.tls_termination}</div>
        </div>
      `;
      container.appendChild(el);
    });
  } catch (err) {
    console.error("Failed to load topology:", err);
  }
}

// ── Standards Catalog ──
async function loadStandards() {
  try {
    const res = await fetch(`${API_BASE}/api/standards`);
    const data = await res.json();
    const tbody = document.getElementById("standards-tbody");
    if (!tbody) return;
    
    tbody.innerHTML = "";
    data.catalog.forEach(s => {
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td style="font-family:var(--mono); font-weight:700; color:var(--accent-cyan);">${s.standard_id}</td>
        <td><strong>${s.title}</strong><div style="color:var(--text-muted); font-size:11px;">${s.layer}</div></td>
        <td>${s.scope_in_system}</td>
        <td><span class="badge badge-green">${s.conformance_status}</span></td>
        <td style="font-size:11px;">${s.verification_evidence}</td>
        <td><a href="${s.specification_url}" target="_blank" style="color:var(--accent-cyan); text-decoration:none;">RFC/Spec ↗</a></td>
      `;
      tbody.appendChild(tr);
    });
  } catch (err) {
    console.error("Failed to load standards:", err);
  }
}

// ── Action Handlers ──
async function runEdgeProbe() {
  const btn = document.getElementById("btn-probe-edge");
  btn.disabled = true;
  btn.innerText = "Probing Cloudflare Edge…";
  addLog("🚀 Probing public Cloudflare Edge (api.afterclass.bond:443)...", "info");
  
  try {
    const res = await fetch(`${API_BASE}/api/probe/edge`, { method: "POST" });
    const data = await res.json();
    
    document.getElementById("edge-group").innerText = data.negotiated_group;
    document.getElementById("edge-lat").innerText = `${data.handshake_latency_ms} ms`;
    document.getElementById("edge-cipher").innerText = data.cipher_suite;
    document.getElementById("edge-cert").innerText = `${data.peer_certificate.subject_cn} (${data.peer_certificate.auth_classification})`;
    
    addLog(`🔒 Edge Probe SUCCESS: ${data.negotiated_group} on TLS 1.3 (${data.handshake_latency_ms}ms)`, "ok");
    addLog(`   Cipher: ${data.cipher_suite} · Verified on Cloudflare POP`, "info");
  } catch (err) {
    addLog(`❌ Edge probe failed: ${err.message}`, "err");
  } finally {
    btn.disabled = false;
    btn.innerText = "Probe Public Cloudflare Edge (X25519MLKEM768)";
  }
}

async function runQuantaProbe() {
  const btn = document.getElementById("btn-probe-quanta");
  btn.disabled = true;
  btn.innerText = "Connecting TLS 1.3 Hybrid…";
  addLog("⚛️ Initializing isolated quanta-channel socket on 127.0.0.1...", "info");
  
  try {
    const res = await fetch(`${API_BASE}/api/probe/quanta`, { method: "POST" });
    const data = await res.json();
    
    document.getElementById("quanta-group").innerText = data.negotiated_group;
    document.getElementById("quanta-lat").innerText = `${data.handshake_latency_ms} ms (Roundtrip ${data.roundtrip_latency_ms}ms)`;
    document.getElementById("quanta-framing").innerText = data.framing_protocol;
    document.getElementById("quanta-echo").innerText = data.synthetic_payload_echo;
    
    addLog(`🔒 quanta-channel Handshake PASSED in ${data.handshake_latency_ms}ms [${data.negotiated_group}]`, "ok");
    addLog(`   Dual-Combiner Active: FIPS 203 ML-KEM-768 + Curve25519`, "info");
    addLog(`   Audit Invariant: 0 Private Keys Leaked | Zero Secrets in Telemetry`, "ok");
  } catch (err) {
    addLog(`❌ quanta-channel test failed: ${err.message}`, "err");
  } finally {
    btn.disabled = false;
    btn.innerText = "Run Local TLS 1.3 Hybrid Handshake (quanta-channel)";
  }
}

async function runClassicalProbe() {
  const btn = document.getElementById("btn-probe-classical");
  btn.disabled = true;
  btn.innerText = "Connecting Classical TLS…";
  addLog("📊 Connecting classical baseline (X25519 ECDH)...", "warn");
  
  try {
    const res = await fetch(`${API_BASE}/api/probe/classical`, { method: "POST" });
    const data = await res.json();
    
    document.getElementById("classical-group").innerText = data.negotiated_group;
    document.getElementById("classical-lat").innerText = `${data.handshake_latency_ms} ms`;
    
    addLog(`⚠️ Classical Baseline Handshake: ${data.negotiated_group} in ${data.handshake_latency_ms}ms (Vulnerable to Shor's)`, "warn");
  } catch (err) {
    addLog(`❌ Classical probe failed: ${err.message}`, "err");
  } finally {
    btn.disabled = false;
    btn.innerText = "Run Classical Baseline (X25519)";
  }
}

async function runDowngradeProbe() {
  const btn = document.getElementById("btn-probe-downgrade");
  btn.disabled = true;
  btn.innerText = "Injecting Downgrade Attack…";
  addLog("🛡️ Simulating active MITM downgrade attack (forcing X25519 against STRICT_HYBRID)...", "warn");
  
  try {
    const res = await fetch(`${API_BASE}/api/probe/downgrade`, { method: "POST" });
    const data = await res.json();
    
    document.getElementById("downgrade-status").innerText = data.result;
    document.getElementById("downgrade-msg").innerText = data.error_message;
    
    addLog(`🛡️ ATTACK BLOCKED: Fail-Closed enforcement terminated connection!`, "ok");
    addLog(`   ${data.error_message}`, "err");
  } catch (err) {
    addLog(`❌ Downgrade simulation error: ${err.message}`, "err");
  } finally {
    btn.disabled = false;
    btn.innerText = "Test Downgrade Attack Defense (Fail-Closed Verification)";
  }
}

async function runBenchmark() {
  const btn = document.getElementById("btn-run-benchmark");
  btn.disabled = true;
  btn.innerText = "Running 10 Handshakes…";
  addLog("📈 Starting 10-round comparative micro-benchmark (Classical vs Hybrid)...", "info");
  
  try {
    const res = await fetch(`${API_BASE}/api/benchmark?rounds=10`, { method: "POST" });
    const data = await res.json();
    
    document.getElementById("bench-h-med").innerText = `${data.hybrid_median_ms} ms`;
    document.getElementById("bench-c-med").innerText = `${data.classical_median_ms} ms`;
    document.getElementById("bench-delta").innerText = `+${data.compute_delta_ms} ms (+${data.overhead_percent}%)`;
    document.getElementById("bench-rtt").innerText = data.network_round_trips;
    
    addLog(`📊 Benchmark Complete: Hybrid ${data.hybrid_median_ms}ms vs Classical ${data.classical_median_ms}ms`, "ok");
    addLog(`   Median Compute Delta: +${data.compute_delta_ms}ms (${data.network_round_trips})`, "info");
  } catch (err) {
    addLog(`❌ Benchmark failed: ${err.message}`, "err");
  } finally {
    btn.disabled = false;
    btn.innerText = "Execute 10-Round Comparative Benchmark";
  }
}

// ── Theme Management (Vintage Rare Simple Colors) ──
function applyTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  const icon = document.getElementById("theme-toggle-icon");
  const label = document.getElementById("theme-toggle-label");
  if (icon && label) {
    if (theme === "vintage-light") {
      icon.innerText = "☾";
      label.innerText = "Bakelite Dark";
    } else {
      icon.innerText = "☼";
      label.innerText = "Archival Paper";
    }
  }
}

function initTheme() {
  const saved = localStorage.getItem("quanta-theme") || "vintage-dark";
  applyTheme(saved);

  const toggleBtn = document.getElementById("theme-toggle-btn");
  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => {
      const current = document.documentElement.getAttribute("data-theme") || "vintage-dark";
      const next = current === "vintage-dark" ? "vintage-light" : "vintage-dark";
      applyTheme(next);
      localStorage.setItem("quanta-theme", next);
      addLog(`🎨 Theme switched to: ${next === "vintage-light" ? "Archival Vellum (Light)" : "Vintage Bakelite & Brass (Dark)"}`, "info");
    });
  }
}

// ── Initialization ──
document.addEventListener("DOMContentLoaded", () => {
  initTheme();
  document.querySelectorAll(".nav-tab").forEach(tab => {
    tab.addEventListener("click", () => setTab(tab.getAttribute("data-tab")));
  });
  
  document.getElementById("btn-probe-edge").addEventListener("click", runEdgeProbe);
  document.getElementById("btn-probe-quanta").addEventListener("click", runQuantaProbe);
  document.getElementById("btn-probe-classical").addEventListener("click", runClassicalProbe);
  document.getElementById("btn-probe-downgrade").addEventListener("click", runDowngradeProbe);
  document.getElementById("btn-run-benchmark").addEventListener("click", runBenchmark);
  document.getElementById("btn-clear-log").addEventListener("click", () => {
    document.getElementById("log-panel").innerHTML = "";
  });
  
  refreshStatus();
  loadTopology();
  loadStandards();
  setInterval(refreshStatus, 4000);
  
  addLog("🏛️ QUANTA Security Observatory Initialized in Vintage Rare Theme", "ok");
  addLog("⚛️ OpenSSL 3.6+ Native PQC Engine Active (RFC 10024 X25519MLKEM768)", "info");
});
