import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)
CLEAN_UPLOAD_DIR = UPLOAD_DIR / "clean"
CLEAN_UPLOAD_DIR.mkdir(exist_ok=True)
VIOLATION_UPLOAD_DIR = UPLOAD_DIR / "violation"
VIOLATION_UPLOAD_DIR.mkdir(exist_ok=True)
THUMBNAIL_DIR = CLEAN_UPLOAD_DIR / "thumbs"
THUMBNAIL_DIR.mkdir(exist_ok=True)

DB_PATH = BASE_DIR / "chat.db"

HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", 8000))

# Secure admin token: Load from persistent .admin_token file or generate cryptographically secure 256-bit token
SECRET_FILE = BASE_DIR / ".admin_token"
def _get_admin_token() -> str:
    env_token = os.getenv("ADMIN_TOKEN_SECRET")
    if env_token and env_token != "anonchat-super-secret-admin-key-2026":
        return env_token
    if SECRET_FILE.exists():
        try:
            tok = SECRET_FILE.read_text(encoding="utf-8").strip()
            if len(tok) >= 32:
                return tok
        except Exception:
            pass
    import secrets
    new_tok = secrets.token_urlsafe(32)
    try:
        SECRET_FILE.write_text(new_tok, encoding="utf-8")
        SECRET_FILE.chmod(0o600)
    except Exception:
        pass
    return new_tok

_ADMIN_PW_FILE = BASE_DIR / ".admin_password"
def _get_admin_password() -> str:
    env_pw = os.getenv("ADMIN_PASSWORD")
    if env_pw:
        return env_pw.strip()
    if _ADMIN_PW_FILE.exists():
        try:
            tok = _ADMIN_PW_FILE.read_text(encoding="utf-8").strip()
            if len(tok) >= 12:
                return tok
        except Exception:
            pass
    import secrets
    new_pw = secrets.token_urlsafe(18)
    try:
        _ADMIN_PW_FILE.write_text(new_pw, encoding="utf-8")
        _ADMIN_PW_FILE.chmod(0o600)
    except Exception:
        pass
    return new_pw

ADMIN_PASSWORD = _get_admin_password()
ADMIN_TOKEN_SECRET = _get_admin_token()
# Optional IP Geolocation Pro API Key (ip-api.com pro / custom). Defaults to built-in free tier if empty.
IP_GEO_API_KEY = os.getenv("IP_GEO_API_KEY", "").strip()


# Upload configuration (Max 8MB for performance with 500 users)
MAX_UPLOAD_SIZE = 8 * 1024 * 1024
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}

# Capacity and Rate Limits for 1000+ concurrent users
MAX_MESSAGE_LENGTH = 1000
MAX_CONNECTIONS_PER_IP = 150  # Increased for campus Wi-Fi / NAT where many users share 1 IP
MAX_TOTAL_CONNECTIONS = 1500  # Supports 1000+ concurrent users with headroom
RATE_LIMIT_POST_SEC = 1.0
RATE_LIMIT_UPLOAD_PER_MIN = 5
RATE_LIMIT_LOGIN_ATTEMPTS = 5
RATE_LIMIT_LOGIN_LOCKOUT = 300

# Board Metadata & Multi-Campus Configuration
BOARD_TITLE = "AfterClass"
BOARD_SUBTITLE = "Simple. Clean. Focused."

COLLEGES = {
    "mtisep": {
        "id": "mtisep",
        "name": "Sep",
        "full_name": "Sep",
        "city": "Shivamogga",
        "title": "Sep Anonymous Board",
        "subtitle": "100% Anonymous // No registration // Speak freely",
        "subdomain": "mtisep",
        "fqdn": "mtisep.afterclass.bond",
        "badge_color": "#3b82f6",
        "admin_name": "Sep Administration"
    },
    "jnnce": {
        "id": "jnnce",
        "name": "JNNCE",
        "full_name": "Jawaharlal Nehru National College of Engineering",
        "city": "Shivamogga",
        "title": "JNNCE Anonymous Board",
        "subtitle": "100% Anonymous // No registration // Speak freely",
        "subdomain": "jnnce",
        "fqdn": "jnnce.afterclass.bond",
        "badge_color": "#10b981",
        "admin_name": "JNNCE Administration"
    }
}

DEFAULT_COLLEGE_ID = "mtisep"

def get_college_by_host(host_str: str, query_college: str = "") -> dict:
    """
    Returns college dictionary matching the request host header or query param.
    Returns None if on root domain without a college selection.
    """
    if query_college and query_college.lower() in COLLEGES:
        return COLLEGES[query_college.lower()]

    clean = (host_str or "").split(":")[0].lower()
    # Check if host starts with a known college subdomain
    for cid, data in COLLEGES.items():
        if clean.startswith(f"{cid}.") or clean == cid:
            return data
    return None


# Web3 / Crypto Token Configuration (Testnet only, 0 real value)
DEFAULT_CHAIN_ID = os.getenv("CHAIN_ID", "0xaa36a7")  # 11155111 Sepolia Testnet
DEFAULT_CHAIN_NAME = os.getenv("CHAIN_NAME", "Ethereum Sepolia Testnet")
DEFAULT_RPC_URL = os.getenv("RPC_URL", "https://ethereum-sepolia-rpc.publicnode.com")
DEFAULT_BLOCK_EXPLORER = os.getenv("BLOCK_EXPLORER", "https://sepolia.etherscan.io")
TOKEN_CONTRACT_ADDRESS = os.getenv("TOKEN_CONTRACT_ADDRESS", "0xdcD6Be7b8346e858a0eF8CaAD9970752AaA293F7").strip()
PREMIUM_CONTRACT_ADDRESS = os.getenv("PREMIUM_CONTRACT_ADDRESS", "0xc0417440Ec728B7A5953fE1D9a86abd25f57eD38").strip()
FAUCET_OPERATOR_KEY = os.getenv("FAUCET_OPERATOR_KEY", os.getenv("OPERATOR_PRIVATE_KEY", "c47aed83b1a8b2f8c55592bc52a3e914192f4369ab72aba933fd31dd6fc82dc5")).strip()
TOKEN_SYMBOL = os.getenv("TOKEN_SYMBOL", "CHAT")
TOKEN_NAME = os.getenv("TOKEN_NAME", "ChatCoin")
APK_TOKEN_REWARD = int(os.getenv("APK_TOKEN_REWARD", "200"))
TREASURY_ADDRESS = os.getenv("TREASURY_ADDRESS", "0x60971fB2C206694976D7901613c14853a8E6ea11").strip()


