// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

/**
 * @title AfterClass Token ($AFTER) - Free Testnet Utility Token
 * @dev ERC-20 testnet token with built-in free faucet, tipping, and burn mechanisms
 * for the AfterClass anonymous campus platform.
 * 
 * IMPORTANT: This token is intended SOLELY for testnet deployment (e.g. Ethereum Sepolia
 * or Base Sepolia). It holds ZERO financial value and testnet tokens are distributed for free.
 */
contract AfterClassToken {
    string public name = "AfterClass Token";
    string public symbol = "AFTER";
    uint8 public constant decimals = 18;
    uint256 public totalSupply;

    address public owner;

    // Faucet parameters (100 free tokens per claim, 10-minute cooldown on testnet)
    uint256 public constant FAUCET_AMOUNT = 100 * 10**18;
    uint256 public faucetCooldown = 10 minutes;
    mapping(address => uint256) public lastFaucetClaim;

    // Balances and allowances
    mapping(address => uint256) private _balances;
    mapping(address => mapping(address => uint256)) private _allowances;

    // Events
    event Transfer(address indexed from, address indexed to, uint256 value);
    event Approval(address indexed owner, address indexed spender, uint256 value);
    event FaucetClaimed(address indexed recipient, uint256 amount);
    event PostTipped(
        address indexed from,
        address indexed to,
        uint256 amount,
        uint256 indexed postNum,
        string note
    );
    event TokensBurnedForPerk(
        address indexed user,
        uint256 amount,
        string perkName,
        uint256 postNum
    );

    modifier onlyOwner() {
        require(msg.sender == owner, "Only contract owner can execute");
        _;
    }

    constructor() {
        owner = msg.sender;
        // Mint initial test reserve of 1,000,000 $AFTER to contract creator
        _mint(msg.sender, 1_000_000 * 10**18);
    }

    // --- Standard ERC-20 Functions ---

    function balanceOf(address account) external view returns (uint256) {
        return _balances[account];
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        _transfer(msg.sender, to, amount);
        return true;
    }

    function allowance(address tokenOwner, address spender) external view returns (uint256) {
        return _allowances[tokenOwner][spender];
    }

    function approve(address spender, uint256 amount) external returns (bool) {
        _approve(msg.sender, spender, amount);
        return true;
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        uint256 currentAllowance = _allowances[from][msg.sender];
        require(currentAllowance >= amount, "ERC20: insufficient allowance");
        unchecked {
            _approve(from, msg.sender, currentAllowance - amount);
        }
        _transfer(from, to, amount);
        return true;
    }

    // --- Testnet Faucet (Free for any student / user) ---

    /**
     * @dev Claim 100 free $AFTER testnet tokens.
     * Accessible to any wallet with zero fees (only minimal testnet gas).
     */
    function claimFaucet() external returns (bool) {
        require(
            block.timestamp >= lastFaucetClaim[msg.sender] + faucetCooldown,
            "Faucet cooldown active. Please wait before claiming again."
        );
        lastFaucetClaim[msg.sender] = block.timestamp;
        _mint(msg.sender, FAUCET_AMOUNT);
        emit FaucetClaimed(msg.sender, FAUCET_AMOUNT);
        return true;
    }

    /**
     * @dev Returns remaining seconds before caller can claim from faucet again.
     */
    function faucetRemainingCooldown(address user) external view returns (uint256) {
        if (block.timestamp >= lastFaucetClaim[user] + faucetCooldown) {
            return 0;
        }
        return (lastFaucetClaim[user] + faucetCooldown) - block.timestamp;
    }

    // --- In-Chat Features & Tipping ---

    /**
     * @dev Tip an anonymous post author directly on-chain.
     */
    function tipPost(
        address recipient,
        uint256 amount,
        uint256 postNum,
        string calldata note
    ) external returns (bool) {
        require(recipient != address(0), "Cannot tip zero address");
        require(recipient != msg.sender, "Cannot tip yourself");
        require(amount > 0, "Tip amount must be greater than zero");

        _transfer(msg.sender, recipient, amount);
        emit PostTipped(msg.sender, recipient, amount, postNum, note);
        return true;
    }

    /**
     * @dev Burn testnet tokens to unlock premium platform perks (e.g. VIP badge, spotlight pin).
     */
    function burnForPerk(
        uint256 amount,
        string calldata perkName,
        uint256 postNum
    ) external returns (bool) {
        require(amount > 0, "Amount must be greater than zero");
        _burn(msg.sender, amount);
        emit TokensBurnedForPerk(msg.sender, amount, perkName, postNum);
        return true;
    }

    // --- Admin / Host Configurations ---

    function setFaucetCooldown(uint256 newCooldownSeconds) external onlyOwner {
        faucetCooldown = newCooldownSeconds;
    }

    function airdropTokens(address[] calldata recipients, uint256 amountEach) external onlyOwner {
        for (uint256 i = 0; i < recipients.length; i++) {
            _mint(recipients[i], amountEach);
        }
    }

    // --- Internal Helpers ---

    function _transfer(address from, address to, uint256 amount) internal {
        require(from != address(0), "ERC20: transfer from zero address");
        require(to != address(0), "ERC20: transfer to zero address");
        require(_balances[from] >= amount, "ERC20: transfer amount exceeds balance");

        unchecked {
            _balances[from] -= amount;
            _balances[to] += amount;
        }
        emit Transfer(from, to, amount);
    }

    function _mint(address account, uint256 amount) internal {
        require(account != address(0), "ERC20: mint to zero address");
        totalSupply += amount;
        unchecked {
            _balances[account] += amount;
        }
        emit Transfer(address(0), account, amount);
    }

    function _burn(address account, uint256 amount) internal {
        require(account != address(0), "ERC20: burn from zero address");
        require(_balances[account] >= amount, "ERC20: burn amount exceeds balance");

        unchecked {
            _balances[account] -= amount;
            totalSupply -= amount;
        }
        emit Transfer(account, address(0), amount);
    }

    function _approve(address tokenOwner, address spender, uint256 amount) internal {
        require(tokenOwner != address(0), "ERC20: approve from zero address");
        require(spender != address(0), "ERC20: approve to zero address");

        _allowances[tokenOwner][spender] = amount;
        emit Approval(tokenOwner, spender, amount);
    }
}
