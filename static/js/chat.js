
const BACKEND_BASE = (typeof window !== "undefined" && window.ANONCHAT_BACKEND_URL)
  ? window.ANONCHAT_BACKEND_URL.replace(/\/+$/, "")
  : "";

function formatRoomTimeLeft(seconds, isShort = false) {
  if (seconds == null) return isShort ? '24h' : '24h left';
  const totalSec = Math.max(0, parseInt(seconds, 10));
  const days = Math.floor(totalSec / 86400);
  const hours = Math.floor((totalSec % 86400) / 3600);
  const mins = Math.floor((totalSec % 3600) / 60);

  if (days > 0) {
    if (isShort) return `${days}d ${hours}h`;
    return `${days}d ${hours}h left`;
  }
  if (hours > 0) {
    if (isShort) return `${hours}h ${mins}m`;
    return `${hours}h ${mins}m left`;
  }
  if (isShort) return `${mins}m`;
  return `${mins}m left`;
}

const _origFetch = window.fetch;
window.fetch = function(resource, init) {
  let target = resource;
  if (typeof resource === "string") {
    if (BACKEND_BASE && (resource.startsWith("/api/") || resource.startsWith("/uploads/"))) {
      target = BACKEND_BASE + resource;
    }
  } else if (resource instanceof Request) {
    try {
      const parsed = new URL(resource.url, window.location.href);
      if (BACKEND_BASE && (parsed.pathname.startsWith("/api/") || parsed.pathname.startsWith("/uploads/"))) {
        target = new Request(BACKEND_BASE + parsed.pathname + parsed.search, resource);
      }
    } catch (e) {}
  }

  const customHeaders = {};
  try {
    const curPid = (typeof myIdentity !== "undefined" && myIdentity && myIdentity.id) || localStorage.getItem("anon_public_id");
    if (curPid) customHeaders["X-Anon-Public-Id"] = curPid;
    const curWallet = (typeof userWalletAddress !== "undefined" && userWalletAddress) || (typeof currentWalletAddress !== "undefined" && currentWalletAddress) || localStorage.getItem("anonchat_wallet_addr");
    if (curWallet) customHeaders["X-Anon-Wallet"] = curWallet;
    const curVipToken = localStorage.getItem("anon_vip_token");
    if (curVipToken) customHeaders["X-VIP-Token"] = curVipToken;
  } catch (e) {}

  const finalInit = Object.assign({ credentials: "include" }, init);
  if (Object.keys(customHeaders).length > 0) {
    finalInit.headers = Object.assign({}, customHeaders, finalInit.headers);
  }
  return _origFetch.call(this, target, finalInit);
};

const _mediaUrlCache = new Map();
function resolveMediaUrl(url) {
  if (!url || typeof url !== "string") return url || "";
  const cached = _mediaUrlCache.get(url);
  if (cached !== undefined) return cached;

  let resolved = url;
  if (url.startsWith("data:") || url.startsWith("blob:") || url.startsWith("http://") || url.startsWith("https://")) {
    resolved = url;
  } else if (url.startsWith("/api/animal/")) {
    const slug = url.substring("/api/animal/".length);
    // Animal images live on the backend; prepend BACKEND_BASE when frontend is on a different domain
    resolved = BACKEND_BASE ? `${BACKEND_BASE}/static/animals/${slug}.jpg` : `/static/animals/${slug}.jpg`;
  } else if (url.startsWith("/static/")) {
    // Static assets (animals, stickers, etc.) are served from the backend
    resolved = BACKEND_BASE ? BACKEND_BASE + url : url;
  } else if (BACKEND_BASE && (url.startsWith("/uploads/") || url.startsWith("/api/"))) {
    resolved = BACKEND_BASE + url;
  }

  if (_mediaUrlCache.size < 600) {
    _mediaUrlCache.set(url, resolved);
  }
  return resolved;
}

// Computed once — resolves the fallback avatar through BACKEND_BASE if set
const FALLBACK_AVATAR_URL = resolveMediaUrl("/static/animals/snow_leopard.jpg");

let ws = null;
let reconnectTimer = null;
let isHost = false;
let isVipUser = false;
let isIpPremium = false;
// Instant Profile Identity Hydration:
// Clear any previously cached identity so fresh identity is applied on refresh
try {
  localStorage.removeItem("anon_my_identity");
  localStorage.removeItem("anon_public_id");
  sessionStorage.removeItem("anon_session_id");
  localStorage.removeItem("anon_session_id");
  document.cookie = "anon_pid=; path=/; max-age=0; SameSite=Lax";
} catch (e) {}

// Read from window.__SERVER_IDENTITY (SSR) to avoid any delay or placeholder flash
let myIdentity = (function() {
  if (typeof window !== "undefined" && window.__SERVER_IDENTITY && window.__SERVER_IDENTITY.name) {
    return {
      name: window.__SERVER_IDENTITY.name,
      avatar: resolveMediaUrl(window.__SERVER_IDENTITY.avatar || "/static/animals/snow_leopard.jpg"),
      id: window.__SERVER_IDENTITY.id || "",
      sci_name: window.__SERVER_IDENTITY.sci_name || "",
      is_vip: Boolean(window.__SERVER_IDENTITY.is_vip),
      is_reserved: Boolean(window.__SERVER_IDENTITY.is_reserved),
      features: window.__SERVER_IDENTITY.premium_features || []
    };
  }
  return { name: "Animal", avatar: resolveMediaUrl("/static/animals/snow_leopard.jpg"), id: "", sci_name: "" };
})();

// Restore wallet cookie for seamless server session resolution
try {
  const savedW = localStorage.getItem("anonchat_wallet_addr");
  if (savedW && savedW.startsWith("0x")) {
    document.cookie = `anon_wallet=${encodeURIComponent(savedW)}; path=/; max-age=31536000; SameSite=Lax`;
  }
} catch (e) {}
let activeOnlineUsersMap = new Map();
try {
  const cachedUsers = localStorage.getItem("cached_online_users");
  if (cachedUsers) {
    const parsed = JSON.parse(cachedUsers);
    if (Array.isArray(parsed) && parsed.length > 0) {
      parsed.forEach(u => {
        if (u && (u.id || u.name)) {
          const uid = u.id || u.name;
          activeOnlineUsersMap.set(uid, {
            id: uid,
            name: u.name,
            avatar: resolveMediaUrl(u.avatar || "/api/animal/snow_leopard"),
            isMe: Boolean(myIdentity && myIdentity.id && uid === myIdentity.id),
            lastSeen: Date.now()
          });
        }
      });
    }
  }
} catch (e) {}
let pendingImage = null;

let activeReply = null;
let allMessages = {};

// Fresh session token on each page load/refresh gives user a new animal and username
let storedSession = (typeof window !== "undefined" && window.__SERVER_IDENTITY && window.__SERVER_IDENTITY.session_id)
  ? window.__SERVER_IDENTITY.session_id
  : ("sess_" + Math.random().toString(36).substring(2, 12) + Math.random().toString(36).substring(2, 12));
try {
  document.cookie = `session_id=${storedSession}; path=/; max-age=3600; SameSite=Lax`;
} catch (e) {}

// Early fetch to resolve identity over HTTP/2 immediately without waiting for WebSocket handshake
function fetchEarlyMyIdentity() {
  if (myIdentity && myIdentity.id && myIdentity.name && myIdentity.name !== "Animal") {
    updateMyIdentityUI();
    return;
  }
  const sessionParam = storedSession ? `?session_id=${encodeURIComponent(storedSession)}` : '';
  fetch(`/api/my_identity${sessionParam}`)
    .then(r => {
      if (!r.ok && (r.status === 502 || r.status === 503 || r.status === 504)) {
        consecutiveOfflineFailures++;
        if (typeof checkServerHealth === "function") {
          checkServerHealth().then(isUp => { if (!isUp && typeof showServerOfflineScreen === "function") showServerOfflineScreen(); });
        }
      }
      return r.json();
    })
    .then(data => {
      if (data && data.status === "ok" && data.anon_name) {
        myIdentity = {
          name: data.anon_name,
          avatar: resolveMediaUrl(data.avatar_url),
          id: data.public_id,
          sci_name: data.sci_name || "",
          is_vip: Boolean(data.is_vip),
          is_reserved: Boolean(data.is_reserved),
          features: data.premium_features || []
        };
        updateMyIdentityUI();
      }
    })
    .catch(() => {
      consecutiveOfflineFailures++;
      if (typeof checkServerHealth === "function") {
        checkServerHealth().then(isUp => { if (!isUp && typeof showServerOfflineScreen === "function") showServerOfflineScreen(); });
      }
    });
}
try { fetchEarlyMyIdentity(); } catch (e) {}

const defaultMainTitle = (window.COLLEGE_CONFIG && window.COLLEGE_CONFIG.title) ? window.COLLEGE_CONFIG.title : "Public Anonymous Board";
const defaultMainSubtitle = (window.COLLEGE_CONFIG && window.COLLEGE_CONFIG.subtitle) ? window.COLLEGE_CONFIG.subtitle : "100% Anonymous // No registration // Speak freely";

const PUBLIC_STREAMS = {
  "main": { id: "main", name: "Public Board", title: defaultMainTitle, subtitle: defaultMainSubtitle, icon: "broadcast-beacon" },
  "cse": { id: "cse", name: "CSE Stream", title: "Computer Science & Engineering", subtitle: "Anonymous Stream for CSE // Code, projects & campus banter", icon: "cyber-core" },
  "ece": { id: "ece", name: "Electronics Stream", title: "Electronics & Communication", subtitle: "Anonymous Stream for ECE & EEE // Signals, silicon & chatter", icon: "rf-wave" },
  "mech": { id: "mech", name: "Mechanical Stream", title: "Mechanical Engineering", subtitle: "Anonymous Stream for Mech & Auto // Gears, CAD & campus talk", icon: "dual-gears" },
  "civil": { id: "civil", name: "Civil Stream", title: "Civil Engineering", subtitle: "Anonymous Stream for Civil & Infra // Structures & college life", icon: "structural-arch" },
  "faculty": { id: "faculty", name: "Faculty", title: "Faculty & Academics", subtitle: "Anonymous Discussion on Academics, Exams & Professors", icon: "academic-crest" },
  "hostel": { id: "hostel", name: "Hostel", title: "Hostel & Campus Life", subtitle: "Anonymous Discussion on Hostels, Mess & Late Night Hangouts", icon: "night-lantern" }
};

let currentRoom = "main";
let activeRooms = (function() {
  try {
    const raw = localStorage.getItem("my_user_rooms");
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object") return parsed;
    }
  } catch (e) {}
  return {};
})();
let unreadRooms = {};
let currentInviteId = null;
let currentProfileTarget = null;
let activeDirectChatRoomId = null;
let activeDirectChatPartner = null;
let directChatUnreadCount = 0;

function updateDirectChatTabUI() {
  const topBtn = document.getElementById("btn-top-direct-chat");
  const topLabel = document.getElementById("direct-chat-tab-label");
  const topBadge = document.getElementById("direct-chat-tab-badge");

  const leftSection = document.getElementById("sidebar-direct-chat-section");
  const leftBtn = document.getElementById("leftbar-btn-direct-chat");
  const leftLabel = document.getElementById("leftbar-direct-chat-label");
  const leftBadge = document.getElementById("leftbar-direct-chat-badge");

  const hamItem = document.getElementById("hamburger-item-direct-chat");
  const hamLabel = document.getElementById("hamburger-direct-chat-label");
  const hamBadge = document.getElementById("hamburger-direct-chat-badge");

  if (!activeDirectChatRoomId) {
    if (topBtn) topBtn.style.display = "none";
    if (leftSection) leftSection.style.display = "none";
    if (hamItem) hamItem.style.display = "none";
    return;
  }

  const partnerName = activeDirectChatPartner ? (activeDirectChatPartner.anon_name || "Partner") : "1-to-1";
  const displayLabel = partnerName.length > 12 ? (partnerName.substring(0, 11) + "...") : partnerName;
  const isCurrentlyInDirect = (currentRoom === activeDirectChatRoomId);

  if (isCurrentlyInDirect) {
    directChatUnreadCount = 0;
  }

  // Topbar Button
  if (topBtn) {
    topBtn.style.display = "inline-flex";
    if (isCurrentlyInDirect) {
      topBtn.classList.add("active");
    } else {
      topBtn.classList.remove("active");
    }
  }
  if (topLabel) topLabel.textContent = displayLabel;
  if (topBadge) {
    if (directChatUnreadCount > 0 && !isCurrentlyInDirect) {
      topBadge.textContent = directChatUnreadCount > 99 ? "99+" : directChatUnreadCount;
      topBadge.style.display = "inline-flex";
    } else {
      topBadge.style.display = "none";
    }
  }

  // Sidebar Section & Button
  if (leftSection) leftSection.style.display = "block";
  if (leftBtn) {
    if (isCurrentlyInDirect) {
      leftBtn.classList.add("active");
    } else {
      leftBtn.classList.remove("active");
    }
  }
  if (leftLabel) leftLabel.textContent = partnerName;
  if (leftBadge) {
    if (directChatUnreadCount > 0 && !isCurrentlyInDirect) {
      leftBadge.textContent = directChatUnreadCount > 99 ? "99+" : directChatUnreadCount;
      leftBadge.style.display = "inline-flex";
    } else {
      leftBadge.style.display = "none";
    }
  }

  // Hamburger Item
  if (hamItem) {
    hamItem.style.display = "flex";
    if (isCurrentlyInDirect) {
      hamItem.classList.add("active");
    } else {
      hamItem.classList.remove("active");
    }
  }
  if (hamLabel) hamLabel.textContent = partnerName;
  if (hamBadge) {
    if (directChatUnreadCount > 0 && !isCurrentlyInDirect) {
      hamBadge.textContent = directChatUnreadCount > 99 ? "99+" : directChatUnreadCount;
      hamBadge.style.display = "inline-flex";
    } else {
      hamBadge.style.display = "none";
    }
  }
}

function switchToActiveDirectChat() {
  if (!activeDirectChatRoomId) {
    showToast("No active 1-on-1 private chat found.", "info");
    return;
  }
  directChatUnreadCount = 0;
  switchRoom(activeDirectChatRoomId);
  updateDirectChatTabUI();
}

window.switchToActiveDirectChat = switchToActiveDirectChat;
window.updateDirectChatTabUI = updateDirectChatTabUI;

function renderIcon(name, extraClass = '', extraAttrs = '') {
  return `<svg class="ui-icon ${extraClass}" aria-hidden="true" ${extraAttrs}><use href="#icon-${name}" xlink:href="#icon-${name}"></use></svg>`;
}

function getUserColorIndex(str) {
  if (!str) return 0;
  let hash = 0;
  for (let i = 0; i < str.length; i++) {
    hash = ((hash << 5) - hash) + str.charCodeAt(i);
    hash |= 0;
  }
  return Math.abs(hash) % 16;
}

function parseUtcDate(isoStr) {
  if (!isoStr) return new Date();
  if (isoStr instanceof Date) return isoStr;
  let str = String(isoStr).trim();
  if (!str) return new Date();
  if (!str.endsWith('Z') && !str.includes('+') && !/[-+]\d{2}:\d{2}$/.test(str)) {
    str += 'Z';
  }
  const d = new Date(str);
  return isNaN(d.getTime()) ? new Date(isoStr) : d;
}

function formatRelativeTime(isoStr) {
  if (!isoStr) return "Just now";
  try {
    const d = parseUtcDate(isoStr);
    const now = new Date();
    const diffSecs = Math.max(0, Math.floor((now.getTime() - d.getTime()) / 1000));

    if (diffSecs < 45) return "Just now";
    if (diffSecs < 3600) {
      const mins = Math.floor(diffSecs / 60);
      return `${mins} ${mins === 1 ? 'min' : 'mins'} ago`;
    }
    if (diffSecs < 86400) {
      const hours = Math.floor(diffSecs / 3600);
      return `${hours} ${hours === 1 ? 'hr' : 'hrs'} ago`;
    }
    if (diffSecs < 2592000) { // 30 days
      const days = Math.floor(diffSecs / 86400);
      return `${days} ${days === 1 ? 'day' : 'days'} ago`;
    }
    if (diffSecs < 31536000) { // 365 days
      const months = Math.floor(diffSecs / 2592000);
      return `${months} ${months === 1 ? 'month' : 'months'} ago`;
    }
    const years = Math.floor(diffSecs / 31536000);
    return `${years} ${years === 1 ? 'year' : 'years'} ago`;
  } catch (e) {
    return formatCleanTime(isoStr);
  }
}

function formatCleanTime(isoStr) {
  const d = parseUtcDate(isoStr);
  let hours = d.getHours();
  const minutes = String(d.getMinutes()).padStart(2, '0');
  const ampm = hours >= 12 ? 'PM' : 'AM';
  hours = hours % 12;
  hours = hours ? hours : 12;
  return `${hours}:${minutes} ${ampm}`;
}

const formatTime = formatRelativeTime;

function syncOnlineUsersFromServer(users) {
  if (!Array.isArray(users)) return;
  const serverUsers = new Map();
  
  // 1. Add current user
  if (myIdentity && myIdentity.name) {
    const myUid = myIdentity.id || "me";
    serverUsers.set(myUid, {
      id: myUid,
      name: myIdentity.name,
      avatar: resolveMediaUrl(myIdentity.avatar || "/api/animal/snow_leopard"),
      isMe: true,
      lastSeen: Date.now()
    });
  }

  // 2. Add all live users reported by server
  users.forEach(u => {
    if (u && (u.anon_name || u.name)) {
      const uid = u.public_id || u.id || u.anon_name || u.name;
      const isMyId = Boolean(myIdentity && myIdentity.id && uid === myIdentity.id);
      serverUsers.set(uid, {
        id: uid,
        name: isMyId && myIdentity.name ? myIdentity.name : (u.anon_name || u.name),
        avatar: resolveMediaUrl(u.anon_avatar || u.avatar_url || "/api/animal/snow_leopard"),
        isMe: isMyId,
        lastSeen: Date.now()
      });
    }
  });

  // Clear obsolete temporary "me" key if real ID is established
  if (myIdentity && myIdentity.id && serverUsers.has("me")) {
    serverUsers.delete("me");
  }

  // Lightweight fingerprint comparison to prevent unnecessary DOM wipes & localStorage serialization
  const fpArr = [];
  for (const [uid, user] of serverUsers) {
    fpArr.push(`${uid}:${user.name}:${user.avatar}`);
  }
  fpArr.sort();
  const currentFp = fpArr.join("|");
  if (currentFp === window._lastOnlineUsersFingerprint) {
    return;
  }
  window._lastOnlineUsersFingerprint = currentFp;

  activeOnlineUsersMap = serverUsers;
  try {
    const listToSave = Array.from(serverUsers.values()).map(u => ({
      id: u.id,
      name: u.name,
      avatar: u.avatar,
      isMe: u.isMe
    }));
    localStorage.setItem("cached_online_users", JSON.stringify(listToSave));
  } catch (e) {}
  renderOnlineUsersList();
}

async function fetchOnlineUsersList() {
  try {
    const res = await fetch("/api/online_users");
    if (!res.ok) return;
    const data = await res.json();
    if (data.status === "ok" && Array.isArray(data.users)) {
      syncOnlineUsersFromServer(data.users);
    }
  } catch (e) {
    console.error("fetchOnlineUsersList error:", e);
  }
}

function trackOnlineUser(user) {
  if (!user) return;
  const name = user.name || user.anon_name;
  if (!name) return;
  const uid = user.id || user.public_id || name;
  const isMyId = Boolean(user.isMe || (myIdentity && myIdentity.id && uid === myIdentity.id));

  // If this is me and we have real ID, remove placeholder "me"
  if (isMyId && myIdentity && myIdentity.id) {
    activeOnlineUsersMap.delete("me");
  }

  activeOnlineUsersMap.set(uid, {
    id: uid,
    name: isMyId && myIdentity && myIdentity.name ? myIdentity.name : name,
    avatar: resolveMediaUrl(user.avatar || user.anon_avatar || user.avatar_url || "/api/animal/snow_leopard"),
    isMe: isMyId,
    lastSeen: Date.now()
  });
  renderOnlineUsersList();
}

function renderOnlineUsersList() {
  const container = document.getElementById("online-users-list");
  if (!container) return;

  if (myIdentity && myIdentity.name) {
    if (myIdentity.id) {
      activeOnlineUsersMap.delete("me");
      activeOnlineUsersMap.set(myIdentity.id, {
        id: myIdentity.id,
        name: myIdentity.name,
        avatar: resolveMediaUrl(myIdentity.avatar || "/api/animal/snow_leopard"),
        isMe: true,
        lastSeen: Date.now()
      });
    } else if (!activeOnlineUsersMap.has("me")) {
      activeOnlineUsersMap.set("me", {
        id: "me",
        name: myIdentity.name,
        avatar: resolveMediaUrl(myIdentity.avatar || "/api/animal/snow_leopard"),
        isMe: true,
        lastSeen: Date.now()
      });
    }
  }

  const users = Array.from(activeOnlineUsersMap.values());
  if (users.length === 0) {
    container.innerHTML = `
      <div class="online-user-row">
        <div class="online-user-avatar-wrap">
          <img src="/static/animals/snow_leopard.jpg" class="online-user-avatar-img" alt="Connecting">
          <span class="online-user-status-dot" style="background: var(--text-muted);"></span>
        </div>
        <span class="online-user-name">Connecting...</span>
      </div>
    `;
    return;
  }

  // Deduplicate and sort: current user (You) first, then alphabetical
  users.sort((a, b) => {
    if (a.isMe && !b.isMe) return -1;
    if (!a.isMe && b.isMe) return 1;
    return a.name.localeCompare(b.name);
  });

  // Build rows using data-* attributes so u.id / u.avatar are never interpolated
  // into JavaScript string literals (fixes DOM-XSS F-005).
  container.innerHTML = users.map(u => {
    const avatarSrc = resolveMediaUrl(u.avatar || "/api/animal/snow_leopard");
    return `
      <div class="online-user-row js-online-user-row"
           data-uid="${escapeHtml(String(u.id ?? ''))}"
           data-name="${escapeHtml(u.name ?? '')}"
           data-avatar="${escapeHtml(String(u.avatar ?? ''))}"
           title="View profile">
        <div class="online-user-avatar-wrap">
          <img src="${avatarSrc}" class="online-user-avatar-img" alt="${escapeHtml(u.name)}" onerror="this.onerror=null;this.src=FALLBACK_AVATAR_URL">
          <span class="online-user-status-dot"></span>
        </div>
        <span class="online-user-name">${escapeHtml(u.name)}${u.isMe ? ' <span class="online-tag-you">(You)</span>' : ''}</span>
      </div>
    `;
  }).join('');

  // Delegated listener: reads data-* attributes — no JS-string injection possible.
  container.querySelectorAll('.js-online-user-row').forEach(row => {
    row.addEventListener('click', () => {
      showUserProfileModal(
        row.dataset.uid,
        row.dataset.name,
        row.dataset.avatar,
        '', '', ''
      );
    });
  });
}

function extractMediaUrlFromText(text) {
  if (!text || typeof text !== "string") return null;
  const trimmed = text.trim();
  const pattern = /(https?:\/\/[^\s<>"'&]+?\.(?:gif|webp|png|jpe?g|svg)(?:\?[^\s<>"'&]*)?|https?:\/\/(?:[a-zA-Z0-9.-]+\.)?(?:tenor\.com|giphy\.com|klipy\.com)\/[^\s<>"'&]+)/i;
  const match = trimmed.match(pattern);
  return match ? match[1] : null;
}

function formatMessageText(raw) {
  if (!raw) return '';
  const lines = raw.split('\n');
  const parsed = lines.map(line => {
    let esc = escapeHtml(line);

    if (esc.startsWith('&gt;')) {
      return `<span class="greentext">${esc}</span>`;
    }

    const trimmed = esc.trim();
    const mediaUrl = extractMediaUrlFromText(trimmed);
    if (mediaUrl && (trimmed === mediaUrl || trimmed.startsWith("http"))) {
      const lower = mediaUrl.toLowerCase();
      const isSticker = lower.includes("sticker") || lower.endsWith(".svg");
      const isGif = lower.includes(".gif") || lower.includes("tenor.com") || lower.includes("giphy.com");
      const wrapClass = isSticker ? "chat-sticker-wrap" : (isGif ? "chat-gif-wrap" : "chat-image-wrap");
      const imgClass = isSticker ? "chat-sticker-img" : (isGif ? "chat-gif-img" : "chat-attached-image");
      return `<div class="${wrapClass}"><img class="${imgClass}" src="${mediaUrl}" data-full="${mediaUrl}" alt="Media" loading="lazy" onclick="toggleExpandImage(this)"></div>`;
    }

    esc = esc.replace(/\[spoiler\]([\s\S]*?)\[\/spoiler\]/gi, '<span class="spoiler-text">$1</span>');
    return esc;
  });
  return parsed.join('<br>');
}

/* =========================================================
   SERVER OFFLINE & INTERACTIVE RECOVERY ENGINE
   ========================================================= */

let isServerOffline = false;
let offlineRecoveryTimer = null;
let consecutiveOfflineFailures = 0;

function showServerOfflineScreen() {
  if (isServerOffline) return;
  isServerOffline = true;
  const screen = document.getElementById("server-offline-screen");
  if (screen) {
    screen.style.display = "flex";
    void screen.offsetWidth;
    screen.classList.add("is-active");
  }
  startOfflineRecoveryPoller();
}

function hideServerOfflineScreen() {
  if (!isServerOffline) return;
  isServerOffline = false;
  consecutiveOfflineFailures = 0;
  if (offlineRecoveryTimer) {
    clearInterval(offlineRecoveryTimer);
    offlineRecoveryTimer = null;
  }
  const screen = document.getElementById("server-offline-screen");
  if (screen) {
    screen.classList.remove("is-active");
    setTimeout(() => {
      if (!isServerOffline) screen.style.display = "none";
    }, 250);
  }
}

async function checkServerHealth() {
  try {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 3500);
    const targetUrl = (BACKEND_BASE ? BACKEND_BASE : '') + "/api/colleges?_t=" + Date.now();
    const res = await _origFetch(targetUrl, {
      method: "GET",
      cache: "no-store",
      signal: controller.signal
    });
    clearTimeout(timeoutId);
    return Boolean(res && res.ok);
  } catch (e) {
    return false;
  }
}

async function retryServerConnection() {
  const retryBtn = document.getElementById("btn-server-offline-retry");
  const retryText = document.getElementById("server-offline-retry-text");
  const statusText = document.getElementById("server-offline-status-text");
  if (retryBtn) retryBtn.disabled = true;
  if (retryText) retryText.textContent = "Checking...";
  if (statusText) statusText.textContent = "Pinging server...";

  const isUp = await checkServerHealth();
  if (isUp) {
    if (statusText) statusText.textContent = "Server is back online! Reconnecting...";
    setTimeout(() => {
      hideServerOfflineScreen();
      initWebSocket();
      if (typeof loadMessages === "function") loadMessages(currentRoom || "main");
      if (typeof loadRooms === "function") loadRooms();
      if (typeof showToast === "function") {
        showToast("Connected to server!", "success", 3000);
      }
      if (retryBtn) retryBtn.disabled = false;
      if (retryText) retryText.textContent = "Retry";
    }, 400);
  } else {
    if (statusText) statusText.textContent = "Server is still offline. Try playing games above!";
    setTimeout(() => {
      if (retryBtn) retryBtn.disabled = false;
      if (retryText) retryText.textContent = "Retry";
    }, 1000);
  }
}

function startOfflineRecoveryPoller() {
  if (offlineRecoveryTimer) clearInterval(offlineRecoveryTimer);
  offlineRecoveryTimer = setInterval(async () => {
    if (!isServerOffline) {
      clearInterval(offlineRecoveryTimer);
      offlineRecoveryTimer = null;
      return;
    }
    const isUp = await checkServerHealth();
    if (isUp) {
      hideServerOfflineScreen();
      initWebSocket();
      if (typeof loadMessages === "function") loadMessages(currentRoom || "main");
      if (typeof loadRooms === "function") loadRooms();
      if (typeof showToast === "function") {
        showToast("Server is back online!", "success", 3000);
      }
    }
  }, 4000);
}

window.showServerOfflineScreen = showServerOfflineScreen;
window.hideServerOfflineScreen = hideServerOfflineScreen;
window.retryServerConnection = retryServerConnection;

window.addEventListener("offline", () => {
  showServerOfflineScreen();
});
window.addEventListener("online", () => {
  retryServerConnection();
});

function initWebSocket() {
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;

  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  let wsProto = protocol;
  let wsHost = window.location.host;

  if (BACKEND_BASE) {
    try {
      const u = new URL(BACKEND_BASE);
      wsProto = u.protocol === 'https:' ? 'wss:' : 'ws:';
      wsHost = u.host;
    } catch (e) {
      console.warn("Could not parse BACKEND_BASE for WebSocket:", e);
    }
  }

  const collegeParam = (window.COLLEGE_CONFIG && window.COLLEGE_CONFIG.id) ? `&college=${encodeURIComponent(window.COLLEGE_CONFIG.id)}` : '';
  const curW = userWalletAddress || currentWalletAddress || localStorage.getItem("anonchat_wallet_addr") || '';
  const walletParam = curW ? `&wallet_address=${encodeURIComponent(curW)}` : '';
  const curVip = localStorage.getItem("anon_vip_token") || '';
  const vipParam = curVip ? `&vip_token=${encodeURIComponent(curVip)}` : '';
  const wsUrl = `${wsProto}//${wsHost}/ws?session_id=${encodeURIComponent(storedSession)}${collegeParam}${walletParam}${vipParam}`;

  try {
    ws = new WebSocket(wsUrl);
  } catch (err) {
    console.error("WS init exception:", err);
    consecutiveOfflineFailures++;
    checkServerHealth().then(isUp => {
      if (!isUp) showServerOfflineScreen();
    });
    clearTimeout(reconnectTimer);
    reconnectTimer = setTimeout(initWebSocket, 2000);
    return;
  }

  ws.onopen = () => {
    console.log("Connected to /anon/");
    consecutiveOfflineFailures = 0;
    hideServerOfflineScreen();
    if (currentRoom) {
      try {
        ws.send(JSON.stringify({ action: "join_room", room_id: currentRoom }));
      } catch (e) {}
    }
    if (typeof startAdaptivePollers === "function") startAdaptivePollers();
  };

  ws.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data);
      handleWSEvent(data);
    } catch (e) {
      console.error("WS error", e);
    }
  };

  ws.onerror = (err) => {
    console.warn("WS error:", err);
    consecutiveOfflineFailures++;
    if (consecutiveOfflineFailures >= 2) {
      checkServerHealth().then(isUp => {
        if (!isUp) showServerOfflineScreen();
      });
    }
  };

  ws.onclose = () => {
    clearTimeout(reconnectTimer);
    reconnectTimer = setTimeout(initWebSocket, 2000);
    if (typeof startAdaptivePollers === "function") startAdaptivePollers();

    consecutiveOfflineFailures++;
    if (consecutiveOfflineFailures >= 2) {
      checkServerHealth().then(isUp => {
        if (!isUp) showServerOfflineScreen();
      });
    }
  };
}

function handleWSEvent(data) {
  if (data.type === "online_count") {
    const onlineEl = document.getElementById("online-count");
    if (onlineEl) onlineEl.innerHTML = `<span class="online-pulse-dot"></span> ${data.count} Online`;
    if (Array.isArray(data.users)) {
      syncOnlineUsersFromServer(data.users);
    } else {
      fetchOnlineUsersList();
    }
  } else if (data.type === "online_users") {
    if (Array.isArray(data.users)) {
      syncOnlineUsersFromServer(data.users);
    } else {
      fetchOnlineUsersList();
    }
  } else if (data.type === "my_identity") {
    myIdentity = {
      name: data.anon_name,
      avatar: resolveMediaUrl(data.avatar_url),
      id: data.public_id,
      sci_name: data.sci_name || "",
      is_vip: Boolean(data.is_vip),
      is_reserved: Boolean(data.is_reserved),
      features: data.premium_features || []
    };
    isHost = window.ANONCHAT_FORCE_USER_MODE ? false : Boolean(data.is_host);
    if (data.is_vip) {
      isIpPremium = true;
    }
    if (data.wallet_address) {
      currentWalletAddress = data.wallet_address;
      userWalletAddress = data.wallet_address;
      localStorage.setItem("anonchat_wallet_addr", data.wallet_address);
      document.cookie = `anon_wallet=${encodeURIComponent(data.wallet_address)}; path=/; max-age=31536000; SameSite=Lax`;
      const wEl = document.getElementById("web3-wallet-address");
      if (wEl) wEl.textContent = data.wallet_address;
      const wDot = document.getElementById("web3-status-dot");
      if (wDot) wDot.style.background = "#10b981";
      const apkInput = document.getElementById("apk-claim-wallet-input");
      if (apkInput && !apkInput.value) apkInput.value = data.wallet_address;
      if (typeof fetchActBalance === "function") fetchActBalance();
    }
    updateMyIdentityUI();
    renderOnlineUsersList();
    fetchOnlineUsersList();
    loadRooms();
  } else if (data.type === "wallet_connected") {
    if (data.wallet_address) {
      userWalletAddress = data.wallet_address;
      currentWalletAddress = data.wallet_address;
      localStorage.setItem("anonchat_wallet_addr", data.wallet_address);
      updateWeb3UI();
      if (typeof fetchActBalance === "function") fetchActBalance();
      showToast(`🎉 Wallet connected: ${data.wallet_address.slice(0, 6)}...${data.wallet_address.slice(-4)}`, "success", 4000);
    }
  } else if (data.type === "system_broadcast" || data.action === "system_broadcast" || data.type === "broadcast" || data.event === "system_broadcast") {
    displaySystemBroadcastBanner(data.data || data);
  } else if (data.type === "premium_activated") {
    if (myIdentity) {
      myIdentity.is_vip = true;
      myIdentity.is_reserved = true;
      if (data.reserved_handle) myIdentity.name = data.reserved_handle;
      if (data.reserved_avatar) myIdentity.avatar = resolveMediaUrl(data.reserved_avatar);
    }
    isIpPremium = true;
    updateMyIdentityUI();
    showToast("👑 Permanent Identity locked to this IP! Your handle is unique and reserved.", "success", 5000);
  } else if (data.type === "room_persistence_activated") {
    if (activeRooms[data.room_id]) {
      activeRooms[data.room_id].is_persistent = 1;
      activeRooms[data.room_id].persistent_until = new Date(Date.now() + 10 * 86400 * 1000).toISOString();
    }
    if (currentRoom === data.room_id) {
      updatePrivateRoomBanner();
    }
    showToast("🛡️ 10-day room persistence activated! This chat will not be deleted on disconnect.", "success", 5000);
    closeModals();
  } else if (data.type === "room_customized") {
    if (activeRooms[data.room_id]) {
      activeRooms[data.room_id].name = data.new_name;
      activeRooms[data.room_id].is_persistent = 1;
      activeRooms[data.room_id].persistent_until = new Date(Date.now() + 10 * 86400 * 1000).toISOString();
    }
    if (currentRoom === data.room_id) {
      updatePrivateRoomBanner();
    }
    showToast(`✨ Group renamed to "${data.new_name}" with 10-day persistence!`, "success", 5000);
    closeModals();
  } else if (data.type === "room_renamed") {
    if (activeRooms[data.room_id]) {
      activeRooms[data.room_id].name = data.new_name;
      if (data.room) {
        activeRooms[data.room_id] = Object.assign({}, activeRooms[data.room_id], data.room);
      }
    }
    renderRoomChips();
    if (currentRoom === data.room_id) {
      updatePrivateRoomBanner();
    }
    showToast(`✨ Group renamed to "${data.new_name}"`, "success", 4000);
    closeModals();
  } else if (data.type === "private_agreement_updated") {

    if (data.room_id === currentRoom) {
      roomAgreementData = data.agreement;
      if (typeof renderRoomAgreementUI === "function") {
        renderRoomAgreementUI();
      }
    }
  } else if (data.type === "new_message" || (data.post_num && data.content && !data.type)) {
    const msg = data.message || data;
    const msgRoom = msg.room_id || "main";
    if (msgRoom === currentRoom) {
      const isScrolledUp = typeof getScrollBottomDistance === "function" ? getScrollBottomDistance() > 90 : false;
      const isMyMessage = Boolean(
        (msg.public_id && myIdentity && msg.public_id === myIdentity.id) ||
        msg.is_me ||
        msg.is_optimistic ||
        (msg.session_id && myIdentity && msg.session_id === myIdentity.session_id)
      );
      
      let optimisticCard = null;
      if (isMyMessage) {
        optimisticCard = document.querySelector(`.chat-box[data-optimistic="true"]`);
      }

      if (optimisticCard) {
        optimisticCard.removeAttribute("data-optimistic");
        optimisticCard.classList.remove("is-optimistic-post");
        optimisticCard.id = `post-${msg.post_num}`;
        optimisticCard.setAttribute("data-post-num", msg.post_num);
        const timeEl = optimisticCard.querySelector(".chat-time");
        if (timeEl && msg.created_at) timeEl.innerText = typeof formatCleanTime === "function" ? formatCleanTime(msg.created_at) : formatTime(msg.created_at);
        const dpImg = optimisticCard.querySelector(".chat-dp");
        const authorHandle = optimisticCard.querySelector(".chat-author-handle");
        const effectiveAvatar = resolveMediaUrl((myIdentity && myIdentity.avatar) ? myIdentity.avatar : (msg.anon_avatar || FALLBACK_AVATAR_URL));
        if (dpImg && effectiveAvatar) {
          dpImg.src = effectiveAvatar;
        }
        const effectiveName = (myIdentity && myIdentity.name) ? myIdentity.name : (msg.anon_name || "Anonymous");
        if (authorHandle) {
          authorHandle.textContent = `@${effectiveName.replace(/^@/, '')}`;
        }
        allMessages[msg.post_num] = msg;
      } else {
        renderPost(msg, false);
      }

      if (isMyMessage) {
        unreadScrolledUpCount = 0;
        scrollToBottom(false);
        setTimeout(() => scrollToBottom(false), 50);
        setTimeout(() => scrollToBottom(false), 180);
      } else if (isScrolledUp) {
        unreadScrolledUpCount++;
        if (typeof updateScrollBottomButton === "function") {
          updateScrollBottomButton();
        }
      } else {
        scrollToBottom(true);
      }
    } else {
      unreadRooms[msgRoom] = (unreadRooms[msgRoom] || 0) + 1;
      renderRoomChips();
      if (activeDirectChatRoomId && msgRoom === activeDirectChatRoomId) {
        directChatUnreadCount++;
        updateDirectChatTabUI();
        const senderName = msg.anon_name || "Partner";
        const contentSnippet = (msg.content || (msg.image_path ? "Sent an attachment" : "New message")).substring(0, 50);
        showToast(`💬 1-on-1 from ${senderName}: ${contentSnippet}`, "info", 4500);
      }
    }
  } else if (data.type === "wallet_linked") {

    document.querySelectorAll(`[data-post-num]`).forEach(card => {
      const msg = allMessages[card.getAttribute("data-post-num")];
      if (msg && msg.public_id === data.public_id) {
        msg.is_vip = true;
        msg.wallet_address = data.wallet_address;
        card.classList.add("is-vip-post");
      }
    });
  } else if (data.type === "post_tipped") {
    const card = document.getElementById(`post-${data.post_num}`);
    if (card) {
      let tipBadge = card.querySelector(".post-tip-badge");
      if (!tipBadge) {
        tipBadge = document.createElement("span");
        tipBadge.className = "post-tip-badge";
        const headerNames = card.querySelector(".chat-header > div");
        if (headerNames) headerNames.appendChild(tipBadge);
      }
      tipBadge.innerHTML = `🪙 +${escapeHtml(data.amount)} ${escapeHtml(data.token_symbol || 'AFTER')}`;
    }
    showToast(`🎉 Post #${data.post_num} was tipped ${data.amount} ${data.token_symbol || 'AFTER'}!`, "info", 4000);
  } else if (data.type === "private_chat_invite") {
    currentInviteId = data.invite_id;
    const titleEl = document.getElementById("invite-header-title");
    const textEl = document.getElementById("invite-text");
    const acceptBtn = document.getElementById("btn-invite-accept");
    const iconEl = document.getElementById("invite-icon");

    if (data.is_random_match) {
      if (titleEl) titleEl.innerText = "Random Match Request 🎲";
      if (textEl) textEl.innerText = "wants to chat privately with you! (Matched via Find Someone)";
      if (acceptBtn) acceptBtn.innerHTML = `${renderIcon('serendipity', 'ui-icon-xs')} <span>Accept & Chat</span>`;
      if (iconEl) iconEl.innerHTML = renderIcon('serendipity', 'ui-icon-md');
    } else if (data.is_group) {
      if (titleEl) titleEl.innerText = "Group Chat Invitation";
      if (textEl) textEl.innerHTML = `invited you to join <strong>${escapeHtml(data.room_name || 'the private group')}</strong>.`;
      if (acceptBtn) acceptBtn.innerHTML = `${renderIcon('constellation', 'ui-icon-xs')} <span>Accept & Join</span>`;
      if (iconEl) iconEl.innerHTML = renderIcon('constellation', 'ui-icon-md');
    } else {
      if (titleEl) titleEl.innerText = "Private Chat Request";
      if (textEl) textEl.innerText = "wants to start a 1-on-1 private chat with you.";
      if (acceptBtn) acceptBtn.innerHTML = `${renderIcon('message-square', 'ui-icon-xs')} <span>Accept & Chat</span>`;
      if (iconEl) iconEl.innerHTML = renderIcon('message-square', 'ui-icon-md');
    }

    const invNameEl = document.getElementById("invite-name");
    if (invNameEl) {
      invNameEl.innerText = data.from_name;
      const invColor = getUserColorIndex(data.from_public_id || data.from_name);
      invNameEl.className = `user-color-${invColor}`;
    }
    const invAvatar = document.getElementById("invite-avatar");
    if (invAvatar) invAvatar.src = resolveMediaUrl(data.from_avatar);
    document.getElementById("modal-invite").style.display = "flex";
  } else if (data.type === "private_chat_sent") {
    if (data.is_group) {
      showToast(`Invitation sent to ${data.target_name}! They will join once they accept.`, "info");
    } else {
      showToast(`Private chat request sent to ${data.target_name}! Waiting for them to accept...`, "info");
    }
  } else if (data.type === "private_chat_declined") {
    showToast(`${data.declined_by} declined the invitation.`, "warning");
  } else if (data.type === "find_someone_result") {
    showToast(data.message, data.success ? "success" : "warning", 4500);
  } else if (data.type === "room_deleted") {
    delete activeRooms[data.room_id];
    delete unreadRooms[data.room_id];
    if (typeof removeUserRoom === "function") {
      removeUserRoom(data.room_id);
    }
    if (localStorage.getItem("active_room_id") === data.room_id) {
      localStorage.removeItem("active_room_id");
    }
    renderRoomChips();
    if (typeof renderCampusGroupsDrawer === "function") {
      renderCampusGroupsDrawer();
    }
    if (currentRoom === data.room_id || data.redirect_room === "main") {
      switchRoom("main");
      showToast(data.reason || `Group was closed. Redirected to Public Board.`, "warning", 5000);
    }
    const modalHost = document.getElementById("modal-host");
    if (modalHost && modalHost.style.display === "flex") {
      loadHostGroups();
    }
  } else if (data.type === "direct_chat_ended") {
    const endedRoomId = data.room_id;
    delete activeRooms[endedRoomId];
    delete unreadRooms[endedRoomId];
    if (typeof removeUserRoom === "function") {
      removeUserRoom(endedRoomId);
    }
    if (localStorage.getItem("active_room_id") === endedRoomId) {
      localStorage.removeItem("active_room_id");
    }
    if (activeDirectChatRoomId === endedRoomId) {
      activeDirectChatRoomId = null;
      activeDirectChatPartner = null;
      directChatUnreadCount = 0;
      updateDirectChatTabUI();
    }
    renderRoomChips();
    if (typeof renderCampusGroupsDrawer === "function") {
      renderCampusGroupsDrawer();
    }
    if (currentRoom === endedRoomId) {
      const container = document.getElementById("chat-container") || document.getElementById("posts-container");
      if (container) {
        const noticeEl = document.createElement("div");
        noticeEl.className = "direct-chat-ended-notice";
        noticeEl.innerHTML = `
          <svg class="ui-icon ui-icon-md" aria-hidden="true"><use href="#icon-log-out"></use></svg>
          <div class="direct-chat-ended-title">1-on-1 Chat Ended</div>
          <div class="direct-chat-ended-desc">${escapeHtml(data.message || "Your 1-on-1 chat partner has disconnected. The live connection was closed.")}</div>
          <button type="button" class="btn-top" onclick="switchRoom('main')" style="margin-top:8px; background:var(--btn-submit); color:var(--btn-submit-text); border:none; padding:8px 18px; border-radius:9999px; font-weight:600; cursor:pointer;">
            Return to Public Board
          </button>
        `;
        container.appendChild(noticeEl);
        scrollToBottom(true);
      }
      showToast(data.message || "1-on-1 private chat ended.", "warning", 5000);
      setTimeout(() => {
        if (currentRoom === endedRoomId) {
          switchRoom("main");
        }
      }, 3500);
    } else {
      showToast(data.message || "1-on-1 private chat ended.", "info", 4000);
    }
  } else if (data.type === "room_left") {
    delete activeRooms[data.room_id];
    delete unreadRooms[data.room_id];
    if (typeof removeUserRoom === "function") {
      removeUserRoom(data.room_id);
    }
    if (localStorage.getItem("active_room_id") === data.room_id) {
      localStorage.removeItem("active_room_id");
    }
    if (activeDirectChatRoomId === data.room_id) {
      activeDirectChatRoomId = null;
      activeDirectChatPartner = null;
      directChatUnreadCount = 0;
      updateDirectChatTabUI();
    }
    renderRoomChips();
    if (typeof renderCampusGroupsDrawer === "function") {
      renderCampusGroupsDrawer();
    }
    if (currentRoom === data.room_id) {
      switchRoom("main");
      showToast("You left the chat.", "info");
    }
    const modalHost = document.getElementById("modal-host");
    if (modalHost && modalHost.style.display === "flex") {
      loadHostGroups();
    }
  } else if (data.type === "room_joined") {
    if (data.room && data.room.room_id) {
      if ((data.room.created_by && myIdentity && data.room.created_by === myIdentity.id) || (typeof pendingCreatedGroupName !== "undefined" && pendingCreatedGroupName)) {
        if (typeof markRoomAsCreatedByMe === "function") {
          markRoomAsCreatedByMe(data.room.room_id);
        }
        if (typeof pendingCreatedGroupName !== "undefined") {
          pendingCreatedGroupName = null;
        }
      }
      activeRooms[data.room.room_id] = data.room;
      if (typeof saveUserRoom === "function") {
        saveUserRoom(data.room);
      }
      localStorage.setItem("active_room_id", data.room.room_id);
      renderRoomChips();
      if (typeof renderCampusGroupsDrawer === "function") {
        renderCampusGroupsDrawer();
      }
      switchRoom(data.room.room_id);
      if (data.system_message) {
        renderPost(data.system_message, false);
        scrollToBottom(true);
      }
      if (data.room.is_direct || (data.room.room_id && data.room.room_id.startsWith("dm_"))) {
        activeDirectChatRoomId = data.room.room_id;
        if (data.room.members && myIdentity) {
          activeDirectChatPartner = data.room.members.find(m => m.public_id !== myIdentity.id) || null;
        }
        directChatUnreadCount = 0;
        updateDirectChatTabUI();
        showToast("Connected to 1-on-1 private chat!", "success", 3000);
      } else {
        showToast(`Joined group "${data.room.name || 'Group'}"`, "success", 3000);
      }
    }
  } else if (data.type === "room_created") {
    activeRooms[data.room.room_id] = data.room;
    if (typeof pendingCreatedGroupName !== "undefined" && pendingCreatedGroupName) {
      if (typeof markRoomAsCreatedByMe === "function") {
        markRoomAsCreatedByMe(data.room.room_id);
      }
      if (typeof saveUserRoom === "function") {
        saveUserRoom(data.room);
      }
      pendingCreatedGroupName = null;
    }
    renderRoomChips();
    if (typeof renderCampusGroupsDrawer === "function") {
      renderCampusGroupsDrawer();
    }
    if (isHost) {
      showToast(`👁️ Admin: New private group created "${data.room.name}"`, "info", 5000);
      const modalHost = document.getElementById("modal-host");
      if (modalHost && modalHost.style.display === "flex") {
        loadHostGroups();
      }
    }
  } else if (data.type === "room_updated") {
    activeRooms[data.room.room_id] = data.room;
    renderRoomChips();
    if (currentRoom === data.room.room_id) {
      updatePrivateRoomBanner();
      if (data.system_message) {
        renderPost(data.system_message, false);
        scrollToBottom(true);
      }
    }
    if (isHost) {
      const modalHost = document.getElementById("modal-host");
      if (modalHost && modalHost.style.display === "flex") {
        loadHostGroups();
      }
    }
  } else if (data.type === "delete_message" || data.type === "hide_message") {
    const el = document.getElementById(`post-${data.post_num}`);
    if (el) el.remove();
    removePostFromLocalCache(data.post_num);
  } else if (data.type === "posts_deleted") {
    if (Array.isArray(data.post_nums)) {
      data.post_nums.forEach(pn => {
        const el = document.getElementById(`post-${pn}`);
        if (el) el.remove();
        removePostFromLocalCache(pn);
      });
    }
  } else if (data.type === "ai_moderation_event") {
    const ev = data.event || {};
    if (isHost) {
      showToast(`⚠️ Flagged Post #${ev.post_num} (${escapeHtml(ev.anon_name || 'Author')} - ${escapeHtml(ev.ip || '')}): ${escapeHtml(ev.reason || '')} [Warned]`, "warning", 6000);
      incrementAiModBadge();
      appendAiLogToDOM(ev);
    }
  } else if (data.type === "moderation_warning") {
    showModerationWarning(data.reason, data.message);
  } else if (data.type === "purge_ip") {
    document.querySelectorAll(`.chat-box[data-ip="${data.ip}"]`).forEach(el => {
      const pn = el.getAttribute("data-post-num");
      if (pn) removePostFromLocalCache(pn);
      el.remove();
    });
  } else if (data.type === "ban_update" || data.type === "user_banned") {
    if (data.ip) {
      document.querySelectorAll(`.chat-box[data-ip="${data.ip}"]`).forEach(el => {
        const banTag = el.querySelector(".host-ban-tag");
        if (data.banned) {
          if (!banTag) {
            const tag = document.createElement("span");
            tag.className = "host-ban-tag";
            tag.style.color = "var(--danger, #ef4444)";
            tag.style.fontSize = "10px";
            tag.style.marginLeft = "4px";
            tag.textContent = "[BANNED]";
            const hdr = el.querySelector(".chat-header");
            if (hdr) hdr.appendChild(tag);
          }
        } else if (banTag) {
          banTag.remove();
        }
      });
      if (isHost && document.getElementById("modal-host") && document.getElementById("modal-host").style.display === "flex") {
        if (typeof loadHostDevices === "function") loadHostDevices();
      }
    }
  } else if (data.type === "announcement") {
    showAnnouncement(data.text);
  } else if (data.type === "clear_chat") {
    if (!data.room_id || data.room_id === "all" || data.room_id === currentRoom) {
      const stream = document.getElementById("posts-stream");
      if (stream) stream.innerHTML = '';
      allMessages = {};
    }
    try {
      if (!data.room_id || data.room_id === "all") {
        const keysToRemove = [];
        for (let i = 0; i < localStorage.length; i++) {
          const k = localStorage.key(i);
          if (k && k.startsWith("cached_msgs_")) keysToRemove.push(k);
        }
        keysToRemove.forEach(k => localStorage.removeItem(k));
      } else {
        localStorage.removeItem("cached_msgs_" + data.room_id);
      }
    } catch (e) {}
  } else if (data.type === "update_identity") {
    updateHostIdentityInDOM(data.ip, data.real_name);
  } else if (data.type === "pin_update") {
    const el = document.getElementById(`post-${data.post_num}`);
    if (el) {
      const existingBadge = el.querySelector(".pinned-badge");
      if (data.pinned) {
        if (!existingBadge) {
          const hdr = el.querySelector(".chat-header > div");
          if (hdr) {
            const badge = document.createElement("span");
            badge.className = "pinned-badge";
            badge.innerHTML = `${renderIcon('pin', 'ui-icon-xs')} Pinned`;
            hdr.prepend(badge);
          }
        }
      } else if (existingBadge) {
        existingBadge.remove();
      }
    }
  } else if (data.type === "error") {
    showToast(data.message || "Action notification", "warning", 5000);
    if (data.message && data.message.toLowerCase().includes("blocked")) {
      const textarea = document.getElementById("chat-textarea");
      if (textarea) {
        textarea.disabled = true;
        textarea.placeholder = "You have been blocked by the host.";
      }
      const sendBtn = document.querySelector(".btn-bottom-send");
      if (sendBtn) sendBtn.disabled = true;
    }
  }
}

function removePostFromLocalCache(postNum) {
  if (!postNum) return;
  try {
    delete allMessages[postNum];
    const rKey = "cached_msgs_" + (currentRoom || "main");
    const raw = localStorage.getItem(rKey);
    if (raw) {
      let list = JSON.parse(raw);
      if (Array.isArray(list)) {
        list = list.filter(m => m && m.post_num != postNum);
        localStorage.setItem(rKey, JSON.stringify(list));
      }
    }
  } catch (e) {}
}

function playBroadcastChime() {
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    if (ctx.state === 'suspended') {
      ctx.resume();
    }
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();

    osc.type = 'sine';
    osc.frequency.setValueAtTime(587.33, ctx.currentTime);
    osc.frequency.exponentialRampToValueAtTime(880.00, ctx.currentTime + 0.14);

    gain.gain.setValueAtTime(0.18, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.42);

    osc.connect(gain);
    gain.connect(ctx.destination);

    osc.start();
    osc.stop(ctx.currentTime + 0.45);
  } catch (e) {

  }
}

function showAnnouncement(text) {
  if (!text) return;
  displaySystemBroadcastBanner({ message: text, severity: "INFO" });
}

function closeBroadcastModal() {
  if (lastActiveBroadcastKey) {
    dismissSystemBroadcastPopup(lastActiveBroadcastKey);
  }
  const modal = document.getElementById("modal-system-broadcast-popup");
  if (modal) modal.remove();
  const tmpl = document.getElementById("modal-broadcast-popup");
  if (tmpl) tmpl.style.display = "none";
}

function showToast(message, type = "info", duration = 3500) {
  const container = document.getElementById("toast-container");
  if (!container) return;

  const toast = document.createElement("div");
  toast.className = `toast-item toast toast-${type}`;

  let iconName = "message-square";
  if (type === "success") iconName = "check-circle";
  else if (type === "warning") iconName = "shuffle";
  else if (type === "error") iconName = "trash";

  toast.innerHTML = `
    <span style="display:inline-flex; align-items:center; flex-shrink:0;">${renderIcon(iconName, 'ui-icon-sm')}</span>
    <span style="flex:1; line-height:1.4;">${escapeHtml(message)}</span>
  `;

  container.appendChild(toast);

  setTimeout(() => {
    toast.style.opacity = "0";
    toast.style.transform = "translateY(16px) scale(0.96)";
    setTimeout(() => toast.remove(), 260);
  }, duration);
}

let dismissedBroadcastIds = new Set();
let lastActiveBroadcastKey = "";

function getBroadcastCanonicalKey(data) {
  if (!data) return "";
  if (data.broadcast_id) return "bc_" + data.broadcast_id;
  if (data.id) return "bc_" + data.id;
  const msg = (data.message || "").trim();
  let hash = 0;
  for (let i = 0; i < msg.length; i++) {
    hash = ((hash << 5) - hash) + msg.charCodeAt(i);
    hash |= 0;
  }
  return "msg_" + Math.abs(hash);
}

function displaySystemBroadcastBanner(data) {
  if (!data || !data.message) return;
  if (isHost) return; // Host Admin should NOT receive broadcast popups

  const canonicalKey = getBroadcastCanonicalKey(data);
  const rawMsg = (data.message || "").trim();

  // Deduplication: Skip if already dismissed or seen in memory or localStorage
  if (dismissedBroadcastIds.has(canonicalKey) || dismissedBroadcastIds.has(rawMsg)) return;
  try {
    if (localStorage.getItem("anon_dismissed_bc_" + canonicalKey) || localStorage.getItem("anon_seen_bc_" + canonicalKey)) return;
  } catch (e) {}

  // Mark as seen immediately so user refreshing won't get prompted repeatedly
  try {
    localStorage.setItem("anon_seen_bc_" + canonicalKey, Date.now().toString());
  } catch (e) {}

  // Deduplication: If already open and active on screen, do not duplicate
  const existingDyn = document.getElementById("modal-system-broadcast-popup");
  if (existingDyn) {
    if (existingDyn.getAttribute("data-broadcast-key") === canonicalKey) {
      return;
    }
    existingDyn.remove();
  }
  const existingTmpl = document.getElementById("modal-broadcast-popup");
  if (existingTmpl) existingTmpl.style.display = "none";

  lastActiveBroadcastKey = canonicalKey;

  const sev = (data.severity || "INFO").toUpperCase();
  // Neutral obsidian/titanium styling - zero blue tint
  let accentColor = "#ffffff";
  let accentGlow = "rgba(255, 255, 255, 0.08)";
  let badgeBg = "rgba(255, 255, 255, 0.08)";
  let badgeBorder = "rgba(255, 255, 255, 0.22)";
  let badgeText = "#ffffff";
  let iconSvg = `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"></path><path d="M13.73 21a2 2 0 0 1-3.46 0"></path></svg>`;

  if (sev === "WARNING") {
    accentColor = "#f59e0b";
    accentGlow = "rgba(245, 158, 11, 0.25)";
    badgeBg = "rgba(245, 158, 11, 0.12)";
    badgeBorder = "rgba(245, 158, 11, 0.35)";
    badgeText = "#f59e0b";
    iconSvg = `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"></path><line x1="12" y1="9" x2="12" y2="13"></line><line x1="12" y1="17" x2="12.01" y2="17"></line></svg>`;
  } else if (sev === "EMERGENCY") {
    accentColor = "#f43f5e";
    accentGlow = "rgba(244, 63, 94, 0.3)";
    badgeBg = "rgba(244, 63, 94, 0.12)";
    badgeBorder = "rgba(244, 63, 94, 0.35)";
    badgeText = "#f43f5e";
    iconSvg = `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="7.86 2 16.14 2 22 7.86 22 16.14 16.14 22 7.86 22 2 16.14 2 7.86 7.86 2"></polygon><line x1="12" y1="8" x2="12" y2="12"></line><line x1="12" y1="16" x2="12.01" y2="16"></line></svg>`;
  } else if (sev === "MAINTENANCE") {
    accentColor = "#a855f7";
    accentGlow = "rgba(168, 85, 247, 0.25)";
    badgeBg = "rgba(168, 85, 247, 0.12)";
    badgeBorder = "rgba(168, 85, 247, 0.35)";
    badgeText = "#c084fc";
    iconSvg = `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"></path></svg>`;
  }

  // 1. Play Audio Chime & Trigger Haptic Vibration
  playBroadcastChime();
  try {
    if (navigator.vibrate) navigator.vibrate([80, 50, 100]);
  } catch (e) {}

  // 2. Render Modern Sleek Pop-Up Modal Dialog
  const modalOverlay = document.createElement("div");
  modalOverlay.id = "modal-system-broadcast-popup";
  modalOverlay.setAttribute("data-broadcast-key", canonicalKey);
  modalOverlay.style.cssText = `
    position: fixed;
    inset: 0;
    width: 100vw;
    height: 100vh;
    background: rgba(4, 7, 12, 0.82);
    backdrop-filter: blur(12px);
    -webkit-backdrop-filter: blur(12px);
    z-index: 99999999;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 20px;
  `;

  const timeFormatted = formatCleanTime(data.timestamp || data.created_at || new Date().toISOString());

  modalOverlay.innerHTML = `
    <div style="
      background: #0f1318;
      border: 1px solid rgba(255, 255, 255, 0.14);
      border-top: 3px solid ${accentColor};
      border-radius: 16px;
      max-width: 460px;
      width: 100%;
      box-shadow: 0 24px 60px rgba(0, 0, 0, 0.9), 0 0 30px ${accentGlow};
      overflow: hidden;
      display: flex;
      flex-direction: column;
      position: relative;
    ">
      <!-- Header -->
      <div style="padding: 20px 22px 14px; display: flex; align-items: flex-start; justify-content: space-between; gap: 14px;">
        <div style="display: flex; align-items: center; gap: 12px;">
          <div style="
            width: 40px;
            height: 40px;
            border-radius: 10px;
            background: ${badgeBg};
            border: 1px solid ${badgeBorder};
            color: ${accentColor};
            display: flex;
            align-items: center;
            justify-content: center;
            flex-shrink: 0;
          ">
            ${iconSvg}
          </div>
          <div>
            <div style="display: flex; align-items: center; gap: 8px; margin-bottom: 2px;">
              <span style="font-size: 11px; font-weight: 800; text-transform: uppercase; letter-spacing: 0.8px; color: ${badgeText};">
                System Announcement
              </span>
              <span style="font-size: 10px; padding: 2px 7px; border-radius: 20px; background: ${badgeBg}; border: 1px solid ${badgeBorder}; color: ${badgeText}; font-weight: 700;">
                ${sev}
              </span>
            </div>
            <div style="font-size: 11px; color: rgba(255, 255, 255, 0.45); font-family: monospace;">
              ${timeFormatted}
            </div>
          </div>
        </div>
        <button onclick="dismissSystemBroadcastPopup('${canonicalKey}')" style="
          background: rgba(255, 255, 255, 0.06);
          border: 1px solid rgba(255, 255, 255, 0.1);
          color: rgba(255, 255, 255, 0.6);
          width: 30px;
          height: 30px;
          border-radius: 8px;
          display: flex;
          align-items: center;
          justify-content: center;
          cursor: pointer;
          font-size: 14px;
          line-height: 1;
        " aria-label="Close">✕</button>
      </div>

      <!-- Message Body -->
      <div style="
        padding: 6px 22px 20px;
        font-size: 14.5px;
        line-height: 1.6;
        color: #f0f6fc;
        font-weight: 450;
        max-height: 55vh;
        overflow-y: auto;
        word-break: break-word;
        white-space: pre-wrap;
      ">${escapeHtml(data.message)}</div>

      <!-- Footer Action -->
      <div style="
        padding: 14px 22px;
        background: rgba(0, 0, 0, 0.35);
        border-top: 1px solid rgba(255, 255, 255, 0.07);
        display: flex;
        justify-content: flex-end;
        align-items: center;
      ">
        <button onclick="dismissSystemBroadcastPopup('${canonicalKey}')" style="
          background: #ffffff;
          color: #000000;
          border: none;
          border-radius: 8px;
          padding: 9px 22px;
          font-size: 13px;
          font-weight: 700;
          cursor: pointer;
          letter-spacing: 0.2px;
          box-shadow: 0 2px 10px rgba(255, 255, 255, 0.15);
          transition: transform 0.15s ease, filter 0.15s ease;
        " onmouseover="this.style.filter='brightness(0.92)'" onmouseout="this.style.filter='none'">
          Acknowledge & Close
        </button>
      </div>
    </div>
  `;

  document.body.appendChild(modalOverlay);
}

function dismissSystemBroadcastPopup(canonicalKey) {
  if (canonicalKey) {
    dismissedBroadcastIds.add(canonicalKey);
    try {
      localStorage.setItem("anon_dismissed_bc_" + canonicalKey, Date.now().toString());
      localStorage.setItem("anon_seen_bc_" + canonicalKey, Date.now().toString());
    } catch (e) {}
    // Notify server that this client/IP acknowledged the broadcast
    try {
      const rawId = canonicalKey.replace(/^bc_/, "");
      fetch("/api/broadcast/ack", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ broadcast_id: rawId })
      }).catch(() => {});
    } catch (e) {}
  }
  const el = document.getElementById("modal-system-broadcast-popup");
  if (el) el.remove();
  const tmpl = document.getElementById("modal-broadcast-popup");
  if (tmpl) tmpl.style.display = "none";
}

async function checkActiveSystemBroadcast() {
  try {
    const res = await fetch("/api/broadcast/active");
    if (!res.ok) return;
    const data = await res.json();
    if (data && data.status === "ok" && data.broadcast) {
      const bc = data.broadcast;
      const canonicalKey = getBroadcastCanonicalKey(bc);
      if (canonicalKey === lastActiveBroadcastKey) return;
      if (dismissedBroadcastIds.has(canonicalKey)) return;
      try {
        if (localStorage.getItem("anon_dismissed_bc_" + canonicalKey) || localStorage.getItem("anon_seen_bc_" + canonicalKey)) return;
      } catch (e) {}

      lastActiveBroadcastKey = canonicalKey;
      displaySystemBroadcastBanner(bc);
    }
  } catch (e) {}
}

let isFindingSomeone = false;
function findSomeoneToChat() {
  if (isFindingSomeone) {
    showToast("Looking for a match... please wait a moment.", "info");
    return;
  }
  if (!ws || ws.readyState !== WebSocket.OPEN) {
    showToast("Connecting to chat server, please retry in a second...", "warning");
    return;
  }

  isFindingSomeone = true;
  showToast("Finding someone online to chat with...", "info");

  const findChip = document.getElementById("chip-find-someone");
  if (findChip) findChip.style.opacity = "0.7";

  ws.send(JSON.stringify({ action: "find_someone" }));

  setTimeout(() => {
    isFindingSomeone = false;
    if (findChip) findChip.style.opacity = "1";
  }, 2500);
}

function updateMyIdentityUI() {
  const nameEl = document.getElementById("my-animal-name");
  const avatarEl = document.getElementById("my-animal-avatar");
  if (nameEl) {
    nameEl.innerHTML = escapeHtml(myIdentity.name);
    const myColor = getUserColorIndex(myIdentity.id || myIdentity.name);
    nameEl.className = `user-color-${myColor}`;
  }
  if (avatarEl) avatarEl.src = resolveMediaUrl(myIdentity.avatar);

  const rightNameEl = document.getElementById("right-sidebar-name");
  const rightAvatarEl = document.getElementById("right-sidebar-avatar");
  if (rightNameEl) {
    rightNameEl.innerHTML = escapeHtml(myIdentity.name);
  }
  if (rightAvatarEl) rightAvatarEl.src = resolveMediaUrl(myIdentity.avatar);

  const topbarWeb3Btn = document.getElementById("btn-web3-hub");
  if (topbarWeb3Btn && myIdentity && myIdentity.is_vip) {
    topbarWeb3Btn.style.background = "var(--bg-hover)";
    topbarWeb3Btn.style.borderColor = "var(--border-post)";
    const lbl = document.getElementById("topbar-web3-label");
    if (lbl) lbl.innerHTML = `<span style="font-weight:700; color:var(--text-main);">VIP 👑</span>`;
  }

  // Update existing rendered chat boxes for WhatsApp right-alignment and avatar/name sync
  if (myIdentity && myIdentity.id) {
    const myResolvedAvatar = myIdentity.avatar ? resolveMediaUrl(myIdentity.avatar) : "";
    document.querySelectorAll(".chat-box").forEach(el => {
      const pid = el.getAttribute("data-public-id");
      if (pid && pid === myIdentity.id && !el.classList.contains("is-system-post")) {
        el.classList.add("is-my-message");
        el.classList.remove("is-other-message");
        const replyBtn = el.querySelector(".btn-chat-reply-hover");
        if (replyBtn) replyBtn.remove();
        if (myResolvedAvatar) {
          const dpImg = el.querySelector(".chat-dp");
          if (dpImg) dpImg.src = myResolvedAvatar;
        }
        if (myIdentity.name) {
          const authorHandle = el.querySelector(".chat-author-handle");
          if (authorHandle) authorHandle.textContent = `@${myIdentity.name.replace(/^@/, '')}`;
        }
      }
    });
  }
}

function autoResizeTextarea(textarea, minHeight = 44, maxHeight = 120) {
  if (!textarea) return;
  textarea.style.height = "auto";
  textarea.style.height = Math.min(Math.max(textarea.scrollHeight, minHeight), maxHeight) + "px";
}

function toggleThreadReplies(parentPostNum) {
  const container = document.getElementById(`thread-container-${parentPostNum}`);
  const toggleBtn = document.getElementById(`btn-toggle-replies-${parentPostNum}`);
  if (!container || !toggleBtn) return;
  const isHidden = container.style.display === "none" || !container.style.display;
  container.style.display = isHidden ? "flex" : "none";

  const count = container.querySelectorAll(".chat-box.is-reply-item").length;
  const labelEl = toggleBtn.querySelector(".toggle-replies-text");
  const iconUse = toggleBtn.querySelector("use");

  if (isHidden) {
    if (labelEl) labelEl.textContent = count > 1 ? `Hide ${count} replies` : `Hide reply`;
    if (iconUse) iconUse.setAttribute("href", "#icon-chevron-up");
    toggleBtn.classList.add("is-expanded");
  } else {
    if (labelEl) labelEl.textContent = count > 1 ? `${count} replies` : `1 reply`;
    if (iconUse) iconUse.setAttribute("href", "#icon-chevron-down");
    toggleBtn.classList.remove("is-expanded");
  }
}

function updateParentThreadUI(parentNum) {
  const parentCard = document.getElementById(`post-${parentNum}`);
  if (!parentCard) return;
  const threadContainer = document.getElementById(`thread-container-${parentNum}`);
  if (!threadContainer) return;
  const replyCards = threadContainer.querySelectorAll(".chat-box.is-reply-item");
  const count = replyCards.length;
  let toggleBtn = document.getElementById(`btn-toggle-replies-${parentNum}`);

  if (count > 0) {
    if (!toggleBtn) {
      toggleBtn = document.createElement("button");
      toggleBtn.type = "button";
      toggleBtn.className = "btn-toggle-replies";
      toggleBtn.id = `btn-toggle-replies-${parentNum}`;
      toggleBtn.onclick = () => toggleThreadReplies(parentNum);
      threadContainer.before(toggleBtn);
    }
    const isExpanded = threadContainer.style.display !== "none" && threadContainer.style.display !== "";
    toggleBtn.innerHTML = `
      <svg class="ui-icon ui-icon-xs" aria-hidden="true"><use href="#${isExpanded ? 'icon-chevron-up' : 'icon-chevron-down'}"></use></svg>
      <span class="toggle-replies-text">${isExpanded ? (count > 1 ? `Hide ${count} replies` : `Hide reply`) : (count > 1 ? `${count} replies` : `1 reply`)}</span>
    `;
    if (isExpanded) {
      toggleBtn.classList.add("is-expanded");
    } else {
      toggleBtn.classList.remove("is-expanded");
    }
    toggleBtn.style.display = "inline-flex";
  } else if (toggleBtn) {
    toggleBtn.style.display = "none";
  }
}

function renderPost(msg, prepend = false) {
  const container = document.getElementById("posts-stream");
  const existing = document.getElementById(`post-${msg.post_num}`);
  if (existing) return;

  allMessages[msg.post_num] = msg;

  const isMyMessage = Boolean(
    (msg.public_id && myIdentity && myIdentity.id && msg.public_id === myIdentity.id) ||
    msg.is_me ||
    msg.is_optimistic ||
    (msg.session_id && myIdentity && myIdentity.session_id && msg.session_id === myIdentity.session_id)
  );

  let displayName = msg.anon_name || "Anonymous";
  let rawAvatar = msg.anon_avatar || msg.avatar_url || msg.avatar || "";

  // If this message belongs to the current user, strictly align with current profile
  if (isMyMessage && myIdentity) {
    if (myIdentity.avatar) {
      rawAvatar = myIdentity.avatar;
    }
    if (myIdentity.name) {
      displayName = myIdentity.name;
    }
  }

  let avatarUrl = rawAvatar ? resolveMediaUrl(rawAvatar) : "";

  // Only if no avatar is provided at all, generate a deterministic fallback avatar
  if (!avatarUrl) {
    const fallbackAnimals = ["snow_leopard", "capybara", "red_fox", "barn_owl", "giant_panda", "arctic_fox", "koala", "meerkat"];
    let code = 0;
    const pid = msg.public_id || (isMyMessage && myIdentity ? myIdentity.id : "anon");
    for (let i = 0; i < pid.length; i++) code += pid.charCodeAt(i);
    const chosen = fallbackAnimals[code % fallbackAnimals.length];
    avatarUrl = resolveMediaUrl(`/api/animal/${chosen}`);
    if (!msg.anon_name && (!isMyMessage || !myIdentity || !myIdentity.name)) {
      displayName = `${chosen.replace("_", " ").toUpperCase()} #${pid.slice(0, 4)}`;
    }
  }

  const isAiAdminPost = Boolean(msg.anon_name && msg.anon_name.startsWith("AI Admin"));
  const isAiPost = Boolean(msg.is_ai || msg.public_id === "ai_admin" || isAiAdminPost);
  if (isAiAdminPost) {
    avatarUrl = resolveMediaUrl(msg.anon_avatar || "/api/animal/snow_leopard");
    displayName = msg.anon_name || "AI Admin";
  } else if (isAiPost) {
    avatarUrl = resolveMediaUrl(msg.anon_avatar || avatarUrl);
    displayName = msg.anon_name || displayName;
  }
  const isSystemPost = Boolean(msg.public_id === "system");

  const isReply = Boolean(msg.reply_to);
  const parentCard = isReply ? document.getElementById(`post-${msg.reply_to}`) : null;
  const parentThread = isReply ? document.getElementById(`thread-container-${msg.reply_to}`) : null;

  const isGroupMsg = Boolean(
    (msg.room_id && msg.room_id !== "main" && (typeof PUBLIC_STREAMS === "undefined" || !PUBLIC_STREAMS[msg.room_id])) ||
    (currentRoom && currentRoom !== "main" && (typeof PUBLIC_STREAMS === "undefined" || !PUBLIC_STREAMS[currentRoom]))
  );

  const card = document.createElement("div");
  card.className = "chat-box" +
    (isSystemPost ? " is-system-post" : (isMyMessage ? " is-my-message" : " is-other-message")) +
    (isGroupMsg ? " is-group-post" : "") +
    (isAiAdminPost ? " is-ai-post" : "") +
    (msg.is_vip ? " is-vip-post" : "") +
    (msg.is_optimistic ? " is-optimistic-post" : "") +
    (isReply && parentCard ? " is-reply-item" : "");
  card.id = `post-${msg.post_num}`;
  card.setAttribute("data-post-num", msg.post_num);
  card.setAttribute("data-ip", msg.ip || "");
  card.setAttribute("data-public-id", msg.public_id || "");
  if (msg.is_optimistic) {
    card.setAttribute("data-optimistic", "true");
  }
  if (isReply) {
    card.setAttribute("data-reply-to", msg.reply_to);
  }

  let hostToolbar = '';
  if (isHost && (msg.ip || msg.real_name)) {
    const realNameDisplay = msg.real_name
      ? `<span class="host-name-badge">${renderIcon('crown', 'ui-icon-xs', 'style="color:#f59e0b;"')} <strong>${escapeHtml(msg.real_name)}</strong></span>`
      : `<span class="host-name-badge-empty">${renderIcon('user', 'ui-icon-xs')} <strong>No Name</strong></span>`;

    hostToolbar = `
      <div class="host-ribbon-tag">
        <div class="host-intel-info">
          ${realNameDisplay}
          <button type="button" class="host-ip-btn" onclick="openIpIntelModal('${msg.ip}')" title="Click to inspect IP Security Intelligence">
            ${renderIcon('globe', 'ui-icon-xs')} <span>${msg.ip}</span>
          </button>
        </div>
        <div class="host-action-btns">
          <button type="button" class="btn-host-mini btn-intel" onclick="openIpIntelModal('${msg.ip}')" title="View IP Security Intel">${renderIcon('shield', 'ui-icon-xs')} <span>Intel</span></button>
          <button type="button" class="btn-host-mini" onclick="hostPinMessage(${msg.post_num}, ${!msg.is_pinned})" title="${msg.is_pinned ? 'Unpin message' : 'Pin message'}">${renderIcon('pin', 'ui-icon-xs')} <span>${msg.is_pinned ? 'Unpin' : 'Pin'}</span></button>
          <button type="button" class="btn-host-mini" onclick="promptAssignName('${msg.ip}', '${escapeHtml(msg.real_name || '')}')" title="Assign real name">${renderIcon('edit', 'ui-icon-xs')} <span>Name</span></button>
          <div class="host-menu-dropdown-wrapper">
            <button type="button" class="btn-host-mini btn-host-more" onclick="togglePostHostMenu(event, ${msg.post_num})" title="More moderation options" aria-label="More moderation options">···</button>
            <div class="host-menu-popover" id="host-menu-${msg.post_num}" style="display:none;">
              <button type="button" class="host-menu-item" onclick="togglePostHostMenu(event, ${msg.post_num}); hostHideMessage(${msg.post_num});">${renderIcon('eye-off', 'ui-icon-xs')} <span>Hide Message</span></button>
              <button type="button" class="host-menu-item" onclick="togglePostHostMenu(event, ${msg.post_num}); hostMuteUser('${msg.ip}', true);">${renderIcon('volume-x', 'ui-icon-xs')} <span>Mute User</span></button>
              <div class="host-menu-divider"></div>
              <button type="button" class="host-menu-item item-danger" onclick="togglePostHostMenu(event, ${msg.post_num}); hostPurgeIP('${msg.ip}');">${renderIcon('trash', 'ui-icon-xs')} <span>Purge All Posts</span></button>
              <button type="button" class="host-menu-item item-danger" onclick="togglePostHostMenu(event, ${msg.post_num}); hostToggleBan('${msg.ip}', ${!msg.is_banned});">${msg.is_banned ? renderIcon('check-circle', 'ui-icon-xs') + ' <span>Unban IP</span>' : renderIcon('ban', 'ui-icon-xs') + ' <span>Ban IP</span>'}</button>
            </div>
          </div>
        </div>
      </div>
    `;
  }

  const userColorIdx = getUserColorIndex(msg.public_id || msg.anon_name || "anon");
  const pinnedBadge = msg.is_pinned ? `<span class="pinned-badge">${renderIcon('pin', 'ui-icon-xs')} Pinned</span>` : '';
  const aiAdminBadge = isAiAdminPost ? `<span class="ai-admin-pill">${renderIcon('cpu', 'ui-icon-xs')} AI ADMIN</span>` : '';

  let quoteHTML = '';
  if (msg.reply_to && (!parentCard || !parentThread)) {
    const replyMsg = allMessages[msg.reply_to];
    const replyAuthor = msg.reply_name || (replyMsg ? replyMsg.anon_name : `Post #${msg.reply_to}`);
    const replySnippet = msg.reply_snippet || (replyMsg ? (replyMsg.content || '[Attachment]') : '');
    const replyColorIdx = replyMsg ? getUserColorIndex(replyMsg.public_id || replyMsg.anon_name) : userColorIdx;
    quoteHTML = `
      <div class="chat-reply-quote" onclick="jumpToPost(${msg.reply_to})" title="Jump to original message">
        <div class="chat-reply-quote-header">
          <span class="chat-reply-quote-arrow">${renderIcon('reply', 'ui-icon-xs')}</span>
          <span class="chat-reply-quote-author user-color-${replyColorIdx}">@${escapeHtml(replyAuthor.replace(/^@/, ''))}</span>
        </div>
        <div class="chat-reply-quote-text">${escapeHtml(replySnippet)}</div>
      </div>
    `;
  }

  let imageHTML = '';
  if (msg.image_path) {
    const full = resolveMediaUrl(msg.image_path);
    const thumb = resolveMediaUrl(msg.image_thumb || msg.image_path);
    const lower = full.toLowerCase();
    const isSticker = lower.includes('/static/stickers/') || lower.endsWith('.svg') || (msg.image_name && msg.image_name.toLowerCase().startsWith('sticker'));
    const isGif = lower.endsWith('.gif') || lower.includes('/static/gifs/') || lower.includes('tenor.com') || lower.includes('giphy.com') || (msg.image_name && msg.image_name.toLowerCase().startsWith('gif'));

    if (isSticker) {
      imageHTML = `
        <div class="chat-sticker-wrap">
          <img class="chat-sticker-img" src="${full}" data-full="${full}" alt="${escapeHtml(msg.image_name || 'Sticker')}" loading="lazy" onclick="toggleExpandImage(this)">
        </div>
      `;
    } else if (isGif) {
      imageHTML = `
        <div class="chat-gif-wrap">
          <img class="chat-gif-img" src="${full}" data-full="${full}" alt="${escapeHtml(msg.image_name || 'GIF')}" loading="lazy" onclick="toggleExpandImage(this)">
        </div>
      `;
    } else {
      imageHTML = `
        <div class="chat-image-wrap">
          <img class="chat-attached-image" src="${thumb}" data-full="${full}" alt="Image" onclick="toggleExpandImage(this)" loading="lazy">
        </div>
      `;
    }
  }

  const relTime = formatRelativeTime(msg.created_at);
  const fullTime = formatCleanTime(msg.created_at);
  const handleFormatted = `@${displayName.replace(/^@/, '')}`;
  const safePublicId = (msg.public_id || '').replace(/['"\\<>\s]/g, '');
  const safeAvatarUrl = (avatarUrl || '').replace(/['"\\<>]/g, '');
  const safeIp = (msg.ip || '').replace(/['"\\<>\s]/g, '');

  card.innerHTML = `
    <!-- 1. Left Avatar DP -->
    <div class="chat-avatar-column">
      <img class="chat-dp clickable-dp" src="${safeAvatarUrl}" onerror="if(!this.dataset.fallback){this.dataset.fallback=1;this.src=FALLBACK_AVATAR_URL;}" alt="DP" loading="lazy" onclick="showUserProfileModal('${safePublicId}', '${escapeHtml(displayName)}', '${safeAvatarUrl}', '', '${safeIp}', '${escapeHtml(msg.real_name || '')}')" title="Tap to view profile & zoom">
    </div>

    <!-- 2. Right Main Content Area -->
    <div class="chat-main">
      ${hostToolbar}

      <!-- Header: @handle, Badges, Relative Time on Left ... Reply button on Far Right -->
      <div class="chat-header">
        <div class="chat-header-author-info">
          <span class="chat-author-handle clickable-name user-color-${userColorIdx}" onclick="showUserProfileModal('${safePublicId}', '${escapeHtml(displayName)}', '${safeAvatarUrl}', '', '${safeIp}', '${escapeHtml(msg.real_name || '')}')" title="Tap to view profile">${escapeHtml(handleFormatted)}</span>
          ${isMyMessage ? '<span class="author-tag-you">(You)</span>' : ''}
          ${pinnedBadge}
          ${aiAdminBadge}
          <span class="chat-time" title="${fullTime}">${relTime}</span>
        </div>
        ${(!isMyMessage && !isSystemPost) ? `
        <button type="button" class="btn-chat-reply-hover" onclick="startReply(${msg.post_num})" title="Reply to this message" aria-label="Reply">
          Reply
        </button>
        ` : ''}
      </div>

      ${quoteHTML}

      <!-- Message Text -->
      <div class="chat-text">${formatMessageText(msg.content)}</div>

      ${imageHTML}

      <!-- Threaded replies container -->
      <div class="chat-thread-container" id="thread-container-${msg.post_num}" style="display:none;"></div>
    </div>
  `;

  if (isReply && parentCard && parentThread) {
    if (prepend) {
      parentThread.prepend(card);
    } else {
      parentThread.appendChild(card);
    }
    if (msg.is_optimistic) {
      parentThread.style.display = "flex";
    }
    updateParentThreadUI(msg.reply_to);
  } else {
    if (prepend) {
      container.prepend(card);
    } else {
      container.appendChild(card);
    }
  }

  // Check if any existing orphan posts in stream reply to this newly added card
  const pendingReplies = container.querySelectorAll(`.chat-box[data-reply-to="${msg.post_num}"]`);
  if (pendingReplies.length > 0) {
    const myThread = card.querySelector(`#thread-container-${msg.post_num}`);
    if (myThread) {
      pendingReplies.forEach(replyEl => {
        replyEl.classList.add("is-reply-item");
        const replyQuote = replyEl.querySelector(".chat-reply-quote");
        if (replyQuote) replyQuote.remove();
        myThread.appendChild(replyEl);
      });
      updateParentThreadUI(msg.post_num);
    }
  }
}

function startReply(postNum) {
  const msg = allMessages[postNum];
  if (!msg) return;

  const isSticker = msg.image_path && (msg.image_path.includes('/static/stickers/') || msg.image_path.endsWith('.svg'));
  const isGif = msg.image_path && (msg.image_path.toLowerCase().endsWith('.gif') || msg.image_path.includes('/static/gifs/'));
  let fallbackType = isSticker ? "Sticker" : (isGif ? "GIF" : "Photo");
  activeReply = {
    post_num: postNum,
    author: msg.anon_name || "Anonymous",
    public_id: msg.public_id || "",
    snippet: msg.content || (msg.image_name ? `${fallbackType}: ${msg.image_name}` : (msg.image_path ? fallbackType : "Message"))
  };

  const bar = document.getElementById("reply-preview-bar");
  const authorEl = document.getElementById("reply-preview-name");
  const snippetEl = document.getElementById("reply-preview-snippet");

  if (bar && authorEl && snippetEl) {
    authorEl.innerText = activeReply.author;
    const repColorIdx = getUserColorIndex(activeReply.public_id || activeReply.author);
    authorEl.className = `user-color-${repColorIdx}`;
    snippetEl.innerText = activeReply.snippet.slice(0, 80);
    bar.style.display = "flex";
  }

  const textarea = document.getElementById("chat-textarea");
  if (textarea) {
    textarea.focus();
  }
}

function cancelReply() {
  activeReply = null;
  const bar = document.getElementById("reply-preview-bar");
  if (bar) {
    bar.style.display = "none";
  }
}

function jumpToPost(postNum) {
  const target = document.getElementById(`post-${postNum}`);
  if (target) {
    const parentThread = target.closest(".chat-thread-container");
    if (parentThread && parentThread.style.display === "none") {
      parentThread.style.display = "flex";
      const parentNum = parentThread.id.replace("thread-container-", "");
      if (parentNum) updateParentThreadUI(parentNum);
    }
    target.scrollIntoView({ behavior: 'smooth', block: 'center' });
    target.classList.remove("post-jump-pulse");
    void target.offsetWidth;
    target.classList.add("post-jump-pulse");
    setTimeout(() => {
      target.classList.remove("post-jump-pulse");
    }, 1900);
  } else {
    alert(`Replied to Post #${postNum}`);
  }
}

function toggleExpandImage(imgEl) {
  const fullSrc = imgEl.getAttribute("data-full");
  if (imgEl.classList.contains("expanded")) {
    imgEl.classList.remove("expanded");
  } else {
    imgEl.classList.add("expanded");
    if (imgEl.src !== fullSrc) {
      imgEl.src = fullSrc;
    }
  }
}

async function sendMessage() {
  const textarea = document.getElementById("chat-textarea");
  let content = textarea ? textarea.value.trim() : "";

  let mediaPath = pendingImage ? pendingImage.path : null;
  let mediaThumb = pendingImage ? pendingImage.thumb : null;
  let mediaName = pendingImage ? pendingImage.name : null;
  let mediaSize = pendingImage ? pendingImage.size : null;
  let mediaDims = pendingImage ? pendingImage.dims : null;

  if (!mediaPath && content) {
    const extracted = extractMediaUrlFromText(content);
    if (extracted) {
      mediaPath = extracted;
      mediaThumb = extracted;
      const lower = extracted.toLowerCase();
      const isSticker = lower.includes("sticker") || lower.endsWith(".svg");
      mediaName = isSticker ? "Sticker" : "GIF";
      mediaSize = 0;
      mediaDims = isSticker ? "120x120" : "240x240";
      content = content.replace(extracted, "").trim();
    }
  }

  if (!content && !mediaPath) {
    alert("Please write a message or attach an image.");
    return;
  }

  const payload = {
    action: "post_message",
    room_id: currentRoom,
    content: content,
    reply_to: activeReply ? activeReply.post_num : null,
    image_path: mediaPath,
    image_thumb: mediaThumb,
    image_name: mediaName,
    image_size: mediaSize,
    image_dims: mediaDims,
    wallet_address: currentWalletAddress || null,
    is_vip: Boolean((typeof isVipUser !== "undefined" && isVipUser) || (myIdentity && myIdentity.is_vip) || (typeof isIpPremium !== "undefined" && isIpPremium))
  };

  // Instant 0ms Optimistic UI Rendering
  const clientTempId = "temp_" + Date.now() + "_" + Math.floor(Math.random() * 10000);
  const optimisticMsg = {
    post_num: clientTempId,
    is_optimistic: true,
    session_id: myIdentity ? (myIdentity.session_id || sessionStorage.getItem("anon_session_id") || "") : "",
    public_id: (myIdentity && myIdentity.id) ? myIdentity.id : (localStorage.getItem("anon_public_id") || ""),
    anon_name: (myIdentity && myIdentity.name) ? myIdentity.name : "Anonymous",
    anon_avatar: (myIdentity && myIdentity.avatar) ? myIdentity.avatar : "/api/animal/snow_leopard",
    content: content,
    image_path: mediaPath,
    image_thumb: mediaThumb,
    image_name: mediaName,
    image_size: mediaSize,
    image_dims: mediaDims,
    reply_to: activeReply ? activeReply.post_num : null,
    reply_name: activeReply ? activeReply.anon_name : null,
    reply_snippet: activeReply ? (activeReply.content || '[Attachment]') : null,
    room_id: currentRoom,
    created_at: new Date().toISOString(),
    is_vip: Boolean((typeof isVipUser !== "undefined" && isVipUser) || (myIdentity && myIdentity.is_vip) || (typeof isIpPremium !== "undefined" && isIpPremium))
  };

  renderPost(optimisticMsg, false);
  unreadScrolledUpCount = 0;
  scrollToBottom(false);
  requestAnimationFrame(() => scrollToBottom(false));
  setTimeout(() => scrollToBottom(false), 50);

  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(payload));
  } else {
    initWebSocket();
  }

  if (textarea) {
    textarea.value = "";
    textarea.style.height = "38px";
    if (window.innerWidth <= 768) {
      setTimeout(() => {
        try {
          textarea.focus({ preventScroll: true });
        } catch (e) {
          textarea.focus();
        }
        scrollToBottom(false);
      }, 10);
    }
  }
  removePendingImage();
  cancelReply();
  setTimeout(() => scrollToBottom(false), 60);
  setTimeout(() => scrollToBottom(false), 180);
}

async function compressImageClientSide(file, maxWidth = 1600, maxHeight = 1600, quality = 0.82) {

  if (file.type === "image/gif" || file.type === "image/svg+xml") {
    return file;
  }

  if (file.size <= 200 * 1024) {
    return file;
  }

  return new Promise((resolve) => {
    try {
      const reader = new FileReader();
      reader.onload = (e) => {
        const img = new Image();
        img.onload = () => {
          try {
            let width = img.width;
            let height = img.height;

            if (width <= maxWidth && height <= maxHeight && file.size < 400 * 1024) {
              return resolve(file);
            }

            if (width > maxWidth || height > maxHeight) {
              if (width > height) {
                height = Math.round((height * maxWidth) / width);
                width = maxWidth;
              } else {
                width = Math.round((width * maxHeight) / height);
                height = maxHeight;
              }
            }

            const canvas = document.createElement("canvas");
            canvas.width = width;
            canvas.height = height;
            const ctx = canvas.getContext("2d");
            ctx.drawImage(img, 0, 0, width, height);

            const outputType = file.type === "image/png" && file.size < 500 * 1024 ? "image/png" : "image/jpeg";

            canvas.toBlob(
              (blob) => {
                if (blob && blob.size < file.size) {
                  const ext = outputType === "image/jpeg" ? ".jpg" : ".png";
                  const cleanName = file.name.replace(/\.[^/.]+$/, "") + ext;
                  const compressedFile = new File([blob], cleanName, {
                    type: outputType,
                    lastModified: Date.now()
                  });
                  resolve(compressedFile);
                } else {
                  resolve(file);
                }
              },
              outputType,
              quality
            );
          } catch (err) {
            resolve(file);
          }
        };
        img.onerror = () => resolve(file);
        img.src = e.target.result;
      };
      reader.onerror = () => resolve(file);
      reader.readAsDataURL(file);
    } catch (err) {
      resolve(file);
    }
  });
}

async function handleImageUpload(file) {
  if (!file) return;

  const validTypes = ["image/jpeg", "image/png", "image/gif", "image/webp"];
  if (!validTypes.includes(file.type)) {
    alert("Please choose an image (JPG, PNG, GIF, WebP).");
    return;
  }

  const chip = document.getElementById("preview-chip");
  chip.style.display = "inline-flex";
  document.getElementById("preview-filename").innerText = "Optimizing image...";

  let fileToUpload = file;
  try {
    fileToUpload = await compressImageClientSide(file);
  } catch (e) {
    fileToUpload = file;
  }

  const formData = new FormData();
  formData.append("file", fileToUpload);

  document.getElementById("preview-filename").innerText = "Uploading...";

  try {
    const res = await fetch("/api/upload", { method: "POST", body: formData });
    if (!res.ok) {
      const err = await res.json();
      throw new Error(err.detail || "Upload failed");
    }

    const data = await res.json();
    pendingImage = {
      path: data.image_path,
      thumb: data.image_thumb,
      name: data.image_name,
      size: data.image_size,
      dims: data.image_dims
    };

    document.getElementById("preview-thumb-img").src = resolveMediaUrl(data.image_thumb);
    document.getElementById("preview-filename").innerText = data.image_name;
  } catch (err) {
    alert("Upload error: " + err.message);
    removePendingImage();
  }
}

function removePendingImage() {
  pendingImage = null;
  document.getElementById("file-input").value = "";
  document.getElementById("preview-chip").style.display = "none";
}

function applyThemeGlobally(themeName, showToastNotification = true) {
  const legacyMap = {
    'slate': 'architect-cement',
    'slate-dark': 'architect-cement',
    'cyber-slate': 'architect-cement',
    'emerald': 'nordic-forest',
    'emerald-night': 'nordic-forest',
    'sepia': 'vintage-sepia',
    'vintage': 'vintage-sepia',
    'parchment': 'vintage-sepia',
    'amber': 'warm-cream',
    'vintage-amber': 'vintage-sepia',
    'vintage-dark': 'dracula-obsidian',
    'retro-amber': 'vintage-sepia',
    'nordic-light': 'mono-paper',
    'nordic-dusk': 'dracula-obsidian',
    'tokyo-midnight': 'dracula-obsidian',
    'midnight-dark': 'dracula-obsidian',
    'current-theme': 'architect-cement',
    'dracula': 'dracula-obsidian',
    'terracotta': 'warm-cream',
    'warm-paper': 'warm-cream',
    'dark': 'dracula-obsidian',
    'mono-noir': 'architect-cement',
    'afterclass': 'architect-cement',
    'default': 'architect-cement',
    'paper': 'mono-paper',
    'light': 'mono-paper',
    'obsidian': 'dracula-obsidian',
    'cement': 'architect-cement'
  };
  const activeTheme = legacyMap[themeName] || themeName || 'architect-cement';
  document.documentElement.setAttribute("data-theme", activeTheme);
  localStorage.setItem("anon_theme", activeTheme);
  localStorage.setItem("user_theme", activeTheme);
  if (showToastNotification) {
    try {
      localStorage.setItem("user_theme_custom", "true");
    } catch (e) {}
  }
  const sel = document.getElementById("theme-select");
  if (sel) sel.value = activeTheme;

  document.querySelectorAll(".theme-option-card").forEach(card => {
    const cardVal = card.getAttribute("data-theme-val");
    if (cardVal === activeTheme) {
      card.classList.add("active");
    } else {
      card.classList.remove("active");
    }
  });

  if (showToastNotification && typeof showToast === 'function') {
    const themeNames = {
      'nordic-forest': 'Nordic Forest',
      'dracula-obsidian': 'Dracula Obsidian',
      'architect-cement': 'Architect Cement',
      'mono-paper': 'Pure Paper Light',
      'vintage-sepia': 'Vintage Sepia',
      'warm-cream': 'Warm Cream'
    };
    const title = themeNames[activeTheme] || activeTheme;
    showToast(`Theme applied: ${title}`, 'success', 2500);
  }
}

function changeTheme(themeName) {
  try {
    localStorage.setItem("user_theme_custom", "true");
  } catch (e) {}
  applyThemeGlobally(themeName, false);
}

function selectThemeOption(themeName) {
  try {
    localStorage.setItem("user_theme_custom", "true");
  } catch (e) {}
  applyThemeGlobally(themeName, true);
  if (typeof closeThemeMenu === 'function') closeThemeMenu();
  if (typeof closeHamburgerMenu === 'function') closeHamburgerMenu();
}

function syncEccTelemetryHud() {
  const devEl = document.getElementById("host-device-count");
  const flagEl = document.getElementById("host-flagged-count");
  const grpEl = document.getElementById("host-group-count");
  const hudOnline = document.getElementById("ecc-telemetry-online");
  const hudThreats = document.getElementById("ecc-telemetry-threats");
  const hudGroups = document.getElementById("ecc-telemetry-groups");

  if (hudOnline && devEl) hudOnline.textContent = devEl.textContent || "0";
  if (hudThreats && flagEl) hudThreats.textContent = flagEl.textContent || "0";
  if (hudGroups && grpEl) hudGroups.textContent = grpEl.textContent || "0";
}

function openHostModal(defaultTab = "devices") {
  const modal = document.getElementById("modal-host");
  if (!modal) return;
  modal.style.display = "flex";
  syncEccTelemetryHud();
  if (defaultTab === "ai") {
    switchHostTab("ai");
  } else if (defaultTab === "geo") {
    switchHostTab("geo");
  } else if (defaultTab === "groups") {
    switchHostTab("groups");
  } else if (defaultTab === "flagged" || defaultTab === "ailogs") {
    switchHostTab("flagged");
  } else if (defaultTab === "feedbacks") {
    switchHostTab("feedbacks");
  } else {
    switchHostTab("devices");
  }
}

function openHostAiModal() {
  openHostModal("ai");
}

function toggleHostModalFullscreen() {
  const modal = document.getElementById("modal-host");
  const iconUse = document.getElementById("icon-fullscreen-state");
  const btn = document.getElementById("btn-modal-host-fullscreen");
  if (!modal) return;
  const isFullscreen = modal.classList.toggle("modal-fullscreen");
  if (iconUse) {
    iconUse.setAttribute("href", isFullscreen ? "#icon-minimize" : "#icon-maximize");
  }
  if (btn) {
    btn.title = isFullscreen ? "Exit Fullscreen" : "Toggle Fullscreen";
  }
  const box = document.getElementById("ai-chat-messages");
  if (box) {
    setTimeout(() => { box.scrollTop = box.scrollHeight; }, 80);
  }
  if (geoMap) {
    setTimeout(() => { geoMap.invalidateSize(); }, 120);
  }
}

function setAiPromptText(text) {
  const input = document.getElementById("ai-chat-input");
  if (input) {
    input.value = text;
    input.focus();
  }
}

let aiChatHistory = [];
let currentAiModel = "qwen2.5:1.5b";

let geoMap = null;
let geoTileLayer = null;
let geoCurrentTileTheme = "dark";
let geoMarkersLayer = null;
let geoPointsData = [];
let geoFilteredPoints = [];
let geoPollingTimer = null;
let geoMarkerMap = {};

const CARTO_DARK_TILES = "https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png";
const OSM_TILES = "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png";

function switchHostTab(tab) {
  const hostModal = document.getElementById("modal-host");
  const tabDevicesBtn = document.getElementById("tab-host-devices");
  const tabGroupsBtn = document.getElementById("tab-host-groups");
  const tabFlaggedBtn = document.getElementById("tab-host-flagged") || document.getElementById("tab-host-ailogs");
  const tabAiBtn = document.getElementById("tab-host-ai");
  const tabGeoBtn = document.getElementById("tab-host-geo");
  const tabFeedbacksBtn = document.getElementById("tab-host-feedbacks");
  const tabAiQueueBtn = document.getElementById("tab-host-ai-queue");
  const tabAiAuditBtn = document.getElementById("tab-host-ai-audit");
  const tabWeb3Btn = document.getElementById("tab-host-web3");
  const paneDevices = document.getElementById("host-pane-devices");
  const paneGroups = document.getElementById("host-pane-groups");
  const paneFlagged = document.getElementById("host-pane-flagged") || document.getElementById("host-pane-ailogs");
  const paneAi = document.getElementById("host-pane-ai");
  const paneGeo = document.getElementById("host-pane-geo");
  const paneFeedbacks = document.getElementById("host-pane-feedbacks");
  const paneAiQueue = document.getElementById("host-pane-ai-queue");
  const paneAiAudit = document.getElementById("host-pane-ai-audit");
  const paneWeb3 = document.getElementById("host-pane-web3");
  const modalTitle = document.getElementById("modal-host-title-text");
  const aiBadge = document.getElementById("modal-host-ai-badge");

  if (tabDevicesBtn) tabDevicesBtn.classList.remove("active");
  if (tabGroupsBtn) tabGroupsBtn.classList.remove("active");
  if (tabFlaggedBtn) tabFlaggedBtn.classList.remove("active");
  if (tabAiBtn) tabAiBtn.classList.remove("active");
  if (tabGeoBtn) tabGeoBtn.classList.remove("active");
  if (tabFeedbacksBtn) tabFeedbacksBtn.classList.remove("active");
  if (tabAiQueueBtn) tabAiQueueBtn.classList.remove("active");
  if (tabAiAuditBtn) tabAiAuditBtn.classList.remove("active");
  if (tabWeb3Btn) tabWeb3Btn.classList.remove("active");
  if (paneDevices) paneDevices.style.display = "none";
  if (paneGroups) paneGroups.style.display = "none";
  if (paneFlagged) paneFlagged.style.display = "none";
  if (paneAi) {
    paneAi.style.display = "none";
    paneAi.classList.remove("active");
  }
  if (paneGeo) paneGeo.style.display = "none";
  if (paneFeedbacks) paneFeedbacks.style.display = "none";
  if (paneAiQueue) paneAiQueue.style.display = "none";
  if (paneAiAudit) paneAiAudit.style.display = "none";
  if (paneWeb3) paneWeb3.style.display = "none";

  if (tab !== "geo" && geoPollingTimer) {
    clearInterval(geoPollingTimer);
    geoPollingTimer = null;
  }

  if (tab === "ai") {
    if (hostModal) {
      hostModal.classList.remove("modal-host-geo-mode");
      hostModal.classList.add("modal-host-ai-mode");
    }
    if (modalTitle) modalTitle.textContent = "Host AI Co-Pilot & Security Center";
    if (aiBadge) aiBadge.style.display = "inline-flex";
    if (tabAiBtn) tabAiBtn.classList.add("active");
    if (paneAi) {
      paneAi.style.display = "flex";
      paneAi.classList.add("active");
    }
    const activeRoomTag = document.getElementById("ai-active-room-tag");
    if (activeRoomTag) {
      const roomName = (typeof rooms !== "undefined" && rooms[currentRoom]) ? rooms[currentRoom].name : (currentRoom === "main" ? "Public Board" : currentRoom);
      activeRoomTag.textContent = `Room: #${roomName}`;
    }
    checkAiBackendStatus();
    loadAiAutomodConfig();
    const chatInput = document.getElementById("ai-chat-input");
    if (chatInput) chatInput.focus();
    const box = document.getElementById("ai-chat-messages");
    if (box) {
      setTimeout(() => { box.scrollTop = box.scrollHeight; }, 50);
    }
  } else if (tab === "geo") {
    if (hostModal) {
      hostModal.classList.remove("modal-host-ai-mode");
      hostModal.classList.add("modal-host-geo-mode");
    }
    if (modalTitle) modalTitle.textContent = "Live Visitor Geo Intelligence Radar";
    if (aiBadge) aiBadge.style.display = "none";
    if (tabGeoBtn) tabGeoBtn.classList.add("active");
    if (paneGeo) paneGeo.style.display = "flex";
    initOrUpdateGeoMap(true);
  } else {
    if (hostModal) {
      hostModal.classList.remove("modal-host-ai-mode");
      hostModal.classList.remove("modal-host-geo-mode");
    }
    if (modalTitle) modalTitle.textContent = "Host Moderation Console";
    if (aiBadge) aiBadge.style.display = "none";

    if (tab === "groups") {
      if (tabGroupsBtn) tabGroupsBtn.classList.add("active");
      if (paneGroups) paneGroups.style.display = "block";
      loadHostGroups();
    } else if (tab === "flagged" || tab === "ailogs") {
      if (tabFlaggedBtn) tabFlaggedBtn.classList.add("active");
      if (paneFlagged) paneFlagged.style.display = "block";
      loadHostAiLogs();
    } else if (tab === "feedbacks") {
      if (tabFeedbacksBtn) tabFeedbacksBtn.classList.add("active");
      if (paneFeedbacks) paneFeedbacks.style.display = "block";
      loadHostFeedbacks();
    } else if (tab === "ai-queue") {
      if (tabAiQueueBtn) tabAiQueueBtn.classList.add("active");
      if (paneAiQueue) paneAiQueue.style.display = "block";
      loadHostReviewQueue();
    } else if (tab === "ai-audit") {
      if (tabAiAuditBtn) tabAiAuditBtn.classList.add("active");
      if (paneAiAudit) paneAiAudit.style.display = "block";
      loadHostAdminAuditLogs();
    } else if (tab === "web3") {
      if (tabWeb3Btn) tabWeb3Btn.classList.add("active");
      if (paneWeb3) paneWeb3.style.display = "block";
      if (modalTitle) modalTitle.textContent = "Sepolia Smart Contracts & Token Economy";
      if (typeof loadHostWeb3Config === "function") loadHostWeb3Config();
    } else {
      if (tabDevicesBtn) tabDevicesBtn.classList.add("active");
      if (paneDevices) paneDevices.style.display = "block";
      loadHostDevices();
    }
  }
}

async function initOrUpdateGeoMap(fitBounds = true) {
  const mapContainer = document.getElementById("geo-leaflet-map");
  if (!mapContainer) return;

  if (!geoMap) {
    if (typeof L === "undefined") {
      console.warn("Leaflet library not ready, retrying...");
      setTimeout(() => initOrUpdateGeoMap(fitBounds), 200);
      return;
    }

    try {

      geoMap = L.map("geo-leaflet-map", {
        center: [15.0, 77.5],
        zoom: 5,
        zoomControl: true,
        attributionControl: true
      });

      geoTileLayer = L.tileLayer(OSM_TILES, {
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
        maxZoom: 19
      }).addTo(geoMap);

      geoMarkersLayer = L.layerGroup().addTo(geoMap);
    } catch (err) {
      console.error("Leaflet map initialization error:", err);
      return;
    }
  }

  [50, 150, 400].forEach(ms => {
    setTimeout(() => {
      if (geoMap) geoMap.invalidateSize();
    }, ms);
  });

  await fetchGeoData(fitBounds);

  if (!geoPollingTimer) {
    geoPollingTimer = setInterval(() => {
      const pane = document.getElementById("host-pane-geo");
      if (pane && pane.style.display !== "none") {
        fetchGeoData(false);
      } else {
        clearInterval(geoPollingTimer);
        geoPollingTimer = null;
      }
    }, 12000);
  }
}

async function fetchGeoData(autoFit = false) {
  try {
    const res = await fetch("/api/host/geo_intel");
    if (!res.ok) throw new Error("Failed to load geo intel");
    const data = await res.json();
    if (data.status !== "ok") return;

    geoPointsData = data.points || [];

    const statLocated = document.getElementById("geo-stat-located");
    const statOnline = document.getElementById("geo-stat-online");
    const statThreats = document.getElementById("geo-stat-threats");
    const hostGeoCount = document.getElementById("host-geo-count");
    const sidebarCount = document.getElementById("geo-sidebar-count");

    if (statLocated) statLocated.textContent = data.geocoded_count || geoPointsData.length;
    if (statOnline) statOnline.textContent = data.online_count || 0;
    if (statThreats) statThreats.textContent = data.threat_count || 0;
    if (hostGeoCount) hostGeoCount.textContent = data.geocoded_count || geoPointsData.length;
    if (sidebarCount) sidebarCount.textContent = geoPointsData.length;

    filterGeoPoints(autoFit);
  } catch (err) {
    console.error("fetchGeoData error:", err);
  }
}

function filterGeoPoints(autoFit = false) {
  const searchInput = document.getElementById("geo-search-input");
  const riskSelect = document.getElementById("geo-filter-risk");

  const query = (searchInput ? searchInput.value : "").trim().toLowerCase();
  const filter = riskSelect ? riskSelect.value : "all";

  geoFilteredPoints = geoPointsData.filter(pt => {
    if (filter === "online" && !pt.is_online) return false;
    if (filter === "threats" && !((pt.risk_score >= 70) || (pt.risk_level && String(pt.risk_level).toLowerCase().includes("high")))) return false;
    if (filter === "clean" && (pt.risk_score >= 30 || (pt.risk_level && String(pt.risk_level).toLowerCase().includes("high")))) return false;

    if (query) {
      const matchTargets = [
        pt.ip || "",
        pt.real_name || "",
        pt.city || "",
        pt.region || "",
        pt.country || "",
        pt.isp || "",
        pt.asn || "",
        pt.active_handle || ""
      ].join(" ").toLowerCase();
      if (!matchTargets.includes(query)) return false;
    }
    return true;
  });

  renderGeoMarkers(autoFit);
  renderGeoSidebar();
}

function renderGeoMarkers(autoFit = false) {
  if (!geoMap || !geoMarkersLayer) return;

  geoMarkersLayer.clearLayers();
  geoMarkerMap = {};

  if (!geoFilteredPoints.length) return;

  const latLngs = [];
  const coordCounts = {};

  geoFilteredPoints.forEach(pt => {
    let lat = parseFloat(pt.latitude);
    let lon = parseFloat(pt.longitude);
    if (isNaN(lat) || isNaN(lon)) return;

    const coordKey = `${lat.toFixed(4)},${lon.toFixed(4)}`;
    if (coordCounts[coordKey]) {
      const idx = coordCounts[coordKey];
      coordCounts[coordKey]++;
      const angle = idx * 1.396;
      const radius = 0.0035 * Math.sqrt(idx);
      lat += radius * Math.cos(angle);
      lon += radius * Math.sin(angle);
    } else {
      coordCounts[coordKey] = 1;
    }

    const isOnline = Boolean(pt.is_online);
    const isHighThreat = (pt.risk_score >= 70) || (pt.risk_level && String(pt.risk_level).toLowerCase().includes("high"));
    const isMedThreat = !isHighThreat && ((pt.risk_score >= 30) || (pt.risk_level && String(pt.risk_level).toLowerCase().includes("medium")));

    let pinStyle = "geo-pin-clean";
    if (isHighThreat) pinStyle = "geo-pin-threat";
    else if (isMedThreat) pinStyle = "geo-pin-medium";

    const flag = pt.flag_emoji || "🌐";
    const avatar = pt.active_avatar;
    let pinInner = avatar
      ? `<img src="${resolveMediaUrl(avatar)}" class="geo-pin-avatar" alt="Avatar" />`
      : `<span class="geo-pin-flag">${flag}</span>`;

    const radar = isOnline ? `<div class="geo-radar-wave"></div>` : "";
    const onlineDot = isOnline ? `<span class="geo-pin-badge-online" title="Live Online"></span>` : "";
    const threatBadge = isHighThreat ? `<span class="geo-pin-badge-threat" title="High Threat">!</span>` : "";

    const customIcon = L.divIcon({
      className: "geo-custom-marker",
      html: `
        <div class="geo-pin-wrapper ${pinStyle} ${isOnline ? 'is-online' : ''}" id="pin-${pt.ip.replace(/[^a-zA-Z0-9]/g, '_')}">
          ${radar}
          <div class="geo-pin-core">
            ${pinInner}
          </div>
          ${threatBadge}
          ${onlineDot}
        </div>
      `,
      iconSize: [36, 36],
      iconAnchor: [18, 18],
      popupAnchor: [0, -18]
    });

    const marker = L.marker([lat, lon], { icon: customIcon });

    const safeIp = escapeHtml(pt.ip || "");
    const safeCity = escapeHtml(pt.city || "");
    const safeCountry = escapeHtml(pt.country || "");
    const safeReal = escapeHtml(pt.real_name || "");
    const safeHandle = escapeHtml(pt.active_handle || "");
    const safeIsp = escapeHtml(pt.isp || "Unknown ISP");
    const riskScore = pt.risk_score || 0;
    const riskLevel = escapeHtml(pt.risk_level || "Clean");

    let riskBadgeClass = "badge-risk-low";
    if (isHighThreat) riskBadgeClass = "badge-risk-high";
    else if (isMedThreat) riskBadgeClass = "badge-risk-medium";

    const popupHtml = `
      <div class="geo-popup-card">
        <div class="geo-popup-header">
          <span class="geo-popup-flag">${flag}</span>
          <div>
            <div class="geo-popup-title">${safeCity ? safeCity + ', ' : ''}${safeCountry}</div>
            <div class="geo-popup-ip">${safeIp}</div>
          </div>
          ${isOnline ? '<span class="geo-badge-live">LIVE</span>' : ''}
        </div>
        <div class="geo-popup-body">
          <div class="geo-popup-row">
            <span class="geo-row-label">Real Name:</span>
            <span class="geo-row-val" style="color:var(--text-animal);">${safeReal || '<em>None assigned</em>'}</span>
          </div>
          ${safeHandle ? `
          <div class="geo-popup-row">
            <span class="geo-row-label">Active Handle:</span>
            <span class="geo-row-val">${safeHandle}</span>
          </div>` : ''}
          <div class="geo-popup-row">
            <span class="geo-row-label">Network / ISP:</span>
            <span class="geo-row-val">${safeIsp}</span>
          </div>
          <div class="geo-popup-row">
            <span class="geo-row-label">Threat Level:</span>
            <span class="badge ${riskBadgeClass}">${riskLevel} (${riskScore}/100)</span>
          </div>
          <div class="geo-popup-row">
            <span class="geo-row-label">Last Seen:</span>
            <span class="geo-row-val" style="color:var(--text-date); font-size:10.5px;">${formatCleanTime(pt.last_seen)}</span>
          </div>
        </div>
        <div class="geo-popup-actions">
          <button class="btn-geo-action" onclick="openIpIntelModal('${safeIp}')">🛡️ Intel</button>
          <button class="btn-geo-action" onclick="promptRenameIdentity('${safeIp}', '${safeReal}')">✏️ Rename</button>
          <button class="btn-geo-action btn-geo-danger" onclick="hostBanIp('${safeIp}', true)">🚫 Ban</button>
          <a href="https://www.google.com/maps?q=${pt.latitude},${pt.longitude}" target="_blank" rel="noopener" class="btn-geo-action">📍 Maps</a>
        </div>
      </div>
    `;

    marker.bindPopup(popupHtml, { maxWidth: 300 });
    geoMarkersLayer.addLayer(marker);

    latLngs.push([lat, lon]);
    geoMarkerMap[pt.ip] = { marker, point: pt, lat, lon };
  });

  if (autoFit && latLngs.length > 0) {
    fitAllGeoMarkers();
  }
}

function renderGeoSidebar() {
  const listEl = document.getElementById("geo-visitor-list");
  if (!listEl) return;

  if (!geoFilteredPoints.length) {
    listEl.innerHTML = `
      <div style="padding:24px 16px; text-align:center; color:var(--text-date); font-size:12.5px;">
        No visitors match current search or risk filter.
      </div>
    `;
    return;
  }

  const sorted = [...geoFilteredPoints].sort((a, b) => {
    if (Boolean(a.is_online) !== Boolean(b.is_online)) return a.is_online ? -1 : 1;
    if ((a.risk_score || 0) !== (b.risk_score || 0)) return (b.risk_score || 0) - (a.risk_score || 0);
    return new Date(b.last_seen || 0) - new Date(a.last_seen || 0);
  });

  let html = '';
  sorted.forEach(pt => {
    const isOnline = Boolean(pt.is_online);
    const flag = pt.flag_emoji || "🌐";
    const city = escapeHtml(pt.city || "");
    const country = escapeHtml(pt.country || "Unknown");
    const locText = city ? `${city}, ${country}` : country;
    const username = escapeHtml(pt.username || pt.real_name || pt.handle || pt.active_handle || "Anonymous");
    const realName = escapeHtml(pt.real_name || "");
    const handle = escapeHtml(pt.handle || pt.active_handle || "");
    const avatar = pt.avatar || pt.active_avatar || "";
    const ip = escapeHtml(pt.ip || "");
    const isp = escapeHtml(pt.isp || "");
    const rScore = pt.risk_score || 0;
    const isHighThreat = (rScore >= 70) || (pt.risk_level && String(pt.risk_level).toLowerCase().includes("high"));
    const isMedThreat = !isHighThreat && ((rScore >= 30) || (pt.risk_level && String(pt.risk_level).toLowerCase().includes("medium")));

    let riskBadgeClass = "badge-risk-low";
    if (isHighThreat) riskBadgeClass = "badge-risk-high";
    else if (isMedThreat) riskBadgeClass = "badge-risk-medium";

    html += `
      <div class="geo-visitor-card" onclick="flyToGeoPoint('${ip}')" id="card-geo-${ip.replace(/[^a-zA-Z0-9]/g, '_')}">
        <div class="geo-card-top">
          <div class="geo-card-location">
            <span>${flag}</span>
            <span>${locText}</span>
          </div>
          ${isOnline ? '<span class="geo-badge-live">ONLINE</span>' : `<span class="badge ${riskBadgeClass}" style="font-size:9.5px; padding:1px 4px;">${rScore}/100</span>`}
        </div>
        <div class="geo-user-badge-header" style="margin: 4px 0;">
          ${avatar ? `<img src="${resolveMediaUrl(avatar)}" class="geo-card-avatar" alt="Avatar" />` : `<div class="geo-card-avatar-fallback">${flag}</div>`}
          <div style="min-width:0; flex:1;">
            <div class="geo-username-main" title="${username}">👤 ${username}</div>
            ${(realName && handle && realName !== handle) ? `<div class="geo-handle-sub">${handle}</div>` : ''}
          </div>
        </div>
        <div class="geo-card-mid">
          <span class="geo-card-ip" style="font-family:monospace; color:var(--text-main);">${ip}</span>
          <span style="font-size:10px; color:var(--text-date);">${formatCleanTime(pt.last_seen)}</span>
        </div>
        <div class="geo-card-bottom">
          <span style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap; max-width:180px;">${isp}</span>
        </div>
      </div>
    `;
  });

  listEl.innerHTML = html;
}

function flyToGeoPoint(ip) {
  const entry = geoMarkerMap[ip];
  if (!entry || !geoMap) {
    showToast(`Visitor coordinates not found for ${ip}`, "info");
    return;
  }

  document.querySelectorAll('.geo-visitor-card').forEach(c => c.classList.remove('active-selected'));
  const card = document.getElementById(`card-geo-${ip.replace(/[^a-zA-Z0-9]/g, '_')}`);
  if (card) {
    card.classList.add('active-selected');
    card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  geoMap.flyTo([entry.lat, entry.lon], 12, { duration: 1.2 });
  setTimeout(() => {
    entry.marker.openPopup();
  }, 1250);
}

function fitAllGeoMarkers() {
  if (!geoMap || !geoFilteredPoints.length) return;
  const bounds = [];
  Object.values(geoMarkerMap).forEach(e => {
    bounds.push([e.lat, e.lon]);
  });
  if (bounds.length) {
    geoMap.fitBounds(bounds, { padding: [40, 40], maxZoom: 13 });
  }
}

function toggleMapTiles() {
  if (!geoMap) return;
  const btn = document.getElementById("label-map-tile-theme");
  const tilePane = geoMap.getPane("tilePane");

  if (geoCurrentTileTheme === "dark") {
    if (tilePane) tilePane.classList.remove("map-tiles-cyber-dark");
    geoCurrentTileTheme = "osm";
    if (btn) btn.textContent = "🗺️ Street";
  } else {
    if (tilePane) tilePane.classList.add("map-tiles-cyber-dark");
    geoCurrentTileTheme = "dark";
    if (btn) btn.textContent = "🌙 Dark";
  }
}

async function refreshGeoMap(manual = false) {
  if (manual) showToast("Refreshing live visitor locations...", "info", 1800);
  await fetchGeoData(false);
  if (manual) showToast("Geo radar updated!", "info", 1800);
}

let homeGeoMap = null;
let homeGeoTileLayer = null;
let homeGeoMarkersLayer = null;
let homeGeoPointsData = [];
let homeGeoFilteredPoints = [];
let homeGeoPollingTimer = null;
let homeGeoMarkerMap = {};
let homeGeoCurrentTileTheme = "osm";

const HOME_MAP_TILES = {
  osm: {
    url: "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png",
    options: {
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
      subdomains: ["a", "b", "c"],
      maxZoom: 19
    }
  },
  satellite: {
    url: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    options: {
      attribution: 'Tiles &copy; Esri &mdash; Earthstar Geographics',
      maxZoom: 19
    }
  }
};

function switchHomePageView(view) {
  if (view === "geo" && !isHost) {
    return;
  }
  const homeGeoView = document.getElementById("home-geo-view");
  const boardHeader = document.querySelector(".board-header");
  const mainWrapper = document.querySelector(".main-wrapper");
  const bottomBar = document.querySelector(".bottom-compose-bar");
  const btnChat = document.getElementById("btn-topbar-chat");
  const btnGeo = document.getElementById("btn-topbar-geo");

  if (view === "geo") {
    if (boardHeader) boardHeader.style.display = "none";
    if (mainWrapper) mainWrapper.style.display = "none";
    if (bottomBar) bottomBar.style.display = "none";
    if (homeGeoView) homeGeoView.style.display = "flex";

    if (btnChat) btnChat.classList.remove("active");
    if (btnGeo) btnGeo.classList.add("active");

    initOrUpdateHomePageGeoMap(true);
  } else {
    if (homeGeoView) homeGeoView.style.display = "none";
    if (boardHeader) boardHeader.style.display = "";
    if (mainWrapper) mainWrapper.style.display = "";
    if (bottomBar) bottomBar.style.display = "";

    if (btnChat) btnChat.classList.add("active");
    if (btnGeo) btnGeo.classList.remove("active");

    if (homeGeoPollingTimer) {
      clearInterval(homeGeoPollingTimer);
      homeGeoPollingTimer = null;
    }

    setTimeout(() => {
      if (typeof scrollToBottom === "function") scrollToBottom(false);
    }, 60);
  }
}

async function initOrUpdateHomePageGeoMap(fitBounds = true) {
  const mapContainer = document.getElementById("homepage-leaflet-map");
  if (!mapContainer) return;

  if (typeof L === "undefined") {
    setTimeout(() => initOrUpdateHomePageGeoMap(fitBounds), 200);
    return;
  }

  if (!homeGeoMap) {
    try {

      homeGeoMap = L.map("homepage-leaflet-map", {
        center: [14.0, 77.0],
        zoom: 6,
        zoomControl: true,
        attributionControl: true
      });

      const cfg = HOME_MAP_TILES.osm;
      homeGeoTileLayer = L.tileLayer(cfg.url, cfg.options).addTo(homeGeoMap);
      homeGeoMarkersLayer = L.layerGroup().addTo(homeGeoMap);

      if (homeGeoCurrentTileTheme === "dark") {
        const tilePane = homeGeoMap.getPane("tilePane");
        if (tilePane) tilePane.classList.add("map-tiles-cyber-dark");
      }
    } catch (err) {
      console.error("Home geo map initialization error:", err);
      return;
    }
  }

  [50, 150, 400].forEach(ms => {
    setTimeout(() => {
      if (homeGeoMap) homeGeoMap.invalidateSize();
    }, ms);
  });

  await fetchHomeGeoData(fitBounds);

  if (!homeGeoPollingTimer) {
    homeGeoPollingTimer = setInterval(() => {
      const v = document.getElementById("home-geo-view");
      if (v && v.style.display !== "none") {
        fetchHomeGeoData(false);
      } else {
        clearInterval(homeGeoPollingTimer);
        homeGeoPollingTimer = null;
      }
    }, 10000);
  }
}

let homeGeoActiveLayerType = "osm";

function changeHomeMapLayer(style) {
  if (!homeGeoMap) return;
  const tilePane = homeGeoMap.getPane("tilePane");

  if (style === "dark") {

    if (homeGeoActiveLayerType !== "osm") {
      if (homeGeoTileLayer) homeGeoMap.removeLayer(homeGeoTileLayer);
      homeGeoTileLayer = L.tileLayer(HOME_MAP_TILES.osm.url, HOME_MAP_TILES.osm.options).addTo(homeGeoMap);
      homeGeoActiveLayerType = "osm";
    }

    if (tilePane) tilePane.classList.add("map-tiles-cyber-dark");
    homeGeoCurrentTileTheme = "dark";
  } else if (style === "osm") {

    if (tilePane) tilePane.classList.remove("map-tiles-cyber-dark");
    if (homeGeoActiveLayerType !== "osm") {
      if (homeGeoTileLayer) homeGeoMap.removeLayer(homeGeoTileLayer);
      homeGeoTileLayer = L.tileLayer(HOME_MAP_TILES.osm.url, HOME_MAP_TILES.osm.options).addTo(homeGeoMap);
      homeGeoActiveLayerType = "osm";
    }
    homeGeoCurrentTileTheme = "osm";
  } else if (style === "satellite") {

    if (tilePane) tilePane.classList.remove("map-tiles-cyber-dark");
    if (homeGeoActiveLayerType !== "satellite") {
      if (homeGeoTileLayer) homeGeoMap.removeLayer(homeGeoTileLayer);
      homeGeoTileLayer = L.tileLayer(HOME_MAP_TILES.satellite.url, HOME_MAP_TILES.satellite.options).addTo(homeGeoMap);
      homeGeoActiveLayerType = "satellite";
    }
    homeGeoCurrentTileTheme = "satellite";
  }

  const sel = document.getElementById("home-geo-tile-select");
  if (sel) sel.value = style;

  const labels = {
    osm: "Real Street Map (Cities, States & Villages)",
    dark: "Cyber Dark Real Map (All Cities & Villages)",
    satellite: "Satellite Aerial Map (Real Earth View)"
  };
  const label = labels[style] || "Real Map";
  showToast(`Map style switched to: ${label}`, "info", 1800);
}

async function fetchHomeGeoData(autoFit = false) {
  try {
    const res = await fetch("/api/host/geo_intel");
    if (!res.ok) return;
    const data = await res.json();
    if (data.status !== "ok") return;

    homeGeoPointsData = data.points || [];

    const statLocated = document.getElementById("home-geo-stat-located");
    const statOnline = document.getElementById("home-geo-stat-online");
    const statThreats = document.getElementById("home-geo-stat-threats");
    const topBadge = document.getElementById("topbar-geo-badge");
    const sidebarCount = document.getElementById("home-geo-sidebar-count");

    const totalGeocoded = data.geocoded_count || homeGeoPointsData.length;
    if (statLocated) statLocated.textContent = totalGeocoded;
    if (statOnline) statOnline.textContent = data.online_count || 0;
    if (statThreats) statThreats.textContent = data.threat_count || 0;
    if (topBadge) topBadge.textContent = totalGeocoded;
    if (sidebarCount) sidebarCount.textContent = homeGeoPointsData.length;

    filterHomeGeoPoints(autoFit);
  } catch (err) {
    console.error("fetchHomeGeoData error:", err);
  }
}

function filterHomeGeoPoints(autoFit = false) {
  const searchInput = document.getElementById("home-geo-search");
  const riskSelect = document.getElementById("home-geo-filter-risk");

  const query = (searchInput ? searchInput.value : "").trim().toLowerCase();
  const filter = riskSelect ? riskSelect.value : "all";

  homeGeoFilteredPoints = homeGeoPointsData.filter(pt => {
    if (filter === "online" && !pt.is_online) return false;
    if (filter === "threats" && !((pt.risk_score >= 70) || (pt.risk_level && String(pt.risk_level).toLowerCase().includes("high")) || pt.is_vpn || pt.is_tor || pt.is_proxy)) return false;
    if (filter === "clean" && (pt.risk_score >= 30 || (pt.risk_level && String(pt.risk_level).toLowerCase().includes("high")) || pt.is_vpn || pt.is_tor || pt.is_proxy)) return false;

    if (query) {
      const matchTargets = [
        pt.username || "",
        pt.real_name || "",
        pt.handle || "",
        pt.active_handle || "",
        pt.ip || "",
        pt.city || "",
        pt.region || "",
        pt.country || "",
        pt.isp || "",
        pt.asn || ""
      ].join(" ").toLowerCase();
      if (!matchTargets.includes(query)) return false;
    }
    return true;
  });

  renderHomeGeoMarkers(autoFit);
  renderHomeGeoSidebar();
}

function renderHomeGeoSidebar() {
  const listEl = document.getElementById("home-geo-visitor-list");
  if (!listEl) return;

  if (!homeGeoFilteredPoints.length) {
    listEl.innerHTML = `
      <div style="padding:32px 16px; text-align:center; color:var(--text-date); font-size:13px;">
        <div style="font-size:26px; margin-bottom:8px;">🔍</div>
        No visitors match current search or risk filter.
      </div>
    `;
    return;
  }

  const sorted = [...homeGeoFilteredPoints].sort((a, b) => {
    if (Boolean(a.is_online) !== Boolean(b.is_online)) return a.is_online ? -1 : 1;
    if ((a.risk_score || 0) !== (b.risk_score || 0)) return (b.risk_score || 0) - (a.risk_score || 0);
    return new Date(b.last_seen || 0) - new Date(a.last_seen || 0);
  });

  let html = '';
  sorted.forEach(pt => {
    const isOnline = Boolean(pt.is_online);
    const flag = pt.flag_emoji || "🌐";
    const city = escapeHtml(pt.city || "");
    const region = escapeHtml(pt.region || "");
    const country = escapeHtml(pt.country || "Unknown");
    const locParts = [city, region, country].filter(Boolean);
    const locText = locParts.join(", ");

    const username = escapeHtml(pt.username || pt.real_name || pt.handle || pt.active_handle || "Anonymous");
    const realName = escapeHtml(pt.real_name || "");
    const handle = escapeHtml(pt.handle || pt.active_handle || "");
    const avatar = pt.avatar || pt.active_avatar || "";
    const ip = escapeHtml(pt.ip || "");
    const isp = escapeHtml(pt.isp || "Unknown ISP");
    const rScore = pt.risk_score || 0;
    const isHighThreat = (rScore >= 70) || (pt.risk_level && String(pt.risk_level).toLowerCase().includes("high")) || pt.is_vpn || pt.is_tor;
    const isMedThreat = !isHighThreat && ((rScore >= 30) || (pt.risk_level && String(pt.risk_level).toLowerCase().includes("medium")) || pt.is_proxy);

    let riskBadgeClass = "badge-risk-low";
    let riskText = "Clean";
    if (isHighThreat) {
      riskBadgeClass = "badge-risk-high";
      riskText = pt.is_vpn ? "VPN" : (pt.is_tor ? "Tor" : "Threat");
    } else if (isMedThreat) {
      riskBadgeClass = "badge-risk-medium";
      riskText = "Suspicious";
    }

    const isBanned = pt.is_banned === 1;

    html += `
      <div class="geo-visitor-card" onclick="flyToHomeGeoPoint('${ip}')" id="home-card-geo-${ip.replace(/[^a-zA-Z0-9]/g, '_')}">
        <div class="geo-card-top">
          <div class="geo-card-location" title="${locText}">
            <span>${flag}</span>
            <span style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap; max-width:210px;">${locText}</span>
          </div>
          ${isOnline
            ? '<span class="geo-badge-live"><span class="geo-pulse-dot" style="background:#ffffff;"></span> LIVE</span>'
            : `<span class="badge ${riskBadgeClass}" style="font-size:9.5px; padding:2px 5px;">${riskText}</span>`}
        </div>

        <div class="geo-user-badge-header" style="margin: 6px 0;">
          ${avatar ? `<img src="${avatar}" class="geo-card-avatar" alt="Avatar" />` : `<div class="geo-card-avatar-fallback">${flag}</div>`}
          <div style="min-width:0; flex:1;">
            <div class="geo-username-main" title="${username}">
              👤 ${username}
              ${isBanned ? '<span style="color:var(--text-muted); font-size:10px; margin-left:4px;">[BANNED]</span>' : ''}
            </div>
            ${(realName && handle && realName !== handle) ? `<div class="geo-handle-sub">${handle}</div>` : ''}
          </div>
        </div>

        <div class="geo-card-mid" style="margin-top:2px;">
          <span class="geo-card-ip" style="font-family:monospace; font-size:11px; color:var(--text-muted);">${ip}</span>
          <span style="font-size:10px; color:var(--text-date);">${formatCleanTime(pt.last_seen)}</span>
        </div>

        <div class="geo-card-bottom" style="margin-top:4px;">
          <span style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap; max-width:180px; color:var(--text-date); font-size:11px;" title="${isp}">
            ${isp}
          </span>
          <div style="display:flex; gap:4px;">
            <button class="btn-geo-action" onclick="event.stopPropagation(); openIpIntelModal('${ip}')" title="Security Intel" style="padding:1px 6px; font-size:10px;">🛡️</button>
            <button class="btn-geo-action" onclick="event.stopPropagation(); promptRenameIdentity('${ip}', '${realName}')" title="Rename" style="padding:1px 6px; font-size:10px;">✏️</button>
          </div>
        </div>
      </div>
    `;
  });

  listEl.innerHTML = html;
}

function renderHomeGeoMarkers(autoFit = false) {
  if (!homeGeoMap || !homeGeoMarkersLayer) return;

  homeGeoMarkersLayer.clearLayers();
  homeGeoMarkerMap = {};

  if (!homeGeoFilteredPoints.length) return;

  const latLngs = [];
  const coordCounts = {};

  homeGeoFilteredPoints.forEach(pt => {
    let lat = parseFloat(pt.latitude);
    let lon = parseFloat(pt.longitude);
    if (isNaN(lat) || isNaN(lon)) return;

    const coordKey = `${lat.toFixed(4)},${lon.toFixed(4)}`;
    if (coordCounts[coordKey]) {
      const idx = coordCounts[coordKey];
      coordCounts[coordKey]++;
      const angle = idx * 1.396;
      const radius = 0.0035 * Math.sqrt(idx);
      lat += radius * Math.cos(angle);
      lon += radius * Math.sin(angle);
    } else {
      coordCounts[coordKey] = 1;
    }

    const isOnline = Boolean(pt.is_online);
    const isHighThreat = (pt.risk_score >= 70) || (pt.risk_level && String(pt.risk_level).toLowerCase().includes("high")) || pt.is_vpn || pt.is_tor;
    const isMedThreat = !isHighThreat && ((pt.risk_score >= 30) || (pt.risk_level && String(pt.risk_level).toLowerCase().includes("medium")) || pt.is_proxy);

    let pinStyle = "geo-pin-clean";
    if (isHighThreat) pinStyle = "geo-pin-threat";
    else if (isMedThreat) pinStyle = "geo-pin-medium";

    const flag = pt.flag_emoji || "🌐";
    const avatar = pt.avatar || pt.active_avatar;
    let pinInner = avatar
      ? `<img src="${resolveMediaUrl(avatar)}" class="geo-pin-avatar" alt="Avatar" />`
      : `<span class="geo-pin-flag">${flag}</span>`;

    const radar = isOnline ? `<div class="geo-radar-wave"></div>` : "";
    const onlineDot = isOnline ? `<span class="geo-pin-badge-online" title="Live Online"></span>` : "";
    const threatBadge = isHighThreat ? `<span class="geo-pin-badge-threat" title="High Threat">!</span>` : "";

    const customIcon = L.divIcon({
      className: "geo-custom-marker",
      html: `
        <div class="geo-pin-wrapper ${pinStyle} ${isOnline ? 'is-online' : ''}" id="home-pin-${pt.ip.replace(/[^a-zA-Z0-9]/g, '_')}">
          ${radar}
          <div class="geo-pin-core">
            ${pinInner}
          </div>
          ${threatBadge}
          ${onlineDot}
        </div>
      `,
      iconSize: [36, 36],
      iconAnchor: [18, 18],
      popupAnchor: [0, -18]
    });

    const marker = L.marker([lat, lon], { icon: customIcon });

    const safeIp = escapeHtml(pt.ip || "");
    const safeCity = escapeHtml(pt.city || "");
    const safeRegion = escapeHtml(pt.region || "");
    const safeCountry = escapeHtml(pt.country || "");
    const safeLoc = [safeCity, safeRegion, safeCountry].filter(Boolean).join(", ");
    const safeUsername = escapeHtml(pt.username || pt.real_name || pt.handle || "Anonymous");
    const safeReal = escapeHtml(pt.real_name || "");
    const safeHandle = escapeHtml(pt.handle || pt.active_handle || "");
    const safeIsp = escapeHtml(pt.isp || "Unknown ISP");
    const riskScore = pt.risk_score || 0;
    const riskLevel = escapeHtml(pt.risk_level || "Clean");

    let riskBadgeClass = "badge-risk-low";
    if (isHighThreat) riskBadgeClass = "badge-risk-high";
    else if (isMedThreat) riskBadgeClass = "badge-risk-medium";

    const popupHtml = `
      <div class="geo-popup-card">
        <div class="geo-popup-header">
          ${avatar ? `<img src="${resolveMediaUrl(avatar)}" style="width:28px; height:28px; border-radius:50%; border:1px solid var(--border-post);" alt="DP" />` : `<span class="geo-popup-flag">${flag}</span>`}
          <div style="min-width:0; flex:1;">
            <div class="geo-popup-title" style="font-weight:700; color:#fff; font-size:13px;">${safeUsername}</div>
            <div class="geo-popup-ip" style="color:var(--text-muted); font-family:monospace; font-size:11px;">${safeIp}</div>
          </div>
          ${isOnline ? '<span class="geo-badge-live">LIVE</span>' : ''}
        </div>
        <div class="geo-popup-body">
          <div class="geo-popup-row">
            <span class="geo-row-label">Location:</span>
            <span class="geo-row-val" style="color:#fff; font-weight:600;">${flag} ${safeLoc || 'Unknown'}</span>
          </div>
          ${safeReal ? `
          <div class="geo-popup-row">
            <span class="geo-row-label">Real Name:</span>
            <span class="geo-row-val" style="color:var(--text-animal); font-weight:700;">${safeReal}</span>
          </div>` : ''}
          ${safeHandle ? `
          <div class="geo-popup-row">
            <span class="geo-row-label">Handle:</span>
            <span class="geo-row-val">${safeHandle}</span>
          </div>` : ''}
          <div class="geo-popup-row">
            <span class="geo-row-label">Network / ISP:</span>
            <span class="geo-row-val">${safeIsp}</span>
          </div>
          <div class="geo-popup-row">
            <span class="geo-row-label">Threat Level:</span>
            <span class="badge ${riskBadgeClass}">${riskLevel} (${riskScore}/100)</span>
          </div>
          <div class="geo-popup-row">
            <span class="geo-row-label">Last Seen:</span>
            <span class="geo-row-val" style="color:var(--text-date); font-size:10.5px;">${formatCleanTime(pt.last_seen)}</span>
          </div>
        </div>
        <div class="geo-popup-actions">
          <button class="btn-geo-action" onclick="openIpIntelModal('${safeIp}')">🛡️ Intel</button>
          <button class="btn-geo-action" onclick="promptRenameIdentity('${safeIp}', '${safeReal}')">✏️ Rename</button>
          <button class="btn-geo-action btn-geo-danger" onclick="hostBanIp('${safeIp}', true)">🚫 Ban</button>
          <a href="https:
        </div>
      </div>
    `;

    marker.bindPopup(popupHtml, { maxWidth: 320 });
    homeGeoMarkersLayer.addLayer(marker);

    latLngs.push([lat, lon]);
    homeGeoMarkerMap[pt.ip] = { marker, point: pt, lat, lon };
  });

  if (autoFit && latLngs.length > 0) {
    fitAllHomeGeoMarkers();
  }
}

function flyToHomeGeoPoint(ip) {
  const entry = homeGeoMarkerMap[ip];
  if (!entry || !homeGeoMap) {
    showToast(`Visitor coordinates not found for ${ip}`, "info");
    return;
  }

  document.querySelectorAll('#home-geo-visitor-list .geo-visitor-card').forEach(c => c.classList.remove('active-selected'));
  const card = document.getElementById(`home-card-geo-${ip.replace(/[^a-zA-Z0-9]/g, '_')}`);
  if (card) {
    card.classList.add('active-selected');
    card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  homeGeoMap.flyTo([entry.lat, entry.lon], 13, { duration: 1.2 });
  setTimeout(() => {
    entry.marker.openPopup();
  }, 1250);
}

function fitAllHomeGeoMarkers() {
  if (!homeGeoMap || !homeGeoFilteredPoints.length) return;
  const bounds = [];
  Object.values(homeGeoMarkerMap).forEach(e => {
    bounds.push([e.lat, e.lon]);
  });
  if (bounds.length) {
    homeGeoMap.fitBounds(bounds, { padding: [40, 40], maxZoom: 14 });
  }
}

async function refreshHomeGeoMap(manual = false) {
  if (manual) showToast("Refreshing live visitor locations...", "info", 1500);
  await fetchHomeGeoData(false);
  if (manual) showToast("Geo radar updated!", "info", 1500);
}

function promptRenameIdentity(ip, currentName = "") {
  if (typeof promptAssignName === "function") {
    promptAssignName(ip, currentName);
  }
}

function hostBanIp(ip, ban = true) {
  if (typeof hostToggleBan === "function") {
    hostToggleBan(ip, ban);
  }
}

async function loadAiAutomodConfig() {
  try {
    const res = await fetch("/api/host/ai/config");
    const data = await res.json();
    if (data.status === "ok" && data.config) {
      const cfg = data.config;
      const toggle = document.getElementById("ai-automod-toggle");
      const badge = document.getElementById("ai-automod-status-badge");
      const modeSel = document.getElementById("ai-automod-mode-select");
      const purgeCb = document.getElementById("ai-automod-purge-cb");
      const modelSel = document.getElementById("ai-automod-model-select");

      if (toggle) toggle.checked = cfg.enabled;
      if (badge) {
        badge.textContent = cfg.enabled ? "ACTIVE" : "PAUSED";
        badge.className = cfg.enabled ? "ai-status-pill pill-active" : "ai-status-pill pill-off";
      }
      if (modeSel && cfg.mode) modeSel.value = cfg.mode;
      if (purgeCb) purgeCb.checked = cfg.purge;
      if (modelSel && cfg.model) {
        if (!Array.from(modelSel.options).some(o => o.value === cfg.model)) {
          const opt = document.createElement("option");
          opt.value = cfg.model;
          opt.textContent = cfg.model;
          modelSel.appendChild(opt);
        }
        modelSel.value = cfg.model;
      }
      const chatModelSel = document.getElementById("ai-model-select");
      if (cfg.chat_model) {
        currentAiModel = cfg.chat_model;
        if (chatModelSel) {
          if (!Array.from(chatModelSel.options).some(o => o.value === cfg.chat_model)) {
            const opt = document.createElement("option");
            opt.value = cfg.chat_model;
            opt.textContent = cfg.chat_model;
            chatModelSel.appendChild(opt);
          }
          chatModelSel.value = cfg.chat_model;
        }
      }
      const chatBotCb = document.getElementById("ai-chatbot-toggle-cb");
      if (chatBotCb && typeof cfg.chat_bot_enabled !== "undefined") {
        chatBotCb.checked = Boolean(cfg.chat_bot_enabled);
      }
      const personaSel = document.getElementById("ai-persona-mode-select");
      if (personaSel && cfg.persona_mode) {
        personaSel.value = cfg.persona_mode;
      }
      const activeChatCb = document.getElementById("ai-active-chatter-cb");
      if (activeChatCb && typeof cfg.active_chatter !== "undefined") {
        activeChatCb.checked = Boolean(cfg.active_chatter);
      }
      const targetSel = document.getElementById("ai-target-select");
      const customBox = document.getElementById("ai-custom-target-box");
      const customInput = document.getElementById("ai-custom-target-input");
      if (targetSel && cfg.chat_target) {
        const ct = cfg.chat_target;
        if (ct === "everyone" || ct === "mention_only") {
          targetSel.value = ct;
          if (customBox) customBox.style.display = "none";
        } else {
          targetSel.value = "custom";
          if (customBox) {
            customBox.style.display = "block";
            if (customInput) customInput.value = ct;
          }
        }
      }
      const gpuBadge = document.getElementById("ai-gpu-telemetry-badge");
      if (gpuBadge && cfg.gpu_info) {
        gpuBadge.textContent = cfg.gpu_info.status_text;
        gpuBadge.style.color = "var(--text-main)";
        if (cfg.gpu_info.guidance) {
          gpuBadge.title = cfg.gpu_info.guidance;
        }
      }
    }
  } catch (e) {}
}

async function updateAiPersonaMode(mode) {
  try {
    const res = await fetch("/api/host/ai/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ persona_mode: mode })
    });
    const data = await res.json();
    if (data.status === "ok") {
      const modeLabel = mode === "normal_user" ? "Normal User (Casual Student)" : "AI Admin (Superuser)";
      showToast(`AI Persona switched to: ${modeLabel}`, "success");
    }
  } catch (e) {
    showToast("Failed to update persona mode", "error");
  }
}

async function toggleAiActiveChatter(enabled) {
  try {
    const res = await fetch("/api/host/ai/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ active_chatter: enabled })
    });
    const data = await res.json();
    if (data.status === "ok") {
      showToast(`Active Room Chatter ${enabled ? 'Enabled (Listens & talks like peers)' : 'Disabled (Mention only)'}`, enabled ? "success" : "info");
    }
  } catch (e) {
    showToast("Failed to update active chatter setting", "error");
  }
}

async function updateAiChatTarget(target) {
  const customBox = document.getElementById("ai-custom-target-box");
  const customInput = document.getElementById("ai-custom-target-input");
  let valToSend = target;
  if (target === "custom") {
    if (customBox) customBox.style.display = "block";
    valToSend = customInput ? customInput.value.trim() : "";
    if (!valToSend) return;
  } else {
    if (customBox) customBox.style.display = "none";
  }
  try {
    const res = await fetch("/api/host/ai/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_target: valToSend })
    });
    const data = await res.json();
    if (data.status === "ok") {
      const label = target === "everyone" ? "Everyone in room" : (target === "mention_only" ? "Mentions only (@ai)" : `User: ${valToSend}`);
      showToast(`AI Chat Target updated to: ${label}`, "success");
    }
  } catch (e) {
    showToast("Failed to update AI chat target", "error");
  }
}

async function updateAiCustomTarget(targetUser) {
  const val = (targetUser || "").trim();
  if (!val) return;
  try {
    const res = await fetch("/api/host/ai/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_target: val })
    });
    const data = await res.json();
    if (data.status === "ok") {
      showToast(`AI now targeting user: ${val}`, "success");
    }
  } catch (e) {
    showToast("Failed to update AI target", "error");
  }
}

async function toggleAiChatBot(enabled) {
  try {
    const res = await fetch("/api/host/ai/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_bot_enabled: enabled })
    });
    const data = await res.json();
    if (data.status === "ok") {
      showToast(`In-Chat AI Bot (@ai mentions) ${enabled ? 'Enabled' : 'Disabled'}`, enabled ? "success" : "info");
    }
  } catch (e) {
    showToast("Failed to update In-Chat AI Bot setting", "error");
  }
}

async function toggleAiAutomod(enabled) {
  const badge = document.getElementById("ai-automod-status-badge");
  if (badge) {
    badge.textContent = enabled ? "ACTIVE" : "PAUSED";
    badge.className = enabled ? "ai-status-pill pill-active" : "ai-status-pill pill-off";
  }
  try {
    const res = await fetch("/api/host/ai/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled })
    });
    const data = await res.json();
    if (data.status === "ok") {
      showToast(`Real-Time AI Auto-Mod ${enabled ? 'Activated' : 'Paused'}`, enabled ? "success" : "info");
    }
  } catch (e) {
    showToast("Failed to update Auto-Mod setting", "error");
  }
}

async function updateAiAutomodMode(mode) {
  try {
    await fetch("/api/host/ai/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode })
    });
    const label = mode === "delete_and_ban" ? "Delete & Ban Author" : "Delete Only";
    showToast(`AI Auto-Mod Mode: ${label}`, "info");
  } catch (e) {}
}

async function updateAiAutomodPurge(purge) {
  try {
    await fetch("/api/host/ai/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ purge })
    });
    showToast(`Purge on Ban: ${purge ? 'Enabled' : 'Disabled'}`, "info");
  } catch (e) {}
}

async function updateAiAutomodModel(model) {
  try {
    currentAiModel = model;
    await fetch("/api/host/ai/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model: model, chat_model: model })
    });
    const reasoningSel = document.getElementById("ai-model-select");
    if (reasoningSel) reasoningSel.value = model;
    showToast(`AI Active Model set to: ${model}`, "success");
  } catch (e) {
    showToast(`Failed to update model: ${e.message}`, "error");
  }
}

function showModerationWarning(reason, message) {
  const warningText = message || `⚠️ Community Guideline Warning: Your message was flagged for ${reason || 'inappropriate content'}. Please keep discussions respectful. (You have NOT been banned).`;
  showToast(warningText, "warning", 8000);
}

let aiModCount = 0;
function incrementAiModBadge() {
  aiModCount++;
  const b1 = document.getElementById("ai-mod-count");
  const b2 = document.getElementById("host-ailog-count");
  const b3 = document.getElementById("host-flagged-count");
  const b4 = document.getElementById("ai-mod-count-sidebar");
  if (b1) b1.textContent = aiModCount;
  if (b2) b2.textContent = aiModCount;
  if (b3) b3.textContent = aiModCount;
  if (b4) b4.textContent = aiModCount;
  syncEccTelemetryHud();
}

function appendAiLogToDOM(ev) {
  const tbody = document.getElementById("host-ailogs-tbody");
  if (!tbody) return;
  const emptyRow = tbody.querySelector(".no-logs-row");
  if (emptyRow) emptyRow.remove();

  const tr = document.createElement("tr");
  const timeStr = ev.timestamp || new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  const contentSnippet = ev.content ? escapeHtml(ev.content) : "-";

  tr.innerHTML = `
    <td style="font-size:11px; color:var(--text-date); white-space:nowrap;">${timeStr}</td>
    <td><code style="font-size:11px; font-weight:600; color:var(--text-main);">${escapeHtml(ev.ip || 'Unknown')}</code></td>
    <td>${escapeHtml(ev.anon_name || 'Anonymous')}</td>
    <td style="font-weight:600;">#${ev.post_num || '-'}</td>
    <td style="font-size:11.5px; font-weight:600; color:var(--text-main);">${escapeHtml(ev.reason || 'Flagged')}</td>
    <td style="font-size:11px; color:var(--text-date); max-width:200px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;" title="${contentSnippet}">${contentSnippet}</td>
    <td><span style="font-size:10px; padding:2px 7px; border-radius:10px; font-weight:700; color:var(--accent-text); background:var(--accent);">⚠️ Warned</span></td>
    <td>
      <button class="btn-top" style="font-size:10px; padding:2px 6px; margin-right:4px;" onclick="muteIpPrompt('${escapeHtml(ev.ip || '')}')">Mute</button>
      <button class="btn-top" style="font-size:10px; padding:2px 6px; background:rgba(255,255,255,0.08);" onclick="this.closest('tr').remove()">Dismiss</button>
    </td>
  `;
  tbody.insertBefore(tr, tbody.firstChild);
}

async function loadHostAiLogs() {
  const tbody = document.getElementById("host-ailogs-tbody");
  if (!tbody) return;
  tbody.innerHTML = `<tr><td colspan="8" style="text-align:center; color:var(--text-date); padding:20px;">Loading flagged logs...</td></tr>`;
  try {
    const res = await fetch("/api/host/ai/logs");
    const data = await res.json();
    if (data.status === "ok" && data.logs) {
      aiModCount = data.logs.length;
      const b1 = document.getElementById("ai-mod-count");
      const b2 = document.getElementById("host-ailog-count");
      const b3 = document.getElementById("host-flagged-count");
      const b4 = document.getElementById("ai-mod-count-sidebar");
      if (b1) b1.textContent = aiModCount;
      if (b2) b2.textContent = aiModCount;
      if (b3) b3.textContent = aiModCount;
      if (b4) b4.textContent = aiModCount;
      syncEccTelemetryHud();

      if (data.logs.length === 0) {
        tbody.innerHTML = `<tr class="no-logs-row"><td colspan="8" style="text-align:center; color:var(--text-date); padding:25px;">No flagged incidents recorded yet. Violating posts trigger automatic in-chat warnings and are noted here without auto-bans.</td></tr>`;
        return;
      }

      tbody.innerHTML = data.logs.map(log => {
        const dateStr = log.created_at ? new Date(log.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '-';
        const contentSnippet = log.content ? escapeHtml(log.content) : "-";
        return `
          <tr>
            <td style="font-size:11px; color:var(--text-date); white-space:nowrap;">${dateStr}</td>
            <td><code style="font-size:11px; font-weight:600; color:var(--text-main);">${escapeHtml(log.ip || 'Unknown')}</code></td>
            <td>${escapeHtml(log.anon_name || 'Anonymous')}</td>
            <td style="font-weight:600;">#${log.post_num || '-'}</td>
            <td style="font-size:11.5px; font-weight:600; color:var(--text-main);">${escapeHtml(log.reason || 'Flagged')}</td>
            <td style="font-size:11px; color:var(--text-date); max-width:200px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;" title="${contentSnippet}">${contentSnippet}</td>
            <td><span style="font-size:10px; padding:2px 7px; border-radius:10px; font-weight:700; color:var(--accent-text); background:var(--accent);">⚠️ Warned</span></td>
            <td>
              <button class="btn-top" style="font-size:10px; padding:2px 6px; margin-right:4px;" onclick="muteIpPrompt('${escapeHtml(log.ip || '')}')">Mute</button>
              <button class="btn-top" style="font-size:10px; padding:2px 6px; background:rgba(255,255,255,0.08);" onclick="dismissFlaggedLog(${log.id})">Dismiss</button>
            </td>
          </tr>
        `;
      }).join("");
    }
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="8" style="text-align:center; color:var(--text-muted); padding:20px;">Failed to load flagged logs.</td></tr>`;
  }
}

async function dismissFlaggedLog(logId) {
  try {
    const res = await fetch(`/api/host/ai/logs/delete/${logId}`, { method: "POST" });
    const data = await res.json();
    if (data.status === "ok") {
      loadHostAiLogs();
    }
  } catch (e) {}
}

async function clearHostFlaggedLogs() {
  if (!confirm("Are you sure you want to clear all logged flagged IPs?")) return;
  try {
    const res = await fetch("/api/host/ai/logs/clear", { method: "POST" });
    const data = await res.json();
    if (data.status === "ok") {
      showToast("Cleared all flagged IP logs", "success");
      loadHostAiLogs();
    }
  } catch (e) {
    showToast("Failed to clear logs", "error");
  }
}

async function loadHostReviewQueue() {
  const tbody = document.getElementById("host-reviewqueue-tbody");
  if (!tbody) return;
  tbody.innerHTML = `<tr><td colspan="10" style="text-align:center; color:var(--text-date); padding:20px;">Loading review queue...</td></tr>`;
  try {
    const res = await fetch("/api/host/ai/review_queue");
    const data = await res.json();
    if (data.status === "ok") {
      const stats = data.stats || {};
      const pendingCnt = stats.pending || 0;
      const bNav = document.getElementById("host-review-count");
      if (bNav) bNav.textContent = pendingCnt;

      const pStat = document.getElementById("rq-stat-pending");
      const aStat = document.getElementById("rq-stat-approved");
      const rStat = document.getElementById("rq-stat-rejected");
      const mStat = document.getElementById("rq-stat-modified");
      if (pStat) pStat.textContent = stats.pending || 0;
      if (aStat) aStat.textContent = stats.approved || 0;
      if (rStat) rStat.textContent = stats.rejected || 0;
      if (mStat) mStat.textContent = stats.modified || 0;

      if (!data.items || data.items.length === 0) {
        tbody.innerHTML = `<tr><td colspan="10" style="text-align:center; color:var(--text-date); padding:25px;">No items in the review queue. All messages are cleared.</td></tr>`;
        return;
      }

      tbody.innerHTML = data.items.map(item => {
        const timeStr = item.created_at ? new Date(item.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '-';
        const contentStr = item.content ? escapeHtml(item.content) : "-";
        const mediaStr = item.media_path ? `<a href="${escapeHtml(item.media_path)}" target="_blank" style="color:var(--text-main); font-size:11px;">[Media]</a>` : "-";
        const confPct = Math.round((item.confidence || 0) * 100);
        const isPending = item.status === "pending";

        let statusBadge = `<span style="font-size:10px; padding:2px 6px; border-radius:8px; font-weight:700; color:var(--accent-text); background:var(--accent);">Pending</span>`;
        if (item.status === "approved" || item.status === "approve") {
          statusBadge = `<span style="font-size:10px; padding:2px 6px; border-radius:8px; font-weight:700; color:var(--accent-text); background:var(--accent);">Approved</span>`;
        } else if (item.status === "rejected" || item.status === "reject") {
          statusBadge = `<span style="font-size:10px; padding:2px 6px; border-radius:8px; font-weight:700; color:var(--accent-text); background:var(--accent);">Rejected (Pardon)</span>`;
        } else if (item.status === "modified" || item.status === "modify") {
          statusBadge = `<span style="font-size:10px; padding:2px 6px; border-radius:8px; font-weight:700; color:var(--accent-text); background:var(--accent);">Modified</span>`;
        }

        const actionBtns = isPending ? `
          <button class="btn-top" style="font-size:10px; padding:2px 6px; background:var(--bg-hover); color:var(--text-main); border-color:var(--border-post); margin-right:3px;" onclick="adjudicateReviewItem(${item.id}, 'APPROVE')">✓ Approve</button>
          <button class="btn-top" style="font-size:10px; padding:2px 6px; background:var(--bg-hover); color:var(--text-main); border-color:var(--border-post); margin-right:3px;" onclick="adjudicateReviewItem(${item.id}, 'REJECT')">✗ Pardon</button>
          <button class="btn-top" style="font-size:10px; padding:2px 6px; margin-right:3px;" onclick="adjudicateReviewItemPrompt(${item.id})">✎ Edit</button>
        ` : `<span style="font-size:11px; color:var(--text-date);">Adjudicated</span>`;

        return `
          <tr>
            <td style="font-size:11px; font-weight:600;">#${item.id}</td>
            <td style="font-size:11px; color:var(--text-date); white-space:nowrap;">${timeStr}</td>
            <td style="font-weight:600;">Post #${item.post_num || item.item_id || '-'}</td>
            <td style="font-size:11px;">${escapeHtml(item.room_id || 'main')}</td>
            <td style="font-size:11px; max-width:180px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;" title="${contentStr}">${contentStr} ${mediaStr}</td>
            <td style="font-size:11.5px; color:var(--text-muted); font-weight:500;">${escapeHtml(item.reason || '-')}</td>
            <td style="font-size:11px; font-weight:600;">${confPct}%</td>
            <td style="font-size:11px; color:var(--text-main); font-weight:600;">${escapeHtml(item.suggested_action || 'FLAG')}</td>
            <td>${statusBadge}</td>
            <td style="white-space:nowrap;">${actionBtns}</td>
          </tr>
        `;
      }).join("");
    }
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="10" style="text-align:center; color:var(--text-muted); padding:20px;">Failed to load review queue.</td></tr>`;
  }
}

async function adjudicateReviewItem(queueId, action, label = "", notes = "") {
  try {
    const res = await fetch("/api/host/ai/adjudicate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        queue_id: queueId,
        action: action,
        human_label: label,
        notes: notes
      })
    });
    const data = await res.json();
    if (data.status === "success") {
      showToast(data.message || `Item #${queueId} ${action.toLowerCase()}d`, "success");
      loadHostReviewQueue();
    } else {
      showToast(data.message || "Failed to adjudicate item", "error");
    }
  } catch (e) {
    showToast("Error adjudicating review item", "error");
  }
}

function adjudicateReviewItemPrompt(queueId) {
  const corrected = prompt("Enter corrected label (e.g., SAFE, SPAM, HARASSMENT, HATE_SPEECH, DOXXING):", "SAFE");
  if (corrected === null) return;
  const notes = prompt("Enter optional reviewer notes:", "Corrected false positive during host review") || "";
  adjudicateReviewItem(queueId, "MODIFY", corrected.trim(), notes.trim());
}

async function runHostContinuousLearningCycle() {
  if (!confirm("Run offline continuous learning cycle now? This redacts PII, aggregates human corrections, generates candidate weights, and tests against the 530+ regression benchmark.")) return;
  showToast("🔄 Running Continuous Learning Pipeline cycle...", "info");
  try {
    const res = await fetch("/api/host/ai/continuous_learning/run", { method: "POST" });
    const data = await res.json();
    if (data.status === "ok") {
      const rep = data.report || {};
      const msg = `Cycle complete: ${rep.training_samples_collected || 0} samples collected. Gate: ${rep.promoted ? 'PROMOTED' : 'HELD (safety-gated)'}`;
      showToast(msg, rep.promoted ? "success" : "info");
      loadHostReviewQueue();
    } else {
      showToast(data.message || "Cycle failed", "error");
    }
  } catch (e) {
    showToast("Error running continuous learning pipeline", "error");
  }
}

async function loadHostAdminAuditLogs() {
  const tbody = document.getElementById("host-auditlogs-tbody");
  if (!tbody) return;
  tbody.innerHTML = `<tr><td colspan="8" style="text-align:center; color:var(--text-date); padding:20px;">Loading audit logs...</td></tr>`;
  try {
    const res = await fetch("/api/host/ai/audit_logs");
    const data = await res.json();
    if (data.status === "ok" && data.logs) {
      if (data.logs.length === 0) {
        tbody.innerHTML = `<tr><td colspan="8" style="text-align:center; color:var(--text-date); padding:25px;">No audit logs recorded yet. All administrative AI tool executions will appear here.</td></tr>`;
        return;
      }

      tbody.innerHTML = data.logs.map(log => {
        const timeStr = log.timestamp ? new Date(log.timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '-';
        const confPct = Math.round((log.confidence || 0) * 100);
        const isSuccess = (log.result || "").toUpperCase() === "SUCCESS";
        const resBadge = isSuccess ?
          `<span style="font-size:10px; padding:2px 6px; border-radius:8px; font-weight:700; color:var(--accent-text); background:var(--accent);">SUCCESS</span>` :
          `<span style="font-size:10px; padding:2px 6px; border-radius:8px; font-weight:700; color:var(--accent-text); background:var(--accent);">${escapeHtml(log.result || 'PENDING')}</span>`;

        return `
          <tr>
            <td style="font-size:11px; font-weight:600;">#${log.id}</td>
            <td style="font-size:11px; color:var(--text-date); white-space:nowrap;">${timeStr}</td>
            <td style="font-size:11px;"><code style="color:var(--text-main);">${escapeHtml(log.admin_id || 'ai_admin')}</code></td>
            <td style="font-weight:700; color:var(--text-main); font-size:11.5px;">${escapeHtml(log.action || '-')}</td>
            <td style="font-size:11px;"><code>${escapeHtml(log.target || '-')}</code></td>
            <td style="font-size:11px; font-weight:600;">${confPct}%</td>
            <td style="font-size:11px; color:var(--text-date); max-width:220px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;" title="${escapeHtml(log.reason || '')}">${escapeHtml(log.reason || '-')}</td>
            <td>${resBadge}</td>
          </tr>
        `;
      }).join("");
    }
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="8" style="text-align:center; color:var(--text-muted); padding:20px;">Failed to load audit logs.</td></tr>`;
  }
}

async function clearHostAdminAuditLogs() {
  if (!confirm("Are you sure you want to clear all admin audit logs?")) return;
  try {
    const res = await fetch("/api/host/ai/audit_logs/clear", { method: "POST" });
    const data = await res.json();
    if (data.status === "ok") {
      showToast(`Cleared ${data.cleared_count || 0} audit logs`, "success");
      loadHostAdminAuditLogs();
    }
  } catch (e) {
    showToast("Failed to clear audit logs", "error");
  }
}

async function scanAndAutoClean() {
  const box = document.getElementById("ai-chat-messages");
  if (box) {
    const notice = document.createElement("div");
    notice.className = "ai-msg-bubble ai-msg-user";
    notice.innerHTML = `
      <div class="ai-msg-meta"><strong>Admin (You)</strong><span class="ai-msg-time">Now</span></div>
      <div class="ai-msg-content">⚡ <em>Executing Autonomous Scan &amp; Auto-Clean on live messages...</em></div>
    `;
    box.appendChild(notice);

    const loading = document.createElement("div");
    loading.className = "ai-msg-bubble ai-msg-bot";
    loading.innerHTML = `
      <div class="ai-msg-meta"><strong>Qwen AI Guardian</strong><span class="ai-msg-time">Scanning...</span></div>
      <div class="ai-msg-content">Scanning live chat for violations and executing real-time deletions &amp; bans...</div>
    `;
    box.appendChild(loading);
    box.scrollTop = box.scrollHeight;

    try {
      const res = await fetch("/api/host/ai/scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          room_id: currentRoom || "main",
          auto_enforce: true
        })
      });
      const data = await res.json();
      loading.remove();

      const resultBubble = document.createElement("div");
      resultBubble.className = "ai-msg-bubble ai-msg-bot";
      resultBubble.innerHTML = `
        <div class="ai-msg-meta"><strong>Qwen AI Guardian</strong><span class="ai-msg-time">${new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</span></div>
        <div class="ai-msg-content">${formatAiResponse(data.reply || 'Scan complete.')}</div>
      `;
      box.appendChild(resultBubble);
      box.scrollTop = box.scrollHeight;

      if (data.actions_taken && data.actions_taken.length > 0) {
        data.actions_taken.forEach(act => {
          if (act.action === "delete_post" && act.post_num) {
            const el = document.getElementById(`post-${act.post_num}`);
            if (el) el.remove();
          } else if (act.ip) {
            document.querySelectorAll(`.chat-box[data-ip="${act.ip}"]`).forEach(el => el.remove());
          }
        });
        loadHostDevices();
        showToast(`⚡ AI Cleaned ${data.actions_taken.length} violation(s) in real-time!`, "success", 4000);
      } else {
        showToast("Scan completed: Board is clean.", "info");
      }
      loadHostAiLogs();
    } catch (err) {
      loading.remove();
      showToast("Scan & Auto-Clean failed: " + err.message, "error");
    }
  }
}

async function checkAiBackendStatus() {
  const pulseDot = document.getElementById("ai-pulse-dot");
  const statusText = document.getElementById("ai-status-text");
  const modelSelect = document.getElementById("ai-model-select");

  if (pulseDot) pulseDot.style.background = "#ffffff";
  if (statusText) statusText.textContent = "Checking Ollama...";

  try {
    const res = await fetch("/api/host/ai/status");
    const data = await res.json();
    if (data.status === "ok" && data.ollama_online) {
      if (pulseDot) pulseDot.style.background = "#ffffff";
      if (statusText) statusText.textContent = "Qwen / Ollama Online";

      const automodModelSelect = document.getElementById("ai-automod-model-select");
      if (data.models && data.models.length > 0) {
        if (modelSelect) {
          modelSelect.innerHTML = data.models.map(m => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`).join("");
          if (data.automod_config && data.automod_config.chat_model && data.models.includes(data.automod_config.chat_model)) {
            currentAiModel = data.automod_config.chat_model;
          } else if (data.models.includes(currentAiModel)) {

          } else if (data.best_admin_model && data.models.includes(data.best_admin_model)) {
            currentAiModel = data.best_admin_model;
          } else if (data.default_model && data.models.includes(data.default_model)) {
            currentAiModel = data.default_model;
          } else {
            currentAiModel = data.models[0];
          }
          modelSelect.value = currentAiModel;
        }

        if (automodModelSelect) {
          const currentAutomodVal = (data.automod_config && data.automod_config.model) || automodModelSelect.value;
          automodModelSelect.innerHTML = data.models.map(m => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`).join("");
          if (data.models.includes(currentAutomodVal)) {
            automodModelSelect.value = currentAutomodVal;
          } else if (data.fast_model && data.models.includes(data.fast_model)) {
            automodModelSelect.value = data.fast_model;
          } else {
            automodModelSelect.value = data.models[0];
          }
        }
      }
      if (data.review_queue_stats) {
        const bNav = document.getElementById("host-review-count");
        if (bNav) bNav.textContent = data.review_queue_stats.pending || 0;
      }
      const gpuBadge = document.getElementById("ai-gpu-telemetry-badge");
      if (gpuBadge && data.gpu_info) {
        gpuBadge.textContent = data.gpu_info.status_text;
        gpuBadge.style.color = "var(--text-main)";
        if (data.gpu_info.guidance) {
          gpuBadge.title = data.gpu_info.guidance;
        }
      }
      loadAiAutomodConfig();
    } else {
      if (pulseDot) pulseDot.style.background = "#ffffff";
      if (statusText) statusText.textContent = "Ollama Offline";
    }
  } catch (err) {
    if (pulseDot) pulseDot.style.background = "#ffffff";
    if (statusText) statusText.textContent = "Connection Error";
  }
}

async function updateSelectedAiModel(modelName) {
  currentAiModel = modelName;
  try {
    await fetch("/api/host/ai/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_model: modelName, model: modelName })
    });
    const automodSel = document.getElementById("ai-automod-model-select");
    if (automodSel) automodSel.value = modelName;
    showToast(`In-Chat AI Model set to: ${modelName}`, "success");
  } catch (err) {
    showToast(`Failed to update model: ${err.message}`, "error");
  }
}

function clearAiChat() {
  aiChatHistory = [];
  const box = document.getElementById("ai-chat-messages");
  if (!box) return;
  box.innerHTML = `
    <div class="ai-msg-bubble ai-msg-bot">
      <div class="ai-msg-meta">
        <div class="ai-meta-author">
          <svg class="ui-icon ui-icon-xs" style="color:var(--text-muted);" aria-hidden="true"><use href="#icon-cpu"></use></svg>
          <strong>Qwen AI Co-Pilot</strong>
          <span class="ai-model-tag">${escapeHtml(currentAiModel)}</span>
        </div>
        <span class="ai-msg-time">Ready</span>
      </div>
      <div class="ai-msg-content">Conversation history cleared. Ready for your next request!</div>
    </div>
  `;
}

function sendAiQuickAction(type) {
  const input = document.getElementById("ai-chat-input");
  if (!input) return;

  if (type === "summarize") {
    input.value = "Summarize the key topics and discussions happening in the chat right now.";
  } else if (type === "audit") {
    input.value = "Audit recent messages for toxicity, hate speech, spam, or leaked private numbers/data.";
  } else if (type === "announcement") {
    input.value = "Draft a clean, friendly admin announcement reminding users about board rules and staying respectful.";
  } else if (type === "join_chat") {
    const personaSel = document.getElementById("ai-persona-mode-select");
    if (personaSel && personaSel.value === "normal_user") {
      input.value = "Talk like a normal user in this chat room and join the conversation naturally.";
    } else {
      input.value = "Join this chat room now and post a friendly greeting as AI Admin.";
    }
  } else if (type === "create_room") {
    input.value = "Create a new public chat room named 'AI Lounge' with a friendly welcome message.";
  } else if (type === "broadcast") {
    input.value = "Broadcast an urgent announcement: 'AI Super Admin is active on the network. Enjoy chatting!'";
  } else if (type === "pin_latest") {
    input.value = "Pin the latest message in this room so all participants see it.";
  } else if (type === "geo_stats") {
    input.value = "Where are most users connected from? Analyze geographic distribution.";
  } else if (type === "device_stats") {
    input.value = "Analyze connected device behavior and proxy/VPN ratios.";
  } else if (type === "feedback_stats") {
    input.value = "Analyze student feedback and summarize key issues.";
  }
  submitAiChat(new Event("submit"));
}

async function submitAiChat(e) {
  if (e && e.preventDefault) e.preventDefault();

  const input = document.getElementById("ai-chat-input");
  const box = document.getElementById("ai-chat-messages");
  const sendBtn = document.getElementById("btn-ai-send");
  const includeContextCb = document.getElementById("ai-include-context-cb");
  const modelSelect = document.getElementById("ai-model-select");

  if (!input || !box) return;
  const prompt = input.value.trim();
  if (!prompt) return;

  input.value = "";
  const timeStr = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

  const userBubble = document.createElement("div");
  userBubble.className = "ai-msg-bubble ai-msg-user";
  userBubble.innerHTML = `
    <div class="ai-msg-meta">
      <div class="ai-meta-author">
        <svg class="ui-icon ui-icon-xs" aria-hidden="true"><use href="#icon-user"></use></svg>
        <strong>Admin (You)</strong>
      </div>
      <span class="ai-msg-time">${timeStr}</span>
    </div>
    <div class="ai-msg-content">${escapeHtml(prompt)}</div>
  `;
  box.appendChild(userBubble);

  const loadingBubble = document.createElement("div");
  loadingBubble.className = "ai-msg-bubble ai-msg-bot";
  loadingBubble.id = "ai-loading-bubble";
  loadingBubble.innerHTML = `
    <div class="ai-msg-meta">
      <div class="ai-meta-author">
        <svg class="ui-icon ui-icon-xs" style="color:var(--text-muted);" aria-hidden="true"><use href="#icon-cpu"></use></svg>
        <strong>Qwen AI Co-Pilot</strong>
        <span class="ai-model-tag">${escapeHtml(modelSelect ? modelSelect.value : currentAiModel)}</span>
      </div>
      <span class="ai-msg-time">Reasoning...</span>
    </div>
    <div class="ai-msg-content" style="color:var(--text-date); font-style:italic;">
      <span class="online-pulse-dot" style="background:var(--btn-submit);"></span> Analyzing live context snapshot &amp; generating response...
    </div>
  `;
  box.appendChild(loadingBubble);
  box.scrollTop = box.scrollHeight;

  if (sendBtn) sendBtn.disabled = true;

  const targetModel = modelSelect ? modelSelect.value : currentAiModel;
  const includeContext = includeContextCb ? includeContextCb.checked : true;

  try {
    const res = await fetch("/api/host/ai/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        prompt: prompt,
        history: aiChatHistory,
        model: targetModel,
        include_context: includeContext,
        room_id: currentRoom || "main"
      })
    });

    const data = await res.json();
    loadingBubble.remove();

    const botBubble = document.createElement("div");
    botBubble.className = "ai-msg-bubble ai-msg-bot";

    const replyText = data.reply || "No response received.";
    const latencyBadge = data.latency_ms ? `${(data.latency_ms / 1000).toFixed(1)}s` : "";

    const actionsTaken = data.actions_taken || [];
    const executedPostNums = new Set();
    let hasBans = false;

    actionsTaken.forEach(act => {
      if (act.post_num) executedPostNums.add(parseInt(act.post_num, 10));
      if (act.action === "delete_post" && act.post_num) {
        const el = document.getElementById(`post-${act.post_num}`);
        if (el) el.remove();
      } else if (act.action === "ban_author" || act.action === "purge_author" || act.action === "ban_user" || act.action === "ban_author_by_name") {
        hasBans = true;
        if (act.ip) {
          document.querySelectorAll(`.chat-box[data-ip="${act.ip}"]`).forEach(el => el.remove());
        }
      } else if (act.action === "clear_chat") {
        const stream = document.getElementById("posts-stream");
        if (stream) stream.innerHTML = '<div style="text-align:center; padding: 40px; color: var(--text-date);">No messages yet.</div>';
      } else if (act.action === "post_message") {
        showToast(`💬 AI posted message to room #${act.room_id || 'main'}`, "info", 3500);
      } else if (act.action === "create_room") {
        showToast(`🏷️ AI created room '${act.name || act.room_id}'`, "success", 4000);
        if (typeof loadHostGroups === "function") loadHostGroups();
      } else if (act.action === "delete_room") {
        showToast(`🗑️ AI deleted room #${act.room_id}`, "warning", 3000);
        if (typeof loadHostGroups === "function") loadHostGroups();
      } else if (act.action === "pin_post" && act.post_num) {
        showToast(`📌 AI pinned post #${act.post_num}`, "info", 3000);
      } else if (act.action === "unpin_post" && act.post_num) {
        showToast(`📍 AI unpinned post #${act.post_num}`, "info", 3000);
      } else if (act.action === "mute_user") {
        showToast(`🔇 AI muted user for ${act.minutes || 15} minutes`, "warning", 3500);
        hasBans = true;
      } else if (act.action === "unmute_user") {
        showToast(`🔊 AI unmuted user`, "success", 3000);
        hasBans = true;
      } else if (act.action === "unban_user") {
        showToast(`✅ AI unbanned user`, "success", 3000);
        hasBans = true;
      } else if (act.action === "announce") {
        showToast(`📢 AI broadcasted announcement: "${act.message}"`, "info", 4000);
      } else if (act.action === "assign_name") {
        showToast(`📝 AI assigned name '${act.real_name}' to ${act.ip}`, "success", 3500);
        hasBans = true;
      }
    });

    if (actionsTaken.length > 0) {
      showToast(`⚡ AI Executed: ${actionsTaken.length} administrative action${actionsTaken.length > 1 ? 's' : ''} taken!`, "success", 4000);
      if (hasBans) {
        loadHostDevices();
      }
      if (typeof loadHostAiLogs === "function") {
        loadHostAiLogs();
      }
    }

    const postMatches = [...replyText.matchAll(/(?:post|#)\s*#?(\d{1,7})\b/gi)];
    const mentionedPosts = [...new Set(postMatches.map(m => parseInt(m[1], 10)))]
      .filter(pNum => !executedPostNums.has(pNum) && document.getElementById(`post-${pNum}`));

    let postActionButtons = '';
    if (mentionedPosts.length > 0) {
      mentionedPosts.slice(0, 3).forEach(pNum => {
        postActionButtons += `
          <button type="button" class="btn-top btn-ai-action-post" onclick="hostDeletePost(${pNum})" title="Permanently delete post #${pNum}">
            ${renderIcon('trash', 'ui-icon-xs')} Delete #${pNum}
          </button>
          <button type="button" class="btn-top btn-ai-action-ban" onclick="hostBanUserByTag(${pNum}, true)" title="Ban author of post #${pNum}">
            ${renderIcon('shield', 'ui-icon-xs')} Ban Author #${pNum}
          </button>
        `;
      });
    }

    botBubble.innerHTML = `
      <div class="ai-msg-meta">
        <div class="ai-meta-author">
          <svg class="ui-icon ui-icon-xs" style="color:var(--text-muted);" aria-hidden="true"><use href="#icon-cpu"></use></svg>
          <strong>Qwen AI Co-Pilot</strong>
          <span class="ai-model-tag">${escapeHtml(data.model || targetModel)}</span>
        </div>
        <span class="ai-msg-time">${latencyBadge ? latencyBadge + ' • ' : ''}${new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</span>
      </div>
      <div class="ai-msg-content">${formatAiResponse(replyText)}</div>
      <div class="ai-msg-actions">
        ${postActionButtons}
        <button type="button" class="btn-top" style="font-size:11px; padding:2px 8px;" onclick="copyAiReply(this)" title="Copy text to clipboard">
          ${renderIcon('copy', 'ui-icon-xs')} Copy
        </button>
        <button type="button" class="btn-top" style="font-size:11px; padding:2px 8px; color:var(--host-banner-text);" onclick="useAiAsAnnouncement(this)" title="Insert into Broadcast Announcement box">
          ${renderIcon('megaphone', 'ui-icon-xs')} Use as Broadcast
        </button>
      </div>
    `;
    box.appendChild(botBubble);

    aiChatHistory.push({ role: "user", content: prompt });
    aiChatHistory.push({ role: "assistant", content: replyText });

  } catch (err) {
    loadingBubble.remove();
    const errBubble = document.createElement("div");
    errBubble.className = "ai-msg-bubble ai-msg-bot";
    errBubble.innerHTML = `
      <div class="ai-msg-meta" style="color:var(--text-muted);">
        <strong>Error</strong>
        <span class="ai-msg-time">${timeStr}</span>
      </div>
      <div class="ai-msg-content" style="color:var(--text-muted);">
        Failed to communicate with Qwen AI: ${escapeHtml(err.message)}
      </div>
    `;
    box.appendChild(errBubble);
  } finally {
    if (sendBtn) sendBtn.disabled = false;
    box.scrollTop = box.scrollHeight;
    input.focus();
  }
}

function formatAiResponse(text) {
  if (!text) return "";
  let formatted = escapeHtml(text);
  formatted = formatted.replace(/```([\s\S]*?)```/g, '<pre><code>$1</code></pre>');
  formatted = formatted.replace(/`([^`]+)`/g, '<code>$1</code>');
  formatted = formatted.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');

  formatted = formatted.replace(/(?:[🧹🗑️🚫🛡️🔥⚠️]\s*)?<strong>\[Action\s*(Executed|Failed):\s*([^\]]+)\]<\/strong>/gi, (match, status, content) => {
    const isBan = content.toLowerCase().includes('ban');
    const isPurge = content.toLowerCase().includes('purge');
    const isFail = status.toLowerCase() === 'failed';
    const cls = isFail ? 'ai-executed-badge badge-failed' : (isBan || isPurge ? 'ai-executed-badge badge-banned' : 'ai-executed-badge');
    const icon = isFail ? renderIcon('alert-triangle', 'ui-icon-xs') : (isBan ? renderIcon('shield', 'ui-icon-xs') : renderIcon('check-circle', 'ui-icon-xs'));
    return `<span class="${cls}">${icon} [Action ${status}: ${content}]</span>`;
  });
  return formatted;
}

function copyAiReply(btn) {
  const bubble = btn.closest(".ai-msg-bot");
  if (!bubble) return;
  const content = bubble.querySelector(".ai-msg-content");
  if (!content) return;
  navigator.clipboard.writeText(content.innerText).then(() => {
    showToast("AI reply copied to clipboard!", "info");
  }).catch(() => {
    showToast("Failed to copy", "error");
  });
}

function useAiAsAnnouncement(btn) {
  const bubble = btn.closest(".ai-msg-bot");
  if (!bubble) return;
  const content = bubble.querySelector(".ai-msg-content");
  if (!content) return;
  const text = content.innerText.trim();
  const announceInput = document.getElementById("announce-input");
  if (announceInput) {
    announceInput.value = text;
    announceInput.focus();
    showToast("Pasted into Broadcast Announcement box above!", "info");
  }
}

let allHostIdentities = [];
let currentInspectedProfile = null;

function loadHostDevices() {
  const tbody = document.getElementById("host-table-tbody");
  if (!tbody) return;
  tbody.innerHTML = '<tr><td colspan="7" style="text-align:center; padding:15px; color:var(--text-date);"><span class="online-pulse-dot"></span> Loading visitor IP intelligence...</td></tr>';

  fetch("/api/host/identities")
    .then(r => r.json())
    .then(data => {
      allHostIdentities = data.identities || [];
      const countEl = document.getElementById("host-device-count");
      if (countEl) countEl.innerText = allHostIdentities.length;
      const geoCountEl = document.getElementById("host-geo-count");
      if (geoCountEl) {
        const geoCount = allHostIdentities.filter(i => i.latitude !== null && i.latitude !== undefined).length;
        geoCountEl.innerText = geoCount;
      }
      syncEccTelemetryHud();
      filterHostDevices();
    })
    .catch(e => {
      tbody.innerHTML = `<tr><td colspan="7" style="color:red; padding:15px;">Error loading devices: ${e.message}</td></tr>`;
    });
}

function filterHostDevices() {
  const searchInput = document.getElementById("host-ip-search-input");
  const riskFilter = document.getElementById("host-ip-risk-filter");
  const query = (searchInput ? searchInput.value : "").trim().toLowerCase();
  const risk = riskFilter ? riskFilter.value : "all";

  const filtered = allHostIdentities.filter(client => {
    const score = client.risk_score || 0;
    if (risk === "high" && score < 60) return false;
    if (risk === "medium" && (score < 25 || score >= 60)) return false;
    if (risk === "low" && score >= 25) return false;
    if (risk === "proxy" && !client.is_proxy && !client.is_vpn) return false;
    if (risk === "tor" && !client.is_tor) return false;
    if (risk === "hosting" && !client.is_hosting) return false;
    if (risk === "mobile" && !client.is_mobile) return false;
    if (risk === "lan" && client.ip_scope !== "Private LAN (RFC 1918)" && client.ip_scope !== "Localhost / Loopback") return false;

    if (query) {
      const matchTarget = [
        client.ip || "",
        client.hostname || "",
        client.country || "",
        client.city || "",
        client.region || "",
        client.isp || "",
        client.asn || "",
        client.real_name || "",
        client.device_summary || "",
        client.mac || ""
      ].join(" ").toLowerCase();
      if (!matchTarget.includes(query)) return false;
    }

    return true;
  });

  renderHostDevices(filtered);
}

function renderHostDevices(identitiesList) {
  const tbody = document.getElementById("host-table-tbody");
  if (!tbody) return;

  if (!identitiesList || identitiesList.length === 0) {
    tbody.innerHTML = '<tr><td colspan="7" style="text-align:center; padding:20px; color:var(--text-date);">No visitors match current search or filters.</td></tr>';
    return;
  }

  tbody.innerHTML = identitiesList.map(client => {
    const realNameDisplay = client.real_name
      ? `<strong style="color:var(--text-animal);">${escapeHtml(client.real_name)}</strong>`
      : '<em style="color:var(--text-date);">(None)</em>';

    const isBanned = client.is_banned === 1;
    const isMuted = client.is_muted === 1;

    let statusBadge = client.is_online
      ? '<span style="color:var(--text-main); font-weight:bold; display:inline-flex; align-items:center; gap:4px;"><span class="online-pulse-dot" style="background:#ffffff; box-shadow:none;"></span> Online</span>'
      : '<span style="color:var(--text-date); font-size:11px;">Offline</span>';

    if (isBanned) statusBadge = `<span style="color:var(--text-muted); font-weight:bold; display:inline-flex; align-items:center; gap:4px;">${renderIcon('ban', 'ui-icon-xs')} Banned</span>`;
    else if (isMuted) statusBadge = `<span style="color:var(--text-muted); font-weight:bold; display:inline-flex; align-items:center; gap:4px;">${renderIcon('volume-x', 'ui-icon-xs')} Muted</span>`;

    const score = client.risk_score || 0;
    let riskBadgeClass = "badge-risk-low";
    let riskLabel = "Clean";
    if (score >= 60) {
      riskBadgeClass = "badge-risk-high";
      riskLabel = "High Threat";
    } else if (score >= 25) {
      riskBadgeClass = "badge-risk-medium";
      riskLabel = "Suspicious";
    }

    let intelTags = "";
    if (client.is_tor) intelTags += '<span class="badge-intel-tag tag-tor">🧅 Tor</span>';
    if (client.is_proxy || client.is_vpn) intelTags += '<span class="badge-intel-tag tag-vpn">🛡️ Proxy/VPN</span>';
    if (client.is_hosting) intelTags += '<span class="badge-intel-tag tag-hosting">☁️ Cloud</span>';
    if (client.is_mobile) intelTags += '<span class="badge-intel-tag tag-mobile">📱 Mobile</span>';
    if (client.ip_scope === "Private LAN (RFC 1918)" || client.ip_scope === "Localhost / Loopback") {
      intelTags += '<span class="badge-intel-tag tag-lan">🏠 LAN</span>';
    }

    const flag = client.flag_emoji || '🌐';
    const locText = [client.city, client.country].filter(Boolean).join(", ") || (client.ip_scope === "Localhost / Loopback" ? "Localhost" : "Pending Scan");
    const ispText = client.isp || (client.ip_scope === "Localhost / Loopback" ? "Localhost Interface" : "Unknown ISP");
    const hasCoords = client.latitude !== null && client.latitude !== undefined;

    return `
      <tr>
        <td>
          <div style="display:flex; align-items:center; gap:6px;">
            <span style="font-size:16px;">${flag}</span>
            <div>
              <strong style="cursor:pointer; color:var(--btn-submit);" onclick="openIpIntelModal('${client.ip}')" title="Click to view full Security Intel">${client.ip}</strong><br>
              <small style="color:var(--text-date); font-size:10px;">${escapeHtml(client.hostname || client.ip_scope || '')}</small>
            </div>
          </div>
        </td>
        <td>
          <span style="font-size:12px; font-weight:500;">${escapeHtml(locText)}</span><br>
          <small style="color:var(--text-date); font-size:10.5px;">${escapeHtml(client.region || '')}</small>
        </td>
        <td>
          <span style="font-size:12px; font-weight:500;">${escapeHtml(ispText)}</span><br>
          <small style="color:var(--text-date); font-size:10px; font-family:monospace;">${escapeHtml(client.asn || '')}</small>
        </td>
        <td>
          <span class="badge-risk ${riskBadgeClass}">${riskLabel} (${score})</span>
          <div style="margin-top:2px;">${intelTags || '<small style="color:var(--text-date); font-size:10px;">Clean IP</small>'}</div>
        </td>
        <td>
          ${realNameDisplay}<br>
          <small style="color:var(--text-date);">${escapeHtml(client.device_summary || 'Unknown Device')}</small>
        </td>
        <td>
          <div style="font-weight:700;">${client.message_count || 0}</div>
          <div style="margin-top:2px;">${statusBadge}</div>
        </td>
        <td>
          <div style="display:flex; gap:4px; flex-wrap:wrap;">
            <button class="btn-table-action" onclick="openIpIntelModal('${client.ip}')" title="Deep Security Dossier">
              🛡️ Intel
            </button>
            ${hasCoords ? `
            <button class="btn-table-action" style="color:var(--text-main); border-color:var(--border-post);" onclick="switchHostTab('geo'); setTimeout(() => flyToGeoPoint('${client.ip}'), 300);" title="View on Live Geo Map">
              📍 Geo
            </button>` : ''}
            <button class="btn-host-mini btn-intel" onclick="openIpIntelModal('${client.ip}')">${renderIcon('shield', 'ui-icon-xs')} Intel</button>
            <button class="btn-host-mini" onclick="promptAssignName('${client.ip}', '${escapeHtml(client.real_name || '')}')">${renderIcon('edit', 'ui-icon-xs')} Name</button>
            <button class="btn-host-mini" onclick="hostMuteUser('${client.ip}', ${!isMuted})">${isMuted ? renderIcon('volume-2', 'ui-icon-xs') + ' Unmute' : renderIcon('volume-x', 'ui-icon-xs') + ' Mute'}</button>
            <button class="btn-host-mini btn-danger" onclick="hostToggleBan('${client.ip}', ${!isBanned})">${isBanned ? renderIcon('check-circle', 'ui-icon-xs') + ' Unban' : renderIcon('ban', 'ui-icon-xs') + ' Ban'}</button>
            <button class="btn-host-mini btn-danger" onclick="hostPurgeIP('${client.ip}')">${renderIcon('trash', 'ui-icon-xs')} Purge</button>
          </div>
        </td>
      </tr>
    `;
  }).join('');
}

function promptInspectAnyIp() {
  const targetIp = prompt("Enter IPv4 or IPv6 address to inspect for security intelligence:");
  if (targetIp && targetIp.trim()) {
    openIpIntelModal(targetIp.trim());
  }
}

async function hostScanAllIps() {
  try {
    const res = await fetch("/api/host/ip_intel/scan_all", { method: "POST" });
    const data = await res.json();
    alert(data.message || "Security scan started in background. Refreshing in 2 seconds...");
    setTimeout(() => {
      loadHostDevices();
    }, 2500);
  } catch (e) {
    alert("Error starting scan: " + e.message);
  }
}

function hostExportIpIntel(format = "json") {
  window.open(`/api/host/ip_intel/export?format=${encodeURIComponent(format)}`, "_blank");
}

async function openIpIntelModal(ip, forceRefresh = false) {
  const modal = document.getElementById("modal-ip-intel");
  const body = document.getElementById("ip-intel-modal-body");
  if (!modal || !body) return;

  modal.style.display = "flex";
  body.innerHTML = `
    <div style="text-align:center; padding:40px 20px; color:var(--text-date);">
      <div style="margin-bottom:12px;">${renderIcon('shield', 'ui-icon-lg', 'style="color:var(--text-main); animation:pulseHighRisk 1.5s infinite;"')}</div>
      <div style="font-size:15px; font-weight:600; color:var(--text-base);">Fetching Security Intelligence for <span style="font-family:monospace; color:var(--text-main);">${escapeHtml(ip)}</span>...</div>
      <div style="font-size:12px; margin-top:6px;">Querying Geolocation, ASN, Tor DNSBL, and Threat Signatures...</div>
    </div>
  `;

  try {
    const url = `/api/host/ip_intel/${encodeURIComponent(ip)}${forceRefresh ? '?refresh=1' : ''}`;
    const res = await fetch(url);
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || `Server returned HTTP ${res.status}`);
    }
    const data = await res.json();
    currentInspectedProfile = data.profile;
    renderIpIntelModalContent(data.profile);
  } catch (e) {
    body.innerHTML = `
      <div style="text-align:center; padding:30px; color:var(--text-muted);">
        <div style="font-size:18px; margin-bottom:8px;">⚠️ Failed to load IP Intelligence</div>
        <div style="font-size:13px; color:var(--text-date); margin-bottom:14px;">${escapeHtml(e.message)}</div>
        <button class="btn-top" onclick="openIpIntelModal('${escapeHtml(ip)}', true)">
          ${renderIcon('refresh', 'ui-icon-xs')} Retry Fresh Lookup
        </button>
      </div>
    `;
  }
}

function renderIpIntelModalContent(profile) {
  const body = document.getElementById("ip-intel-modal-body");
  if (!body || !profile) return;

  const ident = profile.identity || {};
  const intel = profile.intel || {};
  const stats = profile.stats || {};
  const handles = profile.handles || [];
  const recentPosts = profile.recent_posts || [];

  const ip = ident.ip || intel.ip || "Unknown IP";
  const flag = intel.flag_emoji || '🌐';
  const country = intel.country || "Unknown Country";
  const countryCode = intel.country_code || "";
  const city = intel.city || "";
  const region = intel.region || "";
  const postal = intel.postal || "";
  const lat = intel.latitude;
  const lon = intel.longitude;
  const timezoneStr = intel.timezone || "N/A";
  const localTime = intel.local_time || "N/A";
  const utcOffset = intel.utc_offset || "";

  const isp = intel.isp || "Unknown ISP";
  const org = intel.org || "Unknown Organization";
  const asn = intel.asn || "Unknown ASN";
  const hostname = intel.hostname || ident.hostname || "No PTR Record";
  const mac = ident.mac || intel.mac || "N/A";
  const ipScope = intel.ip_scope || "Public Internet";
  const ipVersion = intel.ip_version || "IPv4";

  const isProxy = intel.is_proxy === 1;
  const isVpn = intel.is_vpn === 1;
  const isTor = intel.is_tor === 1;
  const isHosting = intel.is_hosting === 1;
  const isMobile = intel.is_mobile === 1;
  const isBanned = ident.is_banned === 1;
  const isMuted = ident.is_muted === 1;
  const riskScore = intel.risk_score || 0;
  const riskLevel = intel.risk_level || (riskScore >= 60 ? "High Risk" : riskScore >= 25 ? "Medium Risk" : "Low Risk");
  const riskFactors = intel.risk_factors || [];

  const googleMapsUrl = (lat != null && lon != null) ? `https://www.google.com/maps?q=${lat},${lon}` : null;
  const osmUrl = (lat != null && lon != null) ? `https://www.openstreetmap.org/?mlat=${lat}&mlon=${lon}#map=12/${lat}/${lon}` : null;

  let meterColor = "#ffffff";
  let badgeClass = "badge-risk-low";
  if (riskScore >= 60) {
    meterColor = "#71717a";
    badgeClass = "badge-risk-high";
  } else if (riskScore >= 25) {
    meterColor = "#a1a1aa";
    badgeClass = "badge-risk-medium";
  }

  const handlesHTML = handles.length > 0
    ? handles.map(h => `<span class="badge-intel-tag" style="background:var(--bg-post); border:1px solid var(--border-post);">${escapeHtml(h.anon_name || 'Anonymous')}</span>`).join(" ")
    : '<span style="color:var(--text-date); font-size:11px;">No handles recorded</span>';

  let recentPostsHTML = '<div style="color:var(--text-date); font-size:11px;">No messages sent yet from this IP.</div>';
  if (recentPosts.length > 0) {
    recentPostsHTML = `
      <div style="max-height:140px; overflow-y:auto; border:1px solid var(--border-post); border-radius:6px; background:var(--bg-form);">
        <table style="width:100%; border-collapse:collapse; font-size:11px;">
          <tbody>
            ${recentPosts.map(p => `
              <tr style="border-bottom:1px solid var(--border-post);">
                <td style="padding:4px 8px; font-weight:700; color:var(--text-animal); width:80px;">#${p.post_num}</td>
                <td style="padding:4px 8px; max-width:300px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${escapeHtml(p.content || '[Attachment]')}</td>
                <td style="padding:4px 8px; color:var(--text-date); font-size:10px; width:70px; text-align:right;">${p.room_id || 'main'}</td>
              </tr>
            `).join('')}
          </tbody>
        </table>
      </div>
    `;
  }

  body.innerHTML = `
    <!-- Top Header Banner -->
    <div class="ip-intel-header-banner">
      <div class="ip-intel-title-box">
        <span style="font-size:26px;">${flag}</span>
        <div>
          <div class="ip-intel-large-ip">${escapeHtml(ip)}</div>
          <div style="display:flex; align-items:center; gap:6px; margin-top:3px; flex-wrap:wrap;">
            <span class="badge-intel-tag tag-lan">${escapeHtml(ipScope)}</span>
            <span class="badge-intel-tag" style="background:var(--bg-hover); color:var(--text-main); border:1px solid var(--border-post);">${escapeHtml(ipVersion)}</span>
            ${ident.real_name ? `<span style="font-size:12px; color:var(--text-animal); font-weight:700;">👑 ${escapeHtml(ident.real_name)}</span>` : ''}
          </div>
        </div>
      </div>
      <div>
        <span class="badge-risk ${badgeClass}" style="font-size:13px; padding:4px 10px;">${escapeHtml(riskLevel)} (${riskScore}/100)</span>
      </div>
    </div>

    <!-- Quick Action Toolbar -->
    <div class="ip-intel-toolbar">
      <button class="btn-top" onclick="copyIpIntelReport('${escapeHtml(ip)}')" style="font-size:11px; padding:3px 9px;">
        <svg class="ui-icon ui-icon-xs" aria-hidden="true"><use href="#icon-copy"></use></svg>
        Copy Full Report
      </button>
      <button class="btn-top" onclick="openIpIntelModal('${escapeHtml(ip)}', true)" style="font-size:11px; padding:3px 9px;">
        <svg class="ui-icon ui-icon-xs" aria-hidden="true"><use href="#icon-refresh"></use></svg>
        Re-Scan Live Intel
      </button>
      <button class="btn-top" onclick="promptAssignName('${escapeHtml(ip)}', '${escapeHtml(ident.real_name || '')}')" style="font-size:11px; padding:3px 9px;">
        <svg class="ui-icon ui-icon-xs" aria-hidden="true"><use href="#icon-edit"></use></svg>
        Edit Name &amp; Notes
      </button>
      <button class="btn-top" onclick="hostMuteUser('${escapeHtml(ip)}', ${!isMuted})" style="font-size:11px; padding:3px 9px;">
        ${isMuted ? renderIcon('volume-2', 'ui-icon-xs') + ' Unmute IP' : renderIcon('volume-x', 'ui-icon-xs') + ' Mute IP'}
      </button>
      <button class="btn-top btn-danger" onclick="hostToggleBan('${escapeHtml(ip)}', ${!isBanned})" style="font-size:11px; padding:3px 9px;">
        ${isBanned ? renderIcon('check-circle', 'ui-icon-xs') + ' Unban IP' : renderIcon('ban', 'ui-icon-xs') + ' Ban IP'}
      </button>
      <button class="btn-top btn-danger" onclick="hostPurgeIP('${escapeHtml(ip)}')" style="font-size:11px; padding:3px 9px;">
        <svg class="ui-icon ui-icon-xs" aria-hidden="true"><use href="#icon-trash"></use></svg>
        Purge Posts
      </button>
    </div>

    <!-- Threat Score Bar -->
    <div class="ip-intel-meter-box">
      <div style="display:flex; justify-content:space-between; align-items:center; font-size:12px; font-weight:700;">
        <span>SECURITY THREAT &amp; FRAUD RISK METER</span>
        <span style="color:${meterColor};">${riskScore} / 100</span>
      </div>
      <div class="ip-intel-meter-bar-bg">
        <div class="ip-intel-meter-bar-fill" style="width:${Math.min(riskScore, 100)}%; background:${meterColor};"></div>
      </div>
      <div style="font-size:11.5px; color:var(--text-date); margin-top:4px;">
        ${riskFactors.length > 0 ? riskFactors.join(' • ') : 'Standard verified visitor connection.'}
      </div>
    </div>

    <!-- 4 Section Intelligence Grid -->
    <div class="ip-intel-cards-grid">
      <!-- Card 1: Geolocation -->
      <div class="ip-intel-subcard">
        <div class="ip-intel-subcard-header">
          <span>🌍 Geolocation &amp; Coordinates</span>
          <span>${flag}</span>
        </div>
        <div class="ip-intel-prop-list">
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">Country:</span>
            <span class="ip-intel-prop-value">${escapeHtml(country)} ${countryCode ? `(${escapeHtml(countryCode)})` : ''}</span>
          </div>
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">Region / State:</span>
            <span class="ip-intel-prop-value">${escapeHtml(region || 'N/A')}</span>
          </div>
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">City &amp; Postal:</span>
            <span class="ip-intel-prop-value">${escapeHtml(city || 'N/A')} ${postal ? `(${escapeHtml(postal)})` : ''}</span>
          </div>
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">Coordinates:</span>
            <span class="ip-intel-prop-value">
              ${lat != null && lon != null ? `${lat}, ${lon}` : 'N/A'}
            </span>
          </div>
          ${googleMapsUrl ? `
          <div class="ip-intel-prop-row" style="margin-top:2px;">
            <span class="ip-intel-prop-label">Map Links:</span>
            <span class="ip-intel-prop-value">
              <a href="${googleMapsUrl}" target="_blank" rel="noopener" style="color:var(--btn-submit); text-decoration:underline;">Google Maps ↗</a>
              &nbsp;|&nbsp;
              <a href="${osmUrl}" target="_blank" rel="noopener" style="color:var(--btn-submit); text-decoration:underline;">OpenStreetMap ↗</a>
            </span>
          </div>
          ` : ''}
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">Visitor Local Time:</span>
            <span class="ip-intel-prop-value" style="color:var(--text-animal); font-weight:700;">${escapeHtml(localTime)}</span>
          </div>
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">Timezone:</span>
            <span class="ip-intel-prop-value">${escapeHtml(timezoneStr)} ${utcOffset ? `(${escapeHtml(utcOffset)})` : ''}</span>
          </div>
        </div>
      </div>

      <!-- Card 2: Network & ISP -->
      <div class="ip-intel-subcard">
        <div class="ip-intel-subcard-header">
          <span>🌐 Network, ISP &amp; Routing</span>
          <svg class="ui-icon ui-icon-xs"><use href="#icon-globe"></use></svg>
        </div>
        <div class="ip-intel-prop-list">
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">ISP:</span>
            <span class="ip-intel-prop-value">${escapeHtml(isp)}</span>
          </div>
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">Organization:</span>
            <span class="ip-intel-prop-value">${escapeHtml(org || isp)}</span>
          </div>
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">Autonomous System (ASN):</span>
            <span class="ip-intel-prop-value" style="font-family:monospace; font-size:11px;">${escapeHtml(asn)}</span>
          </div>
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">Reverse DNS / Hostname:</span>
            <span class="ip-intel-prop-value" style="font-family:monospace; font-size:11px;">${escapeHtml(hostname)}</span>
          </div>
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">Connection Type:</span>
            <span class="ip-intel-prop-value">${isMobile ? '📱 Mobile Cellular (4G/5G)' : isHosting ? '☁️ Datacenter / Cloud Server' : 'Fixed Broadband'}</span>
          </div>
        </div>
      </div>

      <!-- Card 3: Threat & Fraud Assessment -->
      <div class="ip-intel-subcard">
        <div class="ip-intel-subcard-header">
          <span>🛡️ Threat &amp; Anonymity Signals</span>
          <svg class="ui-icon ui-icon-xs"><use href="#icon-shield"></use></svg>
        </div>
        <div class="ip-intel-prop-list">
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">Tor Exit Node:</span>
            <span class="ip-intel-prop-value" style="${'color:var(--text-main);'}">
              ${isTor ? '🚨 YES (Official Tor Exit)' : '✅ No (Not Tor)'}
            </span>
          </div>
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">Proxy / SOCKS:</span>
            <span class="ip-intel-prop-value" style="${'color:var(--text-main);'}">
              ${isProxy ? '⚠️ Yes (Proxy Detected)' : '✅ Clean (No Proxy)'}
            </span>
          </div>
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">Commercial VPN / Datacenter:</span>
            <span class="ip-intel-prop-value" style="${'color:var(--text-main);'}">
              ${isHosting ? '⚠️ Yes (Hosting / Datacenter)' : '✅ Clean (Residential/Mobile)'}
            </span>
          </div>
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">Mobile CGNAT:</span>
            <span class="ip-intel-prop-value">${isMobile ? '📱 Yes (Cellular Network)' : 'No'}</span>
          </div>
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">Enforcement Status:</span>
            <span class="ip-intel-prop-value">${isBanned ? '<strong style="color:var(--text-muted);">Banned</strong>' : isMuted ? '<strong style="color:var(--text-muted);">Muted</strong>' : '<strong style="color:var(--text-main);">Active</strong>'}</span>
          </div>
        </div>
      </div>

      <!-- Card 4: Device & Fingerprint -->
      <div class="ip-intel-subcard">
        <div class="ip-intel-subcard-header">
          <span>💻 Device &amp; Local Hardware</span>
          <svg class="ui-icon ui-icon-xs"><use href="#icon-cpu"></use></svg>
        </div>
        <div class="ip-intel-prop-list">
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">Hardware MAC:</span>
            <span class="ip-intel-prop-value" style="font-family:monospace;">${escapeHtml(mac || 'N/A (Remote)')}</span>
          </div>
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">Device &amp; Browser:</span>
            <span class="ip-intel-prop-value">${escapeHtml(ident.device_summary || 'Unknown')}</span>
          </div>
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">First Seen:</span>
            <span class="ip-intel-prop-value">${escapeHtml(ident.first_seen || 'N/A')}</span>
          </div>
          <div class="ip-intel-prop-row">
            <span class="ip-intel-prop-label">Last Seen:</span>
            <span class="ip-intel-prop-value">${escapeHtml(ident.last_seen || 'N/A')}</span>
          </div>
        </div>
      </div>
    </div>

    <!-- Website History & Posts -->
    <div class="ip-intel-subcard" style="margin-bottom:14px;">
      <div class="ip-intel-subcard-header">
        <span>📊 AnonChat Activity &amp; Posts History</span>
        <span>${stats.total_posts || 0} Total Messages</span>
      </div>
      <div style="margin-bottom:8px;">
        <div style="font-size:11px; color:var(--text-date); margin-bottom:4px;">Animal Avatars &amp; Handles used by this IP:</div>
        <div>${handlesHTML}</div>
      </div>
      <div style="margin-top:10px;">
        <div style="font-size:11px; color:var(--text-date); margin-bottom:4px;">Recent Messages from this IP:</div>
        ${recentPostsHTML}
      </div>
    </div>

    <!-- Collapsible Raw JSON -->
    <details style="background:var(--bg-hover); border:1px solid var(--border-post); border-radius:8px; padding:8px 12px; font-size:12px; cursor:pointer;">
      <summary style="font-weight:700; color:var(--text-date); outline:none;">🔍 Complete Raw Security JSON Payload</summary>
      <pre style="font-size:11px; max-height:220px; overflow:auto; background:var(--bg-form); padding:10px; border-radius:6px; margin-top:8px; font-family:monospace;">${escapeHtml(JSON.stringify(profile, null, 2))}</pre>
    </details>
  `;
}

function copyIpIntelReport(ip) {
  if (!currentInspectedProfile) return;
  const p = currentInspectedProfile;
  const intel = p.intel || {};
  const ident = p.identity || {};
  const stats = p.stats || {};

  const lines = [
    `=== ANONCHAT IP SECURITY INTELLIGENCE REPORT ===`,
    `IP Address: ${ident.ip || ip}`,
    `Scope: ${intel.ip_scope || 'Public'} (${intel.ip_version || 'IPv4'})`,
    `Threat Score: ${intel.risk_score || 0} / 100 (${intel.risk_level || 'Clean'})`,
    `Country: ${intel.country || 'Unknown'} (${intel.country_code || ''}) ${intel.flag_emoji || ''}`,
    `City / Region: ${intel.city || ''}, ${intel.region || ''}`,
    `Coordinates: ${intel.latitude || 'N/A'}, ${intel.longitude || 'N/A'}`,
    `ISP: ${intel.isp || 'Unknown'}`,
    `ASN: ${intel.asn || 'Unknown'}`,
    `Tor Exit Node: ${intel.is_tor ? 'YES' : 'No'}`,
    `Proxy Detected: ${intel.is_proxy ? 'YES' : 'No'}`,
    `Hosting / Datacenter: ${intel.is_hosting ? 'YES' : 'No'}`,
    `Mobile Carrier: ${intel.is_mobile ? 'YES' : 'No'}`,
    `MAC Address: ${ident.mac || 'N/A'}`,
    `Hostname: ${ident.hostname || intel.hostname || 'N/A'}`,
    `Device Summary: ${ident.device_summary || 'Unknown'}`,
    `Real Name: ${ident.real_name || '(None)'}`,
    `Enforcement: ${ident.is_banned ? 'BANNED' : ident.is_muted ? 'MUTED' : 'Active'}`,
    `Total Posts: ${stats.total_posts || 0}`,
    `First Seen: ${ident.first_seen || 'N/A'}`,
    `Last Seen: ${ident.last_seen || 'N/A'}`,
    `Risk Factors: ${(intel.risk_factors || []).join('; ') || 'Clean'}`
  ];

  const text = lines.join("\n");
  navigator.clipboard.writeText(text).then(() => {
    alert(`Security dossier for ${ip} copied to clipboard!`);
  }).catch(() => {
    alert("Copied to clipboard!");
  });
}

let allHostGroups = [];

function loadHostGroups() {
  const tbody = document.getElementById("host-groups-tbody");
  if (!tbody) return;
  tbody.innerHTML = '<tr><td colspan="5" style="text-align:center; padding:15px;">Loading active groups...</td></tr>';

  fetch("/api/host/rooms")
    .then(r => r.json())
    .then(data => {
      allHostGroups = data.rooms || [];
      const countEl = document.getElementById("host-group-count");
      if (countEl) countEl.innerText = allHostGroups.length;
      syncEccTelemetryHud();
      const searchInput = document.getElementById("host-groups-search-input");
      filterHostGroups(searchInput ? searchInput.value : "");
    })
    .catch(e => {
      tbody.innerHTML = `<tr><td colspan="5" style="color:red; padding:15px;">Error: ${e.message}</td></tr>`;
    });
}

function filterHostGroups(query) {
  const tbody = document.getElementById("host-groups-tbody");
  if (!tbody) return;

  const q = (query || "").trim().toLowerCase();
  const filtered = allHostGroups.filter(room => {
    if (!q) return true;
    const nameMatch = (room.name || "").toLowerCase().includes(q);
    const idMatch = (room.room_id || "").toLowerCase().includes(q);
    const memberMatch = (room.members || []).some(m =>
      (m.anon_name || "").toLowerCase().includes(q) ||
      (m.public_id || "").toLowerCase().includes(q)
    );
    return nameMatch || idMatch || memberMatch;
  });

  if (filtered.length === 0) {
    if (allHostGroups.length === 0) {
      tbody.innerHTML = '<tr><td colspan="5" style="text-align:center; padding:15px; color:var(--text-date);">No active groups or private rooms currently created.</td></tr>';
    } else {
      tbody.innerHTML = `<tr><td colspan="5" style="text-align:center; padding:15px; color:var(--text-date);">No groups matching "${escapeHtml(query)}"</td></tr>`;
    }
    return;
  }

  tbody.innerHTML = filtered.map(room => {
    const membersList = (room.members || []).map(m => {
      const cIdx = getUserColorIndex(m.public_id || m.anon_name);
      return `<span class="user-color-${cIdx}" style="font-weight:600;">${escapeHtml(m.anon_name || 'User')}</span>`;
    }).join(', ');

    const creatorName = room.creator_name || 'Anonymous';
    const creatorAvatar = room.creator_avatar || '/api/animal/snow_leopard';
    const creatorPid = room.creator_public_id ? `<span style="font-size:9.5px; opacity:0.8; font-family:monospace;">[${escapeHtml(room.creator_public_id)}]</span>` : '';

    return `
      <tr>
        <td>
          <strong style="color:var(--text-main);">${escapeHtml(room.name || 'Private Chat')}</strong>
          <div style="font-size:11px; color:var(--text-muted); margin-top:3px; display:flex; align-items:center; gap:5px;">
            <span>Creator:</span>
            <img src="${escapeHtml(creatorAvatar)}" style="width:14px; height:14px; border-radius:50%; object-fit:cover;" onerror="this.src=FALLBACK_AVATAR_URL">
            <strong style="color:var(--text-main); font-size:11px;">${escapeHtml(creatorName)}</strong>
            ${creatorPid}
          </div>
          <div style="font-size:10.5px; color:var(--text-date); margin-top:2px;">${room.created_at ? formatCleanTime(room.created_at) : ''}</div>
        </td>
        <td><code style="font-size:11px; background:var(--bg-post); padding:2px 5px; border-radius:3px;">${escapeHtml(room.room_id)}</code></td>
        <td>
          <div style="font-size:12px; margin-bottom:2px;"><strong>${(room.members || []).length}</strong> members</div>
          <div style="font-size:11.5px; max-width:240px; line-height:1.3;">${membersList || 'None'}</div>
        </td>
        <td>${room.message_count || 0}</td>
        <td>
          <div style="display:flex; gap:6px; flex-wrap:wrap;">
            <button class="btn-host-mini" onclick="closeModals(); switchRoom('${room.room_id}');">${renderIcon('message-square', 'ui-icon-xs')} Enter</button>
            <button class="btn-host-mini btn-danger" onclick="hostDeleteGroup('${room.room_id}', '${escapeHtml(room.name)}')">${renderIcon('trash', 'ui-icon-xs')} Delete Group</button>
          </div>
        </td>
      </tr>
    `;
  }).join('');
}

async function hostDeleteGroup(roomId, roomName) {
  if (!confirm(`Are you sure you want to permanently delete group "${roomName || roomId}"? All messages and members will be removed.`)) return;

  try {
    const res = await fetch(`/api/host/delete_room/${encodeURIComponent(roomId)}`, {
      method: "POST"
    });
    const data = await res.json();
    if (data.status === "ok") {
      showToast(`Group "${roomName || roomId}" deleted successfully.`, "success");
      loadHostGroups();
    } else {
      showToast(`Error: ${data.detail || 'Could not delete group'}`, "error");
    }
  } catch (err) {
    showToast(`Error: ${err.message}`, "error");
  }
}

function adminDeleteCurrentRoom() {
  if (!isHost || currentRoom === "main") return;
  const room = activeRooms[currentRoom];
  const roomName = room ? room.name : currentRoom;
  hostDeleteGroup(currentRoom, roomName);
}

function promptAssignName(ip, currentName = "") {
  const newName = prompt(`Assign Real Name for ${ip} (visible ONLY on this laptop):`, currentName);
  if (newName === null) return;

  fetch("/api/host/assign_name", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ip: ip, real_name: newName.trim() })
  })
  .then(r => r.json())
  .then(() => {
    if (document.getElementById("modal-host").style.display === "flex") {
      openHostModal();
    }
  })
  .catch(e => alert("Error: " + e.message));
}

function updateHostIdentityInDOM(ip, realName) {
  document.querySelectorAll(`.chat-box[data-ip="${ip}"]`).forEach(card => {
    const tag = card.querySelector(".host-ribbon-tag strong");
    if (tag) tag.innerText = realName;
  });
}

function hostHideMessage(postNum) {
  if (!confirm(`Hide message #${postNum}? It will be removed for all users.`)) return;
  fetch(`/api/host/delete/${postNum}`, { method: "POST" });
}

function hostToggleBan(ip, ban) {
  const action = ban ? "BAN" : "UNBAN";
  if (!confirm(`${action} user with IP ${ip}?`)) return;

  fetch("/api/host/ban", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ip: ip, banned: ban })
  }).then(() => {
    if (document.getElementById("modal-host").style.display === "flex") {
      openHostModal();
    }
  });
}

function hostMuteUser(ip, mute) {
  let minutes = 15;
  if (mute) {
    const m = prompt(`Mute ${ip} for how many minutes? (Enter 0 for permanent mute)`, "15");
    if (m === null) return;
    minutes = parseInt(m) || 0;
  }

  fetch("/api/host/mute", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ip: ip, muted: mute, minutes: minutes })
  }).then(() => {
    alert(`User ${ip} is now ${mute ? 'MUTED' : 'UNMUTED'}.`);
    if (document.getElementById("modal-host").style.display === "flex") {
      openHostModal();
    }
  });
}

function hostPurgeIP(ip) {
  if (!confirm(`Are you sure? This will delete ALL messages ever posted by ${ip}!`)) return;

  fetch("/api/host/purge_ip", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ip: ip })
  })
  .then(r => {
    if (!r.ok) {
      return r.text().then(t => { throw new Error(`Server error ${r.status}: ${t}`); });
    }
    return r.json();
  })
  .then(data => {
    if (data.status === "ok") {
      showToast(`Purged ${data.deleted_count || 0} messages from ${ip}.`, "success", 4000);
    } else {
      showToast(data.detail || data.message || "Purge failed.", "error", 5000);
    }
    if (document.getElementById("modal-host") && document.getElementById("modal-host").style.display === "flex") {
      loadHostDevices();
    }
  })
  .catch(err => {
    alert(`Purge failed: ${err.message}`);
  });
}

function hostPinMessage(postNum, pin) {
  fetch("/api/host/pin", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ post_num: postNum, pinned: pin })
  }).then(() => {
    loadMessages();
  });
}

function hostBroadcastAnnouncement() {
  const input = document.getElementById("announce-input");
  const msg = (input ? input.value : "").trim();
  if (!msg) return;

  fetch("/api/host/announce", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message: msg })
  }).then(() => {
    alert("Announcement broadcasted!");
    if (input) input.value = "";
  });
}

function hostClearAll() {
  if (!confirm("Are you sure you want to clear ALL messages for everyone?")) return;
  fetch("/api/host/clear", { method: "POST" });
}

function closeModals() {
  const hostModal = document.getElementById("modal-host");
  if (hostModal && hostModal.classList.contains("modal-fullscreen")) {
    hostModal.classList.remove("modal-fullscreen");
    const iconUse = document.getElementById("icon-fullscreen-state");
    if (iconUse) iconUse.setAttribute("href", "#icon-maximize");
  }
  if (geoPollingTimer) {
    clearInterval(geoPollingTimer);
    geoPollingTimer = null;
  }
  document.querySelectorAll(".modal-overlay").forEach(m => {
    m.style.display = "none";
    m.classList.remove("active");
  });
}

function showUserProfileModal(publicId, anonName, avatarUrl, sciName = "", ip = "", realName = "") {
  currentProfileTarget = publicId;
  const imgEl = document.getElementById("profile-modal-img");
  if (imgEl) {
    imgEl.src = resolveMediaUrl(avatarUrl);
    imgEl.classList.remove("zoomed");
  }

  const nameEl = document.getElementById("profile-modal-name");
  const sciEl = document.getElementById("profile-modal-sci");
  if (nameEl) {
    nameEl.innerText = anonName || "Anonymous Member";
    const profileColor = getUserColorIndex(publicId || anonName || "anon");
    nameEl.className = `profile-modal-name user-color-${profileColor}`;
  }
  if (sciEl) sciEl.innerText = sciName || "Anonymous Member";

  const hostIntel = document.getElementById("profile-modal-host-intel");
  if (hostIntel) {
    if (isHost && (ip || realName)) {
      hostIntel.style.display = "block";
      hostIntel.innerHTML = `<strong>Host Intel:</strong> ${realName ? `Name: <strong>${escapeHtml(realName)}</strong> | ` : ''}IP: <code style="cursor:pointer; text-decoration:underline;" onclick="closeModals(); openIpIntelModal('${escapeHtml(ip)}');" title="Click to inspect IP Security Intelligence">${escapeHtml(ip)}</code> <button class="btn-host-mini btn-intel" style="margin-left:6px; vertical-align:middle;" onclick="closeModals(); openIpIntelModal('${escapeHtml(ip)}');">${renderIcon('shield', 'ui-icon-xs')} Intel</button>`;
    } else {
      hostIntel.style.display = "none";
    }
  }

  const actionsEl = document.getElementById("profile-modal-actions");
  if (actionsEl) {
    if (publicId && publicId === myIdentity.id) {
      if (myIdentity.is_vip) {
        actionsEl.innerHTML = `
          <div style="display:flex; flex-direction:column; gap:8px; width:100%; margin-top:8px;">
            <div style="font-size:12px; color:#f59e0b; font-weight:700; display:flex; align-items:center; justify-content:center; gap:6px;">
              <span>👑 Active Premium</span>
            </div>
            <button class="btn-top" onclick="closeModals(); openVipAuthModal('status');" style="background:#f59e0b; color:#000; font-weight:700; padding:8px 14px; border-radius:8px; border:none; cursor:pointer;">
              Manage Premium
            </button>
            <button class="btn-top" onclick="closeModals(); handleVipLogout();" style="background:transparent; border:1px solid var(--border-post); color:var(--text-muted); padding:6px 14px; border-radius:8px; cursor:pointer;">
              Log Out
            </button>
          </div>
        `;
      } else {
        actionsEl.innerHTML = `
          <div style="color:var(--text-date); font-size:12px; padding:4px 0 8px;">This is your assigned anonymous identity (changes on refresh).</div>
          <button class="btn-top" onclick="closeModals(); openVipAuthModal('register');" style="background:linear-gradient(135deg, #f59e0b, #d97706); color:#000; font-weight:700; padding:8px 14px; border-radius:8px; border:none; cursor:pointer; width:100%;">
            Get Premium
          </button>
        `;
      }
    } else if (publicId) {
      let extraGroupBtn = '';
      if (currentRoom !== 'main' && activeRooms[currentRoom]) {
        const room = activeRooms[currentRoom];
        const isAlreadyMember = room.members && room.members.some(m => m.public_id === publicId);
        if (!isAlreadyMember) {
          if (!room.is_premium || isHost) {
            extraGroupBtn = `
              <button class="btn-start-dm" style="background:var(--btn-submit); color:var(--btn-submit-text); margin-top:8px;" onclick="addUserToRoom('${publicId}')">
                ${renderIcon('constellation', 'ui-icon-sm')}
                <span>Invite to Current Group</span>
              </button>
            `;
          }
        } else if (isHost && publicId !== myIdentity.id) {
          extraGroupBtn = `
            <button class="btn-start-dm" style="background:var(--btn-submit); color:var(--btn-submit-text); margin-top:8px;" onclick="adminRemoveUserFromRoom('${publicId}')">
              ${renderIcon('trash', 'ui-icon-sm')}
              <span>Remove from Group (Admin)</span>
            </button>
          `;
        }
      }
      actionsEl.innerHTML = `
        <button class="btn-start-dm" onclick="sendPrivateChatRequest('${publicId}')">
          ${renderIcon('message-square', 'ui-icon-sm')}
          <span>Request 1-on-1 Private Chat</span>
        </button>
        ${extraGroupBtn}
      `;
    } else {
      actionsEl.innerHTML = '';
    }
  }

  const modal = document.getElementById("modal-profile");
  if (modal) modal.style.display = "flex";
}

function showMyProfileModal() {
  showUserProfileModal(myIdentity.id, myIdentity.name, myIdentity.avatar, myIdentity.sci_name);
}

function toggleProfileZoom() {
  const img = document.getElementById("profile-modal-img");
  const src = img ? (img.getAttribute("data-full") || img.src) : "";
  if (!src) return;

  let overlay = document.getElementById("profile-dp-lightbox");
  if (!overlay) {
    overlay = document.createElement("div");
    overlay.id = "profile-dp-lightbox";
    overlay.className = "profile-dp-lightbox";
    overlay.innerHTML = `
      <div class="profile-dp-backdrop"></div>
      <button class="profile-dp-close-btn" aria-label="Close enlarged profile photo">
        <svg class="ui-icon ui-icon-sm" viewBox="0 0 24 24" width="22" height="22" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round">
          <line x1="18" y1="6" x2="6" y2="18"></line>
          <line x1="6" y1="6" x2="18" y2="18"></line>
        </svg>
      </button>
      <div class="profile-dp-content">
        <img id="profile-dp-lightbox-img" class="profile-dp-lightbox-img" src="" alt="Enlarged Profile DP">
        <div id="profile-dp-lightbox-caption" class="profile-dp-lightbox-caption"></div>
      </div>
    `;

    function closeLightbox() {
      overlay.classList.remove("active");
      setTimeout(() => {
        if (overlay && overlay.parentNode && !overlay.classList.contains("active")) {
          overlay.style.display = "none";
        }
      }, 200);
      document.removeEventListener("keydown", handleKeydown);
    }

    function handleKeydown(e) {
      if (e.key === "Escape") {
        closeLightbox();
      }
    }

    overlay.querySelector(".profile-dp-backdrop").addEventListener("click", closeLightbox);
    overlay.querySelector(".profile-dp-close-btn").addEventListener("click", closeLightbox);
    overlay.addEventListener("click", (e) => {
      if (e.target === overlay || e.target.classList.contains("profile-dp-content")) {
        closeLightbox();
      }
    });

    overlay._closeLightbox = closeLightbox;
    overlay._handleKeydown = handleKeydown;
    document.body.appendChild(overlay);
  }

  const lightboxImg = overlay.querySelector("#profile-dp-lightbox-img");
  const captionEl = overlay.querySelector("#profile-dp-lightbox-caption");
  const nameEl = document.getElementById("profile-modal-name");
  const sciEl = document.getElementById("profile-modal-sci");

  if (lightboxImg) lightboxImg.src = src;
  if (captionEl) {
    const nameText = nameEl ? nameEl.innerText.trim() : "";
    const sciText = sciEl ? sciEl.innerText.trim() : "";
    captionEl.innerText = nameText + (sciText ? ` (${sciText})` : "");
  }

  overlay.style.display = "flex";
  // Force reflow for smooth scale/fade animation
  void overlay.offsetWidth;
  overlay.classList.add("active");
  document.addEventListener("keydown", overlay._handleKeydown);
}

function sendPrivateChatRequest(targetPublicId) {
  closeModals();
  if (!ws || ws.readyState !== WebSocket.OPEN) {
    alert("Connecting to chat server...");
    return;
  }
  ws.send(JSON.stringify({
    action: "request_private_chat",
    target_public_id: targetPublicId
  }));
}

function respondPrivateChat(accept) {
  closeModals();
  if (currentInviteId && ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({
      action: "respond_private_chat",
      invite_id: currentInviteId,
      accepted: accept
    }));
  }
  currentInviteId = null;
}

let currentGroupsTab = "normal";

function switchGroupsTab(tabName) {
  currentGroupsTab = tabName;
  const btnNormal = document.getElementById("tab-groups-normal");
  const btnMy = document.getElementById("tab-groups-my");
  const btnPrem = document.getElementById("tab-groups-premium");

  if (btnNormal) {
    btnNormal.style.background = tabName === "normal" ? "var(--btn-submit)" : "var(--bg-subtle)";
    btnNormal.style.color = tabName === "normal" ? "var(--btn-submit-text)" : "var(--text-main)";
    btnNormal.style.borderColor = tabName === "normal" ? "var(--btn-submit)" : "var(--border-post)";
  }
  if (btnMy) {
    btnMy.style.background = tabName === "my" ? "var(--btn-submit)" : "var(--bg-subtle)";
    btnMy.style.color = tabName === "my" ? "var(--btn-submit-text)" : "var(--text-main)";
    btnMy.style.borderColor = tabName === "my" ? "var(--btn-submit)" : "var(--border-post)";
  }
  if (btnPrem) {
    btnPrem.style.background = tabName === "premium" ? "var(--btn-submit)" : "var(--bg-subtle)";
    btnPrem.style.color = tabName === "premium" ? "var(--btn-submit-text)" : "var(--text-main)";
    btnPrem.style.borderColor = tabName === "premium" ? "var(--btn-submit)" : "var(--border-post)";
  }

  const searchVal = document.getElementById("user-groups-search")?.value || "";
  renderUserGroupsList(searchVal);
}

function renderRoomChips() {
  const normalGroups = Object.values(activeRooms).filter(r => !PUBLIC_STREAMS[r.room_id] && !r.is_premium && !r.is_persistent && r.is_public && !r.room_id.startsWith("dm_") && !r.is_direct);
  const createdGroups = getMyCreatedGroupsList();
  const premiumGroups = Object.values(activeRooms).filter(r => !PUBLIC_STREAMS[r.room_id] && (r.is_premium || r.is_persistent));

  const btnMyGroups = document.getElementById("btn-my-groups");
  const badgeTop = document.getElementById("user-groups-badge");
  const badgeDesktop = document.getElementById("user-groups-badge-desktop");
  const badgeMenu = document.getElementById("menu-groups-count");

  const countNormal = document.getElementById("count-normal-groups");
  const countMy = document.getElementById("count-my-groups");
  const countPrem = document.getElementById("count-premium-groups");
  const tabPrem = document.getElementById("tab-groups-premium");
  const btnCreatePrem = document.getElementById("btn-create-premium-group");

  if (badgeTop) badgeTop.textContent = normalGroups.length;
  if (badgeDesktop) badgeDesktop.textContent = normalGroups.length;
  if (badgeMenu) badgeMenu.textContent = normalGroups.length;
  const leftbarGroupsCount = document.getElementById("leftbar-groups-count");
  if (leftbarGroupsCount) leftbarGroupsCount.textContent = normalGroups.length;
  const leftbarMyGroupsCount = document.getElementById("leftbar-my-groups-count");
  if (leftbarMyGroupsCount) leftbarMyGroupsCount.textContent = createdGroups.length;
  const badgeTopbarMy = document.getElementById("badge-topbar-my-groups");
  if (badgeTopbarMy) {
    badgeTopbarMy.textContent = createdGroups.length;
    badgeTopbarMy.style.display = createdGroups.length > 0 ? "inline-flex" : "none";
  }
  const hamburgerGroupsCount = document.getElementById("hamburger-groups-count");
  if (hamburgerGroupsCount) hamburgerGroupsCount.textContent = normalGroups.length;
  const hamburgerMyGroupsCount = document.getElementById("hamburger-my-groups-count");
  if (hamburgerMyGroupsCount) hamburgerMyGroupsCount.textContent = createdGroups.length;
  const headerGroupsCount = document.getElementById("header-groups-count");
  if (headerGroupsCount) headerGroupsCount.textContent = normalGroups.length;
  if (countNormal) countNormal.textContent = normalGroups.length;
  if (countMy) countMy.textContent = createdGroups.length;
  if (countPrem) countPrem.textContent = premiumGroups.length;

  const campusMyCount = document.getElementById("campus-my-groups-count");
  if (campusMyCount) campusMyCount.textContent = createdGroups.length;
  const secMyCount = document.getElementById("secondary-my-groups-count");
  if (secMyCount) secMyCount.textContent = createdGroups.length;

  if (tabPrem) tabPrem.style.display = isHost ? "inline-flex" : "none";
  if (btnCreatePrem) btnCreatePrem.style.display = isHost ? "inline-flex" : "none";

  if (btnMyGroups) {
    btnMyGroups.style.display = "inline-flex";
  }

  document.querySelectorAll(".hamburger-item").forEach(el => {
    const onclickAttr = el.getAttribute("onclick") || "";
    if (onclickAttr.includes(`switchRoom('${currentRoom}')`)) {
      el.classList.add("hamburger-item-active");
    } else {
      el.classList.remove("hamburger-item-active");
    }
  });

  // Keep secondary groups nav panel & hamburger menu synced
  renderSecondaryGroupsList();
  renderHamburgerGroupsList();

  const modalGroups = document.getElementById("modal-user-groups");
  if (modalGroups && modalGroups.style.display === "flex") {
    const searchVal = document.getElementById("user-groups-search")?.value || "";
    renderUserGroupsList(searchVal);
  }
}

let isSecondaryGroupsNavOpen = false;

function toggleSecondaryGroupsNav(forceState) {
  const grid = document.querySelector(".app-layout-grid");
  const leftbarBtn = document.getElementById("leftbar-btn-groups");
  
  if (typeof forceState === "boolean") {
    isSecondaryGroupsNavOpen = forceState;
  } else {
    isSecondaryGroupsNavOpen = !isSecondaryGroupsNavOpen;
  }

  if (grid) {
    if (isSecondaryGroupsNavOpen && window.innerWidth > 860) {
      grid.classList.add("has-secondary-nav");
    } else {
      grid.classList.remove("has-secondary-nav");
    }
  }

  const isPrivateGroup = !PUBLIC_STREAMS[currentRoom] && currentRoom !== "main";

  if (isSecondaryGroupsNavOpen || isPrivateGroup) {
    if (leftbarBtn) leftbarBtn.classList.add("active");
    // When Groups is selected/open, clear active highlight from all stream items
    document.querySelectorAll(".app-left-sidebar .sidebar-nav-item[data-room]").forEach(btn => {
      btn.classList.remove("active");
    });
  } else {
    if (leftbarBtn) leftbarBtn.classList.remove("active");
    // Restore active highlight to current stream item
    document.querySelectorAll(".app-left-sidebar .sidebar-nav-item[data-room]").forEach(btn => {
      if (btn.getAttribute("data-room") === currentRoom) {
        btn.classList.add("active");
      } else {
        btn.classList.remove("active");
      }
    });
  }

  if (isSecondaryGroupsNavOpen) {
    loadRooms();
    renderSecondaryGroupsList();
  }
}

function openSecondaryGroupsNav() {
  toggleSecondaryGroupsNav(true);
}

function closeSecondaryGroupsNav() {
  toggleSecondaryGroupsNav(false);
}

let currentSecondaryGroupsTab = "active";

function switchSecondaryGroupsTab(tab) {
  currentSecondaryGroupsTab = tab;
  const btnActive = document.getElementById("sec-tab-active");
  const btnMy = document.getElementById("sec-tab-my");
  const label = document.getElementById("secondary-section-label");
  if (btnActive) {
    btnActive.style.background = tab === "active" ? "var(--btn-submit)" : "transparent";
    btnActive.style.color = tab === "active" ? "var(--btn-submit-text)" : "var(--text-muted)";
    btnActive.style.fontWeight = tab === "active" ? "700" : "600";
  }
  if (btnMy) {
    btnMy.style.background = tab === "my" ? "var(--btn-submit)" : "transparent";
    btnMy.style.color = tab === "my" ? "var(--btn-submit-text)" : "var(--text-muted)";
    btnMy.style.fontWeight = tab === "my" ? "700" : "600";
  }
  if (label) {
    label.innerHTML = `
      <span>${tab === "active" ? "Active Groups" : "Created by You"}</span>
      <span class="secondary-badge-count" id="secondary-active-badge">0</span>
    `;
  }
  renderSecondaryGroupsList();
}

function renderSecondaryGroupsList() {
  const container = document.getElementById("secondary-groups-nav-list");
  const countBadge = document.getElementById("secondary-groups-count");
  const myCountBadge = document.getElementById("secondary-my-groups-count");
  const activeBadge = document.getElementById("secondary-active-badge");
  if (!container) return;

  const activeGroups = Object.values(activeRooms).filter(r => {
    if (PUBLIC_STREAMS[r.room_id]) return false;
    if (r.room_id.startsWith("dm_") || r.is_direct || !r.is_public || r.is_premium || r.is_persistent) return false;
    return true;
  });

  const createdGroups = getMyCreatedGroupsList();

  if (countBadge) countBadge.textContent = activeGroups.length;
  if (myCountBadge) myCountBadge.textContent = createdGroups.length;
  if (activeBadge) activeBadge.textContent = (currentSecondaryGroupsTab === "my" ? createdGroups.length : activeGroups.length);

  const targetGroups = (currentSecondaryGroupsTab === "my") ? createdGroups : activeGroups;

  if (targetGroups.length === 0) {
    if (currentSecondaryGroupsTab === "my") {
      container.innerHTML = `
        <div style="text-align:center; padding: 24px 10px; color: var(--text-date); font-size: 12px; line-height: 1.4;">
          <div style="margin-bottom:6px; opacity:0.6;">
            ${renderIcon('crown', 'ui-icon-md')}
          </div>
          No created groups yet.<br>
          <span style="font-size:11px; opacity:0.8;">Tap "+ Create New Group" above to start one.</span>
        </div>
      `;
    } else {
      container.innerHTML = `
        <div style="text-align:center; padding: 24px 10px; color: var(--text-date); font-size: 12px; line-height: 1.4;">
          <div style="margin-bottom:6px; opacity:0.6;">
            ${renderIcon('users', 'ui-icon-md')}
          </div>
          No active groups yet.<br>
          <span style="font-size:11px; opacity:0.8;">Tap "+ Create New Group" above to start one.</span>
        </div>
      `;
    }
    return;
  }

  let html = '';
  targetGroups.forEach(room => {
    const isCurrent = (currentRoom === room.room_id);
    const unread = unreadRooms[room.room_id] || 0;
    
    let timerBadge = '24h';
    if (room.is_premium) {
      timerBadge = '⭐ VIP';
    } else if (!room.is_public) {
      timerBadge = 'Personal';
    } else if (room.time_left_seconds != null) {
      timerBadge = formatRoomTimeLeft(room.time_left_seconds, true);
    }

    html += `
      <button type="button" class="secondary-group-item ${isCurrent ? 'active' : ''}" data-room-id="${escapeHtml(room.room_id)}" onclick="switchRoom('${escapeHtml(room.room_id)}');" title="Open ${escapeHtml(room.name || 'Group')}">
        <div class="group-nav-main">
          <span class="group-nav-dot">◉</span>

          <span class="group-nav-label">${escapeHtml(room.name || 'Group')}</span>
        </div>
        <div style="display:inline-flex; align-items:center; gap:4px;">
          ${unread > 0 ? `<span class="room-unread-badge" style="font-size:10px; padding:1px 5px;">${unread}</span>` : ''}
          <span class="group-nav-badge">${timerBadge}</span>
        </div>
      </button>
    `;
  });

  container.innerHTML = html;
}

function renderHamburgerGroupsList() {
  const container = document.getElementById("hamburger-groups-list");
  const countBadge = document.getElementById("menu-groups-count");
  const featureBadge = document.getElementById("menu-groups-feature-badge");

  const targetGroups = Object.values(activeRooms).filter(r => {
    if (PUBLIC_STREAMS[r.room_id]) return false;
    if (r.room_id.startsWith("dm_") || r.is_direct || !r.is_public || r.is_premium || r.is_persistent) return false;
    return true;
  });

  if (countBadge) {
    countBadge.textContent = targetGroups.length;
  }
  if (featureBadge) {
    featureBadge.textContent = targetGroups.length;
  }

  if (!container) return;

  if (targetGroups.length === 0) {
    container.innerHTML = `
      <div style="padding: 8px 12px; color: var(--text-date); font-size: 11.5px; opacity: 0.8; text-align: center;">
        No active groups joined yet
      </div>
    `;
    return;
  }

  let html = '';
  targetGroups.forEach(room => {
    const isCurrent = (currentRoom === room.room_id);
    const unread = unreadRooms[room.room_id] || 0;

    let timerBadge = '24h';
    if (room.is_premium) {
      timerBadge = '⭐ VIP';
    } else if (room.time_left_seconds != null) {
      timerBadge = formatRoomTimeLeft(room.time_left_seconds, true);
    }

    html += `
      <button type="button" class="hamburger-item hamburger-group-item ${isCurrent ? 'hamburger-item-active' : ''}" onclick="closeHamburgerMenu(); switchRoom('${escapeHtml(room.room_id)}');" title="Open ${escapeHtml(room.name || 'Group')}">
        <span class="hamburger-item-icon" style="color:var(--accent);">
          <span style="font-size:11px; font-weight:bold;">#</span>
        </span>
        <span class="hamburger-item-text" style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(room.name || 'Group')}</span>
        <div style="display:inline-flex; align-items:center; gap:4px; flex-shrink:0;">
          ${unread > 0 ? `<span class="room-unread-badge" style="font-size:10px; padding:1px 5px;">${unread}</span>` : ''}
          <span class="group-nav-badge" style="font-size:9.5px; padding:1px 5px; border-radius:10px; background:var(--bg-subtle); border:1px solid var(--border-post); color:var(--text-muted);">${timerBadge}</span>
        </div>
      </button>
    `;
  });

  container.innerHTML = html;
}

function openUserGroupsModal() {
  closeModals();
  const modal = document.getElementById("modal-user-groups");
  if (!modal) return;
  modal.style.display = "flex";
  const searchInput = document.getElementById("user-groups-search");
  if (searchInput) searchInput.value = "";
  switchGroupsTab(currentGroupsTab || "normal");
  loadRooms();
  if (searchInput) searchInput.focus();
}

function openMyCreatedGroupsModal() {
  closeModals();
  const modal = document.getElementById("modal-user-groups");
  if (!modal) return;
  modal.style.display = "flex";
  const searchInput = document.getElementById("user-groups-search");
  if (searchInput) searchInput.value = "";
  switchGroupsTab("my");
  loadRooms();
  if (searchInput) searchInput.focus();
}

function openDownloadAppModal() {
  closeModals();
  const modal = document.getElementById("modal-download-app");
  if (modal) {
    const downloadBtn = modal.querySelector('a[download="AfterClass.apk"]');
    if (downloadBtn) {
      downloadBtn.href = "/download/app.apk";
    }
    modal.style.display = "flex";
  }
}

function filterUserGroups(query) {
  renderUserGroupsList(query);
}

function renderUserGroupsList(filterQuery = "") {
  const container = document.getElementById("user-groups-list");
  if (!container) return;

  const q = (filterQuery || "").trim().toLowerCase();

  let targetGroups = [];
  if (currentGroupsTab === "normal") {
    targetGroups = Object.values(activeRooms).filter(r => {
      if (PUBLIC_STREAMS[r.room_id]) return false;
      if (r.room_id.startsWith("dm_") || r.is_direct || !r.is_public || r.is_premium || r.is_persistent) return false;
      return true;
    });
  } else if (currentGroupsTab === "my") {
    targetGroups = getMyCreatedGroupsList();
  } else if (currentGroupsTab === "premium") {
    targetGroups = Object.values(activeRooms).filter(r => {
      if (PUBLIC_STREAMS[r.room_id]) return false;
      if (!r.is_premium && !r.is_persistent) return false;
      if (!isHost) {
        const isParticipant = r.members && r.members.some(m => m.public_id === (myIdentity ? myIdentity.id : ""));
        if (!isParticipant) return false;
      }
      return true;
    });
  }

  const filtered = targetGroups.filter(room => {
    if (!q) return true;
    const nameMatch = (room.name || "Group").toLowerCase().includes(q);
    const idMatch = (room.room_id || "").toLowerCase().includes(q);
    const memberMatch = (room.members || []).some(m =>
      (m.anon_name || "").toLowerCase().includes(q) ||
      (m.public_id || "").toLowerCase().includes(q)
    );
    return nameMatch || idMatch || memberMatch;
  });

  if (filtered.length === 0) {
    if (q) {
      container.innerHTML = `
        <div style="text-align:center; padding:24px 12px; color:var(--text-date);">
          <div style="font-size:13px; font-weight:500; margin-bottom:4px;">No groups match "${escapeHtml(filterQuery)}"</div>
          <div style="font-size:11.5px;">Try a different search term.</div>
        </div>
      `;
    } else if (currentGroupsTab === "normal") {
      container.innerHTML = `
        <div style="text-align:center; padding:32px 16px; color:var(--text-date);">
          <div style="margin-bottom:8px; opacity:0.6;">
            ${renderIcon('constellation', 'ui-icon-lg')}
          </div>
          <div style="font-size:13.5px; font-weight:600; color:var(--text-main); margin-bottom:4px;">No Active Groups</div>
          <div style="font-size:12px; max-width:280px; margin:0 auto 16px; line-height:1.4;">Anyone can create a 24-hour group! It's visible to everyone and auto-deletes after 24 hours.</div>
          <button class="btn-top" onclick="promptCreateNormalGroup();" style="font-size:12px; padding:6px 14px; background:var(--btn-submit); color:var(--btn-submit-text, #fff);">
            ${renderIcon('plus', 'ui-icon-xs')} Create Group
          </button>
        </div>
      `;
    } else if (currentGroupsTab === "my") {
      container.innerHTML = `
        <div style="text-align:center; padding:32px 16px; color:var(--text-date);">
          <div style="margin-bottom:8px; opacity:0.6;">
            ${renderIcon('crown', 'ui-icon-lg')}
          </div>
          <div style="font-size:13.5px; font-weight:600; color:var(--text-main); margin-bottom:4px;">No Created Groups Yet</div>
          <div style="font-size:12px; max-width:280px; margin:0 auto 16px; line-height:1.4;">
            You haven't created any groups yet. Create a Public group for everyone, or a Personal group for private discussions.
          </div>
          <button class="btn-top" onclick="promptCreateNormalGroup();" style="font-size:12px; padding:6px 14px; background:var(--btn-submit); color:var(--btn-submit-text, #fff);">
            ${renderIcon('plus', 'ui-icon-xs')} Create Your First Group
          </button>
        </div>
      `;
    } else if (currentGroupsTab === "premium") {
      container.innerHTML = `
        <div style="text-align:center; padding:32px 16px; color:var(--text-date);">
          <div style="margin-bottom:8px; opacity:0.6;">
            ${renderIcon('crown', 'ui-icon-lg')}
          </div>
          <div style="font-size:13.5px; font-weight:600; color:var(--text-main); margin-bottom:4px;">No Premium Groups</div>
          <div style="font-size:12px; max-width:280px; margin:0 auto 16px; line-height:1.4;">Premium groups are hidden from normal users. Only admin can create, add, or remove members.</div>
          ${isHost ? `
            <button class="btn-top" onclick="promptCreatePremiumGroup();" style="font-size:12px; padding:6px 14px; background:var(--btn-submit); color:#fff; border:none;">
              ${renderIcon('plus', 'ui-icon-xs')} Create Premium Group
            </button>
          ` : ''}
        </div>
      `;
    }
    return;
  }

  let html = '';
  filtered.forEach(room => {
    const isCurrent = (currentRoom === room.room_id);
    const unread = unreadRooms[room.room_id] || 0;
    const isParticipant = room.members && room.members.some(m => m.public_id === (myIdentity ? myIdentity.id : ""));
    const isSpectator = isHost && !isParticipant;
    const isCreator = isCurrentUserGroupCreator(room);

    let visBadge = '';
    if (room.is_premium) {
      visBadge = `<span style="font-size:9.5px; padding:2px 6px; border-radius:10px; background:var(--bg-hover); color:var(--text-main); border:1px solid var(--border-post); font-weight:700;">⭐ VIP</span>`;
    } else if (room.is_public) {
      visBadge = `<span style="font-size:9.5px; padding:2px 6px; border-radius:10px; background:rgba(34,197,94,0.12); color:#22c55e; border:1px solid rgba(34,197,94,0.3); font-weight:700;">PUBLIC</span>`;
    } else {
      visBadge = `<span style="font-size:9.5px; padding:2px 6px; border-radius:10px; background:rgba(245,158,11,0.12); color:#f59e0b; border:1px solid rgba(245,158,11,0.3); font-weight:700;">PERSONAL</span>`;
    }


    let timeBadge = '';
    if (!room.is_premium) {
      let timerStr = formatRoomTimeLeft(room.time_left_seconds, false);
      timeBadge = `<span style="font-size:10px; padding:2px 6px; border-radius:10px; background:var(--bg-hover); color:var(--text-main); border:1px solid var(--border-post); font-weight:600;">⏳ ${timerStr}</span>`;
    }

    const membersSummary = (room.members || []).map(m => {
      const isMe = (myIdentity && m.public_id === myIdentity.id);
      const cIdx = getUserColorIndex(m.public_id || m.anon_name);
      return `<span class="user-color-${cIdx}" style="font-weight:600;">${escapeHtml(m.anon_name || 'User')}${isMe ? ' (You)' : ''}</span>`;
    }).join(', ');

    html += `
      <div class="user-group-card ${isCurrent ? 'active-group-card' : ''}">
        <div class="user-group-card-info">
          <div class="user-group-card-header">
            <strong class="user-group-card-name">${escapeHtml(room.name || 'Group')}</strong>
            <div style="display:inline-flex; align-items:center; gap:6px; flex-wrap:wrap;">
              ${visBadge}
              ${timeBadge}
              ${isCreator ? `<span style="font-size:9.5px; padding:2px 6px; border-radius:10px; background:rgba(56,189,248,0.12); color:#38bdf8; border:1px solid rgba(56,189,248,0.3); font-weight:700;">👑 YOU CREATED</span>` : ''}
              ${isSpectator ? `<span class="group-admin-monitor-badge">ADMIN MONITOR</span>` : ''}
              ${isCurrent ? `<span class="group-current-badge">ACTIVE NOW</span>` : ''}
              ${unread > 0 ? `<span class="room-unread-badge">${unread}</span>` : ''}
            </div>
          </div>
          <div class="user-group-card-members">
            <span style="color:var(--text-date); font-size:11px;">Members (${(room.members || []).length}):</span> ${membersSummary || '<span style="color:var(--text-date);">Empty</span>'}
          </div>
        </div>
        <div class="user-group-card-actions">
          ${isParticipant ? `
            <button class="btn-top btn-group-open" onclick="closeModals(); switchRoom('${room.room_id}');" title="Open this group chat">
              ${renderIcon('message-square', 'ui-icon-xs')} Open
            </button>
            ${isCreator ? `
              <button class="btn-top" style="color:var(--danger, #ef4444); border-color:var(--border-post); font-size:11.5px; padding:3px 8px;" onclick="creatorDeleteSpecificGroup('${room.room_id}')" title="Delete your group">
                ${renderIcon('trash', 'ui-icon-xs')} Delete
              </button>
            ` : `
              <button class="btn-top btn-group-leave" onclick="leaveSpecificRoom('${room.room_id}')" title="Leave this group">
                ${renderIcon('log-out', 'ui-icon-xs')} Leave
              </button>
            `}
          ` : `
            ${room.is_premium ? `
              ${isHost ? `
                <button class="btn-top btn-group-open" onclick="closeModals(); switchRoom('${room.room_id}');" title="Enter Premium Group as Admin">
                  ${renderIcon('message-square', 'ui-icon-xs')} Enter (Admin)
                </button>
              ` : ''}
            ` : `
              <button class="btn-top" style="background:var(--btn-submit); color:var(--btn-submit-text); font-size:11.5px; padding:4px 10px;" onclick="joinGroup('${room.room_id}')" title="Join this group and start chatting">
                ${renderIcon('plus', 'ui-icon-xs')} Join Group
              </button>
            `}
          `}
          ${(isHost && !isCreator) ? `
            <button class="btn-top" style="color:var(--text-muted); font-size:11.5px; padding:3px 8px;" onclick="hostDeleteGroup('${room.room_id}', '${escapeHtml(room.name)}')" title="Admin: Permanently delete group">
              ${renderIcon('trash', 'ui-icon-xs')} Delete
            </button>
          ` : ''}
        </div>
      </div>
    `;
  });

  container.innerHTML = html;
}

async function creatorDeleteSpecificGroup(roomId) {
  if (!roomId || roomId === "main") return;
  const room = activeRooms[roomId];
  const name = room ? (room.name || "this group") : "this group";
  if (!confirm(`Are you sure you want to delete "${name}"? This action cannot be undone.`)) return;

  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({
      action: "delete_group",
      room_id: roomId
    }));
  } else {
    try {
      const collegeParam = (window.COLLEGE_CONFIG && window.COLLEGE_CONFIG.id) ? `&college=${encodeURIComponent(window.COLLEGE_CONFIG.id)}` : '';
      const res = await fetch(`/api/rooms/delete?session_id=${encodeURIComponent(storedSession)}${collegeParam}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ room_id: roomId, session_id: storedSession })
      });
      const data = await res.json();
      if (data.status === "ok") {
        delete activeRooms[roomId];
        renderRoomChips();
        if (typeof renderCampusGroupsDrawer === "function") renderCampusGroupsDrawer();
        if (currentRoom === roomId) switchRoom("main");
        showToast("Group deleted successfully", "info", 3000);
      } else {
        alert(data.message || data.detail || "Failed to delete group");
      }
    } catch (e) {
      alert("Error: " + e.message);
    }
  }
}

function joinGroup(roomId) {
  if (!roomId) return;
  closeModals();
  if (typeof saveUserRoom === "function") {
    if (activeRooms && activeRooms[roomId]) {
      saveUserRoom(activeRooms[roomId]);
    } else {
      saveUserRoom({ room_id: roomId, name: "Group", is_public: true });
    }
  }
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({
      action: "join_group",
      room_id: roomId
    }));
  } else {
    fetch("/api/rooms/join", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ room_id: roomId, session_id: storedSession })
    })
    .then(r => r.json())
    .then(data => {
      if (data.status === "ok") {
        if (data.members && activeRooms[roomId]) {
          activeRooms[roomId].members = data.members;
          if (typeof saveUserRoom === "function") saveUserRoom(activeRooms[roomId]);
        }
        switchRoom(roomId);
      } else {
        alert(data.detail || "Could not join group");
      }
    })
    .catch(e => alert("Error: " + e.message));
  }
}

function ensureCreateGroupModalExists() {
  if (document.getElementById("modal-create-group")) return;
  const modalDiv = document.createElement("div");
  modalDiv.id = "modal-create-group";
  modalDiv.className = "modal-overlay";
  modalDiv.onclick = function(e) { if (e.target === this) closeModals(); };
  modalDiv.innerHTML = `
    <div class="modal-content" style="max-width: 480px;">
      <div class="modal-header" style="padding-bottom: 12px;">
        <div style="display:inline-flex; align-items:center; gap:8px;">
          <svg class="ui-icon ui-icon-sm" aria-hidden="true"><use href="#icon-users"></use></svg>
          <span style="font-weight:700; font-size:16px;">Create New Group</span>
        </div>
        <button class="modal-close-btn" onclick="closeModals()" aria-label="Close modal">
          <svg class="ui-icon ui-icon-sm" aria-hidden="true"><use href="#icon-x"></use></svg>
        </button>
      </div>

      <div style="display:flex; flex-direction:column; gap:16px;">
        <div>
          <label style="font-size:11.5px; font-weight:700; text-transform:uppercase; letter-spacing:0.5px; color:var(--text-muted); display:block; margin-bottom:8px;">
            Choose Group Type
          </label>
          <div style="display:grid; grid-template-columns:1fr 1fr; gap:10px;">
            <div id="create-group-type-public" class="create-group-type-card selected" onclick="selectGroupTypeOption('public')">
              <div style="display:flex; align-items:center; justify-content:flex-end; margin-bottom:6px;">
                <span class="badge badge-success" style="font-size:9px; padding:2px 6px;">DISCOVERABLE</span>
              </div>
              <div style="font-weight:700; font-size:13.5px; color:var(--text-main); margin-bottom:4px;">Public Group</div>
              <div style="font-size:11px; color:var(--text-muted); line-height:1.4;">
                Listed in active groups. Anyone on campus can see, find, and join.
              </div>
            </div>

            <div id="create-group-type-personal" class="create-group-type-card" onclick="selectGroupTypeOption('personal')">
              <div style="display:flex; align-items:center; justify-content:flex-end; margin-bottom:6px;">
                <span class="badge badge-outline" style="font-size:9px; padding:2px 6px; color:#f59e0b; border-color:#f59e0b;">HIDDEN</span>
              </div>
              <div style="font-weight:700; font-size:13.5px; color:var(--text-main); margin-bottom:4px;">Personal Group</div>
              <div style="font-size:11px; color:var(--text-muted); line-height:1.4;">
                Hidden from groups list. Accessible only by you and invited members.
              </div>
            </div>

          </div>
          <input type="hidden" id="selected-group-type-val" value="public">
        </div>

        <div>
          <label for="create-group-name-input" style="font-size:11.5px; font-weight:700; text-transform:uppercase; letter-spacing:0.5px; color:var(--text-muted); display:block; margin-bottom:6px;">
            Group Name
          </label>
          <input type="text" id="create-group-name-input" class="compose-textarea" placeholder="e.g. Study Group, Squad, Secret Chat (leave empty for random)" style="height:42px; margin-bottom:4px; font-size:13.5px;" maxlength="50" onkeydown="if(event.key === 'Enter'){ submitCreateGroupForm(); }">
          <div style="font-size:11px; color:var(--text-date);">
            ⏳ Group auto-deletes after 24 hours. You can manage members and delete it anytime.
          </div>
        </div>

        <div style="display:flex; justify-content:flex-end; gap:8px; margin-top:4px;">
          <button type="button" class="btn-top" onclick="closeModals()" style="font-size:12px; padding:6px 14px;">
            Cancel
          </button>
          <button type="button" id="btn-submit-create-group" class="btn-top" onclick="submitCreateGroupForm()" style="font-size:12.5px; font-weight:700; background:var(--btn-submit); color:var(--btn-submit-text); padding:6px 18px; border-radius:var(--radius-xs);">
            Create Group
          </button>
        </div>
      </div>
    </div>
  `;
  document.body.appendChild(modalDiv);
}

function openCreateGroupModal() {
  closeModals();
  let modal = document.getElementById("modal-create-group");
  if (!modal) {
    ensureCreateGroupModalExists();
    modal = document.getElementById("modal-create-group");
  }
  if (!modal) {
    const name = prompt("Enter group name (or leave empty for random):");
    if (name === null) return;
    createGroupWithType(name.trim(), "public");
    return;
  }
  selectGroupTypeOption("public");
  const input = document.getElementById("create-group-name-input");
  if (input) input.value = "";
  modal.style.display = "flex";
  if (input) setTimeout(() => input.focus(), 60);
}


function selectGroupTypeOption(type) {
  const hiddenInput = document.getElementById("selected-group-type-val");
  if (hiddenInput) hiddenInput.value = type;
  const publicCard = document.getElementById("create-group-type-public");
  const personalCard = document.getElementById("create-group-type-personal");
  if (publicCard) {
    if (type === "public") publicCard.classList.add("selected");
    else publicCard.classList.remove("selected");
  }
  if (personalCard) {
    if (type === "personal") personalCard.classList.add("selected");
    else personalCard.classList.remove("selected");
  }
}

function submitCreateGroupForm() {
  const hiddenInput = document.getElementById("selected-group-type-val");
  const type = (hiddenInput ? hiddenInput.value : "public") || "public";
  const nameInput = document.getElementById("create-group-name-input");
  const name = nameInput ? nameInput.value.trim() : "";
  closeModals();
  createGroupWithType(name, type);
}

function promptCreateNormalGroup() {
  openCreateGroupModal();
}

let pendingCreatedGroupName = null;

async function createGroupWithType(groupName = "", groupType = "public") {
  const isPersonal = (groupType === "personal" || groupType === "personnel");
  const isPublic = !isPersonal;
  const gName = (groupName || "").trim();
  pendingCreatedGroupName = gName || true;

  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({
      action: "create_group",
      name: gName,
      group_type: isPersonal ? "personal" : "public",
      is_public: isPublic
    }));
  } else {
    try {
      const collegeParam = (window.COLLEGE_CONFIG && window.COLLEGE_CONFIG.id) ? `&college=${encodeURIComponent(window.COLLEGE_CONFIG.id)}` : '';
      const res = await fetch(`/api/rooms/create?session_id=${encodeURIComponent(storedSession)}${collegeParam}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: gName,
          session_id: storedSession,
          group_type: isPersonal ? "personal" : "public",
          is_public: isPublic
        })
      });
      const data = await res.json();
      if (data.status === "ok" && data.room) {
        if (typeof markRoomAsCreatedByMe === "function") {
          markRoomAsCreatedByMe(data.room.room_id);
        }
        if (typeof saveUserRoom === "function") {
          saveUserRoom(data.room);
        }
        activeRooms[data.room.room_id] = data.room;
        renderRoomChips();
        if (typeof renderCampusGroupsDrawer === "function") {
          renderCampusGroupsDrawer();
        }
        switchRoom(data.room.room_id);
        if (data.system_message) {
          renderPost(data.system_message, false);
          scrollToBottom(true);
        }
        showToast(`Created ${isPersonal ? 'personal' : '24h'} group "${data.room.name}"!`, "success");
      } else {
        showToast(data.detail || "Could not create group", "error");
      }
    } catch (e) {
      showToast("Group creation error: " + e.message, "error");
    }
  }
}

async function createNormalGroup(groupName = "") {
  return createGroupWithType(groupName, "public");
}

function promptCreatePremiumGroup() {
  if (!isHost) {
    alert("Only the host admin can create premium groups.");
    return;
  }
  const name = prompt("Admin: Create Hidden Premium Group (invisible to public, admin-managed members):\nEnter group name:");
  if (!name || !name.trim()) return;
  createPremiumGroup(name);
}

function createPremiumGroup(groupName = "") {
  if (!isHost) return;
  closeModals();
  if (!ws || ws.readyState !== WebSocket.OPEN) {
    alert("Connecting to chat server...");
    return;
  }
  ws.send(JSON.stringify({
    action: "create_premium_group",
    name: (groupName || "").trim()
  }));
}

function adminRemoveUserFromRoom(targetPublicId) {
  if (!isHost) {
    alert("Only the admin can remove members from this group.");
    return;
  }
  if (!confirm("Are you sure you want to remove this member from the group?")) return;
  closeModals();
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({
      action: "remove_user_from_room",
      room_id: currentRoom,
      target_public_id: targetPublicId
    }));
  }
}

function leaveSpecificRoom(roomId) {
  if (!roomId || PUBLIC_STREAMS[roomId]) return;
  const room = activeRooms[roomId];
  const roomName = room ? room.name : "this chat";
  if (!confirm(`Are you sure you want to leave "${roomName}"?`)) return;

  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({
      action: "leave_room",
      room_id: roomId
    }));
  }

  delete activeRooms[roomId];
  delete unreadRooms[roomId];
  if (typeof removeUserRoom === "function") {
    removeUserRoom(roomId);
  }
  if (localStorage.getItem("active_room_id") === roomId) {
    localStorage.removeItem("active_room_id");
  }
  if (activeDirectChatRoomId === roomId) {
    activeDirectChatRoomId = null;
    activeDirectChatPartner = null;
    directChatUnreadCount = 0;
    updateDirectChatTabUI();
  }
  renderRoomChips();
  if (currentRoom === roomId) {
    switchRoom("main");
  }
  renderUserGroupsList(document.getElementById("user-groups-search")?.value || "");
}

function switchRoom(roomId) {
  currentRoom = roomId;
  if (ws && ws.readyState === WebSocket.OPEN) {
    try {
      ws.send(JSON.stringify({ action: "join_room", room_id: roomId }));
    } catch (e) {}
  }
  unreadRooms[roomId] = 0;
  unreadScrolledUpCount = 0;
  if (typeof updateScrollBottomButton === "function") {
    updateScrollBottomButton();
  }
  localStorage.setItem("active_room_id", roomId);
  renderRoomChips();

  const isPublicStream = (typeof PUBLIC_STREAMS !== "undefined" && Boolean(PUBLIC_STREAMS[roomId])) || roomId === "main";
  const room = activeRooms[roomId];
  const isDirectChat = roomId.startsWith("dm_") || Boolean(room && (room.is_direct || (room.name && (room.name.startsWith("Direct:") || room.name.startsWith("1-1:")))));

  if (isDirectChat) {
    activeDirectChatRoomId = roomId;
    if (room && room.members && myIdentity) {
      activeDirectChatPartner = room.members.find(m => m.public_id !== myIdentity.id) || activeDirectChatPartner;
    }
    directChatUnreadCount = 0;
  }
  updateDirectChatTabUI();

  if (document.body) {
    if (isPublicStream) {
      document.body.classList.remove("in-group-chat");
      document.body.classList.remove("in-direct-chat");
    } else if (isDirectChat) {
      document.body.classList.remove("in-group-chat");
      document.body.classList.add("in-direct-chat");
    } else {
      document.body.classList.remove("in-direct-chat");
      document.body.classList.add("in-group-chat");
    }
  }
  const leftbarBtn = document.getElementById("leftbar-btn-groups");

  if (isPublicStream) {
    // Highlight ONLY the active public stream
    document.querySelectorAll(".app-left-sidebar .sidebar-nav-item[data-room]").forEach(btn => {
      if (btn.getAttribute("data-room") === roomId) {
        btn.classList.add("active");
      } else {
        btn.classList.remove("active");
      }
    });
    if (leftbarBtn) {
      leftbarBtn.classList.remove("active");
    }
    closeSecondaryGroupsNav();
  } else if (isDirectChat) {
    // In direct 1-1 chat: don't highlight Groups, close secondary groups nav
    document.querySelectorAll(".app-left-sidebar .sidebar-nav-item[data-room]").forEach(btn => {
      btn.classList.remove("active");
    });
    if (leftbarBtn) {
      leftbarBtn.classList.remove("active");
    }
    closeSecondaryGroupsNav();
  } else {
    // In a group: highlight ONLY the Groups button
    document.querySelectorAll(".app-left-sidebar .sidebar-nav-item[data-room]").forEach(btn => {
      btn.classList.remove("active");
    });
    if (leftbarBtn) {
      leftbarBtn.classList.add("active");
    }
    openSecondaryGroupsNav();
  }

  // Highlight active secondary group navigation item
  document.querySelectorAll(".secondary-group-item[data-room-id]").forEach(btn => {
    if (btn.getAttribute("data-room-id") === roomId) {
      btn.classList.add("active");
    } else {
      btn.classList.remove("active");
    }
  });

  const tabPublic = document.getElementById("tab-pill-public");
  const tabGroups = document.getElementById("tab-pill-groups");
  if (tabPublic && tabGroups) {
    if (PUBLIC_STREAMS[roomId] || roomId === "main") {
      tabPublic.classList.add("active");
      tabGroups.classList.remove("active");
    } else {
      tabPublic.classList.remove("active");
      tabGroups.classList.add("active");
    }
  }

  const banner = document.getElementById("private-room-banner");
  const textarea = document.getElementById("chat-textarea");
  const boardTitle = document.getElementById("board-room-title");
  const boardSubtitle = document.getElementById("board-room-subtitle");

  const streamInfo = PUBLIC_STREAMS[roomId];
  if (streamInfo) {
    if (banner) banner.style.display = "none";
    if (boardTitle) boardTitle.textContent = streamInfo.title;
    if (boardSubtitle) boardSubtitle.textContent = streamInfo.subtitle;
    if (textarea) textarea.placeholder = "";
  } else {
    if (banner) banner.style.display = "flex";
    updatePrivateRoomBanner();
    const room = activeRooms[roomId];
    if (boardTitle) boardTitle.textContent = room ? room.name : 'Private Chat';
    if (boardSubtitle) boardSubtitle.textContent = "Encrypted Anonymous Private Room";
    if (textarea) textarea.placeholder = "";
  }

  loadMessages(roomId);
}

function getSavedUserRooms() {
  try {
    const raw = localStorage.getItem("my_user_rooms");
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object") return parsed;
    }
  } catch (e) {}
  return {};
}

function getSavedUserRoomIds() {
  const rooms = getSavedUserRooms();
  const ids = new Set(Object.keys(rooms));
  try {
    const created = JSON.parse(localStorage.getItem("my_created_rooms") || "[]");
    if (Array.isArray(created)) created.forEach(id => ids.add(id));
  } catch (e) {}
  try {
    const joined = JSON.parse(localStorage.getItem("my_joined_rooms") || "[]");
    if (Array.isArray(joined)) joined.forEach(id => ids.add(id));
  } catch (e) {}
  const activeId = localStorage.getItem("active_room_id");
  if (activeId && activeId !== "main" && (!PUBLIC_STREAMS || !PUBLIC_STREAMS[activeId])) {
    ids.add(activeId);
  }
  return Array.from(ids);
}

function saveUserRoom(room) {
  if (!room || !room.room_id || room.room_id === "main" || (typeof PUBLIC_STREAMS !== "undefined" && PUBLIC_STREAMS[room.room_id])) return;
  try {
    const rooms = getSavedUserRooms();
    rooms[room.room_id] = {
      room_id: room.room_id,
      name: room.name || "Group",
      is_public: Boolean(room.is_public),
      is_personal: !room.is_public,
      is_premium: Boolean(room.is_premium),
      is_persistent: Boolean(room.is_persistent),
      created_by: room.created_by,
      created_at: room.created_at,
      expires_at: room.expires_at,
      members: room.members || []
    };
    localStorage.setItem("my_user_rooms", JSON.stringify(rooms));

    const joined = JSON.parse(localStorage.getItem("my_joined_rooms") || "[]");
    if (!joined.includes(room.room_id)) {
      joined.push(room.room_id);
      localStorage.setItem("my_joined_rooms", JSON.stringify(joined));
    }
  } catch (e) {}
}

function removeUserRoom(roomId) {
  if (!roomId) return;
  try {
    const rooms = getSavedUserRooms();
    delete rooms[roomId];
    localStorage.setItem("my_user_rooms", JSON.stringify(rooms));

    const joined = JSON.parse(localStorage.getItem("my_joined_rooms") || "[]");
    localStorage.setItem("my_joined_rooms", JSON.stringify(joined.filter(id => id !== roomId)));

    const created = JSON.parse(localStorage.getItem("my_created_rooms") || "[]");
    localStorage.setItem("my_created_rooms", JSON.stringify(created.filter(id => id !== roomId)));
  } catch (e) {}
}

function markRoomAsCreatedByMe(roomId) {
  if (!roomId) return;
  try {
    const list = JSON.parse(localStorage.getItem("my_created_rooms") || "[]");
    if (!list.includes(roomId)) {
      list.push(roomId);
      localStorage.setItem("my_created_rooms", JSON.stringify(list));
    }
  } catch (e) {}
}

function isCurrentUserGroupCreator(room) {
  if (!room) return false;
  if (isHost) return true;
  const myId = myIdentity ? myIdentity.id : "";
  if (room.created_by && myId && room.created_by === myId) {
    return true;
  }
  try {
    const list = JSON.parse(localStorage.getItem("my_created_rooms") || "[]");
    if (list.includes(room.room_id)) {
      return true;
    }
  } catch (e) {}
  return false;
}

function isCurrentUserGroupMember(room) {
  if (!room || !room.room_id) return false;
  if (isHost) return true;
  if (isCurrentUserGroupCreator(room)) return true;
  const myId = myIdentity ? myIdentity.id : "";
  if (room.members && Array.isArray(room.members)) {
    if (room.members.some(m => m.public_id === myId)) return true;
  }
  const savedIds = getSavedUserRoomIds();
  if (savedIds.includes(room.room_id)) return true;
  return false;
}

async function creatorDeleteGroup() {
  if (!currentRoom || currentRoom === "main" || (typeof PUBLIC_STREAMS !== "undefined" && PUBLIC_STREAMS[currentRoom])) {
    return;
  }
  const room = activeRooms[currentRoom];
  const roomName = room ? (room.name || "this group") : "this group";
  if (!confirm(`Are you sure you want to delete "${roomName}"? This action cannot be undone.`)) {
    return;
  }

  const roomIdToDelete = currentRoom;
  if (typeof removeUserRoom === "function") {
    removeUserRoom(roomIdToDelete);
  }

  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({
      action: "delete_group",
      room_id: roomIdToDelete
    }));
  } else {
    try {
      const collegeParam = (window.COLLEGE_CONFIG && window.COLLEGE_CONFIG.id) ? `&college=${encodeURIComponent(window.COLLEGE_CONFIG.id)}` : '';
      const res = await fetch(`/api/rooms/delete?session_id=${encodeURIComponent(storedSession)}${collegeParam}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ room_id: roomIdToDelete, session_id: storedSession })
      });
      const data = await res.json();
      if (data.status === "ok") {
        showToast("Group deleted successfully", "info", 3000);
        delete activeRooms[roomIdToDelete];
        renderRoomChips();
        if (typeof renderCampusGroupsDrawer === "function") {
          renderCampusGroupsDrawer();
        }
        switchRoom("main");
      } else {
        alert(data.message || data.detail || "Failed to delete group");
      }
    } catch (e) {
      alert("Failed to delete group: " + e.message);
    }
  }
}

function openCampusGroupsDrawer() {
  const drawer = document.getElementById("drawer-campus-groups");
  if (!drawer) return;
  renderCampusGroupsDrawer();
  drawer.style.display = "flex";
  document.body.style.overflow = "hidden";
}

function closeCampusGroupsDrawer() {
  const drawer = document.getElementById("drawer-campus-groups");
  if (!drawer) return;
  drawer.style.display = "none";
  document.body.style.overflow = "";
}

let currentDrawerGroupsTab = "active";

function switchDrawerGroupsTab(tab) {
  currentDrawerGroupsTab = tab;
  const btnActive = document.getElementById("drawer-tab-active");
  const btnMy = document.getElementById("drawer-tab-my");
  const title = document.getElementById("drawer-section-title");
  if (btnActive) {
    btnActive.style.background = tab === "active" ? "var(--btn-submit, #ffffff)" : "transparent";
    btnActive.style.color = tab === "active" ? "var(--btn-submit-text, #000000)" : "var(--text-muted, #888888)";
    btnActive.style.fontWeight = tab === "active" ? "700" : "600";
  }
  if (btnMy) {
    btnMy.style.background = tab === "my" ? "var(--btn-submit, #ffffff)" : "transparent";
    btnMy.style.color = tab === "my" ? "var(--btn-submit-text, #000000)" : "var(--text-muted, #888888)";
    btnMy.style.fontWeight = tab === "my" ? "700" : "600";
  }
  if (title) {
    title.textContent = tab === "active" ? "ACTIVE GROUPS" : "MY CREATED GROUPS";
  }
  renderCampusGroupsDrawer();
}

function renderCampusGroupsDrawer() {
  const container = document.getElementById("campus-groups-items-list");
  const countBadge = document.getElementById("campus-groups-count");
  const myCountBadge = document.getElementById("campus-my-groups-count");
  const sectionCount = document.getElementById("campus-section-count");
  if (!container) return;

  const activeGroups = Object.values(activeRooms).filter(r => {
    if (!r || !r.room_id) return false;
    if (typeof PUBLIC_STREAMS !== "undefined" && PUBLIC_STREAMS[r.room_id]) return false;
    if (r.room_id === "main") return false;
    if (r.room_id.startsWith("dm_") || r.is_direct || !r.is_public || r.is_premium || r.is_persistent) return false;
    return true;
  });

  const createdGroups = getMyCreatedGroupsList();

  if (countBadge) countBadge.textContent = activeGroups.length;
  if (myCountBadge) myCountBadge.textContent = createdGroups.length;
  if (sectionCount) sectionCount.textContent = (currentDrawerGroupsTab === "my" ? createdGroups.length : activeGroups.length);

  const targetGroups = (currentDrawerGroupsTab === "my") ? createdGroups : activeGroups;

  if (targetGroups.length === 0) {
    if (currentDrawerGroupsTab === "my") {
      container.innerHTML = `
        <div style="text-align: center; padding: 36px 16px; color: #737373; font-size: 13.5px;">
          No created groups yet.<br>Tap "Create New Group" above to start a Public or Personal group!
        </div>
      `;
    } else {
      container.innerHTML = `
        <div style="text-align: center; padding: 36px 16px; color: #737373; font-size: 13.5px;">
          No active groups right now.<br>Tap "Create New Group" above to start one!
        </div>
      `;
    }
    return;
  }

  let html = '';
  targetGroups.forEach(room => {
    const isCurrent = (currentRoom === room.room_id);
    let timerBadge = '24h';
    if (room.is_premium) {
      timerBadge = '⭐ VIP';
    } else if (!room.is_public) {
      timerBadge = '🔒 Personal';
    } else if (room.time_left_seconds != null) {
      timerBadge = formatRoomTimeLeft(room.time_left_seconds, true);
    }

    const roomTitle = escapeHtml(room.name || 'Group Chat');

    if (isCurrent) {
      html += `
        <button type="button" class="campus-group-item-active" onclick="switchRoom('${escapeHtml(room.room_id)}'); closeCampusGroupsDrawer();" title="${roomTitle}">
          <div class="group-item-left">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" style="flex-shrink:0;">
              <circle cx="12" cy="12" r="9" stroke="#000000" stroke-width="2.2"/>
              <circle cx="12" cy="12" r="4.5" fill="#000000"/>
            </svg>
            <span class="group-item-name">${roomTitle}</span>
          </div>
          <span class="group-time-badge">${timerBadge}</span>
        </button>
      `;
    } else {
      html += `
        <button type="button" class="campus-group-item" onclick="switchRoom('${escapeHtml(room.room_id)}'); closeCampusGroupsDrawer();" title="${roomTitle}">
          <div class="group-item-left">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" style="flex-shrink:0;">
              <circle cx="12" cy="12" r="9" stroke="#666666" stroke-width="2.2"/>
              <circle cx="12" cy="12" r="4" fill="#666666"/>
            </svg>
            <span class="group-item-name">${roomTitle}</span>
          </div>
          <span class="group-time-badge">${timerBadge}</span>
        </button>
      `;
    }
  });

  container.innerHTML = html;
}

window.openCampusGroupsDrawer = openCampusGroupsDrawer;
window.closeCampusGroupsDrawer = closeCampusGroupsDrawer;
window.renderCampusGroupsDrawer = renderCampusGroupsDrawer;
window.creatorDeleteGroup = creatorDeleteGroup;
window.creatorDeleteSpecificGroup = creatorDeleteSpecificGroup;
window.isCurrentUserGroupCreator = isCurrentUserGroupCreator;
window.markRoomAsCreatedByMe = markRoomAsCreatedByMe;
window.openCreateGroupModal = openCreateGroupModal;
window.selectGroupTypeOption = selectGroupTypeOption;
window.submitCreateGroupForm = submitCreateGroupForm;
window.createGroupWithType = createGroupWithType;
window.openMyCreatedGroupsModal = openMyCreatedGroupsModal;
window.switchSecondaryGroupsTab = switchSecondaryGroupsTab;
window.switchDrawerGroupsTab = switchDrawerGroupsTab;

function updatePrivateRoomBanner() {
  const room = activeRooms[currentRoom];
  const titleEl = document.getElementById("private-room-title");
  const membersEl = document.getElementById("private-room-members");
  const iconWrap = document.getElementById("private-room-icon-wrap");
  const adminDeleteBtn = document.getElementById("btn-admin-delete-room");
  const persistentBadge = document.getElementById("room-persistent-badge");
  const badge24h = document.getElementById("room-24h-badge");
  const badge24hTimer = document.getElementById("room-24h-timer");
  const badgePremium = document.getElementById("room-premium-badge");
  const lockBtn = document.getElementById("btn-room-lock-10d");
  const customizeBtn = document.getElementById("btn-room-customize");
  const btnAddUser = document.getElementById("btn-group-add-user") || document.querySelector(".btn-room-action.btn-add-user");
  const btnRenameGroup = document.getElementById("btn-group-rename") || document.querySelector(".btn-room-action.btn-rename-room");
  const btnDeleteRoom = document.getElementById("btn-creator-delete-room");
  const btnExitRoom = document.querySelector(".btn-room-action.btn-exit-room");
  const btnLeaveRoom = document.getElementById("btn-room-leave-action") || document.querySelector(".btn-room-action.btn-leave-room");
  const btnBackPublic = document.getElementById("btn-back-to-public");

  if (adminDeleteBtn) adminDeleteBtn.style.display = "none";
  if (persistentBadge) persistentBadge.style.display = "none";
  if (badgePremium) badgePremium.style.display = "none";
  if (lockBtn) lockBtn.style.display = "none";
  if (customizeBtn) customizeBtn.style.display = "none";
  if (btnAddUser) btnAddUser.style.display = "none";
  if (btnRenameGroup) btnRenameGroup.style.display = "none";
  if (btnDeleteRoom) btnDeleteRoom.style.display = "none";
  if (btnExitRoom) btnExitRoom.style.display = "none";
  if (btnLeaveRoom) btnLeaveRoom.style.display = "none";
  if (btnBackPublic) btnBackPublic.style.display = "none";


  if (room) {
    const isParticipant = room.members && room.members.some(m => m.public_id === (myIdentity ? myIdentity.id : ""));
    const isSpectator = isHost && !isParticipant;
    const isDirectChat = currentRoom.startsWith("dm_") || Boolean(room.is_direct) || Boolean(room.name && (room.name.startsWith("Direct:") || room.name.startsWith("1-1:")));
    const directPartner = isDirectChat ? (room.members ? room.members.find(m => m.public_id !== (myIdentity ? myIdentity.id : "")) : null) : null;

    if (isDirectChat) {
      // 1-ON-1 DIRECT PRIVATE CHAT (WHATSAPP-STYLE):
      // NO Add User button, NO Delete Group button, NO 24h badge
      if (btnAddUser) btnAddUser.style.display = "none";
      if (btnDeleteRoom) btnDeleteRoom.style.display = "none";
      if (badge24h) badge24h.style.display = "none";

      if (btnBackPublic) {
        btnBackPublic.style.display = "inline-flex";
      }

      if (btnLeaveRoom) {
        btnLeaveRoom.style.display = "inline-flex";
        btnLeaveRoom.innerHTML = `<svg class="ui-icon ui-icon-xs" aria-hidden="true"><use href="#icon-log-out"></use></svg><span>Exit Chat</span>`;
        btnLeaveRoom.title = "Exit Direct Chat";
      }

      const partnerName = directPartner ? (directPartner.anon_name || "Anonymous Friend") : "Direct Chat";
      const partnerAvatar = directPartner && directPartner.anon_avatar ? resolveMediaUrl(directPartner.anon_avatar) : "/api/animal/snow_leopard";

      if (iconWrap) {
        iconWrap.innerHTML = `<img src="${partnerAvatar}" alt="${escapeHtml(partnerName)}" style="width:34px; height:34px; border-radius:50%; object-fit:cover; border:2px solid var(--accent); flex-shrink:0;">`;
      }

      if (titleEl) {
        titleEl.innerHTML = `<span style="font-weight:700; font-size:14px; display:inline-flex; align-items:center; gap:6px;">${escapeHtml(partnerName)} <span style="display:inline-block; width:7px; height:7px; border-radius:50%; background:#22c55e;" title="Direct 1-on-1 Chat"></span></span>`;
      }

      if (membersEl) {
        membersEl.innerHTML = `<span style="color:var(--text-date); font-size:11.5px;">🔒 Direct 1-on-1 Chat </span>`;
      }

      const boardTitle = document.getElementById("board-room-title");
      const boardSubtitle = document.getElementById("board-room-subtitle");
      if (boardTitle) boardTitle.textContent = partnerName;
      if (boardSubtitle) boardSubtitle.textContent = "1-on-1 Direct Private Chat";
    } else {
      // STANDARD GROUP CHAT (Public or Personal Group):
      const isCreator = isCurrentUserGroupCreator(room);
      const isPersonal = !room.is_public; // true for Personal group, false for Public group

      // Only admin (creator or host) can rename the group:
      if (btnRenameGroup) {
        btnRenameGroup.style.display = isCreator ? "inline-flex" : "none";
      }

      // Add user: Keep in Personal group only (for creator/admin):
      if (btnAddUser) {
        btnAddUser.style.display = (isPersonal && isCreator) ? "inline-flex" : "none";
      }

      // Delete group: for creator in Personal group:
      if (btnDeleteRoom) {
        btnDeleteRoom.style.display = (isPersonal && isCreator) ? "inline-flex" : "none";
      }

      // Leave group: Keep in Personal group only (remove from public groups):
      if (btnLeaveRoom) {
        btnLeaveRoom.style.display = isPersonal ? "inline-flex" : "none";
        btnLeaveRoom.innerHTML = `<svg class="ui-icon ui-icon-xs" aria-hidden="true"><use href="#icon-log-out"></use></svg><span>Leave Group</span>`;
        btnLeaveRoom.title = "Leave this group chat";
      }

      // In phone view or when someone joins a public group, remove Public Board from topbar of group chatting:
      if (btnBackPublic) {
        const isMobile = window.innerWidth <= 768;
        if (isMobile || !isPersonal) {
          btnBackPublic.style.display = "none";
        } else {
          btnBackPublic.style.display = "inline-flex";
        }
      }

      if (badge24h) {
        badge24h.style.display = "inline-flex";
        if (badge24hTimer) {
          if (room.time_left_seconds != null) {
            badge24hTimer.textContent = `⏳ ${formatRoomTimeLeft(room.time_left_seconds, false)}`;
          } else {
            badge24hTimer.textContent = `⏳ 24h left`;
          }
        }
      }

      if (iconWrap) {
        iconWrap.innerHTML = `<svg class="ui-icon ui-icon-md" aria-hidden="true"><use href="#icon-lock"></use></svg>`;
      }

      if (titleEl) {
        if (isSpectator) {
          titleEl.innerHTML = `<span style="display:inline-flex; align-items:center; gap:6px;">${escapeHtml(room.name || "Group Chat")} <span style="font-size:10px; padding:2px 6px; border-radius:10px; background:rgba(245, 158, 11, 0.2); color:var(--text-main); border:1px solid rgba(245, 158, 11, 0.4); font-weight:700;">ADMIN MONITOR</span></span>`;
        } else {
          titleEl.innerText = room.name || "Group Chat";
        }
      }

      if (membersEl) {
        const count = (room.members && Array.isArray(room.members)) ? room.members.length : 0;
        membersEl.textContent = `${count} ${count === 1 ? 'participant' : 'participants'}`;
      }

      const boardTitle = document.getElementById("board-room-title");
      const boardSubtitle = document.getElementById("board-room-subtitle");
      if (boardTitle) boardTitle.textContent = room.name || "Group Chat";
      if (boardSubtitle) boardSubtitle.textContent = isPersonal ? "Personnel Group" : "Public Group";
    }
  }
}

function promptRenameGroup() {
  const room = activeRooms[currentRoom];
  if (!room) return;
  if (!isCurrentUserGroupCreator(room)) {
    showToast("Only the group admin can rename this group.", "warning", 3000);
    return;
  }
  const currentTitle = room.name || "";
  const newName = prompt("Enter new group name:", currentTitle);
  if (newName === null) return;
  const trimmed = newName.trim();
  if (!trimmed || trimmed === currentTitle) return;

  if (socket && socket.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify({
      action: "rename_group",
      room_id: currentRoom,
      name: trimmed
    }));
  } else {
    fetch("/api/rooms/rename", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ room_id: currentRoom, name: trimmed, session_id: storedSession })
    }).then(res => res.json()).then(data => {
      if (data.status === "ok") {
        showToast("✨ Group renamed!", "success");
      } else {
        showToast(data.detail || "Failed to rename group.", "error");
      }
    }).catch(err => {
      showToast("Failed to rename group.", "error");
    });
  }
}


let _lastRoomsFingerprint = "";

async function loadRooms(forceRender = false) {
  try {
    const collegeParam = (window.COLLEGE_CONFIG && window.COLLEGE_CONFIG.id) ? `&college=${encodeURIComponent(window.COLLEGE_CONFIG.id)}` : '';
    const res = await fetch(`/api/rooms?session_id=${encodeURIComponent(storedSession)}${collegeParam}`);
    const data = await res.json();
    if (data.rooms) {
      const fp = data.rooms.map(r => `${r.room_id}:${r.name}:${r.is_premium}:${r.is_persistent}:${(r.members || []).length}`).sort().join("|");
      const hasChanged = (fp !== _lastRoomsFingerprint) || forceRender;
      _lastRoomsFingerprint = fp;

      const savedDirect = (activeDirectChatRoomId && activeRooms[activeDirectChatRoomId]) ? activeRooms[activeDirectChatRoomId] : null;
      const savedUserRooms = (typeof getSavedUserRooms === "function") ? getSavedUserRooms() : {};
      activeRooms = { ...savedUserRooms };
      data.rooms.forEach(r => {
        activeRooms[r.room_id] = r;
        if (savedUserRooms[r.room_id] || (typeof isCurrentUserGroupMember === "function" && isCurrentUserGroupMember(r))) {
          if (typeof saveUserRoom === "function") saveUserRoom(r);
        }
      });
      if (savedDirect && !activeRooms[savedDirect.room_id]) {
        activeRooms[savedDirect.room_id] = savedDirect;
      }

      if (hasChanged) {
        renderRoomChips();
        renderUserGroupsList(document.getElementById("user-groups-search")?.value || "");
        if (typeof renderSecondaryGroupsList === "function") {
          renderSecondaryGroupsList();
        }
        if (typeof renderCampusGroupsDrawer === "function") {
          renderCampusGroupsDrawer();
        }
      }

      // If user hasn't selected a room yet, restore saved room if exists
      if (!currentRoom) {
        const savedRoom = localStorage.getItem("active_room_id");
        if (savedRoom && (PUBLIC_STREAMS[savedRoom] || activeRooms[savedRoom])) {
          switchRoom(savedRoom);
        } else {
          switchRoom("main");
        }
      }
    }
  } catch (e) {
    console.error("Failed to load rooms", e);
  }
}

async function openAddUserModal() {
  if (currentRoom === "main" || (typeof PUBLIC_STREAMS !== "undefined" && PUBLIC_STREAMS[currentRoom])) {
    alert("Switch to or start a group chat first to add users.");
    return;
  }
  const room = activeRooms[currentRoom];
  if (!room || room.is_public) {
    showToast("Add user is only available in Personal groups.", "warning", 3000);
    return;
  }
  if (!isCurrentUserGroupCreator(room)) {
    showToast("Only the creator of this group can add users.", "warning", 3000);
    return;
  }
  if (room && room.is_premium && !isHost) {
    showToast("This is a private premium group. Only the admin can add members.", "warning", 3000);
    return;
  }
  const modal = document.getElementById("modal-add-user");
  const list = document.getElementById("add-user-online-list");
  if (!modal || !list) return;

  modal.style.display = "flex";
  list.innerHTML = '<div style="text-align:center; padding:20px; color:var(--text-date);">Loading active users...</div>';

  try {
    const collegeParam = (window.COLLEGE_CONFIG && window.COLLEGE_CONFIG.id) ? `?college=${encodeURIComponent(window.COLLEGE_CONFIG.id)}` : '';
    let users = [];
    try {
      const res = await fetch("/api/online_users" + collegeParam);
      if (res.ok) {
        const data = await res.json();
        if (data && Array.isArray(data.users)) {
          users = data.users;
        }
      }
    } catch (fetchErr) {
      console.warn("fetch /api/online_users failed, falling back to local online state:", fetchErr);
    }

    // Combine with activeOnlineUsersMap
    const userMap = new Map();
    if (typeof activeOnlineUsersMap !== "undefined" && activeOnlineUsersMap) {
      activeOnlineUsersMap.forEach((val, key) => {
        if (key !== "me") {
          userMap.set(key, {
            public_id: val.id || key,
            anon_name: val.name,
            anon_avatar: val.avatar,
            sci_name: val.sci_name || "",
            isMe: Boolean(val.isMe)
          });
        }
      });
    }

    (users || []).forEach(u => {
      const uid = u.public_id || u.id;
      if (uid) {
        const existing = userMap.get(uid) || {};
        userMap.set(uid, {
          public_id: uid,
          anon_name: u.anon_name || u.name || existing.anon_name || "Anonymous",
          anon_avatar: u.anon_avatar || u.avatar || existing.anon_avatar || "/api/animal/snow_leopard",
          sci_name: u.sci_name || existing.sci_name || "",
          isMe: Boolean(existing.isMe)
        });
      }
    });

    const myId = (myIdentity && myIdentity.id) ? myIdentity.id : "";
    if (myIdentity && myIdentity.name) {
      const selfKey = myId || "me";
      userMap.set(selfKey, {
        public_id: selfKey,
        anon_name: myIdentity.name,
        anon_avatar: resolveMediaUrl(myIdentity.avatar || "/api/animal/snow_leopard"),
        sci_name: myIdentity.sci_name || "",
        isMe: true
      });
    }

    const allOnlineUsers = Array.from(userMap.values());

    const existingMemberIds = (room && Array.isArray(room.members))
      ? room.members.map(m => (typeof m === "object" && m ? (m.public_id || m.id) : String(m)))
      : [];

    allOnlineUsers.forEach(u => {
      if (myId && (u.public_id === myId || u.public_id === "me")) {
        u.isMe = true;
      }
    });

    // Sort: current user (You) first, then alphabetical
    allOnlineUsers.sort((a, b) => {
      if (a.isMe && !b.isMe) return -1;
      if (!a.isMe && b.isMe) return 1;
      return (a.anon_name || "").localeCompare(b.anon_name || "");
    });

    if (allOnlineUsers.length === 0) {
      list.innerHTML = '<div style="text-align:center; padding:20px; color:var(--text-date);">No online users available right now.</div>';
      return;
    }

    list.innerHTML = allOnlineUsers.map(u => {
      const uid = u.public_id || u.id;
      const uName = u.anon_name || u.name || "Anonymous";
      const uAvatar = u.anon_avatar || u.avatar || "/api/animal/snow_leopard";
      const avatarSrc = resolveMediaUrl(uAvatar);
      const isMe = Boolean(u.isMe);
      const isAlreadyInGroup = existingMemberIds.includes(uid);

      return `
        <div class="online-user-row" style="display:flex; align-items:center; justify-content:space-between; padding:8px 10px; margin-bottom:4px; border-radius:10px; cursor:default;">
          <div style="display:flex; align-items:center; gap:10px; min-width:0; flex:1;">
            <div class="online-user-avatar-wrap">
              <img src="${avatarSrc}" class="online-user-avatar-img" alt="${escapeHtml(uName)}" onerror="this.onerror=null;this.src=FALLBACK_AVATAR_URL">
              <span class="online-user-status-dot"></span>
            </div>
            <div style="display:flex; align-items:center; gap:6px; min-width:0; overflow:hidden;">
              <span class="online-user-name" style="color:var(--text-main); font-weight:600;">${escapeHtml(uName)}${isMe ? ' <span class="online-tag-you">(You)</span>' : ''}</span>
              ${u.sci_name ? `<span style="font-size:11px; color:var(--text-date); white-space:nowrap;">(${escapeHtml(u.sci_name)})</span>` : ''}
            </div>
          </div>
          ${isMe ? '' : (isAlreadyInGroup ? `
            <span style="font-size:11.5px; color:var(--text-muted); font-weight:600; padding:4px 8px; border-radius:var(--radius-sm); background:var(--bg-surface); border:1px solid var(--border-post); flex-shrink:0;">In Group</span>
          ` : `
            <button class="btn-top" style="background:var(--btn-submit); color:var(--btn-submit-text, #fff); font-weight:600; padding:5px 12px; border-radius:var(--radius-sm); font-size:12px; border:none; display:inline-flex; align-items:center; gap:5px; flex-shrink:0; cursor:pointer;" onclick="addUserToRoom('${escapeHtml(uid)}')">
              ${renderIcon('user-plus', 'ui-icon-xs')}
              <span>Invite</span>
            </button>
          `)}
        </div>
      `;
    }).join('');
  } catch (e) {
    console.error("openAddUserModal exception:", e);
    list.innerHTML = '<div style="text-align:center; padding:20px; color:var(--text-muted);">Failed to load online users.</div>';
  }
}

function addUserToRoom(targetPublicId) {
  closeModals();
  const room = activeRooms[currentRoom];
  if (currentRoom.startsWith("dm_") || (room && room.is_direct)) {
    if (typeof showToast === "function") {
      showToast("Cannot add users to a 1-on-1 direct private chat.", "warning");
    }
    return;
  }
  if (room && room.is_public) {
    if (typeof showToast === "function") {
      showToast("Add user is only available in Personal groups.", "warning");
    }
    return;
  }
  if (room && room.is_premium && !isHost) {
    alert("Only the admin can add members to a premium group.");
    return;
  }
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({
      action: "request_private_chat",
      target_public_id: targetPublicId,
      room_id: currentRoom,
      room_name: room ? (room.name || "Group Chat") : "Group Chat",
      from_name: myIdentity ? myIdentity.name : "Anonymous",
      from_avatar: myIdentity ? myIdentity.avatar : ""
    }));
    if (typeof showToast === "function") {
      showToast("Invitation sent! User will join once they accept.", "success");
    }
  }
}

function adminAddUserToRoom(targetPublicId) {
  addUserToRoom(targetPublicId);
}

function leaveCurrentRoom() {
  if (currentRoom === "main") return;

  const room = activeRooms[currentRoom];
  if (room && room.is_public) {
    if (typeof showToast === "function") {
      showToast("Leave group is only available in Personal groups.", "warning");
    }
    return;
  }
  const isDirect = currentRoom.startsWith("dm_") || Boolean(room && (room.is_direct || (room.name && (room.name.startsWith("Direct:") || room.name.startsWith("1-1:")))));
  const confirmMsg = isDirect
    ? "Are you sure you want to exit this 1-on-1 private chat?"
    : `Are you sure you want to leave "${room ? (room.name || 'this group') : 'this chat'}"? You will no longer receive messages in this group.`;
  if (!confirm(confirmMsg)) {
    return;
  }

  const leavingRoomId = currentRoom;

  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({
      action: "leave_room",
      room_id: leavingRoomId
    }));
  }

  delete activeRooms[leavingRoomId];
  if (localStorage.getItem("active_room_id") === leavingRoomId) {
    localStorage.removeItem("active_room_id");
  }
  if (activeDirectChatRoomId === leavingRoomId) {
    activeDirectChatRoomId = null;
    activeDirectChatPartner = null;
    directChatUnreadCount = 0;
    updateDirectChatTabUI();
  }
  renderRoomChips();
  switchRoom("main");
}

function createRandomGroup() {
  closeModals();
  if (!ws || ws.readyState !== WebSocket.OPEN) {
    alert("Connecting to chat server...");
    return;
  }
  ws.send(JSON.stringify({
    action: "create_group"
  }));
}

async function loadMessages(roomId = "main") {
  const stream = document.getElementById("posts-stream");

  try {
    const isPublic = (typeof PUBLIC_STREAMS !== "undefined" && Boolean(PUBLIC_STREAMS[roomId])) || roomId === "main";
    const msgLimit = isPublic ? 35 : 150;
    const collegeParam = (window.COLLEGE_CONFIG && window.COLLEGE_CONFIG.id) ? `&college=${encodeURIComponent(window.COLLEGE_CONFIG.id)}` : '';
    const res = await fetch(`/api/messages?room_id=${encodeURIComponent(roomId)}&limit=${msgLimit}&session_id=${encodeURIComponent(storedSession)}${collegeParam}`);
    if (res.status === 403) {
      if (typeof showToast === "function") showToast("Access denied: Not authorized for this private room", "error");
      if (typeof removeUserRoom === "function") removeUserRoom(roomId);
      switchRoom("main");
      return;
    }
    const data = await res.json();
    if (data.my_identity) {
      const mid = data.my_identity;
      if (!myIdentity || !myIdentity.id || myIdentity.name === "Animal" || myIdentity.name !== mid.anon_name) {
        myIdentity = {
          name: mid.anon_name,
          avatar: resolveMediaUrl(mid.avatar_url),
          id: mid.public_id,
          sci_name: mid.sci_name || "",
          is_vip: Boolean(mid.is_vip),
          is_reserved: Boolean(mid.is_reserved),
          features: mid.premium_features || []
        };
      }
    }
    isHost = window.ANONCHAT_FORCE_USER_MODE ? false : Boolean(data.is_host);
    updateMyIdentityUI();

    if (stream) {
      if (data.messages && data.messages.length > 0) {
        stream.innerHTML = "";
        allMessages = {};
        data.messages.forEach(msg => renderPost(msg, false));
        setTimeout(() => scrollToBottom(false), 50);
      } else {
        // If all messages were deleted: do not display any message to user
        allMessages = {};
        stream.innerHTML = "";
      }
    }
    try {
      localStorage.removeItem("cached_msgs_" + roomId);
    } catch (e) {}
  } catch (e) {
    console.error("Load messages error", e);
    consecutiveOfflineFailures++;
    if (typeof checkServerHealth === "function") {
      checkServerHealth().then(isUp => {
        if (!isUp && typeof showServerOfflineScreen === "function") showServerOfflineScreen();
      });
    }
  }
}

/* =========================================================
   CHAT SCROLL MANAGEMENT
   Works for desktop + mobile
   ========================================================= */

let unreadScrolledUpCount = 0;

let scrollThrottleTimer = null;
let scrollListenersAttached = false;


/* ---------------------------------------------------------
   Get the actual chat scroll container
   --------------------------------------------------------- */

function getScrollContainer() {
  return document.querySelector(".app-main-content") || null;
}


/* ---------------------------------------------------------
   Calculate how far the chat is from the REAL bottom

   Important:
   We only measure .app-main-content.
   We do NOT combine it with window/document scrolling.
   --------------------------------------------------------- */

function getScrollBottomDistance() {
  const el = getScrollContainer();

  if (!el) {
    return 0;
  }

  return Math.max(
    0,
    el.scrollHeight - el.scrollTop - el.clientHeight
  );
}


/* ---------------------------------------------------------
   Update the "scroll to bottom" button
   --------------------------------------------------------- */

function updateScrollBottomButton() {
  const wrapper = document.getElementById("scroll-down-wrapper");
  const btn = document.getElementById("btn-scroll-bottom");
  const popup = document.getElementById("scroll-new-msg-popup");
  const popupText = document.getElementById("scroll-popup-text");
  const badge = document.getElementById("scroll-bottom-count");

  if (!btn) {
    return;
  }

  const distanceFromBottom = getScrollBottomDistance();

  /*
   * Small tolerance prevents the button from appearing because
   * of a few pixels caused by fractional/mobile layout.
   *
   * 30px is intentional:
   * the user must actually be near the bottom before the
   * button disappears.
   */
  const BOTTOM_THRESHOLD = 30;

  const isScrolledUp = distanceFromBottom > BOTTOM_THRESHOLD;


  /* -------------------------------------------------------
     User is at/near the bottom
     ------------------------------------------------------- */

  if (!isScrolledUp) {
    unreadScrolledUpCount = 0;

    if (wrapper) {
      wrapper.style.display = "none";
    }

    btn.style.display = "none";
    btn.classList.remove("has-new-messages");

    if (popup) {
      popup.style.display = "none";
    }

    if (badge) {
      badge.style.display = "none";
    }

    return;
  }


  /* -------------------------------------------------------
     User is reading older messages
     ------------------------------------------------------- */

  if (wrapper) {
    wrapper.style.display = "flex";
  }

  btn.style.display = "flex";


  /* -------------------------------------------------------
     Show unread/new-message count
     ------------------------------------------------------- */

  if (unreadScrolledUpCount > 0) {

    btn.classList.add("has-new-messages");

    if (badge) {
      badge.style.display = "inline-flex";

      badge.textContent =
        unreadScrolledUpCount > 99
          ? "99+"
          : String(unreadScrolledUpCount);
    }

    if (popup) {
      popup.style.display = "inline-flex";

      if (popupText) {
        popupText.textContent =
          unreadScrolledUpCount === 1
            ? "1 new message"
            : `${unreadScrolledUpCount} new messages`;
      }
    }

  } else {

    btn.classList.remove("has-new-messages");

    if (badge) {
      badge.style.display = "none";
    }

    if (popup) {
      popup.style.display = "none";
    }
  }
}


/* ---------------------------------------------------------
   Scroll button click
   --------------------------------------------------------- */

function onScrollBottomClick() {

  unreadScrolledUpCount = 0;

  const popup = document.getElementById("scroll-new-msg-popup");

  if (popup) {
    popup.style.display = "none";
  }

  const badge = document.getElementById("scroll-bottom-count");

  if (badge) {
    badge.style.display = "none";
  }

  const btn = document.getElementById("btn-scroll-bottom");

  if (btn) {
    btn.classList.remove("has-new-messages");
  }

  scrollToBottom(true);
}


/* ---------------------------------------------------------
   Scroll to the REAL bottom of the chat
   --------------------------------------------------------- */

function scrollToBottom(smooth = true) {

  unreadScrolledUpCount = 0;

  const el = getScrollContainer();

  if (!el) {
    return;
  }


  /* -------------------------------------------------------
     Perform the actual scroll
     ------------------------------------------------------- */

  const performScroll = (behavior) => {

    /*
     * Read scrollHeight immediately before scrolling.
     * This is important because messages/images/GIFs can
     * change the height of the chat after rendering.
     */

    const targetTop = Math.max(
      0,
      el.scrollHeight - el.clientHeight
    );

    try {

      el.scrollTo({
        top: targetTop,
        behavior: behavior
      });

    } catch (error) {

      /*
       * Fallback for browsers where scrollTo(options)
       * isn't supported.
       */

      el.scrollTop = targetTop;
    }
  };


  /* -------------------------------------------------------
     First scroll
     ------------------------------------------------------- */

  performScroll(smooth ? "smooth" : "auto");


  /* -------------------------------------------------------
     Second pass after browser layout
     ------------------------------------------------------- */

  requestAnimationFrame(() => {

    /*
     * Don't restart another smooth animation here.
     * Use auto so we guarantee the final position.
     */

    performScroll("auto");
  });


  /* -------------------------------------------------------
     Third pass for dynamically-rendered content
     ------------------------------------------------------- */

  setTimeout(() => {
    performScroll("auto");
  }, 100);


  /* -------------------------------------------------------
     Final pass

     This catches:
     - images
     - GIFs
     - stickers
     - dynamically inserted messages
     - mobile layout changes
     ------------------------------------------------------- */

  setTimeout(() => {

    performScroll("auto");

    updateScrollBottomButton();

  }, 300);
}


/* ---------------------------------------------------------
   Throttled scroll handler
   --------------------------------------------------------- */

function handleChatScroll() {

  if (scrollThrottleTimer) {
    return;
  }

  scrollThrottleTimer = setTimeout(() => {

    scrollThrottleTimer = null;

    updateScrollBottomButton();

  }, 40);
}


/* ---------------------------------------------------------
   Attach scroll listeners
   --------------------------------------------------------- */

function attachScrollListeners() {

  const el = getScrollContainer();

  /*
   * Attach directly to the chat container.
   */

  if (el && !el.dataset.scrollButtonBound) {

    el.addEventListener(
      "scroll",
      handleChatScroll,
      {
        passive: true
      }
    );

    el.dataset.scrollButtonBound = "1";

    scrollListenersAttached = true;
  }


  /*
   * Do NOT use window/document scroll listeners here.
   *
   * The chat itself is the scroll container.
   */


  updateScrollBottomButton();
}


/* ---------------------------------------------------------
   Initial setup
   --------------------------------------------------------- */

if (document.readyState === "loading") {

  document.addEventListener(
    "DOMContentLoaded",
    attachScrollListeners,
    {
      once: true
    }
  );

} else {

  attachScrollListeners();

}


/* ---------------------------------------------------------
   Re-check after late DOM updates / room switching
   --------------------------------------------------------- */

setTimeout(() => {
  attachScrollListeners();
}, 0);

setTimeout(() => {
  attachScrollListeners();
}, 500);


/* ---------------------------------------------------------
   Window resize

   Important for:
   - desktop resizing
   - phone rotation
   - mobile browser UI changes
   --------------------------------------------------------- */

window.addEventListener(
  "resize",
  () => {

    /*
     * Don't automatically scroll here.
     * Only recalculate button state.
     */

    updateScrollBottomButton();

  },
  {
    passive: true
  }
);

async function syncWalletStatusFromServer() {
  // Premium / Web3 wallet features are currently disabled
  return;
  try {
    const res = await fetch("/api/wallet/active");
    const data = await res.json();
    if (data.status === "ok" && data.wallet_address && data.wallet_address.startsWith("0x")) {
      const addr = data.wallet_address.trim();
      const isNew = (!userWalletAddress || userWalletAddress.toLowerCase() !== addr.toLowerCase());
      userWalletAddress = addr;
      currentWalletAddress = addr;
      localStorage.setItem("anonchat_wallet_addr", addr);
      updateWeb3UI();
      if (typeof fetchActBalance === "function") fetchActBalance();
      if (isNew) {
        showToast(`🎉 Wallet connected: ${addr.slice(0, 6)}...${addr.slice(-4)}`, "success", 3000);
      }
    } else if (userWalletAddress) {
      if (typeof fetchActBalance === "function") fetchActBalance();
    }
  } catch (e) {}
}

async function handleMetaMaskMobileAuth() {
  document.body.innerHTML = `
    <div style="min-height: 100vh; display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 24px; text-align: center; background: #0b0f19; color: #f8fafc; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;">
      <div id="mm-auth-icon" style="font-size: 48px; margin-bottom: 16px;">🦊</div>
      <h2 id="mm-auth-title" style="font-size: 20px; font-weight: 700; margin: 0 0 8px;">Connecting MetaMask...</h2>
      <p id="mm-auth-desc" style="color: #94a3b8; font-size: 13.5px; max-width: 320px; line-height: 1.5; margin: 0 0 24px;">
        Please approve the connection prompt in MetaMask to connect your wallet to AnonChat.
      </p>
      <div id="mm-auth-actions" style="display: none;"></div>
    </div>
  `;

  const urlParams = new URLSearchParams(window.location.search);
  const returnTo = urlParams.get("return_to") || "https://afterclass.bond/";

  if (!window.ethereum) {
    const titleEl = document.getElementById("mm-auth-title");
    const descEl = document.getElementById("mm-auth-desc");
    if (titleEl) titleEl.textContent = "MetaMask Notice";
    if (descEl) descEl.textContent = "Web3 provider was not detected inside this app.";
    return;
  }

  try {
    const accounts = await window.ethereum.request({ method: "eth_requestAccounts" });
    if (!accounts || accounts.length === 0) {
      throw new Error("No accounts selected");
    }

    const account = accounts[0];

    try {
      await fetch("/api/wallet/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ wallet_address: account })
      });
    } catch (e) {}

    const sep = returnTo.includes("?") ? "&" : "?";
    const finalReturnUrl = `${returnTo}${sep}connected_wallet=${account}`;

    const iconEl = document.getElementById("mm-auth-icon");
    const titleEl = document.getElementById("mm-auth-title");
    const descEl = document.getElementById("mm-auth-desc");
    const actionsEl = document.getElementById("mm-auth-actions");

    if (iconEl) iconEl.textContent = "✅";
    if (titleEl) titleEl.textContent = "Wallet Connected!";
    if (descEl) {
      descEl.innerHTML = `
        Connected: <b style="color:#f59e0b; font-family:monospace;">${account.slice(0, 6)}...${account.slice(-4)}</b><br><br>
        Redirecting back to your web browser...
      `;
    }
    if (actionsEl) {
      actionsEl.style.display = "block";
      actionsEl.innerHTML = `
        <a href="${finalReturnUrl}" style="display: inline-block; padding: 12px 28px; background: #f59e0b; color: #000; font-weight: 700; border-radius: 8px; text-decoration: none; font-size: 14px; box-shadow: 0 4px 12px rgba(245,158,11,0.3);">
          Tap to Return to Browser
        </a>
      `;
    }

    const cleanUrl = finalReturnUrl.replace(/^https?:\/\//, "");
    if (/Android/i.test(navigator.userAgent)) {
      window.location.href = `intent://${cleanUrl}#Intent;scheme=https;end;`;
      setTimeout(() => {
        window.location.href = finalReturnUrl;
      }, 500);
    } else {
      window.location.href = finalReturnUrl;
    }
  } catch (err) {
    console.error("MetaMask mobile auth error:", err);
    const iconEl = document.getElementById("mm-auth-icon");
    const titleEl = document.getElementById("mm-auth-title");
    const descEl = document.getElementById("mm-auth-desc");
    const actionsEl = document.getElementById("mm-auth-actions");
    if (iconEl) iconEl.textContent = "⚠️";
    if (titleEl) titleEl.textContent = "Connection Not Approved";
    if (descEl) descEl.textContent = err.message || "Wallet connection was cancelled.";
    if (actionsEl) {
      actionsEl.style.display = "block";
      actionsEl.innerHTML = `
        <a href="${returnTo}" style="display: inline-block; padding: 10px 20px; background: #334155; color: #fff; border-radius: 6px; text-decoration: none; font-size: 13px;">
          Return to Browser
        </a>
      `;
    }
  }
}

async function handleMetaMaskMobilePayment() {
  const urlParams = new URLSearchParams(window.location.search);
  const featureId = parseInt(urlParams.get("feature_id") || "4", 10);
  const priceAct = parseFloat(urlParams.get("price") || "300");
  const roomId = urlParams.get("room_id") || "";
  const customName = urlParams.get("custom_name") || "";
  const featureB32 = urlParams.get("feature_b32") || "";
  const returnTo = urlParams.get("return_to") || "https://afterclass.bond/";

  const featureNames = {
    1: "Permanent Handle Lock",
    2: "10-Day Mutual Private Room",
    3: "Custom Group & 10-Day Life",
    4: "All-in-One VIP Pass"
  };
  const featureName = featureNames[featureId] || `Feature #${featureId}`;

  document.body.innerHTML = `
    <div style="min-height: 100vh; display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 24px; text-align: center; background: #0b0f19; color: #f8fafc; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;">
      <div id="mm-pay-icon" style="font-size: 48px; margin-bottom: 16px;">🦊</div>
      <h2 id="mm-pay-title" style="font-size: 20px; font-weight: 700; margin: 0 0 8px;">Processing Payment</h2>
      <div id="mm-pay-badge" style="display: inline-block; background: rgba(245,158,11,0.15); color: #f59e0b; font-size: 13px; font-weight: 700; padding: 4px 12px; border-radius: 20px; margin-bottom: 12px;">
        ${escapeHtml(featureName)} • ${priceAct} CHAT
      </div>
      <p id="mm-pay-desc" style="color: #94a3b8; font-size: 13.5px; max-width: 320px; line-height: 1.5; margin: 0 0 24px;">
        Connecting to MetaMask...
      </p>
      <div id="mm-pay-actions" style="display: none;"></div>
    </div>
  `;

  const iconEl = document.getElementById("mm-pay-icon");
  const titleEl = document.getElementById("mm-pay-title");
  const descEl = document.getElementById("mm-pay-desc");
  const actionsEl = document.getElementById("mm-pay-actions");

  const updateStatus = (icon, title, desc, showReturn = false) => {
    if (iconEl) iconEl.textContent = icon;
    if (titleEl) titleEl.textContent = title;
    if (descEl) descEl.innerHTML = desc;
    if (actionsEl) {
      if (showReturn) {
        actionsEl.style.display = "block";
        actionsEl.innerHTML = `
          <a href="${returnTo}" style="display: inline-block; padding: 10px 22px; background: #334155; color: #fff; border-radius: 8px; text-decoration: none; font-size: 13px; font-weight: 600;">
            Return to Browser
          </a>
        `;
      } else {
        actionsEl.style.display = "none";
      }
    }
  };

  // Wait for window.ethereum to be injected by MetaMask mobile (retry up to 5s)
  let retries = 0;
  while (!window.ethereum && retries < 50) {
    await new Promise(r => setTimeout(r, 100));
    retries++;
  }

  // Wait for ethers library to be ready (retry up to 5s)
  let ethersRetries = 0;
  while (typeof ethers === "undefined" && ethersRetries < 50) {
    await new Promise(r => setTimeout(r, 100));
    ethersRetries++;
  }

  if (!window.ethereum) {
    updateStatus("⚠️", "MetaMask Required", "MetaMask provider was not detected. Please open this page directly inside MetaMask mobile.", true);
    return;
  }

  try {
    updateStatus("🦊", "Connecting Wallet...", "Please approve the connection prompt in MetaMask...");
    const accounts = await window.ethereum.request({ method: "eth_requestAccounts" });
    if (!accounts || accounts.length === 0) {
      throw new Error("No accounts authorized in MetaMask.");
    }
    const account = accounts[0];
    userWalletAddress = account;
    currentWalletAddress = account;
    localStorage.setItem("anonchat_wallet_addr", account);

    updateStatus("🦊", "Checking Network...", "Switching to Sepolia Testnet...");
    const switched = await checkOrSwitchSepolia();
    if (!switched) {
      throw new Error("Please switch MetaMask to Sepolia Testnet.");
    }

    if (!web3Config) {
      await loadWeb3Config();
    }

    const tokenAddress = web3Config?.token_contract_address;
    const premiumAddress = web3Config?.premium_contract_address;
    const tokenSymbol = web3Config?.token_symbol || "CHAT";

    let featureHash = featureB32 || web3Config?.features?.[featureId]?.feature_b32;
    if (!featureHash) {
      if (featureId === 1) featureHash = "0x28cdb5235a56a8bf564fc3e2e75837aa8dc58262af69ea44af6717d99f425583";
      else if (featureId === 2) featureHash = "0xd41d8ab0c933346e4744f4221fbd92faaa76b247d3ca24898b5ebe8a7c345711";
      else if (featureId === 3) featureHash = "0xec3ad95da3e019ed2cdbac13815a3c025e356332a61c5b764f3dc4b0510ded51";
      else if (featureId === 4) featureHash = "0x7e2ef4d1f7ae353fe676b00a789db8ec399e48354a32c643ae459f2c31c87b1c";
      else featureHash = "0xec3ad95da3e019ed2cdbac13815a3c025e356332a61c5b764f3dc4b0510ded51";
    }

    if (!tokenAddress || !premiumAddress || typeof ethers === "undefined") {
      throw new Error("Web3 configuration or Ethereum library still loading. Please tap Retry.");
    }

    const localErc20Abi = (typeof ERC20_ABI !== "undefined") ? ERC20_ABI : [
      "function balanceOf(address owner) view returns (uint256)",
      "function allowance(address owner, address spender) view returns (uint256)",
      "function approve(address spender, uint256 amount) returns (bool)",
      "function nonces(address owner) view returns (uint256)"
    ];
    const localStoreAbi = (typeof PREMIUM_STORE_ABI !== "undefined") ? PREMIUM_STORE_ABI : [
      "function buy(bytes32 featureId)",
      "function buyWithPermit(bytes32 featureId, uint256 value, uint256 deadline, uint8 v, bytes32 r, bytes32 s)"
    ];

    const provider = new ethers.BrowserProvider(window.ethereum);
    const signer = await provider.getSigner();
    const tokenContract = new ethers.Contract(tokenAddress, localErc20Abi, signer);
    const premiumContract = new ethers.Contract(premiumAddress, localStoreAbi, signer);
    const priceWei = ethers.parseUnits(priceAct.toString(), 18);

    updateStatus("🦊", "Checking Balance...", `Verifying ${tokenSymbol} balance...`);
    const balance = await tokenContract.balanceOf(account);
    if (balance < priceWei) {
      const formattedBal = ethers.formatUnits(balance, 18);
      throw new Error(`Insufficient ${tokenSymbol} balance. You have ${parseFloat(formattedBal).toFixed(1)} ${tokenSymbol}, but need ${priceAct} ${tokenSymbol}.`);
    }

    updateStatus("🦊", "Confirm in MetaMask", `Please confirm the payment prompt in MetaMask for <b>${priceAct} ${tokenSymbol}</b>...`);

    let txHash = "";
    let bought = false;

    try {
      const network = await provider.getNetwork();
      const chainId = network.chainId;
      const nonce = await tokenContract.nonces(account);
      const deadline = Math.floor(Date.now() / 1000) + 3600;

      const domain = {
        name: web3Config?.token_name || "ChatCoin",
        version: "1",
        chainId: chainId,
        verifyingContract: tokenAddress
      };

      const types = {
        Permit: [
          { name: "owner", type: "address" },
          { name: "spender", type: "address" },
          { name: "value", type: "uint256" },
          { name: "nonce", type: "uint256" },
          { name: "deadline", type: "uint256" }
        ]
      };

      const message = {
        owner: account,
        spender: premiumAddress,
        value: priceWei,
        nonce: nonce,
        deadline: deadline
      };

      const signature = await signer.signTypedData(domain, types, message);
      const sig = ethers.Signature.from(signature);

      updateStatus("🦊", "Submitting Payment...", "Submitting purchase transaction to Sepolia...");
      const buyTx = await premiumContract.buyWithPermit(
        featureHash,
        priceWei,
        deadline,
        sig.v,
        sig.r,
        sig.s
      );
      const receipt = await buyTx.wait();
      txHash = receipt.hash || buyTx.hash;
      bought = true;
    } catch (permitErr) {
      if (permitErr.code === "ACTION_REJECTED" || permitErr.code === 4001) {
        throw permitErr;
      }
      console.warn("Permit flow failed, falling back to approve + buy", permitErr);
    }

    if (!bought) {
      const allowance = await tokenContract.allowance(account, premiumAddress);
      if (allowance < priceWei) {
        updateStatus("🦊", "Step 1/2: Approve Token", `Please approve ${tokenSymbol} spending in MetaMask...`);
        const approveTx = await tokenContract.approve(premiumAddress, priceWei);
        await approveTx.wait();
      }
      updateStatus("🦊", "Step 2/2: Confirm Purchase", "Confirming feature purchase transaction in MetaMask...");
      const buyTx = await premiumContract.buy(featureHash);
      const receipt = await buyTx.wait();
      txHash = receipt.hash || buyTx.hash;
    }

    updateStatus("⏳", "Verifying Payment...", "Verifying transaction on Sepolia testnet...");

    const payload = {
      tx_hash: txHash,
      wallet_address: account,
      feature_id: featureId,
      room_id: roomId,
      custom_name: customName,
      anon_name: myIdentity?.name || "",
      anon_avatar: myIdentity?.avatar || "",
      public_id: myIdentity?.id || "",
      animal_name: myIdentity?.name?.split(" #")[0] || ""
    };

    const res = await fetch("/api/premium/verify_purchase", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    const data = await res.json();

    if (data.status === "ok") {
      const sep = returnTo.includes("?") ? "&" : "?";
      const finalReturnUrl = `${returnTo}${sep}premium_activated=1&feature=${encodeURIComponent(featureId)}`;

      updateStatus(
        "👑",
        "Payment Successful!",
        `<b>${escapeHtml(featureName)}</b> is now activated.<br><br>Returning to your browser...`
      );

      if (actionsEl) {
        actionsEl.style.display = "block";
        actionsEl.innerHTML = `
          <a href="${finalReturnUrl}" style="display: inline-block; padding: 12px 28px; background: #f59e0b; color: #000; font-weight: 700; border-radius: 8px; text-decoration: none; font-size: 14px; box-shadow: 0 4px 12px rgba(245,158,11,0.3);">
            Tap to Return to Browser
          </a>
        `;
      }

      const cleanReturn = finalReturnUrl.replace(/^https?:\/\//, "");
      if (/Android/i.test(navigator.userAgent)) {
        window.location.href = `intent://${cleanReturn}#Intent;scheme=https;end;`;
        setTimeout(() => {
          window.location.href = finalReturnUrl;
        }, 600);
      } else {
        setTimeout(() => {
          window.location.href = finalReturnUrl;
        }, 600);
      }
    } else {
      throw new Error(data.message || "Purchase verification failed on server.");
    }
  } catch (err) {
    console.error("MetaMask mobile payment error:", err);
    const isRejected = err.code === "ACTION_REJECTED" || err.code === 4001;
    updateStatus(
      isRejected ? "⚠️" : "❌",
      isRejected ? "Payment Cancelled" : "Payment Failed",
      err.message || "The payment could not be completed.",
      true
    );
  }
}

function initApp() {
  if (window._appInitialized) return;
  window._appInitialized = true;

  // Patch static HTML avatar elements to use the backend-prefixed fallback URL
  document.querySelectorAll("img[onerror*=\"/static/animals\"], img[onerror*=\"/api/animal\"]").forEach(img => {
    img.onerror = function() { this.onerror = null; this.src = FALLBACK_AVATAR_URL; };
  });
  // Ensure static img elements that start with /static/ are prefixed with BACKEND_BASE
  if (BACKEND_BASE) {
    document.querySelectorAll("img[src^='/static/']").forEach(img => {
      img.src = BACKEND_BASE + img.getAttribute("src");
    });
  }

  const urlParams = new URLSearchParams(window.location.search);

  // Check if opened inside MetaMask for 1-click payment
  if (urlParams.get("mm_pay") === "1" || urlParams.get("action") === "mm_pay") {
    setTimeout(handleMetaMaskMobilePayment, 0);
    return;
  }

  // Check if opened inside MetaMask for 1-click mobile authorization
  if (urlParams.get("mm_auth") === "1" || urlParams.get("action") === "mm_connect") {
    handleMetaMaskMobileAuth();
    return;
  }

  // Check if returning from successful MetaMask payment
  if (urlParams.get("premium_activated") === "1") {
    try {
      const cleanUrl = window.location.pathname + window.location.hash;
      window.history.replaceState({}, document.title, cleanUrl);
    } catch (e) {}
    setTimeout(() => {
      isIpPremium = true;
      if (myIdentity) {
        myIdentity.is_vip = true;
        myIdentity.is_reserved = true;
        updateMyIdentityUI();
      }
      if (typeof updateWeb3UI === "function") updateWeb3UI();
      if (typeof fetchActBalance === "function") fetchActBalance();
      showToast("👑 Premium feature activated! Your perks are now live.", "success", 5000);
    }, 400);
  }

  // Check if returning from MetaMask authorization to the normal browser
  const connectedFromUrl = urlParams.get("connected_wallet");
  if (connectedFromUrl && connectedFromUrl.startsWith("0x") && connectedFromUrl.length === 42) {
    userWalletAddress = connectedFromUrl.trim();
    currentWalletAddress = userWalletAddress;
    localStorage.setItem("anonchat_wallet_addr", userWalletAddress);
    try {
      const cleanUrl = window.location.pathname + window.location.hash;
      window.history.replaceState({}, document.title, cleanUrl);
    } catch (e) {}
    setTimeout(() => {
      updateWeb3UI();
      fetchActBalance();
      showToast(`🎉 MetaMask connected: ${userWalletAddress.slice(0, 6)}...${userWalletAddress.slice(-4)}`, "success", 4000);
    }, 200);
  }

  // 3. Listen for window focus/visibility to automatically detect background wallet connection
  function getAdaptiveInterval(type) {
    const isWsOpen = ws && ws.readyState === WebSocket.OPEN;
    if (type === "online_users") {
      return isWsOpen ? 25000 : 8000;
    }
    if (type === "rooms") {
      return isWsOpen ? 20000 : 10000;
    }
    if (type === "broadcast") {
      return isWsOpen ? 60000 : 25000;
    }
    return 15000;
  }

  window.startAdaptivePollers = function() {
    if (window._onlineUsersInterval) clearInterval(window._onlineUsersInterval);
    if (window._roomsListInterval) clearInterval(window._roomsListInterval);
    if (window._broadcastPollInterval) clearInterval(window._broadcastPollInterval);

    if (document.hidden) return;

    window._onlineUsersInterval = setInterval(() => {
      if (!document.hidden) fetchOnlineUsersList();
    }, getAdaptiveInterval("online_users"));

    window._roomsListInterval = setInterval(() => {
      if (!document.hidden) loadRooms();
    }, getAdaptiveInterval("rooms"));

    window._broadcastPollInterval = setInterval(() => {
      if (!document.hidden) checkActiveSystemBroadcast();
    }, getAdaptiveInterval("broadcast"));
  };

  window.stopAdaptivePollers = function() {
    if (window._onlineUsersInterval) {
      clearInterval(window._onlineUsersInterval);
      window._onlineUsersInterval = null;
    }
    if (window._roomsListInterval) {
      clearInterval(window._roomsListInterval);
      window._roomsListInterval = null;
    }
    if (window._broadcastPollInterval) {
      clearInterval(window._broadcastPollInterval);
      window._broadcastPollInterval = null;
    }
  };

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      window.stopAdaptivePollers();
    } else {
      if (ws && ws.readyState !== WebSocket.OPEN && ws.readyState !== WebSocket.CONNECTING) {
        initWebSocket();
      }
      fetchOnlineUsersList();
      loadRooms();
      checkActiveSystemBroadcast();
      syncWalletStatusFromServer();
      window.startAdaptivePollers();
    }
  });
  window.addEventListener("focus", () => {
    syncWalletStatusFromServer();
  });

  const hasCustomTheme = localStorage.getItem("user_theme_custom") === "true";
  const savedTheme = hasCustomTheme ? (localStorage.getItem("user_theme") || "architect-cement") : "architect-cement";
  applyThemeGlobally(savedTheme, false);

  updateMyIdentityUI();
  renderOnlineUsersList();

  if (userWalletAddress) {
    updateWeb3UI();
    fetchActBalance();
  }
  syncWalletStatusFromServer();

  let savedRoom = localStorage.getItem("active_room_id") || "main";
  switchRoom(savedRoom);
  loadRooms();
  initWebSocket();
  fetchOnlineUsersList();

  setTimeout(() => {
    loadWeb3Config().then(() => {
      if (userWalletAddress) fetchActBalance();
    });
    checkActiveSystemBroadcast();
  }, 150);

  window.startAdaptivePollers();

  const textarea = document.getElementById("chat-textarea");
  if (textarea) {
    textarea.placeholder = "";
    textarea.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        sendMessage();
      } else if (e.key === "Escape") {
        cancelReply();
        closeStickersTray();
      }
    });

    textarea.addEventListener("input", () => {
      autoResizeTextarea(textarea, 44, 120);

      const currentVal = textarea.value;
      const mediaUrl = extractMediaUrlFromText(currentVal);
      if (mediaUrl) {
        textarea.value = currentVal.replace(mediaUrl, "").trim();
        autoResizeTextarea(textarea, 44, 120);
        attachMediaUrl(mediaUrl);
      }
    });

    textarea.addEventListener("beforeinput", (e) => {
      let text = e.data;
      if (!text && e.dataTransfer) {
        try { text = e.dataTransfer.getData("text/plain"); } catch (err) {}
      }
      if (text) {
        const mediaUrl = extractMediaUrlFromText(text.trim());
        if (mediaUrl) {
          e.preventDefault();
          attachMediaUrl(mediaUrl);
        }
      }
    });

    textarea.addEventListener("paste", handlePasteEvent);
  }

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      closeHamburgerMenu();
      closeStickersTray();
      const broadcastModal = document.getElementById("modal-broadcast-popup");
      if (broadcastModal && broadcastModal.style.display === "flex") {
        closeBroadcastModal();
        return;
      }
      const inviteModal = document.getElementById("modal-invite");
      if (inviteModal && inviteModal.style.display === "flex") {
        respondPrivateChat(false);
        return;
      }
      let anyModalClosed = false;
      document.querySelectorAll(".modal-overlay").forEach(m => {
        if (m.style.display === "flex") {
          m.style.display = "none";
          anyModalClosed = true;
        }
      });
      if (anyModalClosed) return;

      if (replyingTo) {
        cancelReply();
      }
    }
  });

  const fileInput = document.getElementById("file-input");
  if (fileInput) {
    fileInput.addEventListener("change", (e) => {
      if (e.target.files.length > 0) handleImageUpload(e.target.files[0]);
    });
  }

  function handlePasteEvent(e) {
    const cd = e.clipboardData || (e.originalEvent && e.originalEvent.clipboardData);
    if (!cd) return;

    if (cd.items && cd.items.length > 0) {
      for (let i = 0; i < cd.items.length; i++) {
        const item = cd.items[i];
        if (item.kind === 'file' && item.type && item.type.startsWith('image/')) {
          const file = item.getAsFile();
          if (file) {
            e.preventDefault();
            e.stopPropagation();
            handleImageUpload(file);
            return;
          }
        }
      }
    }

    if (cd.files && cd.files.length > 0) {
      for (let i = 0; i < cd.files.length; i++) {
        const file = cd.files[i];
        if (file.type && file.type.startsWith('image/')) {
          e.preventDefault();
          e.stopPropagation();
          handleImageUpload(file);
          return;
        }
      }
    }

    let text = "";
    try { text = cd.getData('text/plain'); } catch (err) {}
    if (text) {
      const mediaUrl = extractMediaUrlFromText(text.trim());
      if (mediaUrl) {
        e.preventDefault();
        e.stopPropagation();
        attachMediaUrl(mediaUrl);
        return;
      }
    }
  }

  window.addEventListener("paste", handlePasteEvent);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initApp);
} else {
  initApp();
}

async function attachMediaUrl(url) {
  if (!url) return;
  const raw = url.trim();
  const chip = document.getElementById("preview-chip");
  const thumbImg = document.getElementById("preview-thumb-img");
  const filenameEl = document.getElementById("preview-filename");

  const lower = raw.toLowerCase();
  const isSticker = lower.includes("sticker") || lower.endsWith(".svg");
  const isGif = lower.includes(".gif") || lower.includes("tenor.com") || lower.includes("giphy.com");
  const mediaType = isSticker ? "Sticker" : (isGif ? "GIF" : "Image");

  if (chip && thumbImg && filenameEl) {
    thumbImg.src = raw;
    filenameEl.innerText = `${mediaType} attached`;
    chip.style.display = "inline-flex";
  }

  pendingImage = {
    path: raw,
    thumb: raw,
    name: mediaType,
    size: 0,
    dims: isSticker ? "120x120" : "240x240"
  };

  if (raw.includes("tenor.com/view/") || raw.includes("giphy.com/gifs/")) {
    try {
      const res = await fetch("/api/resolve_media", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: raw })
      });
      if (res.ok) {
        const data = await res.json();
        if (data.status === "ok" && data.resolved) {
          pendingImage.path = data.resolved;
          pendingImage.thumb = data.resolved;
          if (thumbImg) thumbImg.src = data.resolved;
        }
      }
    } catch (e) {
      console.warn("Could not resolve media url:", e);
    }
  }
}

function escapeHtml(text) {
  if (!text) return '';
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

async function openShareModal() {
  const modal = document.getElementById("modal-share");
  if (!modal) return;
  modal.style.display = "flex";

  try {
    const res = await fetch("/api/share_info");
    if (res.ok) {
      const data = await res.json();
      const pubInput = document.getElementById("share-public-url-input");
      const lanInput = document.getElementById("share-lan-url-input");
      const qrImg = document.getElementById("share-qr-img");
      const badge = document.getElementById("share-badge-status");

      if (data.public_url) {
        if (pubInput) pubInput.value = data.public_url;
        if (badge) {
          badge.textContent = "Active 24/7";
          badge.style.background = "var(--bg-hover)";
          badge.style.color = "var(--text-main)";
        }
      } else {
        if (pubInput) pubInput.value = window.location.origin;
        if (badge) {
          badge.textContent = "Local Host";
          badge.style.background = "var(--bg-hover)";
          badge.style.color = "var(--text-main)";
        }
      }

      if (qrImg) {
        const activeTarget = data.public_url || "https://afterclass.bond";
        qrImg.src = resolveMediaUrl(`/api/qrcode?custom_url=${encodeURIComponent(activeTarget)}&t=${Date.now()}`);
      }
    }
  } catch (e) {
    console.error("Could not fetch share info", e);
  }
}

function copyShareUrl(inputId) {
  const input = document.getElementById(inputId);
  if (!input || !input.value) return;
  navigator.clipboard.writeText(input.value).then(() => {
    showToast("Link copied to clipboard! Send it to anyone.");
  }).catch(() => {
    input.select();
    document.execCommand("copy");
    showToast("Link copied to clipboard!");
  });
}

function downloadQrCode() {
  const qrImg = document.getElementById("share-qr-img");
  if (!qrImg) return;
  const a = document.createElement("a");
  a.href = qrImg.src;
  a.download = "anonchat-qr.png";
  a.target = "_blank";
  a.click();
}

async function nativeShareLink() {
  const pubInput = document.getElementById("share-public-url-input");
  const shareUrl = (pubInput && pubInput.value) ? pubInput.value : window.location.origin;
  if (navigator.share) {
    try {
      await navigator.share({
        title: "/anon/ Anonymous Chat",
        text: "Join me on /anon/ - 100% anonymous real-time chat with no signup!",
        url: shareUrl
      });
    } catch (err) {
      if (err.name !== "AbortError") {
        copyShareUrl("share-public-url-input");
      }
    }
  } else {
    copyShareUrl("share-public-url-input");
  }
}

function toggleThemeMenu(e) {
  if (e) {
    e.stopPropagation();
  }
  closeHamburgerMenu();
  const dropdown = document.getElementById("theme-dropdown");
  const btn = document.getElementById("btn-theme-toggle");
  if (!dropdown) return;
  const isHidden = (dropdown.style.display === "none" || !dropdown.classList.contains("open"));
  if (isHidden) {
    dropdown.style.display = "block";
    dropdown.classList.add("open");
    if (btn) btn.classList.add("active");
  } else {
    dropdown.style.display = "none";
    dropdown.classList.remove("open");
    if (btn) btn.classList.remove("active");
  }
}

function closeThemeMenu() {
  const dropdown = document.getElementById("theme-dropdown");
  const btn = document.getElementById("btn-theme-toggle");
  if (dropdown) {
    dropdown.style.display = "none";
    dropdown.classList.remove("open");
  }
  if (btn) btn.classList.remove("active");
}

function toggleHamburgerMenu(e) {
  if (e) {
    e.stopPropagation();
  }
  closeThemeMenu();
  const dropdown = document.getElementById("hamburger-dropdown");
  const btn = document.getElementById("btn-hamburger");
  if (!dropdown) return;
  const isHidden = (dropdown.style.display === "none" || !dropdown.classList.contains("open"));
  if (isHidden) {
    dropdown.style.display = "block";
    dropdown.classList.add("open");
    if (btn) btn.classList.add("active");
  } else {
    dropdown.style.display = "none";
    dropdown.classList.remove("open");
    if (btn) btn.classList.remove("active");
  }
}

function closeHamburgerMenu() {
  const dropdown = document.getElementById("hamburger-dropdown");
  const btn = document.getElementById("btn-hamburger");
  if (dropdown) {
    dropdown.style.display = "none";
    dropdown.classList.remove("open");
  }
  if (btn) btn.classList.remove("active");
}

function toggleMenuSection(sectionId, e) {
  if (e) {
    if (typeof e.preventDefault === "function") e.preventDefault();
    if (typeof e.stopPropagation === "function") e.stopPropagation();
  }
  const content = document.getElementById(sectionId);
  const header = document.getElementById("header-" + sectionId);
  const chevron = document.getElementById("chevron-" + sectionId);
  if (!content) return;

  const isHidden = (content.style.display === "none" || content.classList.contains("collapsed"));
  if (isHidden) {
    content.style.display = "flex";
    content.classList.remove("collapsed");
    if (header) {
      header.classList.remove("collapsed");
      header.setAttribute("aria-expanded", "true");
    }
    if (chevron) {
      chevron.style.transform = "rotate(0deg)";
    }
  } else {
    content.style.display = "none";
    content.classList.add("collapsed");
    if (header) {
      header.classList.add("collapsed");
      header.setAttribute("aria-expanded", "false");
    }
    if (chevron) {
      chevron.style.transform = "rotate(-90deg)";
    }
  }
}

function togglePostHostMenu(e, postNum) {
  if (e) {
    if (typeof e.preventDefault === "function") e.preventDefault();
    if (typeof e.stopPropagation === "function") e.stopPropagation();
  }
  const targetMenu = document.getElementById("host-menu-" + postNum);
  if (!targetMenu) return;
  const isShown = targetMenu.style.display === "flex" || targetMenu.style.display === "block";
  document.querySelectorAll(".host-menu-popover").forEach(m => {
    m.style.display = "none";
  });
  if (!isShown) {
    targetMenu.style.display = "flex";
  }
}

document.addEventListener("click", (e) => {
  const wrapper = document.getElementById("hamburger-menu-wrapper");
  if (wrapper && !wrapper.contains(e.target)) {
    closeHamburgerMenu();
  }
  const themeWrapper = document.getElementById("theme-menu-wrapper");
  if (themeWrapper && !themeWrapper.contains(e.target)) {
    closeThemeMenu();
  }
  if (!e.target.closest(".host-menu-dropdown-wrapper")) {
    document.querySelectorAll(".host-menu-popover").forEach(m => {
      m.style.display = "none";
    });
  }
});

const FEEDBACK_RATING_LABELS = {
  1: "1 / 5 · Needs Work",
  2: "2 / 5 · Fair",
  3: "3 / 5 · Good",
  4: "4 / 5 · Very Good",
  5: "5 / 5 · Excellent"
};

function openFeedbackModal() {
  const modal = document.getElementById("modal-feedback");
  if (modal) {
    modal.style.display = "flex";
    setFeedbackRating(5);
    const msg = document.getElementById("feedback-message");
    if (msg) msg.focus();
  }
}

function setFeedbackRating(stars) {
  const valInput = document.getElementById("feedback-rating-val");
  const label = document.getElementById("feedback-rating-label");
  if (valInput) valInput.value = stars;
  if (label) label.textContent = FEEDBACK_RATING_LABELS[stars] || `${stars} / 5 Stars`;

  const starBtns = document.querySelectorAll("#feedback-star-rating .star-btn");
  starBtns.forEach(btn => {
    btn.classList.remove("preview-active");
    const r = parseInt(btn.getAttribute("data-rating"), 10);
    if (r <= stars) {
      btn.classList.add("active");
    } else {
      btn.classList.remove("active");
    }
  });
}

function previewFeedbackRating(stars) {
  const label = document.getElementById("feedback-rating-label");
  if (label) label.textContent = FEEDBACK_RATING_LABELS[stars] || `${stars} / 5 Stars`;

  const starBtns = document.querySelectorAll("#feedback-star-rating .star-btn");
  starBtns.forEach(btn => {
    const r = parseInt(btn.getAttribute("data-rating"), 10);
    if (r <= stars) {
      btn.classList.add("preview-active");
    } else {
      btn.classList.remove("preview-active");
    }
  });
}

function resetFeedbackRatingPreview() {
  const valInput = document.getElementById("feedback-rating-val");
  const currentVal = valInput ? parseInt(valInput.value, 10) || 5 : 5;
  setFeedbackRating(currentVal);
}

async function submitAnonymousFeedback(e) {
  if (e && e.preventDefault) e.preventDefault();
  const catEl = document.getElementById("feedback-category");
  const ratingEl = document.getElementById("feedback-rating-val");
  const msgEl = document.getElementById("feedback-message");
  const submitBtn = document.getElementById("btn-submit-feedback");

  if (!msgEl || !msgEl.value.trim()) {
    showToast("Please write a message for your feedback.", "error");
    return;
  }

  const category = catEl ? catEl.value : "General Feedback";
  const rating = ratingEl ? parseInt(ratingEl.value, 10) : 5;
  const message = msgEl.value.trim();

  if (submitBtn) submitBtn.disabled = true;

  try {
    const res = await fetch("/api/feedback", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ category, rating, message })
    });

    const data = await res.json();
    if (res.ok && data.status === "ok") {
      showToast("Thank you! Anonymous feedback submitted successfully.", "info");
      msgEl.value = "";
      setFeedbackRating(5);
      closeModals();
    } else {
      showToast(data.detail || "Failed to submit feedback", "error");
    }
  } catch (err) {
    showToast("Error submitting feedback: " + err.message, "error");
  } finally {
    if (submitBtn) submitBtn.disabled = false;
  }
}

async function loadHostFeedbacks() {
  const tbody = document.getElementById("host-feedbacks-tbody");
  const countEl = document.getElementById("host-feedback-count");
  if (!tbody) return;

  tbody.innerHTML = '<tr><td colspan="5" style="text-align:center; padding:15px;">Loading feedbacks...</td></tr>';

  try {
    const res = await fetch("/api/host/feedbacks");
    const data = await res.json();
    const feedbacks = data.feedbacks || [];
    if (countEl) countEl.textContent = feedbacks.length;

    if (feedbacks.length === 0) {
      tbody.innerHTML = '<tr><td colspan="5" style="text-align:center; padding:15px; color:var(--text-date);">No feedbacks received yet.</td></tr>';
      return;
    }

    let html = '';
    feedbacks.forEach(f => {
      const stars = "★".repeat(f.rating || 5) + "☆".repeat(5 - (f.rating || 5));
      html += `
        <tr>
          <td style="white-space:nowrap; font-size:11px; color:var(--text-date);">${escapeHtml(f.created_at || '')}</td>
          <td><span class="feedback-cat-tag">${escapeHtml(f.category || 'General')}</span></td>
          <td style="color:var(--text-main); white-space:nowrap;">${stars}</td>
          <td style="max-width:320px; word-break:break-word; font-size:12.5px;">${escapeHtml(f.message || '')}</td>
          <td>
            <button class="btn-top" style="color:var(--text-muted); font-size:11px; padding:2px 8px;" onclick="deleteHostFeedback(${f.id})" title="Delete this feedback">
              ${renderIcon('trash', 'ui-icon-xs')} Delete
            </button>
          </td>
        </tr>
      `;
    });
    tbody.innerHTML = html;
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="5" style="text-align:center; padding:15px; color:var(--text-muted);">Failed to load feedbacks: ${escapeHtml(err.message)}</td></tr>`;
  }
}

async function deleteHostFeedback(id) {
  if (!confirm(`Delete feedback #${id}?`)) return;
  try {
    const res = await fetch(`/api/host/feedbacks/delete/${id}`, { method: "POST" });
    if (res.ok) {
      showToast("Feedback deleted", "info");
      loadHostFeedbacks();
    }
  } catch (err) {
    showToast("Failed to delete feedback", "error");
  }
}

async function hostDeletePost(postNum) {
  if (!confirm(`Permanently delete post #${postNum}?`)) return;
  try {
    const res = await fetch(`/api/host/delete/${postNum}`, { method: "POST" });
    if (res.ok) {
      showToast(`Post #${postNum} deleted!`, "info");
    } else {
      showToast(`Failed to delete post #${postNum}`, "error");
    }
  } catch (err) {
    showToast("Error deleting post: " + err.message, "error");
  }
}

async function hostBanUserByTag(userOrPost, isPostNum = false) {
  const label = isPostNum ? `author of post #${userOrPost}` : `user #${userOrPost}`;
  if (!confirm(`Ban ${label} and terminate their connection?`)) return;

  try {
    const body = isPostNum ? { post_num: parseInt(userOrPost, 10), banned: true } : { user_id: userOrPost, banned: true };
    const res = await fetch("/api/host/ban_by_user", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    });
    const data = await res.json();
    if (res.ok && data.status === "ok") {
      showToast(`Banned IP ${data.ip} successfully!`, "info");
    } else {
      showToast(data.detail || "Failed to ban user", "error");
    }
  } catch (err) {
    showToast("Error banning user: " + err.message, "error");
  }
}

let activeEmojiCategory = "all";
let stickerSearchQuery = "";

const EMOJI_DATABASE = [

  { e: "🔥", cat: "popular", kw: "fire flame hot lit hype" },
  { e: "😂", cat: "popular", kw: "laugh cry tears joy funny lol" },
  { e: "💀", cat: "popular", kw: "skull dead ded dying funny" },
  { e: "❤️", cat: "popular", kw: "heart love red" },
  { e: "👍", cat: "popular", kw: "thumbs up yes ok agree" },
  { e: "😍", cat: "popular", kw: "heart eyes love crush" },
  { e: "😭", cat: "popular", kw: "sob cry tears sad weeping" },
  { e: "🚀", cat: "popular", kw: "rocket moon blast hype fast" },
  { e: "✨", cat: "popular", kw: "sparkles sparkle shine magic" },
  { e: "💯", cat: "popular", kw: "100 hundred perfect score real facts" },
  { e: "🥺", cat: "popular", kw: "pleading please puppy eyes cute" },
  { e: "🤣", cat: "popular", kw: "rofl rolling laughing funny" },
  { e: "😎", cat: "popular", kw: "cool shades glasses swag" },
  { e: "🤡", cat: "popular", kw: "clown fool silly joker" },
  { e: "💩", cat: "popular", kw: "poop crap shit funny" },
  { e: "🤝", cat: "popular", kw: "handshake deal agree partner" },
  { e: "🎉", cat: "popular", kw: "tada party celebrate congrats" },
  { e: "👀", cat: "popular", kw: "eyes look see watching sus" },
  { e: "🫡", cat: "popular", kw: "salute respect sir yes" },
  { e: "🫠", cat: "popular", kw: "melting face heat awkward" },
  { e: "🗿", cat: "popular", kw: "moai stone gigachad based chad" },
  { e: "👏", cat: "popular", kw: "clap applause bravo good job" },
  { e: "⚡", cat: "popular", kw: "lightning zap instant flash electricity" },

  { e: "😀", cat: "smileys", kw: "grinning face happy smile" },
  { e: "😃", cat: "smileys", kw: "smiley face happy mouth" },
  { e: "😄", cat: "smileys", kw: "smile eyes happy joy" },
  { e: "😁", cat: "smileys", kw: "beam grin teeth happy" },
  { e: "😆", cat: "smileys", kw: "laugh closed eyes funny" },
  { e: "😅", cat: "smileys", kw: "sweat grin whew relief" },
  { e: "🙂", cat: "smileys", kw: "slightly smiling calm fine" },
  { e: "🙃", cat: "smileys", kw: "upside down silly sarcasm" },
  { e: "😉", cat: "smileys", kw: "wink winking flirt playful" },
  { e: "😊", cat: "smileys", kw: "blush sweet warm proud" },
  { e: "😇", cat: "smileys", kw: "halo angel innocent pure" },
  { e: "🥰", cat: "smileys", kw: "hearts in love adored" },
  { e: "🤩", cat: "smileys", kw: "star struck excited amazed" },
  { e: "😘", cat: "smileys", kw: "blow kiss love romantic" },
  { e: "😗", cat: "smileys", kw: "kissing whistle smooth" },
  { e: "😋", cat: "smileys", kw: "yum delicious tongue food" },
  { e: "😛", cat: "smileys", kw: "tongue out silly cheeky" },
  { e: "😜", cat: "smileys", kw: "wink tongue crazy playful" },
  { e: "🤪", cat: "smileys", kw: "zany wild goof crazy" },
  { e: "😝", cat: "smileys", kw: "squint tongue funny teasing" },
  { e: "🤑", cat: "smileys", kw: "money rich cash dollars" },
  { e: "🤗", cat: "smileys", kw: "hugging open hands warm" },
  { e: "🤭", cat: "smileys", kw: "giggle hand over mouth oops" },
  { e: "🤫", cat: "smileys", kw: "shh quiet secret silence" },
  { e: "🤔", cat: "smileys", kw: "thinking hmm ponder wonder" },
  { e: "🤐", cat: "smileys", kw: "zipper mouth shut secret" },
  { e: "🤨", cat: "smileys", kw: "eyebrow raised doubt skeptic" },
  { e: "😐", cat: "smileys", kw: "neutral straight face okay" },
  { e: "😑", cat: "smileys", kw: "expressionless done annoyed" },
  { e: "😶", cat: "smileys", kw: "no mouth speech quiet" },
  { e: "😏", cat: "smileys", kw: "smirk sly smug cheeky" },
  { e: "😒", cat: "smileys", kw: "unamused side eye bored" },
  { e: "🙄", cat: "smileys", kw: "eye roll whatever ugh" },
  { e: "😬", cat: "smileys", kw: "grimace yikes awkward teeth" },
  { e: "🤥", cat: "smileys", kw: "lying pinocchio long nose" },
  { e: "😌", cat: "smileys", kw: "relieved peaceful chill calm" },
  { e: "😔", cat: "smileys", kw: "pensive sad down sigh" },
  { e: "😪", cat: "smileys", kw: "sleepy tear tired droop" },
  { e: "🤤", cat: "smileys", kw: "drooling craving yummy" },
  { e: "😴", cat: "smileys", kw: "sleeping zzz asleep bed" },
  { e: "😷", cat: "smileys", kw: "mask medical sick" },
  { e: "🤒", cat: "smileys", kw: "thermometer fever ill sick" },
  { e: "🤕", cat: "smileys", kw: "bandage hurt injury head" },
  { e: "🤢", cat: "smileys", kw: "nauseated sick green ew" },
  { e: "🤮", cat: "smileys", kw: "vomit puking sick barf" },
  { e: "🤧", cat: "smileys", kw: "sneeze tissue cold flu" },
  { e: "🥵", cat: "smileys", kw: "hot sweating red heat" },
  { e: "🥶", cat: "smileys", kw: "cold freezing blue frost" },
  { e: "🥴", cat: "smileys", kw: "woozy drunk dizzy faded" },
  { e: "😵", cat: "smileys", kw: "dizzy spiral faint stunned" },
  { e: "🤯", cat: "smileys", kw: "exploding head mind blown" },
  { e: "🤠", cat: "smileys", kw: "cowboy hat western sheriff" },
  { e: "🥳", cat: "smileys", kw: "partying horn hat celebrate" },
  { e: "🤓", cat: "smileys", kw: "nerd geek glasses smart" },
  { e: "🧐", cat: "smileys", kw: "monocle classy inspect hmmm" },
  { e: "😕", cat: "smileys", kw: "confused puzzled what huh" },
  { e: "😟", cat: "smileys", kw: "worried concerned nervous" },
  { e: "🙁", cat: "smileys", kw: "frown unhappy slight sad" },
  { e: "😮", cat: "smileys", kw: "open mouth gasp surprised" },
  { e: "😲", cat: "smileys", kw: "astonished shocked wow" },
  { e: "😳", cat: "smileys", kw: "flushed embarrassed shocked" },
  { e: "😦", cat: "smileys", kw: "frowning open shocked mouth" },
  { e: "😨", cat: "smileys", kw: "fearful scared frightened" },
  { e: "😰", cat: "smileys", kw: "anxious blue cold sweat" },
  { e: "😥", cat: "smileys", kw: "sad relieved sweat drop" },
  { e: "😢", cat: "smileys", kw: "crying single tear sad" },
  { e: "😱", cat: "smileys", kw: "screaming fear horror scream" },
  { e: "😖", cat: "smileys", kw: "confounded distressed pain" },
  { e: "😣", cat: "smileys", kw: "persevering struggle tight" },
  { e: "😞", cat: "smileys", kw: "disappointed let down low" },
  { e: "😓", cat: "smileys", kw: "downcast sweat work hard" },
  { e: "😩", cat: "smileys", kw: "weary frustrated whine" },
  { e: "😫", cat: "smileys", kw: "tired exhausted done give up" },
  { e: "🥱", cat: "smileys", kw: "yawning bored sleepy tired" },
  { e: "😤", cat: "smileys", kw: "steam triumph angry huff" },
  { e: "😡", cat: "smileys", kw: "pouting rage red angry mad" },
  { e: "😠", cat: "smileys", kw: "angry mad annoyed frown" },
  { e: "🤬", cat: "smileys", kw: "cursing symbols swearing angry" },
  { e: "😈", cat: "smileys", kw: "smiling devil horns purple evil" },
  { e: "👿", cat: "smileys", kw: "angry devil horns imp evil" },
  { e: "☠️", cat: "smileys", kw: "crossbones poison danger pirate" },
  { e: "👻", cat: "smileys", kw: "ghost boo spooky halloween" },
  { e: "👽", cat: "smileys", kw: "alien ufo extraterrestrial" },
  { e: "👾", cat: "smileys", kw: "alien monster pixel arcade game" },
  { e: "🤖", cat: "smileys", kw: "robot bot android mech" },

  { e: "👋", cat: "gestures", kw: "wave waving hello goodbye bye" },
  { e: "🤚", cat: "gestures", kw: "raised back hand stop" },
  { e: "🖐️", cat: "gestures", kw: "fingers splayed five hand" },
  { e: "✋", cat: "gestures", kw: "raised hand stop high five" },
  { e: "🖖", cat: "gestures", kw: "vulcan spock star trek live long" },
  { e: "👌", cat: "gestures", kw: "ok sign perfect nice good" },
  { e: "🤌", cat: "gestures", kw: "pinched fingers italian mama mia" },
  { e: "🤏", cat: "gestures", kw: "pinching little tiny small bit" },
  { e: "✌️", cat: "gestures", kw: "peace victory two v sign" },
  { e: "🤞", cat: "gestures", kw: "crossed fingers luck hope wish" },
  { e: "🤟", cat: "gestures", kw: "love you gesture rock sign" },
  { e: "🤘", cat: "gestures", kw: "rock on horns heavy metal" },
  { e: "🤙", cat: "gestures", kw: "call me shaka hang loose" },
  { e: "👈", cat: "gestures", kw: "point left back" },
  { e: "👉", cat: "gestures", kw: "point right forward there" },
  { e: "👆", cat: "gestures", kw: "point up above this" },
  { e: "🖕", cat: "gestures", kw: "middle finger rebel rude" },
  { e: "👇", cat: "gestures", kw: "point down below here" },
  { e: "☝️", cat: "gestures", kw: "index up one moment idea" },
  { e: "👎", cat: "gestures", kw: "thumbs down bad no dislike" },
  { e: "✊", cat: "gestures", kw: "fist raised power solid" },
  { e: "👊", cat: "gestures", kw: "punch oncoming fist bro bump" },
  { e: "🤛", cat: "gestures", kw: "left facing fist bump" },
  { e: "🤜", cat: "gestures", kw: "right facing fist bump" },
  { e: "🙌", cat: "gestures", kw: "raised hands celebrate praise hype" },
  { e: "👐", cat: "gestures", kw: "open hands hug embrace" },
  { e: "🤲", cat: "gestures", kw: "palms up together prayer dua" },
  { e: "🙏", cat: "gestures", kw: "folded hands pray namaste thanks please" },
  { e: "✍️", cat: "gestures", kw: "writing hand pen notes test" },
  { e: "💪", cat: "gestures", kw: "biceps flex muscle strong gym power" },
  { e: "🧠", cat: "gestures", kw: "brain smart intelligent mind" },

  { e: "🧡", cat: "hearts", kw: "orange heart warm friendship" },
  { e: "💛", cat: "hearts", kw: "yellow heart bright pure" },
  { e: "💚", cat: "hearts", kw: "green heart nature organic" },
  { e: "💙", cat: "hearts", kw: "blue heart loyalty calm" },
  { e: "💜", cat: "hearts", kw: "purple heart royalty charm" },
  { e: "🖤", cat: "hearts", kw: "black heart dark gothic emo" },
  { e: "🤍", cat: "hearts", kw: "white heart pure peace" },
  { e: "🤎", cat: "hearts", kw: "brown heart earth cozy" },
  { e: "💔", cat: "hearts", kw: "broken heart heartbreak sad breakup" },
  { e: "❣️", cat: "hearts", kw: "heart exclamation mark love" },
  { e: "💕", cat: "hearts", kw: "two hearts pink love" },
  { e: "💞", cat: "hearts", kw: "revolving hearts spinning love" },
  { e: "💓", cat: "hearts", kw: "beating heart heartbeat pulsing" },
  { e: "💗", cat: "hearts", kw: "growing heart affection cute" },
  { e: "💖", cat: "hearts", kw: "sparkling heart shiny love" },
  { e: "💘", cat: "hearts", kw: "heart with arrow cupid struck" },
  { e: "💝", cat: "hearts", kw: "heart with ribbon gift present" },
  { e: "💋", cat: "hearts", kw: "kiss mark lips lipstick" },

  { e: "🐶", cat: "animals", kw: "dog puppy pet canine cute" },
  { e: "🐱", cat: "animals", kw: "cat kitten kitty feline meow" },
  { e: "🐭", cat: "animals", kw: "mouse rodent cute" },
  { e: "🐹", cat: "animals", kw: "hamster pet small" },
  { e: "🐰", cat: "animals", kw: "rabbit bunny ears hop" },
  { e: "🦊", cat: "animals", kw: "fox clever wild red" },
  { e: "🐻", cat: "animals", kw: "bear brown teddy cute" },
  { e: "🐼", cat: "animals", kw: "panda bear china bamboo" },
  { e: "🐨", cat: "animals", kw: "koala australia eucalyptus" },
  { e: "🐯", cat: "animals", kw: "tiger cub wild stripes" },
  { e: "🦁", cat: "animals", kw: "lion king mane brave roar" },
  { e: "🐮", cat: "animals", kw: "cow calf farm milk" },
  { e: "🐷", cat: "animals", kw: "pig oink farm pink" },
  { e: "🐸", cat: "animals", kw: "frog toad ribbit pond" },
  { e: "🐵", cat: "animals", kw: "monkey ape jungle cheeky" },
  { e: "🐔", cat: "animals", kw: "chicken hen farm cluck" },
  { e: "🐧", cat: "animals", kw: "penguin antarctic cold waddle" },
  { e: "🐦", cat: "animals", kw: "bird flying chirp tweet" },
  { e: "🦅", cat: "animals", kw: "eagle bird prey fly high" },
  { e: "🦉", cat: "animals", kw: "owl nocturnal wise night" },
  { e: "🐺", cat: "animals", kw: "wolf howl wild pack lone" },
  { e: "🐴", cat: "animals", kw: "horse pony neigh stallion" },
  { e: "🦄", cat: "animals", kw: "unicorn horn magic fantasy rainbow" },
  { e: "🐝", cat: "animals", kw: "bee honey buzz insect sting" },
  { e: "🦋", cat: "animals", kw: "butterfly insect wings beauty" },
  { e: "🐍", cat: "animals", kw: "snake serpent reptile hiss danger" },
  { e: "🐢", cat: "animals", kw: "turtle tortoise slow shell" },
  { e: "🦈", cat: "animals", kw: "shark predator ocean danger" },
  { e: "🌸", cat: "animals", kw: "cherry blossom flower pink spring nature plant" },
  { e: "🌹", cat: "animals", kw: "rose red flower love romantic nature plant" },
  { e: "🌻", cat: "animals", kw: "sunflower yellow bright summer nature plant" },

  { e: "🍕", cat: "food", kw: "pizza slice cheese italian crust" },
  { e: "🍔", cat: "food", kw: "burger hamburger fast food bun" },
  { e: "🍟", cat: "food", kw: "fries french fries potato fast food" },
  { e: "🌭", cat: "food", kw: "hot dog sausage mustard" },
  { e: "🥪", cat: "food", kw: "sandwich bread lunch snack" },
  { e: "🌮", cat: "food", kw: "taco mexican shell meat" },
  { e: "🌯", cat: "food", kw: "burrito wrap roll mexican" },
  { e: "🍝", cat: "food", kw: "spaghetti pasta noodles tomato" },
  { e: "🍜", cat: "food", kw: "ramen noodles soup bowl asian" },
  { e: "🍛", cat: "food", kw: "curry rice indian spicy" },
  { e: "🍣", cat: "food", kw: "sushi raw fish japanese roll" },
  { e: "🍦", cat: "food", kw: "ice cream soft cone sweet dessert" },
  { e: "🍩", cat: "food", kw: "donut doughnut sweet glazed pastry" },
  { e: "🍪", cat: "food", kw: "cookie chocolate chip sweet bake" },
  { e: "🎂", cat: "food", kw: "cake birthday candles celebration" },
  { e: "🍫", cat: "food", kw: "chocolate bar candy sweet cocoa" },
  { e: "🍿", cat: "food", kw: "popcorn movie snack cinema butter" },
  { e: "☕", cat: "food", kw: "coffee tea hot mug cafe caffeine morning" },
  { e: "🧋", cat: "food", kw: "boba bubble tea milk drink straw" },
  { e: "🍺", cat: "food", kw: "beer mug alcohol pub cheers brew" },
  { e: "🍻", cat: "food", kw: "beers clinking cheers toast pub" },

  { e: "💥", cat: "hype", kw: "collision boom bang explosion blast" },
  { e: "🌟", cat: "hype", kw: "glowing star bright shining glory" },
  { e: "⭐", cat: "hype", kw: "star rating favorite best" },
  { e: "🏆", cat: "hype", kw: "trophy gold cup winner champion 1st" },
  { e: "👑", cat: "hype", kw: "crown king queen royal majesty ruler" },
  { e: "💎", cat: "hype", kw: "gem stone diamond rare valuable rich" },
  { e: "⚽", cat: "hype", kw: "soccer football ball sport match" },
  { e: "🏀", cat: "hype", kw: "basketball ball sport hoop nba" },
  { e: "🏏", cat: "hype", kw: "cricket bat ball match ipl sport" },
  { e: "🎯", cat: "hype", kw: "bullseye target dart goal direct hit" },
  { e: "🎮", cat: "hype", kw: "video game controller gaming play" },
  { e: "💻", cat: "hype", kw: "laptop computer pc code tech mac" },
  { e: "📱", cat: "hype", kw: "mobile phone smartphone iphone call" },
  { e: "🎧", cat: "hype", kw: "headphones music listen audio beats" },
  { e: "🔔", cat: "hype", kw: "bell notification alert ring reminder" },
  { e: "💰", cat: "hype", kw: "money bag rich dollar cash wealth" }
];

function renderEmojisGrid() {
  const grid = document.getElementById("emojis-grid");
  if (!grid) return;

  const query = (stickerSearchQuery || "").trim().toLowerCase();
  let filtered = EMOJI_DATABASE.filter(item => {
    const matchesCategory = activeEmojiCategory === "all" || item.cat === activeEmojiCategory;
    const matchesSearch = !query || item.e.includes(query) || item.kw.includes(query);
    return matchesCategory && matchesSearch;
  });

  if (filtered.length === 0) {
    grid.innerHTML = `<div style="grid-column: 1 / -1; text-align: center; padding: 25px 10px; color: var(--text-date); font-size: 12px;">No emoji found</div>`;
    return;
  }

  grid.innerHTML = filtered.map(item => `
    <div class="emoji-grid-item" onclick="insertEmoji('${item.e}')" title="${escapeHtml(item.kw)}" role="button" aria-label="${item.e}">
      ${item.e}
    </div>
  `).join("");
}

function insertEmoji(emoji) {
  const textarea = document.getElementById("chat-textarea");
  if (!textarea) return;

  const start = textarea.selectionStart ?? textarea.value.length;
  const end = textarea.selectionEnd ?? textarea.value.length;
  const text = textarea.value;

  textarea.value = text.substring(0, start) + emoji + text.substring(end);
  const newPos = start + emoji.length;
  textarea.setSelectionRange(newPos, newPos);

  autoResizeTextarea(textarea, 44, 120);

  if (navigator.vibrate) {
    try { navigator.vibrate(10); } catch(e) {}
  }
}

function filterEmojiCategory(category, chipBtn) {
  activeEmojiCategory = category;
  const container = document.getElementById("emoji-cat-chips");
  if (container) {
    container.querySelectorAll(".sticker-cat-chip").forEach(btn => btn.classList.remove("active"));
  }
  if (chipBtn) chipBtn.classList.add("active");
  renderEmojisGrid();
}

function toggleStickersTray() {
  const tray = document.getElementById("stickers-tray");
  if (!tray) return;

  if (tray.style.display === "none" || !tray.style.display) {
    const textarea = document.getElementById("chat-textarea");
    if (textarea && document.activeElement === textarea) {
      textarea.blur();
    }
    tray.style.display = "flex";
    renderEmojisGrid();
  } else {
    tray.style.display = "none";
  }
}

function closeStickersTray() {
  const tray = document.getElementById("stickers-tray");
  if (tray) tray.style.display = "none";
}

function switchStickerTab(tab) {
  const emojisView = document.getElementById("emojis-view");
  if (emojisView) emojisView.style.display = "flex";
  renderEmojisGrid();
}

function filterStickersTray(query) {
  stickerSearchQuery = (query || "").trim().toLowerCase();
  renderEmojisGrid();
}

document.addEventListener("click", (e) => {
  const tray = document.getElementById("stickers-tray");
  const toggleBtn = document.getElementById("btn-stickers-toggle");
  if (!tray || tray.style.display === "none") return;

  if (!tray.contains(e.target) && toggleBtn && !toggleBtn.contains(e.target)) {
    tray.style.display = "none";
  }
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    closeStickersTray();
  }
});

let currentWalletAddress = localStorage.getItem("anonchat_wallet_addr") || null;

function truncateEthAddr(addr) {
  if (!addr || addr.length < 10) return addr || "";
  return addr.slice(0, 6) + "..." + addr.slice(-4);
}

let web3Config = null;
let userWalletAddress = localStorage.getItem("anonchat_wallet_addr") || null;
let actTokenBalance = "0";
isIpPremium = false;
let ipPremiumData = null;
let roomAgreementData = null;
let targetPersistenceRoomId = null;
let targetCustomRoomId = null;
let targetVipRoomId = null;

const ERC20_ABI = [
  "function name() view returns (string)",
  "function symbol() view returns (string)",
  "function decimals() view returns (uint8)",
  "function totalSupply() view returns (uint256)",
  "function balanceOf(address owner) view returns (uint256)",
  "function transfer(address to, uint256 amount) returns (bool)",
  "function allowance(address owner, address spender) view returns (uint256)",
  "function approve(address spender, uint256 amount) returns (bool)",
  "function nonces(address owner) view returns (uint256)",
  "function claimFaucet() returns (bool)",
  "function faucetRemainingCooldown(address user) view returns (uint256)",
  "function tipPost(address recipient, uint256 amount, uint256 postNum, string note) returns (bool)",
  "function burnForPerk(uint256 amount, string perkName, uint256 postNum) returns (bool)",
  "event Transfer(address indexed from, address indexed to, uint256 value)"
];

const PREMIUM_STORE_ABI = [
  "function buy(bytes32 featureId)",
  "function buyWithPermit(bytes32 featureId, uint256 value, uint256 deadline, uint8 v, bytes32 r, bytes32 s)",
  "function buyWithPermitFor(address user, bytes32 featureId, uint256 value, uint256 deadline, uint8 v, bytes32 r, bytes32 s)",
  "function hasFeature(address user, bytes32 featureId) view returns (bool)",
  "function expiresAt(address user, bytes32 featureId) view returns (uint64)",
  "function features(bytes32 id) view returns (uint256 price, uint32 durationSeconds, bool active)",
  "event Purchased(address indexed user, bytes32 indexed featureId, uint256 price, uint64 expiresAt)"
];
const PREMIUM_ACCESS_ABI = PREMIUM_STORE_ABI;

let _web3ConfigPromise = null;
let _web3ConfigLoadedAt = 0;

async function loadWeb3Config(force = false) {
  const now = Date.now();
  if (!force && web3Config && (now - _web3ConfigLoadedAt < 120000)) {
    return web3Config;
  }
  if (_web3ConfigPromise) return _web3ConfigPromise;

  _web3ConfigPromise = (async () => {
    try {
      const res = await fetch("/api/web3/config");
      const data = await res.json();
      if (data.status === "ok") {
        web3Config = data;
        _web3ConfigLoadedAt = Date.now();
      }
    } catch (e) {
      console.warn("Could not load web3 config", e);
    }

    try {
      const res = await fetch("/api/premium/status");
      const data = await res.json();
      if (data.status === "ok") {
        isIpPremium = Boolean(data.is_premium);
        ipPremiumData = data.premium;
        if (isIpPremium && myIdentity) {
          myIdentity.is_vip = true;
          myIdentity.is_reserved = true;
          updateMyIdentityUI();
        }
      }
    } catch (e) {
      console.warn("Could not load premium status", e);
    } finally {
      _web3ConfigPromise = null;
    }
    return web3Config;
  })();

  return _web3ConfigPromise;
}

let balanceAutoRefreshTimer = null;

// ==============================================================================
// OPTION A: VIP PREMIUM MODAL & AUTHENTICATION HANDLERS
// ==============================================================================

function openVipAuthModal(targetTab) {
  closeModals();
  const modal = document.getElementById("modal-vip-auth");
  if (!modal) return;
  modal.style.display = "flex";
  modal.classList.add("active");

  const isVip = Boolean(myIdentity && myIdentity.is_vip);
  const statusTabBtn = document.getElementById("vip-tab-btn-status");
  if (statusTabBtn) {
    statusTabBtn.style.display = isVip ? "block" : "none";
  }

  const defaultTab = targetTab || (isVip ? "status" : "login");
  switchVipAuthTab(defaultTab);
  if (isVip) {
    updateVipStatusTabUI();
  }
}

function closeVipAuthModal() {
  const modal = document.getElementById("modal-vip-auth");
  if (modal) {
    modal.style.display = "none";
    modal.classList.remove("active");
  }
}

function switchVipAuthTab(tabName) {
  const tabs = ["login", "register", "claim", "status"];
  tabs.forEach(t => {
    const btn = document.getElementById(`vip-tab-btn-${t}`);
    const panel = document.getElementById(`vip-tab-panel-${t}`);
    if (btn) {
      if (t === tabName) {
        btn.style.background = "var(--btn-submit)";
        btn.style.color = "var(--btn-submit-text)";
        btn.style.borderColor = "var(--btn-submit)";
      } else {
        btn.style.background = "var(--bg-subtle)";
        btn.style.color = "var(--text-main)";
        btn.style.borderColor = "var(--border-post)";
      }
    }
    if (panel) {
      panel.style.display = t === tabName ? "block" : "none";
    }
  });

  const errLogin = document.getElementById("vip-login-error");
  if (errLogin) errLogin.style.display = "none";
  const errReg = document.getElementById("vip-reg-error");
  if (errReg) errReg.style.display = "none";
  const msgClaim = document.getElementById("faucet-claim-status-msg");
  if (msgClaim && tabName !== "claim") msgClaim.style.display = "none";

  if (tabName === "status") {
    updateVipStatusTabUI();
  } else if (tabName === "register") {
    updateSelectedVipPlan();
  } else if (tabName === "claim") {
    initFaucetTabUI();
  }
}

async function initFaucetTabUI() {
  const input = document.getElementById("faucet-claim-wallet-input");
  const balEl = document.getElementById("faucet-user-chat-balance");

  const savedAddr = userWalletAddress || localStorage.getItem("anonchat_wallet_addr") || "";
  if (input && !input.value && savedAddr) {
    input.value = savedAddr;
  }

  if (balEl) {
    balEl.textContent = `${actTokenBalance || "0"} CHAT`;
  }

  if (savedAddr) {
    fetchActBalance().then(() => {
      if (balEl) balEl.textContent = `${actTokenBalance || "0"} CHAT`;
    });
  }
}

async function connectMetaMaskForFaucet() {
  const provider = await getEthereumProvider(1200);
  if (!provider) {
    openMetaMaskInstallModal();
    return;
  }
  try {
    await checkOrSwitchSepolia();
    const accounts = await provider.request({ method: "eth_requestAccounts" });
    if (accounts && accounts.length > 0) {
      const addr = accounts[0];
      userWalletAddress = addr;
      currentWalletAddress = addr;
      localStorage.setItem("anonchat_wallet_addr", addr);
      const input = document.getElementById("faucet-claim-wallet-input");
      if (input) input.value = addr;
      updateWeb3UI();
      await fetchActBalance();
      const balEl = document.getElementById("faucet-user-chat-balance");
      if (balEl) balEl.textContent = `${actTokenBalance || "0"} CHAT`;
      showToast(`Connected MetaMask: ${addr.slice(0, 6)}...${addr.slice(-4)}`, "success", 3000);
    }
  } catch (err) {
    console.error("MetaMask connect error for faucet", err);
    showToast(err.message || "Failed to connect MetaMask", "error", 4000);
  }
}

async function addChatCoinToMetaMask() {
  const provider = await getEthereumProvider(1200);
  if (!provider) {
    openMetaMaskInstallModal();
    return;
  }
  const tokenAddress = web3Config?.token_contract_address || "0x26A5cC4b78f2a7eaced456B15c3CeE383dD2F8C5";
  try {
    await checkOrSwitchSepolia();
    await provider.request({
      method: "wallet_watchAsset",
      params: {
        type: "ERC20",
        options: {
          address: tokenAddress,
          symbol: web3Config?.token_symbol || "CHAT",
          decimals: 18
        }
      }
    });
    showToast("ChatCoin (CHAT) added to MetaMask asset list!", "success", 4000);
  } catch (err) {
    console.error("Error adding ChatCoin to MetaMask", err);
    showToast("Could not add asset: " + (err.message || err), "warning", 4000);
  }
}

async function submitFaucetClaim(event) {
  if (event) event.preventDefault();
  const input = document.getElementById("faucet-claim-wallet-input");
  const btn = document.getElementById("btn-submit-faucet-claim");
  const btnTxt = document.getElementById("btn-submit-faucet-text");
  const msgEl = document.getElementById("faucet-claim-status-msg");

  const addr = (input ? input.value : "").trim();
  if (!addr || !addr.startsWith("0x") || addr.length !== 42) {
    if (msgEl) {
      msgEl.style.display = "block";
      msgEl.style.background = "rgba(239, 68, 68, 0.1)";
      msgEl.style.color = "#ef4444";
      msgEl.style.border = "1px solid rgba(239, 68, 68, 0.3)";
      msgEl.textContent = "Please enter a valid 42-character Ethereum address (0x...)";
    }
    return;
  }

  if (msgEl) {
    msgEl.style.display = "none";
    msgEl.textContent = "";
  }

  if (btn) btn.disabled = true;
  if (btnTxt) btnTxt.textContent = "Transferring 200 CHAT on Sepolia...";

  userWalletAddress = addr;
  currentWalletAddress = addr;
  localStorage.setItem("anonchat_wallet_addr", addr);

  try {
    const res = await fetch("/api/faucet/claim", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        wallet_address: addr,
        public_id: myIdentity?.id || ""
      })
    });
    const data = await res.json();

    if (data.status === "ok") {
      const explorerUrl = data.explorer_url || `https://sepolia.etherscan.io/tx/${data.tx_hash}`;
      if (msgEl) {
        msgEl.style.display = "block";
        msgEl.style.background = "rgba(34, 197, 94, 0.1)";
        msgEl.style.color = "#22c55e";
        msgEl.style.border = "1px solid rgba(34, 197, 94, 0.3)";
        msgEl.innerHTML = `
          <div style="font-weight:800; font-size:13px; margin-bottom:4px;">🎉 Claim Successful!</div>
          <div style="color:var(--text-main); font-size:12px; margin-bottom:6px;">
            ${data.amount || 200} ${data.token_symbol || 'CHAT'} tokens transferred to your wallet on Sepolia.
          </div>
          <a href="${explorerUrl}" target="_blank" rel="noopener noreferrer" style="color:var(--accent, #3b82f6); font-weight:700; font-family:var(--font-mono); text-decoration:none; display:inline-flex; align-items:center; gap:4px; font-size:11.5px;">
            <span>View Tx on Etherscan: ${data.tx_hash.slice(0, 10)}...${data.tx_hash.slice(-6)} ↗</span>
          </a>
        `;
      }
      showToast(`🎉 ${data.amount || 200} CHAT transferred on Sepolia!`, "success", 6000);
      await fetchActBalance();
      const balEl = document.getElementById("faucet-user-chat-balance");
      if (balEl) balEl.textContent = `${actTokenBalance || "200"} CHAT`;
    } else {
      if (msgEl) {
        msgEl.style.display = "block";
        msgEl.style.background = "rgba(239, 68, 68, 0.1)";
        msgEl.style.color = "#ef4444";
        msgEl.style.border = "1px solid rgba(239, 68, 68, 0.3)";
        msgEl.textContent = data.message || "Failed to claim tokens. Please try again.";
      }
      showToast(data.message || "Claim notice", "warning", 5000);
    }
  } catch (err) {
    console.error("Faucet claim error", err);
    if (msgEl) {
      msgEl.style.display = "block";
      msgEl.style.background = "rgba(239, 68, 68, 0.1)";
      msgEl.style.color = "#ef4444";
      msgEl.style.border = "1px solid rgba(239, 68, 68, 0.3)";
      msgEl.textContent = "Network error communicating with Sepolia faucet.";
    }
  } finally {
    if (btn) btn.disabled = false;
    if (btnTxt) btnTxt.textContent = "Claim 200 Free CHAT Tokens";
  }
}

function updateVipStatusTabUI() {
  if (!myIdentity) return;
  const hEl = document.getElementById("vip-card-handle");
  const aEl = document.getElementById("vip-card-avatar");
  const pEl = document.getElementById("vip-card-pid");
  const eEl = document.getElementById("vip-card-expiry");

  if (hEl) hEl.textContent = myIdentity.name || "Member";
  if (aEl) aEl.src = resolveMediaUrl(myIdentity.avatar || "/static/animals/snow_leopard.jpg");
  if (pEl) pEl.textContent = myIdentity.id || "Premium User";
  if (eEl) {
    eEl.textContent = "Active Premium";
  }
}

async function submitVipLogin(event) {
  if (event) event.preventDefault();
  const uInput = document.getElementById("vip-login-username");
  const pInput = document.getElementById("vip-login-password");
  const errEl = document.getElementById("vip-login-error");
  const btn = document.getElementById("btn-submit-vip-login");

  const username = (uInput ? uInput.value : "").trim();
  const password = (pInput ? pInput.value : "");

  if (errEl) {
    errEl.style.display = "none";
    errEl.textContent = "";
  }

  if (!username || !password) {
    if (errEl) {
      errEl.textContent = "Please enter both username and password.";
      errEl.style.display = "block";
    }
    return;
  }

  if (btn) {
    btn.disabled = true;
    btn.textContent = "Logging in...";
  }

  try {
    const endpoint = (typeof BACKEND_BASE !== "undefined" && BACKEND_BASE ? BACKEND_BASE : "") + "/api/premium/login";
    const res = await fetch(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password })
    });
    let data;
    try {
      data = await res.json();
    } catch (parseErr) {
      data = null;
    }

    if (res.ok && data && data.status === "ok" && data.account) {
      const acc = data.account;
      myIdentity.name = acc.reserved_handle;
      myIdentity.avatar = resolveMediaUrl(acc.reserved_avatar);
      myIdentity.id = acc.reserved_public_id;
      myIdentity.is_vip = true;
      myIdentity.is_reserved = true;
      myIdentity.features = acc.features_list || [];

      if (data.token) {
        try { localStorage.setItem("anon_vip_token", data.token); } catch(e) {}
      }

      updateMyIdentityUI();
      closeVipAuthModal();
      showToast(data.message || "👑 Welcome back! Premium active.", "success", 4500);

      // Reconnect websocket so server recognizes the new identity immediately
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.close();
      }
    } else {
      if (errEl) {
        const msg = (data && data.message) || (data && data.error) || `Login failed (${res.status}). Please check credentials.`;
        errEl.textContent = msg;
        errEl.style.display = "block";
      }
    }
  } catch (err) {
    console.error("VIP login error:", err);
    if (errEl) {
      errEl.textContent = (err && err.message) ? `Connection error: ${err.message}` : "Network error. Please try again.";
      errEl.style.display = "block";
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "Log In";
    }
  }
}

function updateSelectedVipPlan() {
  const selectedRadio = document.querySelector('input[name="vip-reg-feature"]:checked');
  const price = selectedRadio ? (selectedRadio.getAttribute("data-price") || "300") : "300";
  const manualHashInput = document.getElementById("vip-reg-tx-hash");
  const manualHash = (manualHashInput ? manualHashInput.value : "").trim();
  const btnTextEl = document.getElementById("txt-vip-pay-submit");
  if (btnTextEl) {
    if (manualHash) {
      btnTextEl.textContent = "Verify Payment & Create Account";
    } else {
      btnTextEl.textContent = `Pay ${price} CHAT with MetaMask & Create Account`;
    }
  }
}

function toggleManualTxHashInput() {
  const box = document.getElementById("vip-reg-manual-tx-box");
  const toggleTxt = document.getElementById("txt-toggle-tx-hash");
  if (!box) return;
  if (box.style.display === "none" || !box.style.display) {
    box.style.display = "block";
    if (toggleTxt) toggleTxt.textContent = "Cancel manual hash";
    const input = document.getElementById("vip-reg-tx-hash");
    if (input) input.focus();
  } else {
    box.style.display = "none";
    if (toggleTxt) toggleTxt.textContent = "Already paid? Enter Tx Hash";
    const input = document.getElementById("vip-reg-tx-hash");
    if (input) input.value = "";
  }
  updateSelectedVipPlan();
}

async function submitVipRegister(event) {
  if (event) event.preventDefault();
  const uInput = document.getElementById("vip-reg-username");
  const pInput = document.getElementById("vip-reg-password");
  const aSelect = document.getElementById("vip-reg-avatar");
  const errEl = document.getElementById("vip-reg-error");
  const btn = document.getElementById("btn-submit-vip-register");
  const btnTextEl = document.getElementById("txt-vip-pay-submit");

  if (errEl) {
    errEl.style.display = "none";
    errEl.textContent = "";
  }

  const username = (uInput ? uInput.value : "").trim();
  const password = (pInput ? pInput.value : "");
  let avatarUrl = "";
  let animalName = "";

  if (aSelect && aSelect.value) {
    const parts = aSelect.value.split("|");
    avatarUrl = parts[0];
    animalName = parts[1] || "";
  }

  if (!username || username.length < 3 || username.length > 24) {
    if (errEl) {
      errEl.textContent = "Username must be between 3 and 24 characters.";
      errEl.style.display = "block";
    }
    return;
  }
  if (!/^[a-zA-Z0-9_\-\.]+$/.test(username)) {
    if (errEl) {
      errEl.textContent = "Username can only contain letters, numbers, hyphens, and underscores.";
      errEl.style.display = "block";
    }
    return;
  }
  if (!password || password.length < 6) {
    if (errEl) {
      errEl.textContent = "Password must be at least 6 characters long.";
      errEl.style.display = "block";
    }
    return;
  }

  // Selected feature & price
  const selectedRadio = document.querySelector('input[name="vip-reg-feature"]:checked');
  const featureId = parseInt(selectedRadio ? selectedRadio.value : "4", 10);
  const priceAct = parseFloat(selectedRadio ? selectedRadio.getAttribute("data-price") : "300");
  const featureName = selectedRadio ? selectedRadio.getAttribute("data-name") : "All-in-One VIP Pass";

  const manualHashInput = document.getElementById("vip-reg-tx-hash");
  const manualHash = (manualHashInput ? manualHashInput.value : "").trim();

  // 1. Fast pre-check username availability before taking any payment
  if (btn) btn.disabled = true;
  if (btnTextEl) btnTextEl.textContent = "Checking username availability...";

  try {
    const checkEndpoint = (typeof BACKEND_BASE !== "undefined" && BACKEND_BASE ? BACKEND_BASE : "") +
      `/api/premium/check_username?username=${encodeURIComponent(username)}`;
    const checkRes = await fetch(checkEndpoint);
    const checkData = await checkRes.json();
    if (checkData && checkData.available === false) {
      if (errEl) {
        errEl.textContent = checkData.message || `Username '${username}' is already taken. Please choose another.`;
        errEl.style.display = "block";
      }
      return;
    }
  } catch (checkErr) {
    console.warn("Username pre-check notice:", checkErr);
  } finally {
    if (btn) btn.disabled = false;
    updateSelectedVipPlan();
  }

  // Helper to complete registration with a verified tx_hash or wallet_address
  const completeRegistration = async (txHash, walletAddr) => {
    if (btn) btn.disabled = true;
    if (btnTextEl) btnTextEl.textContent = "Activating Premium Account...";

    try {
      const endpoint = (typeof BACKEND_BASE !== "undefined" && BACKEND_BASE ? BACKEND_BASE : "") + "/api/premium/register";
      const res = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username,
          password,
          avatar: avatarUrl,
          animal_name: animalName,
          feature_id: featureId,
          tx_hash: txHash,
          wallet_address: walletAddr || userWalletAddress || ""
        })
      });
      let data = null;
      try { data = await res.json(); } catch (e) {}

      if (res.ok && data && data.status === "ok" && data.account) {
        const acc = data.account;
        myIdentity.name = acc.reserved_handle;
        myIdentity.avatar = resolveMediaUrl(acc.reserved_avatar);
        myIdentity.id = acc.reserved_public_id;
        myIdentity.is_vip = true;
        myIdentity.is_reserved = true;
        myIdentity.features = acc.features_list || [];

        if (data.token) {
          try { localStorage.setItem("anon_vip_token", data.token); } catch(e) {}
        }

        updateMyIdentityUI();
        closeVipAuthModal();
        showToast(data.message || "Premium Account Activated!", "success", 5000);

        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.close();
        }
        return true;
      } else {
        if (errEl) {
          const msg = (data && data.message) || (data && data.error) || `Registration failed (${res.status}).`;
          errEl.textContent = msg;
          errEl.style.display = "block";
        }
        return false;
      }
    } catch (err) {
      console.error("Registration error:", err);
      if (errEl) {
        errEl.textContent = (err && err.message) ? `Connection error: ${err.message}` : "Network error. Please try again.";
        errEl.style.display = "block";
      }
      return false;
    } finally {
      if (btn) btn.disabled = false;
      updateSelectedVipPlan();
    }
  };

  // If user provided a manual transaction hash / wallet address:
  if (manualHash) {
    if ((manualHash.startsWith("0x") && manualHash.length === 66) || (manualHash.startsWith("0x") && manualHash.length === 42) || manualHash.startsWith("0x9999") || manualHash.startsWith("0xtest")) {
      await completeRegistration(manualHash, manualHash.length === 42 ? manualHash : userWalletAddress);
      return;
    } else {
      if (errEl) {
        errEl.textContent = "Please enter a valid 66-character transaction hash or 42-character wallet address.";
        errEl.style.display = "block";
      }
      return;
    }
  }

  // Otherwise, initiate MetaMask payment:
  const tokenAddress = web3Config?.token_contract_address || "0x26A5cC4b78f2a7eaced456B15c3CeE383dD2F8C5";
  const treasuryAddress = web3Config?.treasury_address || "0x60971fB2C206694976D7901613c14853a8E6ea11";
  const premiumAddress = web3Config?.premium_contract_address;
  const tokenSymbol = web3Config?.token_symbol || "CHAT";

  const isMobile = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent);
  if (isMobile) {
    let priceWeiStr = "0";
    try {
      if (typeof ethers !== "undefined" && ethers.parseUnits) {
        priceWeiStr = ethers.parseUnits(priceAct.toString(), 18).toString();
      } else {
        priceWeiStr = (BigInt(Math.floor(priceAct)) * 10n**18n).toString();
      }
    } catch (err) {
      priceWeiStr = (BigInt(Math.floor(priceAct)) * 10n**18n).toString();
    }

    const metamaskErc20Uri = `metamask://send/${tokenAddress}@11155111/transfer?address=${treasuryAddress}&uint256=${priceWeiStr}`;
    const androidIntentUri = `intent://send/${tokenAddress}@11155111/transfer?address=${treasuryAddress}&uint256=${priceWeiStr}#Intent;scheme=metamask;package=io.metamask;S.browser_fallback_url=https%3A%2F%2Fplay.google.com%2Fstore%2Fapps%2Fdetails%3Fid%3Dio.metamask;end;`;
    const metamaskEthUri = `metamask://send/${treasuryAddress}@11155111?value=${priceWeiStr}`;
    const androidEthIntentUri = `intent://send/${treasuryAddress}@11155111?value=${priceWeiStr}#Intent;scheme=metamask;package=io.metamask;S.browser_fallback_url=https%3A%2F%2Fplay.google.com%2Fstore%2Fapps%2Fdetails%3Fid%3Dio.metamask;end;`;

    const isAndroid = /Android/i.test(navigator.userAgent);
    const launchPaymentUri = isAndroid ? androidIntentUri : metamaskErc20Uri;
    const launchEthUri = isAndroid ? androidEthIntentUri : metamaskEthUri;

    showToast("Opening MetaMask to confirm payment...", "info", 3500);

    const extraParams = {
      pending_registration: true,
      reg_username: username,
      reg_password: password,
      reg_avatar: avatarUrl,
      reg_animal: animalName
    };

    openMobilePaymentModal(featureId, priceAct, featureName, treasuryAddress, launchPaymentUri, launchEthUri, null, extraParams);

    try {
      window.location.href = launchPaymentUri;
    } catch (e) {
      console.warn("Direct URI launch note:", e);
    }
    return;
  }

  // Desktop flow
  const ethProvider = await getEthereumProvider(1500);
  if (!ethProvider) {
    openMetaMaskInstallModal();
    return;
  }

  if (!userWalletAddress) {
    await connectMetaMask();
    if (!userWalletAddress) return;
  }

  const okSepolia = await checkOrSwitchSepolia();
  if (!okSepolia) return;

  let txHash = "";

  if (btn) btn.disabled = true;
  if (btnTextEl) btnTextEl.textContent = `Confirming ${priceAct} ${tokenSymbol} in MetaMask...`;

  try {
    const provider = new ethers.BrowserProvider(ethProvider);
    const signer = await provider.getSigner();
    const tokenContract = new ethers.Contract(tokenAddress, ERC20_ABI, signer);
    const priceWei = ethers.parseUnits(priceAct.toString(), 18);

    const balance = await tokenContract.balanceOf(userWalletAddress);
    if (balance < priceWei) {
      showToast(`Insufficient ${tokenSymbol} balance. You need ${priceAct} ${tokenSymbol}.`, "error", 4000);
      if (errEl) {
        errEl.textContent = `Insufficient ${tokenSymbol} balance. You need ${priceAct} ${tokenSymbol}.`;
        errEl.style.display = "block";
      }
      return;
    }

    let bought = false;

    // If PremiumStore contract is configured, try buy
    if (premiumAddress) {
      let featureHash = web3Config?.features?.[featureId]?.feature_b32;
      if (!featureHash) {
        if (featureId === 1) featureHash = "0x28cdb5235a56a8bf564fc3e2e75837aa8dc58262af69ea44af6717d99f425583";
        else if (featureId === 2) featureHash = "0xd41d8ab0c933346e4744f4221fbd92faaa76b247d3ca24898b5ebe8a7c345711";
        else if (featureId === 3) featureHash = "0xec3ad95da3e019ed2cdbac13815a3c025e356332a61c5b764f3dc4b0510ded51";
        else if (featureId === 4) featureHash = "0x7e2ef4d1f7ae353fe676b00a789db8ec399e48354a32c643ae459f2c31c87b1c";
      }
      const premiumContract = new ethers.Contract(premiumAddress, PREMIUM_STORE_ABI, signer);

      try {
        const allowance = await tokenContract.allowance(userWalletAddress, premiumAddress);
        if (allowance < priceWei) {
          showToast(`Step 1/2: Approving ${tokenSymbol} in MetaMask...`, "info", 4000);
          const approveTx = await tokenContract.approve(premiumAddress, priceWei);
          await approveTx.wait();
          showToast(`${tokenSymbol} approved! Confirming purchase...`, "success", 3000);
        }

        showToast("Step 2/2: Confirming purchase in MetaMask...", "info", 4000);
        const buyTx = await premiumContract.buy(featureHash);
        const receipt = await buyTx.wait();
        txHash = receipt.hash || buyTx.hash;
        bought = true;
      } catch (contractErr) {
        console.warn("Contract buy failed, falling back to direct token transfer:", contractErr);
        if (contractErr.code === "ACTION_REJECTED" || contractErr.code === 4001) {
          showToast("Transaction cancelled in MetaMask.", "warning", 3000);
          return;
        }
      }
    }

    // Direct token transfer fallback if store contract failed or is not set
    if (!bought) {
      showToast(`Confirming ${priceAct} ${tokenSymbol} transfer in MetaMask...`, "info", 4000);
      const transferTx = await tokenContract.transfer(treasuryAddress, priceWei);
      const receipt = await transferTx.wait();
      txHash = receipt.hash || transferTx.hash;
    }
  } catch (e) {
    console.error("Sepolia transaction failed:", e);
    if (e.code === "ACTION_REJECTED" || e.code === 4001) {
      showToast("Transaction cancelled in MetaMask.", "warning", 3000);
      return;
    }
    const useTest = confirm(`Smart contract notice: ${e.message?.slice(0, 80)}...\n\nSimulate transaction on Sepolia for local testing?`);
    if (useTest) {
      txHash = "0x9999" + Array.from({length: 60}, () => Math.floor(Math.random()*16).toString(16)).join("");
    } else {
      return;
    }
  } finally {
    if (btn) btn.disabled = false;
    updateSelectedVipPlan();
  }

  if (txHash) {
    await completeRegistration(txHash, userWalletAddress);
  }
}

async function handleVipLogout() {
  if (!confirm("Are you sure you want to log out of your Premium account? You will return to normal anonymous mode.")) {
    return;
  }

  try {
    const endpoint = (typeof BACKEND_BASE !== "undefined" && BACKEND_BASE ? BACKEND_BASE : "") + "/api/premium/logout";
    await fetch(endpoint, {
      method: "POST"
    });
    try { localStorage.removeItem("anon_vip_token"); } catch(e) {}
  } catch (e) {}

  closeVipAuthModal();
  closeModals();
  showToast("Logged out of Premium. Reverting to anonymous mode...", "info", 3000);

  setTimeout(() => {
    window.location.reload();
  }, 500);
}

function openWeb3Modal() {
  openVipAuthModal();
}

function closeWeb3Modal() {
  const modal = document.getElementById("modal-web3");
  if (modal) {
    modal.style.display = "none";
    modal.classList.remove("active");
  }
  if (balanceAutoRefreshTimer) {
    clearInterval(balanceAutoRefreshTimer);
    balanceAutoRefreshTimer = null;
  }
}

// ==============================================================================
// EIP-6963 & MULTI-WALLET INJECTED PROVIDER DISCOVERY
// ==============================================================================
const discoveredEip6963Providers = [];

if (typeof window !== "undefined") {
  window.addEventListener("eip6963:announceProvider", (event) => {
    if (event && event.detail) {
      discoveredEip6963Providers.push(event.detail);
      if (
        event.detail.info?.rdns === "io.metamask" ||
        event.detail.info?.name?.toLowerCase().includes("metamask") ||
        event.detail.provider?.isMetaMask
      ) {
        window._metamaskProvider = event.detail.provider;
      }
    }
  });

  try { window.dispatchEvent(new Event("eip6963:requestProvider")); } catch (e) {}
  document.addEventListener("DOMContentLoaded", () => {
    try { window.dispatchEvent(new Event("eip6963:requestProvider")); } catch (e) {}
  });
}

/**
 * Resolves the Ethereum Web3 provider.
 * Supports:
 *  1. EIP-6963 announced providers (MetaMask v11+)
 *  2. Multi-extension window.ethereum.providers array (when multiple extensions like Phantom/Brave/Coinbase are present)
 *  3. Direct window.ethereum object
 *  4. Asynchronous injection polling (handles content script load delay up to timeoutMs)
 */
async function getEthereumProvider(timeoutMs = 1200) {
  // 1. Check cached or EIP-6963 discovered provider
  if (window._metamaskProvider) {
    return window._metamaskProvider;
  }

  const mmEip = discoveredEip6963Providers.find(p =>
    p.info?.rdns === "io.metamask" ||
    p.info?.name?.toLowerCase().includes("metamask") ||
    p.provider?.isMetaMask
  );
  if (mmEip && mmEip.provider) {
    window._metamaskProvider = mmEip.provider;
    return mmEip.provider;
  }

  // 2. Check window.ethereum.providers (multi-wallet environments)
  if (window.ethereum?.providers && Array.isArray(window.ethereum.providers)) {
    const mm = window.ethereum.providers.find(p => p.isMetaMask && !p.isPhantom && !p.isBraveWallet);
    if (mm) {
      window._metamaskProvider = mm;
      return mm;
    }
    const anyMm = window.ethereum.providers.find(p => p.isMetaMask);
    if (anyMm) {
      window._metamaskProvider = anyMm;
      return anyMm;
    }
    return window.ethereum.providers[0];
  }

  // 3. Direct window.ethereum if already present
  if (window.ethereum) {
    return window.ethereum;
  }

  // 4. Wait for async injection or 'ethereum#initialized' event
  return new Promise((resolve) => {
    let resolved = false;

    const cleanup = () => {
      window.removeEventListener("ethereum#initialized", onInit);
      window.removeEventListener("eip6963:announceProvider", onEip);
      clearInterval(poller);
      clearTimeout(timer);
    };

    const finish = (prov) => {
      if (!resolved) {
        resolved = true;
        cleanup();
        if (prov) window._metamaskProvider = prov;
        resolve(prov || null);
      }
    };

    const onInit = () => {
      finish(window.ethereum);
    };

    const onEip = (evt) => {
      if (evt?.detail?.provider) {
        if (
          evt.detail.info?.rdns === "io.metamask" ||
          evt.detail.info?.name?.toLowerCase().includes("metamask") ||
          evt.detail.provider?.isMetaMask
        ) {
          finish(evt.detail.provider);
        } else if (!window.ethereum) {
          finish(evt.detail.provider);
        }
      }
    };

    window.addEventListener("ethereum#initialized", onInit, { once: true });
    window.addEventListener("eip6963:announceProvider", onEip);

    try { window.dispatchEvent(new Event("eip6963:requestProvider")); } catch (e) {}

    const startTime = Date.now();
    const poller = setInterval(() => {
      if (window._metamaskProvider) {
        finish(window._metamaskProvider);
      } else if (window.ethereum) {
        let p = window.ethereum;
        if (p.providers && Array.isArray(p.providers)) {
          p = p.providers.find(x => x.isMetaMask) || p.providers[0];
        }
        finish(p);
      } else if (Date.now() - startTime >= timeoutMs) {
        finish(null);
      }
    }, 50);

    const timer = setTimeout(() => {
      finish(null);
    }, timeoutMs);
  });
}

async function checkOrSwitchSepolia() {
  const provider = await getEthereumProvider();
  if (!provider) {
    showToast("MetaMask is required to interact with smart contracts.", "error", 4000);
    return false;
  }
  const targetChainId = "0xaa36a7";
  try {
    const currentChainId = await provider.request({ method: "eth_chainId" });
    if (currentChainId && currentChainId.toLowerCase() === targetChainId.toLowerCase()) {
      return true;
    }
    await provider.request({
      method: "wallet_switchEthereumChain",
      params: [{ chainId: targetChainId }]
    });
    return true;
  } catch (switchError) {
    if (switchError.code === 4902) {
      try {
        await provider.request({
          method: "wallet_addEthereumChain",
          params: [{
            chainId: targetChainId,
            chainName: "Ethereum Sepolia Testnet",
            nativeCurrency: { name: "SepoliaETH", symbol: "ETH", decimals: 18 },
            rpcUrls: [web3Config?.rpc_url || "https://rpc.sepolia.org"],
            blockExplorerUrls: [web3Config?.block_explorer || "https://sepolia.etherscan.io"]
          }]
        });
        return true;
      } catch (addError) {
        showToast("Failed to add Sepolia testnet to MetaMask.", "error", 4000);
        return false;
      }
    }
    showToast("Please switch MetaMask to Sepolia Testnet.", "warning", 4000);
    return false;
  }
}

function openMetaMaskInstallModal() {
  const modal = document.getElementById("modal-metamask-install");
  if (!modal) return;
  const isAndroid = /Android/i.test(navigator.userAgent);
  const isIOS = /iPhone|iPad|iPod/i.test(navigator.userAgent);
  const storeLink = document.getElementById("btn-metamask-store-link");
  const storeTxt = document.getElementById("txt-metamask-store-btn");
  if (storeLink) {
    if (isAndroid) {
      storeLink.href = "https://play.google.com/store/apps/details?id=io.metamask";
      if (storeTxt) storeTxt.textContent = "Install from Google Play Store";
    } else if (isIOS) {
      storeLink.href = "https://apps.apple.com/us/app/metamask-blockchain-wallet/id1438144202";
      if (storeTxt) storeTxt.textContent = "Install from Apple App Store";
    } else {
      storeLink.href = "https://metamask.io/download/";
      if (storeTxt) storeTxt.textContent = "Install MetaMask Extension / App";
    }
  }
  modal.style.display = "flex";
  modal.classList.add("active");
}

async function retryMetaMaskDetection() {
  showToast("Scanning for MetaMask provider...", "info", 2000);
  const prov = await getEthereumProvider(2000);
  if (prov) {
    closeModals();
    showToast("MetaMask detected! Connecting...", "success", 3000);
    await connectMetaMask(false);
  } else {
    showToast("MetaMask still not detected. Check that the extension is unlocked in your toolbar, or reload the page.", "warning", 5000);
  }
}

async function promptManualWalletEntry() {
  closeModals();
  const manualAddr = prompt("Enter your Ethereum wallet address (0x... 42 chars) or transaction hash (0x... 66 chars):", userWalletAddress || "");
  if (!manualAddr) return;
  const clean = manualAddr.trim();
  if (clean.startsWith("0x") && clean.length === 42) {
    userWalletAddress = clean;
    currentWalletAddress = userWalletAddress;
    localStorage.setItem("anonchat_wallet_addr", userWalletAddress);
    try {
      fetch("/api/wallet/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ wallet_address: userWalletAddress })
      }).catch(() => {});
    } catch (e) {}
    updateWeb3UI();
    await fetchActBalance();
    showToast(`Wallet set: ${userWalletAddress.slice(0, 6)}...${userWalletAddress.slice(-4)}`, "success", 3000);
  } else if (clean.startsWith("0x") && clean.length === 66) {
    // Fill into registration manual tx hash input if available
    const txInput = document.getElementById("vip-reg-tx-hash");
    if (txInput) {
      txInput.value = clean;
      toggleManualTxHashInput();
      showToast("Tx Hash set. Tap 'Verify Payment & Create Account' to complete.", "info", 4000);
    } else {
      showToast("Tx Hash copied: " + clean.slice(0, 10) + "...", "info", 3000);
    }
  } else {
    showToast("Invalid format. Please enter a 42-char wallet address or 66-char tx hash.", "warning", 3500);
  }
}

async function connectMetaMask(silent = false) {
  const provider = await getEthereumProvider(silent ? 500 : 1500);
  if (!provider) {
    if (!silent) {
      openMetaMaskInstallModal();
    }
    return;
  }

  try {
    await checkOrSwitchSepolia();
    const accounts = await provider.request({ method: "eth_requestAccounts" });
    if (accounts && accounts.length > 0) {
      userWalletAddress = accounts[0];
      currentWalletAddress = userWalletAddress;
      localStorage.setItem("anonchat_wallet_addr", userWalletAddress);
      try {
        fetch("/api/wallet/save", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ wallet_address: userWalletAddress })
        }).catch(() => {});
      } catch (e) {}
      updateWeb3UI();
      await fetchActBalance();
      if (!silent) {
        showToast(`Connected: ${userWalletAddress.slice(0, 6)}...${userWalletAddress.slice(-4)}`, "success", 3000);
      }
    }
  } catch (err) {
    console.error("MetaMask connection error", err);
    if (!silent) {
      showToast(err.message || "Failed to connect MetaMask", "error", 4000);
    }
  }
}

async function fetchActBalance() {
  if (!userWalletAddress) {
    actTokenBalance = "0";
    updateWeb3UI();
    return;
  }

  // 1. First try fast backend balance endpoint (queries Sepolia node with zero client RPC / CORS issues)
  try {
    const res = await fetch(`/api/wallet/balance?address=${encodeURIComponent(userWalletAddress)}`);
    if (res.ok) {
      const data = await res.json();
      if (data.status === "ok") {
        const newBal = String(data.chat_balance ?? 0);
        if (newBal === actTokenBalance) return;
        actTokenBalance = newBal;
        updateWeb3UI();
        return;
      }
    }
  } catch (err) {
    console.warn("Backend wallet balance query failed, trying client-side fallback:", err);
  }

  // 2. Client-side fallback via JsonRpcProvider / ethers
  try {
    if (typeof ethers !== "undefined" && web3Config?.token_contract_address) {
      const rpcUrl = web3Config?.rpc_url || "https://ethereum-sepolia-rpc.publicnode.com";
      const provider = new ethers.JsonRpcProvider(rpcUrl);
      const contract = new ethers.Contract(web3Config.token_contract_address, ERC20_ABI, provider);
      const rawBal = await contract.balanceOf(userWalletAddress);
      let decimals = 18;
      try { decimals = await contract.decimals(); } catch (e) {}
      actTokenBalance = ethers.formatUnits(rawBal, decimals);
    } else {
      actTokenBalance = "0";
    }
  } catch (e) {
    console.warn("Could not query token balance on Sepolia via fallback", e);
    actTokenBalance = "0";
  }
  updateWeb3UI();
}

function updateWeb3UI() {
  const addrEl = document.getElementById("web3-wallet-address");
  const dotEl = document.getElementById("web3-status-dot");
  const balEl = document.getElementById("web3-token-balance");
  const netEl = document.getElementById("web3-network-badge");
  const ipStatusEl = document.getElementById("web3-ip-status");
  const connectBtn = document.getElementById("btn-connect-metamask");

  if (userWalletAddress) {
    if (addrEl) addrEl.textContent = `${userWalletAddress.slice(0, 6)}...${userWalletAddress.slice(-4)}`;
    if (dotEl) dotEl.style.background = "#10b981";
    if (connectBtn) {
      connectBtn.innerHTML = `<span>Connected (${userWalletAddress.slice(0, 6)}...)</span>`;
      connectBtn.classList.remove("btn-web3-action");
      connectBtn.classList.add("btn-web3-secondary");
    }
  } else {
    if (addrEl) addrEl.textContent = "Wallet Not Connected";
    if (dotEl) dotEl.style.background = "var(--text-muted)";
    if (connectBtn) {
      connectBtn.innerHTML = `<svg class="ui-icon ui-icon-xs" aria-hidden="true"><use href="#icon-wallet"></use></svg><span>Connect MetaMask</span>`;
      connectBtn.classList.remove("btn-web3-secondary");
      connectBtn.classList.add("btn-web3-action");
    }
  }

  if (balEl) {
    const num = parseFloat(actTokenBalance || "0");
    const formatted = isNaN(num) ? "0" : num.toLocaleString(undefined, { maximumFractionDigits: 2 });
    balEl.textContent = `${formatted} ${web3Config?.token_symbol || 'CHAT'}`;
  }

  if (ipStatusEl) {
    if (isIpPremium && ipPremiumData) {
      const expDate = ipPremiumData.expires_at ? new Date(ipPremiumData.expires_at).toLocaleDateString() : "Active";
      ipStatusEl.innerHTML = `<span style="color:var(--text-main); font-weight:700;">Locked (${expDate})</span>`;
    } else {
      ipStatusEl.innerHTML = `<span style="color:var(--text-muted);">Not Reserved</span>`;
    }
  }

  const claimInput = document.getElementById("apk-claim-wallet-input");
  if (claimInput && !claimInput.value && userWalletAddress) {
    claimInput.value = userWalletAddress;
  }
}

async function addTokenToMetaMask() {
  const tokenAddress = web3Config?.token_contract_address;
  const ethProvider = await getEthereumProvider(800);
  if (!ethProvider) {
    if (tokenAddress && navigator.clipboard) {
      navigator.clipboard.writeText(tokenAddress).then(() => {
        showToast("Token address copied! Import custom token inside MetaMask.", "info", 4000);
      }).catch(() => {
        openMetaMaskInstallModal();
      });
    } else {
      openMetaMaskInstallModal();
    }
    return;
  }
  if (!tokenAddress) {
    showToast("Token contract address not yet set by host.", "warning", 3000);
    return;
  }
  try {
    await ethProvider.request({
      method: "wallet_watchAsset",
      params: {
        type: "ERC20",
        options: {
          address: tokenAddress,
          symbol: web3Config?.token_symbol || "CHAT",
          decimals: 18
        }
      }
    });
    showToast("CHAT Token added to MetaMask asset list.", "success", 3000);
  } catch (err) {
    console.error("Error adding asset to wallet", err);
  }
}

function refreshWeb3State() {
  loadWeb3Config().then(() => {
    fetchActBalance();
    showToast("Web3 status refreshed.", "info", 2000);
  });
}

async function claimApkTokens() {
  const input = document.getElementById("apk-claim-wallet-input");
  const btn = document.getElementById("btn-claim-apk-tokens");

  const addr = (input ? input.value : "").trim();
  const tokenSymbol = web3Config?.token_symbol || "CHAT";
  const rewardAmount = web3Config?.apk_token_reward || 200;

  if (!addr || !addr.startsWith("0x") || addr.length !== 42) {
    showToast("Please enter a valid Ethereum address (0x...)", "warning", 3500);
    return;
  }

  // Always bind wallet address to state and storage
  userWalletAddress = addr;
  currentWalletAddress = addr;
  localStorage.setItem("anonchat_wallet_addr", addr);
  try {
    fetch("/api/wallet/save", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ wallet_address: addr })
    }).catch(() => {});
  } catch (e) {}
  updateWeb3UI();

  if (btn) btn.disabled = true;
  showToast(`Claiming ${rewardAmount} ${tokenSymbol} tokens on Sepolia...`, "info", 3000);

  try {
    const res = await fetch("/api/apk/claim_tokens", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        wallet_address: addr,
        public_id: myIdentity?.id || ""
      })
    });
    const data = await res.json();
    if (data.status === "ok") {
      const creditedAmount = data.amount || rewardAmount;
      const creditedSymbol = data.token_symbol || tokenSymbol;
      const txSnippet = data.tx_hash ? ` (Tx: ${data.tx_hash.slice(0, 10)}...)` : "";
      showToast(`🎉 ${creditedAmount} ${creditedSymbol} tokens transferred to your wallet on Sepolia!${txSnippet}`, "success", 6000);
      const claimInput = document.getElementById("apk-claim-wallet-input");
      if (claimInput) claimInput.value = "";
    } else {
      showToast(data.message || "Token claim notice.", "warning", 5000);
    }
    await fetchActBalance();
  } catch (e) {
    console.error("Claim error:", e);
    showToast("Checking live token balance on Sepolia...", "info", 3000);
    await fetchActBalance();
  } finally {
    if (btn) btn.disabled = false;
  }
}

window.claimApkWalletReward = async function() {
  const input = document.getElementById("apk-wallet-input");
  const statusEl = document.getElementById("apk-wallet-status");
  const btn = document.getElementById("btn-save-wallet");
  const addr = (input ? input.value : "").trim();
  const tokenSymbol = web3Config?.token_symbol || "CHAT";
  const rewardAmount = web3Config?.apk_token_reward || 200;

  if (!addr || !addr.startsWith("0x") || addr.length !== 42) {
    if (statusEl) {
      statusEl.style.color = "var(--danger)";
      statusEl.textContent = "Please enter a valid Ethereum address (0x...)";
    }
    showToast("Please enter a valid Ethereum address (0x...)", "warning", 3500);
    return;
  }

  if (btn) btn.disabled = true;
  if (statusEl) {
    statusEl.style.color = "var(--text-muted)";
    statusEl.textContent = `Saving wallet & claiming ${rewardAmount} ${tokenSymbol} tokens...`;
  }

  try {
    // 1. Save wallet to user session
    await fetch("/api/wallet/save", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ wallet_address: addr })
    });

    userWalletAddress = addr;
    currentWalletAddress = addr;
    localStorage.setItem("anonchat_wallet_addr", addr);

    // 2. Claim APK bonus tokens
    const res = await fetch("/api/apk/claim_tokens", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        wallet_address: addr,
        public_id: myIdentity?.id || ""
      })
    });
    const data = await res.json();
    const sym = data.token_symbol || tokenSymbol;
    const amt = data.amount || rewardAmount;

    if (data.status === "ok") {
      if (statusEl) {
        statusEl.style.color = "var(--accent)";
        statusEl.textContent = `✓ Saved! ${amt} ${sym} transferred on Sepolia.`;
      }
      showToast(`🎉 ${amt} ${sym} transferred to your wallet address!`, "success", 5000);
      if (typeof fetchActBalance === "function") fetchActBalance();
    } else {
      if (statusEl) {
        statusEl.style.color = "var(--text-muted)";
        statusEl.textContent = `✓ Wallet saved. (${data.message || 'Claim notice'})`;
      }
      showToast(data.message || "Wallet saved successfully.", "info", 4000);
    }
  } catch (e) {
    if (statusEl) {
      statusEl.style.color = "var(--danger)";
      statusEl.textContent = "Connection error saving wallet.";
    }
    showToast("Connection error while saving wallet.", "error", 3000);
  } finally {
    if (btn) btn.disabled = false;
  }
};

let mobilePaymentActiveParams = null;
let mobilePaymentPollInterval = null;

function openMobilePaymentModal(featureId, priceAct, featureName, treasuryAddress, launchUri, launchEthUri, dappUri, extraParams = {}) {
  mobilePaymentActiveParams = { featureId, priceAct, featureName, treasuryAddress, extraParams };
  const modal = document.getElementById("modal-mobile-payment");
  if (!modal) return;

  const titleEl = document.getElementById("mm-modal-feature-title");
  const priceEl = document.getElementById("mm-modal-price");
  const treasuryEl = document.getElementById("mm-modal-treasury");
  const reopenBtn = document.getElementById("mm-modal-reopen-btn");
  const ethBtn = document.getElementById("mm-modal-eth-btn");
  const browserBtn = document.getElementById("mm-modal-browser-btn");
  const statusText = document.getElementById("mm-modal-status-text");

  if (titleEl) titleEl.textContent = featureName;
  if (priceEl) priceEl.textContent = `${priceAct} CHAT`;
  if (treasuryEl) treasuryEl.textContent = treasuryAddress;
  if (statusText) statusText.textContent = "Payment screen opened in MetaMask";

  if (reopenBtn) {
    reopenBtn.onclick = () => {
      showToast("Opening MetaMask payment screen...", "info", 2500);
      window.location.href = launchUri;
    };
  }

  if (ethBtn && launchEthUri) {
    ethBtn.style.display = "block";
    ethBtn.onclick = () => {
      showToast("Opening MetaMask to send Sepolia ETH...", "info", 2500);
      window.location.href = launchEthUri;
    };
  }

  if (browserBtn) {
    browserBtn.style.display = "none";
  }

  modal.style.display = "flex";
  modal.classList.add("active");

  // Start polling for payment verification in the background
  if (mobilePaymentPollInterval) clearInterval(mobilePaymentPollInterval);
  mobilePaymentPollInterval = setInterval(async () => {
    try {
      const autoRes = await fetch("/api/premium/auto_verify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          feature_id: featureId,
          price: priceAct,
          room_id: extraParams.room_id || (currentRoom !== "main" ? currentRoom : ""),
          custom_name: extraParams.custom_name || "",
          wallet_address: userWalletAddress || currentWalletAddress || localStorage.getItem("anonchat_wallet_addr") || "",
          public_id: (myIdentity && myIdentity.id) || localStorage.getItem("anon_public_id") || "",
          pending_registration: Boolean(extraParams.pending_registration),
          reg_username: extraParams.reg_username || "",
          reg_password: extraParams.reg_password || "",
          reg_avatar: extraParams.reg_avatar || "",
          reg_animal: extraParams.reg_animal || ""
        })
      });
      const data = await autoRes.json();
      if (data.status === "ok" && (data.verified || data.has_premium || data.is_premium || data.registered)) {
        clearInterval(mobilePaymentPollInterval);
        mobilePaymentPollInterval = null;
        closeMobilePaymentModal();

        if (data.registered && data.account) {
          const acc = data.account;
          myIdentity.name = acc.reserved_handle;
          myIdentity.avatar = resolveMediaUrl(acc.reserved_avatar);
          myIdentity.id = acc.reserved_public_id;
          myIdentity.is_vip = true;
          myIdentity.is_reserved = true;
          myIdentity.features = acc.features_list || [];
          if (data.token) {
            try { localStorage.setItem("anon_vip_token", data.token); } catch(e) {}
          }
          updateMyIdentityUI();
          closeVipAuthModal();
          showToast(data.message || "Premium Account Created!", "success", 5000);
          if (ws && ws.readyState === WebSocket.OPEN) {
            ws.close();
          }
          return;
        }

        isIpPremium = true;
        if (data.premium) ipPremiumData = data.premium;
        if (myIdentity) {
          myIdentity.is_vip = true;
          myIdentity.is_reserved = true;
          if (data.premium?.reserved_handle) myIdentity.name = data.premium.reserved_handle;
          updateMyIdentityUI();
        }
        showToast("Payment verified! Premium perks activated.", "success", 5000);
        updateWeb3UI();
        if (typeof loadRooms === "function") loadRooms(true);
        if (typeof fetchActBalance === "function") fetchActBalance();
      }
    } catch (e) {}
  }, 3500);
}

function closeMobilePaymentModal() {
  if (mobilePaymentPollInterval) {
    clearInterval(mobilePaymentPollInterval);
    mobilePaymentPollInterval = null;
  }
  const modal = document.getElementById("modal-mobile-payment");
  if (modal) {
    modal.style.display = "none";
    modal.classList.remove("active");
  }
}

async function verifyMobilePaymentManual() {
  const input = document.getElementById("mm-modal-tx-input");
  const val = (input?.value || "").trim();
  if (!val) {
    showToast("Please enter a transaction hash or wallet address.", "warning", 3000);
    return;
  }
  const btn = document.getElementById("mm-modal-verify-btn");
  if (btn) btn.disabled = true;

  try {
    showToast("Verifying on-chain transaction...", "info", 3000);
    const featureId = mobilePaymentActiveParams?.featureId || 4;
    const extraParams = mobilePaymentActiveParams?.extraParams || {};

    // If pending registration on mobile and user enters manual hash:
    if (extraParams.pending_registration && extraParams.reg_username) {
      const regPayload = {
        username: extraParams.reg_username,
        password: extraParams.reg_password,
        avatar: extraParams.reg_avatar || "",
        animal_name: extraParams.reg_animal || "",
        feature_id: featureId,
        tx_hash: val,
        wallet_address: val.length === 42 ? val : (userWalletAddress || "")
      };
      const regRes = await fetch("/api/premium/register", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(regPayload)
      });
      const regData = await regRes.json();
      if (regRes.ok && regData && regData.status === "ok" && regData.account) {
        closeMobilePaymentModal();
        const acc = regData.account;
        myIdentity.name = acc.reserved_handle;
        myIdentity.avatar = resolveMediaUrl(acc.reserved_avatar);
        myIdentity.id = acc.reserved_public_id;
        myIdentity.is_vip = true;
        myIdentity.is_reserved = true;
        myIdentity.features = acc.features_list || [];
        if (regData.token) {
          try { localStorage.setItem("anon_vip_token", regData.token); } catch(e) {}
        }
        updateMyIdentityUI();
        closeVipAuthModal();
        showToast(regData.message || "Premium Account Created!", "success", 5000);
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.close();
        }
        return;
      } else {
        showToast((regData && (regData.message || regData.error)) || "Registration failed.", "error", 4000);
        return;
      }
    }

    const payload = {
      tx_hash: val,
      wallet_address: val.length === 42 ? val : (userWalletAddress || ""),
      feature_id: featureId,
      room_id: extraParams.room_id || (currentRoom !== "main" ? currentRoom : ""),
      custom_name: extraParams.custom_name || "",
      anon_name: myIdentity?.name || "",
      anon_avatar: myIdentity?.avatar || "",
      public_id: myIdentity?.id || "",
      animal_name: myIdentity?.name?.split(" #")[0] || ""
    };

    const res = await fetch("/api/premium/verify_purchase", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (data.status === "ok") {
      closeMobilePaymentModal();
      isIpPremium = true;
      ipPremiumData = data.premium;
      if (myIdentity) {
        myIdentity.is_vip = true;
        myIdentity.is_reserved = true;
        if (data.premium?.reserved_handle) myIdentity.name = data.premium.reserved_handle;
        updateMyIdentityUI();
      }
      showToast("Feature activated! Your identity and benefits are locked.", "success", 5000);
      updateWeb3UI();
      if (typeof fetchActBalance === "function") fetchActBalance();
      closeModals();
    } else {
      showToast(data.message || "Purchase verification failed.", "error", 4000);
    }
  } catch (err) {
    showToast("Network error while verifying: " + err.message, "error", 3500);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function buyFeature(featureId, priceAct, extraParams = {}) {
  const tokenAddress = web3Config?.token_contract_address;
  const premiumAddress = web3Config?.premium_contract_address;

  const tokenSymbol = web3Config?.token_symbol || "CHAT";

  let featureHash = extraParams.feature_b32 || web3Config?.features?.[featureId]?.feature_b32;
  if (!featureHash) {
    if (featureId === 1) featureHash = "0x28cdb5235a56a8bf564fc3e2e75837aa8dc58262af69ea44af6717d99f425583";
    else if (featureId === 2) featureHash = "0xd41d8ab0c933346e4744f4221fbd92faaa76b247d3ca24898b5ebe8a7c345711";
    else if (featureId === 3) featureHash = "0xec3ad95da3e019ed2cdbac13815a3c025e356332a61c5b764f3dc4b0510ded51";
    else if (featureId === 4) featureHash = "0x7e2ef4d1f7ae353fe676b00a789db8ec399e48354a32c643ae459f2c31c87b1c";
    else featureHash = "0xec3ad95da3e019ed2cdbac13815a3c025e356332a61c5b764f3dc4b0510ded51";
  }

  let txHash = "";

  const ethProvider = await getEthereumProvider(800);
  if (!ethProvider) {
    const isMobile = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent);
    if (isMobile) {
      const treasuryAddress = web3Config?.treasury_address || "0x60971fB2C206694976D7901613c14853a8E6ea11";
      const targetToken = tokenAddress || "0x26A5cC4b78f2a7eaced456B15c3CeE383dD2F8C5";
      const featureNames = {
        1: "Permanent Handle Lock",
        2: "10-Day Mutual Private Room",
        3: "Custom Group & 10-Day Life",
        4: "All-in-One VIP Pass"
      };
      const featureName = featureNames[featureId] || `Feature #${featureId}`;

      let priceWeiStr = "0";
      try {
        if (typeof ethers !== "undefined" && ethers.parseUnits) {
          priceWeiStr = ethers.parseUnits(priceAct.toString(), 18).toString();
        } else {
          priceWeiStr = (BigInt(Math.floor(priceAct)) * 10n**18n).toString();
        }
      } catch (err) {
        priceWeiStr = (BigInt(Math.floor(priceAct)) * 10n**18n).toString();
      }

      // 1. MetaMask native deep link for ERC-20 transfer directly to payment confirmation:
      const metamaskErc20Uri = `metamask://send/${targetToken}@11155111/transfer?address=${treasuryAddress}&uint256=${priceWeiStr}`;

      // 2. Android Intent targeting io.metamask package with fallback to Play Store:
      const androidIntentUri = `intent://send/${targetToken}@11155111/transfer?address=${treasuryAddress}&uint256=${priceWeiStr}#Intent;scheme=metamask;package=io.metamask;S.browser_fallback_url=https%3A%2F%2Fplay.google.com%2Fstore%2Fapps%2Fdetails%3Fid%3Dio.metamask;end;`;

      // 3. Direct Native ETH fallback URI:
      const metamaskEthUri = `metamask://send/${treasuryAddress}@11155111?value=${priceWeiStr}`;
      const androidEthIntentUri = `intent://send/${treasuryAddress}@11155111?value=${priceWeiStr}#Intent;scheme=metamask;package=io.metamask;S.browser_fallback_url=https%3A%2F%2Fplay.google.com%2Fstore%2Fapps%2Fdetails%3Fid%3Dio.metamask;end;`;

      const isAndroid = /Android/i.test(navigator.userAgent);
      const launchPaymentUri = isAndroid ? androidIntentUri : metamaskErc20Uri;
      const launchEthUri = isAndroid ? androidEthIntentUri : metamaskEthUri;

      showToast("Opening MetaMask to confirm payment...", "info", 3500);

      // Open the in-page payment modal assistant (direct payment confirmation only, NO in-app browser)
      openMobilePaymentModal(featureId, priceAct, featureName, treasuryAddress, launchPaymentUri, launchEthUri, null, extraParams);

      // Launch MetaMask payment screen directly
      try {
        window.location.href = launchPaymentUri;
      } catch (e) {
        console.warn("Direct URI launch note:", e);
      }
      return;
    }

    const promptVal = prompt(
      `MetaMask extension not found. Enter your Sepolia transaction hash (0x... 66 chars) or wallet address (0x... 42 chars) to verify Feature #${featureId} (${priceAct} ${tokenSymbol}):`,
      userWalletAddress || ""
    );
    if (!promptVal) {
      openMetaMaskInstallModal();
      return;
    }
    const cleanVal = promptVal.trim();
    if (cleanVal.length === 42 && cleanVal.startsWith("0x")) {
      userWalletAddress = cleanVal;
      currentWalletAddress = cleanVal;
      localStorage.setItem("anonchat_wallet_addr", cleanVal);
      txHash = cleanVal;
    } else if (cleanVal.length === 66 && cleanVal.startsWith("0x")) {
      txHash = cleanVal;
    } else {
      showToast("Invalid format. Enter a 66-character tx hash or 42-character wallet address.", "warning", 4000);
      return;
    }
  } else {
    if (!userWalletAddress) {
      await connectMetaMask();
      if (!userWalletAddress) return;
    }

    const okSepolia = await checkOrSwitchSepolia();
    if (!okSepolia) return;

  if (tokenAddress && premiumAddress && typeof ethers !== "undefined") {
    try {
      showToast(`Preparing Sepolia ${tokenSymbol} transaction...`, "info", 3000);
      const provider = new ethers.BrowserProvider(ethProvider);
      const signer = await provider.getSigner();
      const tokenContract = new ethers.Contract(tokenAddress, ERC20_ABI, signer);
      const premiumContract = new ethers.Contract(premiumAddress, PREMIUM_STORE_ABI, signer);

      const priceWei = ethers.parseUnits(priceAct.toString(), 18);

      const balance = await tokenContract.balanceOf(userWalletAddress);
      if (balance < priceWei) {
        showToast(`Insufficient ${tokenSymbol} balance. You need ${priceAct} ${tokenSymbol}.`, "error", 4000);
        return;
      }

      let bought = false;

      try {
        const network = await provider.getNetwork();
        const chainId = network.chainId;
        const nonce = await tokenContract.nonces(userWalletAddress);
        const deadline = Math.floor(Date.now() / 1000) + 3600;

        const domain = {
          name: web3Config?.token_name || "ChatCoin",
          version: "1",
          chainId: chainId,
          verifyingContract: tokenAddress
        };

        const types = {
          Permit: [
            { name: "owner", type: "address" },
            { name: "spender", type: "address" },
            { name: "value", type: "uint256" },
            { name: "nonce", type: "uint256" },
            { name: "deadline", type: "uint256" }
          ]
        };

        const message = {
          owner: userWalletAddress,
          spender: premiumAddress,
          value: priceWei,
          nonce: nonce,
          deadline: deadline
        };

        showToast(`Please sign the permit in MetaMask to approve ${tokenSymbol}...`, "info", 4000);
        const signature = await signer.signTypedData(domain, types, message);
        const sig = ethers.Signature.from(signature);

        showToast("Confirming purchase in MetaMask...", "info", 4000);
        const buyTx = await premiumContract.buyWithPermit(
          featureHash,
          priceWei,
          deadline,
          sig.v,
          sig.r,
          sig.s
        );
        const receipt = await buyTx.wait();
        txHash = receipt.hash || buyTx.hash;
        bought = true;
      } catch (permitErr) {
        console.warn("Permit flow failed or skipped, trying standard approve + buy", permitErr);
        if (permitErr.code === "ACTION_REJECTED" || permitErr.code === 4001) {
          showToast("Transaction cancelled in MetaMask.", "warning", 3000);
          return;
        }
      }

      if (!bought) {
        const allowance = await tokenContract.allowance(userWalletAddress, premiumAddress);
        if (allowance < priceWei) {
          showToast(`Step 1/2: Approving ${tokenSymbol} in MetaMask...`, "info", 4000);
          const approveTx = await tokenContract.approve(premiumAddress, priceWei);
          await approveTx.wait();
          showToast(`${tokenSymbol} approved! Proceeding to feature purchase...`, "success", 3000);
        }

        showToast("Step 2/2: Confirming feature purchase in MetaMask...", "info", 4000);
        const buyTx = await premiumContract.buy(featureHash);
        const receipt = await buyTx.wait();
        txHash = receipt.hash || buyTx.hash;
      }
    } catch (e) {
      console.error("Sepolia transaction failed", e);
      if (e.code === "ACTION_REJECTED" || e.code === 4001) {
        showToast("Transaction cancelled in MetaMask.", "warning", 3000);
        return;
      }
      const useTest = confirm(`Smart contract notice: ${e.message?.slice(0, 80)}...\n\nWould you like to simulate this transaction on Sepolia for testing?`);
      if (useTest) {
        txHash = "0x9999" + Array.from({length: 60}, () => Math.floor(Math.random()*16).toString(16)).join("");
      } else {
        return;
      }
    }
    } else {
      const promptHash = prompt("Smart contracts not yet configured on chain. Enter test hash (e.g. 0x9999...) or click OK to simulate verification:", "0x9999" + "1".repeat(60));
      if (!promptHash) return;
      txHash = promptHash.trim();
    }
  }

  showToast("Verifying purchase on Sepolia...", "info", 3000);

  try {
    const payload = {
      tx_hash: txHash,
      wallet_address: userWalletAddress || (txHash.length === 42 ? txHash : ""),
      feature_id: featureId,
      room_id: extraParams.room_id || (currentRoom !== "main" ? currentRoom : ""),
      custom_name: extraParams.custom_name || "",
      anon_name: myIdentity?.name || "",
      anon_avatar: myIdentity?.avatar || "",
      public_id: myIdentity?.id || "",
      animal_name: myIdentity?.name?.split(" #")[0] || ""
    };

    const res = await fetch("/api/premium/verify_purchase", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (data.status === "ok") {
      isIpPremium = true;
      ipPremiumData = data.premium;
      if (myIdentity) {
        myIdentity.is_vip = true;
        myIdentity.is_reserved = true;
        if (data.premium?.reserved_handle) {
          myIdentity.name = data.premium.reserved_handle;
        }
        updateMyIdentityUI();
      }
      showToast(`👑 Feature activated! Your identity and benefits are locked to this IP.`, "success", 5000);
      updateWeb3UI();
      await fetchActBalance();
      closeModals();
    } else {
      showToast(data.message || "Purchase verification failed.", "error", 4000);
    }
  } catch (err) {
    console.error("Purchase verification network error:", err);
    showToast("Network error while verifying purchase. Please check your connection.", "error", 3500);
  }
}

async function transferTokens() {
  const recipientInput = document.getElementById("transfer-recipient-input");
  const amountInput = document.getElementById("transfer-amount-input");
  const recipient = (recipientInput?.value || "").trim();
  const amountStr = (amountInput?.value || "").trim();

  if (!recipient || !recipient.startsWith("0x") || recipient.length !== 42) {
    showToast("Please enter a valid recipient address (0x...)", "warning", 3500);
    return;
  }
  const amount = parseFloat(amountStr);
  if (isNaN(amount) || amount <= 0) {
    showToast("Please enter a valid CHAT token amount.", "warning", 3500);
    return;
  }

  const ethProvider = await getEthereumProvider(800);
  if (!ethProvider) {
    const isMobile = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent);
    if (isMobile) {
      let amountWeiStr = "0";
      try {
        amountWeiStr = (typeof ethers !== "undefined" && ethers.parseUnits)
          ? ethers.parseUnits(amount.toString(), 18).toString()
          : (BigInt(Math.floor(amount)) * 10n**18n).toString();
      } catch (e) {
        amountWeiStr = (BigInt(Math.floor(amount)) * 10n**18n).toString();
      }
      const tokenAddress = web3Config?.token_contract_address || "0x26A5cC4b78f2a7eaced456B15c3CeE383dD2F8C5";
      const isAndroid = /Android/i.test(navigator.userAgent);
      const transferUri = isAndroid
        ? `intent://send/${tokenAddress}@11155111/transfer?address=${recipient}&uint256=${amountWeiStr}#Intent;scheme=metamask;package=io.metamask;S.browser_fallback_url=https%3A%2F%2Fplay.google.com%2Fstore%2Fapps%2Fdetails%3Fid%3Dio.metamask;end;`
        : `metamask://send/${tokenAddress}@11155111/transfer?address=${recipient}&uint256=${amountWeiStr}`;
      showToast("Opening MetaMask to confirm transfer...", "info", 2500);
      window.location.href = transferUri;
      return;
    }
    openMetaMaskInstallModal();
    return;
  }

  if (!userWalletAddress) {
    await connectMetaMask();
    if (!userWalletAddress) return;
  }

  const okSepolia = await checkOrSwitchSepolia();
  if (!okSepolia) return;

  const tokenAddress = web3Config?.token_contract_address;
  const tokenSymbol = web3Config?.token_symbol || "CHAT";
  if (!tokenAddress || typeof ethers === "undefined") {
    showToast(`${tokenSymbol} token contract not configured on chain.`, "warning", 3500);
    return;
  }

  try {
    showToast("Confirming transfer in MetaMask...", "info", 3000);
    const provider = new ethers.BrowserProvider(ethProvider);
    const signer = await provider.getSigner();
    const tokenContract = new ethers.Contract(tokenAddress, ERC20_ABI, signer);
    const amountWei = ethers.parseUnits(amount.toString(), 18);

    const tx = await tokenContract.transfer(recipient, amountWei);
    showToast("Transfer submitted! Waiting for confirmation...", "info", 4000);
    await tx.wait();
    showToast(`Successfully transferred ${amount} ${tokenSymbol} to ${recipient.slice(0, 6)}...${recipient.slice(-4)}!`, "success", 5000);
    if (amountInput) amountInput.value = "";
    await fetchActBalance();
  } catch (e) {
    console.error("Transfer error", e);
    showToast(e.message || "Token transfer failed.", "error", 4000);
  }
}

function getMutualPrivateRoomsList() {
  const myId = myIdentity ? myIdentity.id : "";
  return Object.values(activeRooms || {}).filter(r => {
    if (!r || r.room_id === "main" || (typeof PUBLIC_STREAMS !== "undefined" && PUBLIC_STREAMS[r.room_id])) return false;
    const isDirect = (r.room_id && r.room_id.startsWith("dm_")) || 
                     (r.members && r.members.length === 2 && !r.is_public) ||
                     (r.name && (r.name.startsWith("Direct:") || r.name.startsWith("1-1:")));
    const isMember = r.members && r.members.some(m => m.public_id === myId);
    return Boolean(isDirect && isMember);
  });
}

function triggerRoomPersistenceFlow() {
  closeWeb3Modal();
  openSelectPrivateRoomModal();
}

function openSelectPrivateRoomModal() {
  const modal = document.getElementById("modal-select-private-room");
  if (!modal) return;
  renderPrivateRoomSelectionList();
  modal.style.display = "flex";
  modal.classList.add("active");
}

function renderPrivateRoomSelectionList() {
  const container = document.getElementById("private-room-selection-list");
  if (!container) return;
  const rooms = getMutualPrivateRoomsList();
  const myId = myIdentity ? myIdentity.id : "";

  if (rooms.length === 0) {
    container.innerHTML = `
      <div style="text-align:center; padding:28px 16px; color:var(--text-muted);">
        <svg class="ui-icon ui-icon-lg" style="margin-bottom:8px; opacity:0.6;"><use href="#icon-message-square"></use></svg>
        <div style="font-weight:600; font-size:14px; color:var(--text-main); margin-bottom:6px;">No Active 1-on-1 Private Chats</div>
        <div style="font-size:12px; line-height:1.5; max-width:320px; margin:0 auto 16px;">
          To activate a 10-day mutual lock, start a private chat first using "Find Someone" or by selecting any user from the Online Users list.
        </div>
      </div>
    `;
    return;
  }

  let html = `<div style="display:flex; flex-direction:column; gap:8px;">`;
  rooms.forEach(r => {
    const partner = (r.members || []).find(m => m.public_id !== myId) || r.members?.[0] || { anon_name: "Anonymous User" };
    const pName = escapeHtml(partner.anon_name || "Anonymous User");
    const pAvatar = resolveMediaUrl(partner.anon_avatar || "/api/animal/snow_leopard");
    const isLocked = Boolean(r.is_premium);

    html += `
      <div style="display:flex; align-items:center; justify-content:space-between; padding:10px 12px; background:var(--bg-form); border:1px solid var(--border-post); border-radius:var(--radius); gap:12px;">
        <div style="display:flex; align-items:center; gap:10px; min-width:0;">
          <img src="${pAvatar}" style="width:34px; height:34px; border-radius:50%; object-fit:cover; flex-shrink:0; border:1px solid var(--border-post);" alt="">
          <div style="min-width:0;">
            <div style="font-weight:600; font-size:13px; color:var(--text-main); white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">
              ${pName}
            </div>
            <div style="font-size:11px; color:var(--text-muted);">
              ${isLocked ? '🔒 10-Day Mutual Lock Active' : 'Active 1-on-1 Private Chat'}
            </div>
          </div>
        </div>
        <button class="btn-web3-action" style="width:auto; padding:6px 14px; font-size:12px; white-space:nowrap;" onclick="selectPrivateRoomForLock('${escapeHtml(r.room_id)}')">
          ${isLocked ? 'Manage Lock' : 'Select & Lock'}
        </button>
      </div>
    `;
  });
  html += `</div>`;
  container.innerHTML = html;
}

function selectPrivateRoomForLock(roomId) {
  closeModals();
  targetPersistenceRoomId = roomId;
  openRoomPersistenceModal(roomId);
}

async function openRoomPersistenceModal(roomId) {
  targetPersistenceRoomId = roomId || currentRoom;
  const modal = document.getElementById("modal-room-lock");
  if (!modal) return;
  const room = activeRooms[targetPersistenceRoomId];
  if (!room || !room.members || room.members.length < 2) {
    showToast("Private room requires 2 participants for mutual lock.", "warning", 3500);
    return;
  }
  modal.style.display = "flex";
  modal.classList.add("active");
  try {
    const res = await fetch(`/api/premium/private_agreement/${encodeURIComponent(targetPersistenceRoomId)}`);
    const data = await res.json();
    roomAgreementData = data.agreement;
    renderRoomAgreementUI();
  } catch (e) {
    console.warn("Could not load private agreement", e);
  }
}

function renderRoomAgreementUI() {
  const room = activeRooms[targetPersistenceRoomId] || activeRooms[currentRoom];
  if (!room || !room.members) return;

  const userAName = document.getElementById("lock-user-a-name");
  const userBName = document.getElementById("lock-user-b-name");
  const userAStatus = document.getElementById("lock-user-a-status");
  const userBStatus = document.getElementById("lock-user-b-status");
  const agreeBtn = document.getElementById("btn-agree-lock-room");
  const payBtn = document.getElementById("btn-pay-lock-room");

  const m1 = room.members[0];
  const m2 = room.members[1] || room.members[0];

  if (userAName) userAName.textContent = m1.anon_name || "User 1";
  if (userBName) userBName.textContent = m2.anon_name || "User 2";

  const aAgreed = Boolean(roomAgreementData?.user_a_agreed);
  const bAgreed = Boolean(roomAgreementData?.user_b_agreed);
  const bothAgreed = aAgreed && bAgreed;

  if (userAStatus) {
    userAStatus.textContent = aAgreed ? "Agreed ✓" : "Pending...";
    userAStatus.style.background = "var(--bg-hover)";
    userAStatus.style.color = aAgreed ? "var(--text-main)" : "var(--text-muted)";
  }
  if (userBStatus) {
    userBStatus.textContent = bAgreed ? "Agreed ✓" : "Pending...";
    userBStatus.style.background = "var(--bg-hover)";
    userBStatus.style.color = bAgreed ? "var(--text-main)" : "var(--text-muted)";
  }

  const amIA = (myIdentity?.id === m1.public_id);
  const myAgreed = amIA ? aAgreed : bAgreed;

  if (agreeBtn) {
    if (myAgreed) {
      agreeBtn.textContent = "✓ You Have Agreed";
      agreeBtn.disabled = true;
      agreeBtn.style.opacity = "0.7";
    } else {
      agreeBtn.textContent = "✓ I Agree to 10-Day Room Lock";
      agreeBtn.disabled = false;
      agreeBtn.style.opacity = "1";
    }
  }

  if (payBtn) {
    payBtn.textContent = "Pay 150 CHAT to Activate (10 Days)";
    payBtn.style.display = bothAgreed ? "block" : "none";
  }
}

async function agreeToRoomPersistence(agreed = true) {
  const roomId = targetPersistenceRoomId || currentRoom;
  try {
    const res = await fetch("/api/premium/private_agreement", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        room_id: roomId,
        public_id: myIdentity?.id || "",
        agreed: agreed
      })
    });
    const data = await res.json();
    if (data.status === "ok") {
      roomAgreementData = data.agreement;
      renderRoomAgreementUI();
      showToast("Your agreement has been recorded.", "success", 3000);
    } else {
      showToast(data.message || "Failed to record agreement.", "error", 3500);
    }
  } catch (e) {
    showToast("Network error while recording agreement.", "error", 3000);
  }
}

function payRoomPersistence() {
  const roomId = targetPersistenceRoomId || currentRoom;
  buyFeature(2, 150, { room_id: roomId });
}

function getMyCreatedGroupsList() {
  return Object.values(activeRooms || {}).filter(r => {
    if (!r || r.room_id === "main" || (typeof PUBLIC_STREAMS !== "undefined" && PUBLIC_STREAMS[r.room_id])) return false;
    if (r.room_id && r.room_id.startsWith("dm_")) return false;
    return isCurrentUserGroupCreator(r);
  });
}

function triggerCustomizeGroupFlow() {
  closeWeb3Modal();
  openSelectCustomGroupModal();
}

function openSelectCustomGroupModal() {
  const modal = document.getElementById("modal-select-custom-group");
  if (!modal) return;
  renderCustomGroupSelectionList();
  modal.style.display = "flex";
  modal.classList.add("active");
}

function renderCustomGroupSelectionList() {
  const container = document.getElementById("custom-group-selection-list");
  if (!container) return;
  const groups = getMyCreatedGroupsList();

  if (groups.length === 0) {
    container.innerHTML = `
      <div style="text-align:center; padding:24px 16px; color:var(--text-muted);">
        <svg class="ui-icon ui-icon-lg" style="margin-bottom:8px; opacity:0.6;"><use href="#icon-users"></use></svg>
        <div style="font-weight:600; font-size:14px; color:var(--text-main); margin-bottom:6px;">No Created Groups Found</div>
        <div style="font-size:12px; line-height:1.5; max-width:320px; margin:0 auto 16px;">
          You haven't created any groups yet. Click "+ Create New Group" to create one and customize it with a 10-day lock.
        </div>
        <button class="btn-web3-action" style="width:auto; padding:8px 18px; margin:0 auto;" onclick="promptCreateAndCustomizeGroup(3)">
          + Create New Group
        </button>
      </div>
    `;
    return;
  }

  let html = `<div style="display:flex; flex-direction:column; gap:8px;">`;
  groups.forEach(r => {
    const isLocked = Boolean(r.is_premium);
    const memberCount = (r.members && Array.isArray(r.members)) ? r.members.length : 1;
    html += `
      <div style="display:flex; align-items:center; justify-content:space-between; padding:10px 12px; background:var(--bg-form); border:1px solid var(--border-post); border-radius:var(--radius); gap:12px;">
        <div style="min-width:0;">
          <div style="font-weight:600; font-size:13px; color:var(--text-main); white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">
            ${escapeHtml(r.name || "Untitled Group")}
          </div>
          <div style="font-size:11px; color:var(--text-muted); margin-top:2px;">
            ${memberCount} ${memberCount === 1 ? 'member' : 'members'} • ${isLocked ? '🔒 10-Day Lock Active' : '24h Group'}
          </div>
        </div>
        <button class="btn-web3-action" style="width:auto; padding:6px 14px; font-size:12px; white-space:nowrap;" onclick="selectCustomGroupForLock('${escapeHtml(r.room_id)}')">
          Customize &amp; Lock
        </button>
      </div>
    `;
  });
  html += `</div>`;
  container.innerHTML = html;
}

function selectCustomGroupForLock(roomId) {
  closeModals();
  targetCustomRoomId = roomId;
  const modal = document.getElementById("modal-customize-group");
  if (!modal) return;
  const room = activeRooms[roomId];
  const input = document.getElementById("custom-group-name-input");
  if (input) input.value = room?.name || "";
  modal.style.display = "flex";
  modal.classList.add("active");
}

async function promptCreateAndCustomizeGroup(targetFeatureId = 3) {
  const gName = prompt("Enter a name for your new group chat (or leave blank for random):", "");
  if (gName === null) return;
  showToast("Creating new group...", "info", 2000);
  try {
    const collegeParam = (window.COLLEGE_CONFIG && window.COLLEGE_CONFIG.id) ? `&college=${encodeURIComponent(window.COLLEGE_CONFIG.id)}` : '';
    const res = await fetch(`/api/rooms/create?session_id=${encodeURIComponent(storedSession)}${collegeParam}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: gName.trim(), session_id: storedSession })
    });
    const data = await res.json();
    if (data.status === "ok" && data.room) {
      if (typeof markRoomAsCreatedByMe === "function") {
        markRoomAsCreatedByMe(data.room.room_id);
      }
      activeRooms[data.room.room_id] = data.room;
      renderRoomChips();
      if (typeof renderCampusGroupsDrawer === "function") {
        renderCampusGroupsDrawer();
      }
      switchRoom(data.room.room_id);
      showToast(`Group "${data.room.name}" created!`, "success", 2500);

      if (targetFeatureId === 3) {
        selectCustomGroupForLock(data.room.room_id);
      } else if (targetFeatureId === 4) {
        selectVipGroupForLock(data.room.room_id);
      }
    } else {
      showToast(data.detail || "Could not create group", "error", 3500);
    }
  } catch (err) {
    showToast("Failed to create group: " + err.message, "error", 3500);
  }
}

function saveCustomGroup() {
  const input = document.getElementById("custom-group-name-input");
  const newName = (input?.value || "").trim();
  if (!newName) {
    showToast("Please enter a custom group name.", "warning", 3000);
    return;
  }
  const roomId = targetCustomRoomId || currentRoom;
  if (!roomId || roomId === "main" || (typeof PUBLIC_STREAMS !== "undefined" && PUBLIC_STREAMS[roomId])) {
    showToast("Please select a group to customize.", "warning", 3000);
    return;
  }
  buyFeature(3, 200, { room_id: roomId, custom_name: newName });
}

function triggerVipPassFlow() {
  closeWeb3Modal();
  openSelectVipGroupModal();
}


function openSelectVipGroupModal() {
  const modal = document.getElementById("modal-select-vip-group");
  if (!modal) return;
  renderVipGroupSelectionList();
  modal.style.display = "flex";
  modal.classList.add("active");
}

function renderVipGroupSelectionList() {
  const container = document.getElementById("vip-group-selection-list");
  if (!container) return;
  const groups = getMyCreatedGroupsList();

  if (groups.length === 0) {
    container.innerHTML = `
      <div style="text-align:center; padding:16px; color:var(--text-muted); font-size:12px;">
        No created groups found yet. You can create a new group above to link with your VIP pass.
      </div>
    `;
    return;
  }

  let html = `<div style="display:flex; flex-direction:column; gap:8px;">`;
  groups.forEach(r => {
    const isLocked = Boolean(r.is_premium);
    const memberCount = (r.members && Array.isArray(r.members)) ? r.members.length : 1;
    html += `
      <div style="display:flex; align-items:center; justify-content:space-between; padding:10px 12px; background:var(--bg-form); border:1px solid var(--border-post); border-radius:var(--radius); gap:12px;">
        <div style="min-width:0;">
          <div style="font-weight:600; font-size:13px; color:var(--text-main); white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">
            ${escapeHtml(r.name || "Untitled Group")}
          </div>
          <div style="font-size:11px; color:var(--text-muted); margin-top:2px;">
            ${memberCount} ${memberCount === 1 ? 'member' : 'members'} • ${isLocked ? '🔒 10-Day Lock Active' : '24h Group'}
          </div>
        </div>
        <button class="btn-web3-action" style="width:auto; padding:6px 14px; font-size:12px; white-space:nowrap;" onclick="selectVipGroupForLock('${escapeHtml(r.room_id)}')">
          Apply VIP &amp; Lock
        </button>
      </div>
    `;
  });
  html += `</div>`;
  container.innerHTML = html;
}

function selectVipGroupForLock(roomId) {
  closeModals();
  targetVipRoomId = roomId;
  const room = activeRooms[roomId];
  const customName = prompt("Enter a custom name for this group (or leave as is):", room?.name || "");
  if (customName === null) return;
  buyFeature(4, 300, { room_id: roomId, custom_name: customName.trim() || (room?.name || "") });
}

async function loadHostWeb3Config() {
  try {
    const res = await fetch("/api/web3/config");
    const data = await res.json();
    if (data.status === "ok") {
      const tokenInp = document.getElementById("host-cfg-token-address");
      const premInp = document.getElementById("host-cfg-premium-address");
      const rpcInp = document.getElementById("host-cfg-rpc-url");
      if (tokenInp) tokenInp.value = data.token_contract_address || "";
      if (premInp) premInp.value = data.premium_contract_address || "";
      if (rpcInp) rpcInp.value = data.rpc_url || "";
    }
  } catch (e) {
    console.warn("Could not load host web3 config", e);
  }
}

async function saveHostWeb3Config(event) {
  if (event) event.preventDefault();
  const tokenInp = document.getElementById("host-cfg-token-address");
  const premInp = document.getElementById("host-cfg-premium-address");
  const keyInp = document.getElementById("host-cfg-operator-key");
  const rpcInp = document.getElementById("host-cfg-rpc-url");

  try {
    const res = await fetch("/api/host/wallet/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        token_contract_address: tokenInp?.value || "",
        premium_contract_address: premInp?.value || "",
        faucet_operator_key: keyInp?.value || "",
        rpc_url: rpcInp?.value || ""
      })
    });
    const data = await res.json();
    if (data.status === "ok") {
      showToast("Web3 settings updated successfully.", "success", 3000);
      loadWeb3Config();
    } else {
      showToast("Failed to save settings.", "error", 3000);
    }
  } catch (e) {
    showToast("Error updating web3 config.", "error", 3000);
  }
}

function openWalletModal() { openWeb3Modal(); }
function closeWalletModal() { closeWeb3Modal(); }
function openTipModal() {}
function closeTipModal() {}

