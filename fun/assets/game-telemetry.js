/**
 * AfterClass Games Telemetry & Active Player Tracker
 * - Automatically tracks active players (IPs) for all separate games
 * - Measures and accumulates individual IP play hours accurately
 * - Deduplicates returning players without creating redundant logs
 * - Designed for Cloudflare hosting (e.g. fun.afterclass.bond) and local environments
 */
(function () {
  if (window.__AFTERCLASS_GAME_TELEMETRY__) return;
  window.__AFTERCLASS_GAME_TELEMETRY__ = true;

  // 1. Resolve Game ID
  let gameId = "game";
  const currentScript = document.currentScript;
  if (currentScript && currentScript.dataset && currentScript.dataset.game) {
    gameId = currentScript.dataset.game;
  } else if (window.GAME_ID) {
    gameId = window.GAME_ID;
  } else {
    const p = window.location.pathname.toLowerCase();
    if (p.includes("art")) gameId = "art";
    else if (p.includes("space")) gameId = "space";
    else if (p.includes("move")) gameId = "move";
    else if (p.includes("surprise")) gameId = "surprise";
    else if (p.includes("life") || p.includes("alchemia")) gameId = "alchemia";
    else if (p === "/" || p.endsWith("index.html")) gameId = "hub";
  }

  // 2. Resolve Backend Target Endpoint
  const endpoints = [];
  if (window.GAME_TELEMETRY_ENDPOINT) {
    endpoints.push(window.GAME_TELEMETRY_ENDPOINT);
  }

  const hostname = window.location.hostname || "localhost";
  const isCloudflare =
    hostname.includes("afterclass.bond") ||
    hostname.includes("pages.dev") ||
    hostname.includes("workers.dev");

  if (isCloudflare) {
    // When hosted on Cloudflare, ping the production backend directly
    endpoints.push("https://afterclass.bond/api/games/heartbeat");
    endpoints.push("/api/games/heartbeat");
  } else {
    // Local development
    endpoints.push("/api/games/heartbeat");
    if (window.location.port === "3001") {
      endpoints.push(`http://${hostname}:8000/api/games/heartbeat`);
      endpoints.push(`http://${hostname}:8001/api/games/heartbeat`);
    }
  }

  let lastTick = Date.now();
  let isTabActive = !document.hidden;

  function sendHeartbeat(event = "heartbeat", forcedElapsed = null) {
    const now = Date.now();
    let elapsed = 0;

    if (forcedElapsed !== null) {
      elapsed = forcedElapsed;
    } else if (isTabActive) {
      const diff = now - lastTick;
      elapsed = Math.max(0, Math.min(diff / 1000, 60));
    }
    lastTick = now;

    const payload = JSON.stringify({
      game_id: gameId,
      elapsed_seconds: Number(elapsed.toFixed(1)),
      event: event,
      title: document.title || gameId,
      screen: `${window.innerWidth}x${window.innerHeight}`
    });

    const target = endpoints[0];

    // Use sendBeacon for unload events if available
    if (event === "exit" && navigator.sendBeacon) {
      try {
        const blob = new Blob([payload], { type: "application/json" });
        if (navigator.sendBeacon(target, blob)) return;
      } catch (e) {}
    }

    fetch(target, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: payload,
      mode: "cors",
      keepalive: event === "exit"
    }).catch(() => {
      // Fallback to secondary endpoint if primary fails and not exit
      if (endpoints.length > 1 && event !== "exit") {
        fetch(endpoints[1], {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: payload,
          mode: "cors"
        }).catch(() => {});
      }
    });
  }

  // Initial startup ping
  sendHeartbeat("start", 0);

  // Periodic 15s active heartbeat
  const intervalTimer = setInterval(() => {
    if (!document.hidden && isTabActive) {
      sendHeartbeat("heartbeat");
    }
  }, 15000);

  // Pause time accumulation when tab is hidden, resume when focused
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      if (isTabActive) {
        sendHeartbeat("pause");
      }
      isTabActive = false;
    } else {
      isTabActive = true;
      lastTick = Date.now();
      sendHeartbeat("resume", 0);
    }
  });

  // Track window focus/blur
  window.addEventListener("focus", () => {
    if (!document.hidden && !isTabActive) {
      isTabActive = true;
      lastTick = Date.now();
      sendHeartbeat("resume", 0);
    }
  });

  // Flush final played time on unload
  window.addEventListener("pagehide", () => sendHeartbeat("exit"));
  window.addEventListener("beforeunload", () => sendHeartbeat("exit"));
})();
