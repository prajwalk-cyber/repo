// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import "@openzeppelin/contracts/access/Ownable.sol";

/**
 * @title PremiumAccess
 * @dev Manages feature pricing in ACT, receives payments, and records premium feature expiry.
 * Emits on-chain events that the AfterClass backend verifies via Sepolia RPC.
 */
contract PremiumAccess is Ownable {
    IERC20 public immutable actToken;
    address public treasury;

    struct Feature {
        uint256 price;      // In wei (ACT * 10**18)
        uint256 duration;   // Duration in seconds (e.g. 10 days = 864,000s; 30 days = 2,592,000s)
        bool active;
        string name;
    }

    // featureId => Feature details
    mapping(uint256 => Feature) public features;

    // userAddress => featureId => expiration timestamp
    mapping(address => mapping(uint256 => uint256)) public userAccess;

    event FeatureConfigured(uint256 indexed featureId, string name, uint256 price, uint256 duration, bool active);
    event FeaturePurchased(address indexed buyer, uint256 indexed featureId, uint256 expiresAt, uint256 cost);
    event TreasuryUpdated(address indexed oldTreasury, address indexed newTreasury);

    constructor(address _actToken) Ownable(msg.sender) {
        require(_actToken != address(0), "Invalid token address");
        actToken = IERC20(_actToken);
        treasury = msg.sender;

        // Pre-configure default campus features:
        // Feature 1: Permanent Username & Profile Lock (30 days, 100 ACT)
        features[1] = Feature(100 * 10**18, 30 days, true, "Permanent Username Lock (30 Days)");
        emit FeatureConfigured(1, "Permanent Username Lock (30 Days)", 100 * 10**18, 30 days, true);

        // Feature 2: 10-Day Persistent Private Chat (10 days, 50 ACT)
        features[2] = Feature(50 * 10**18, 10 days, true, "10-Day Persistent Private Chat");
        emit FeatureConfigured(2, "10-Day Persistent Private Chat", 50 * 10**18, 10 days, true);

        // Feature 3: Custom Group Name & 10-Day Group Persistence (10 days, 75 ACT)
        features[3] = Feature(75 * 10**18, 10 days, true, "Custom Group 10-Day Persistence");
        emit FeatureConfigured(3, "Custom Group 10-Day Persistence", 75 * 10**18, 10 days, true);

        // Feature 4: AI Premium Chat Access (30 days, 100 ACT)
        features[4] = Feature(100 * 10**18, 30 days, true, "AI Premium Chat Access (30 Days)");
        emit FeatureConfigured(4, "AI Premium Chat Access (30 Days)", 100 * 10**18, 30 days, true);
    }

    function setTreasury(address _newTreasury) external onlyOwner {
        require(_newTreasury != address(0), "Invalid treasury address");
        address old = treasury;
        treasury = _newTreasury;
        emit TreasuryUpdated(old, _newTreasury);
    }

    function setFeature(
        uint256 featureId,
        string calldata name,
        uint256 price,
        uint256 duration,
        bool active
    ) external onlyOwner {
        features[featureId] = Feature(price, duration, active, name);
        emit FeatureConfigured(featureId, name, price, duration, active);
    }

    /**
     * @dev User buys a feature by paying the required ACT tokens.
     * Tokens are transferred to the treasury address for recycling into the faucet.
     */
    function buyFeature(uint256 featureId) external {
        Feature memory f = features[featureId];
        require(f.active, "Feature is currently disabled");
        require(actToken.balanceOf(msg.sender) >= f.price, "Insufficient ACT balance");

        // Transfer ACT from user to treasury wallet
        require(actToken.transferFrom(msg.sender, treasury, f.price), "ACT token transfer failed");

        uint256 currentExpiry = userAccess[msg.sender][featureId];
        uint256 start = currentExpiry > block.timestamp ? currentExpiry : block.timestamp;
        uint256 newExpiry = start + f.duration;
        userAccess[msg.sender][featureId] = newExpiry;

        emit FeaturePurchased(msg.sender, featureId, newExpiry, f.price);
    }

    /**
     * @dev Check if a given user currently has active access to a feature.
     */
    function hasAccess(address user, uint256 featureId) external view returns (bool) {
        return userAccess[user][featureId] > block.timestamp;
    }

    /**
     * @dev Get timestamp when feature access expires for a user (0 if not purchased/expired).
     */
    function getAccessExpiry(address user, uint256 featureId) external view returns (uint256) {
        return userAccess[user][featureId];
    }
}
