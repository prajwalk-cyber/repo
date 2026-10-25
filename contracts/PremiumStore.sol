// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import "@openzeppelin/contracts/token/ERC20/extensions/IERC20Permit.sol";
import "@openzeppelin/contracts/access/Ownable.sol";

contract PremiumStore is Ownable {
    using SafeERC20 for IERC20;

    IERC20 public immutable token;
    address public treasury;

    struct Feature {
        uint256 price;
        uint32 durationSeconds; // 0 = lifetime
        bool active;
    }

    mapping(bytes32 => Feature) public features;
    mapping(address => mapping(bytes32 => uint64)) public expiresAt;

    event Purchased(address indexed user, bytes32 indexed featureId, uint256 price, uint64 expiresAt);
    event FeatureUpdated(bytes32 indexed featureId, uint256 price, uint32 duration, bool active);
    event TreasuryUpdated(address indexed oldTreasury, address indexed newTreasury);

    constructor(IERC20 _token, address _treasury) Ownable(msg.sender) {
        require(address(_token) != address(0), "Invalid token");
        require(_treasury != address(0), "Invalid treasury");
        token = _token;
        treasury = _treasury;
    }

    function setTreasury(address _treasury) external onlyOwner {
        require(_treasury != address(0), "Invalid treasury");
        emit TreasuryUpdated(treasury, _treasury);
        treasury = _treasury;
    }

    function setFeature(bytes32 id, uint256 price, uint32 duration, bool active) external onlyOwner {
        features[id] = Feature(price, duration, active);
        emit FeatureUpdated(id, price, duration, active);
    }

    function setFeatureActive(bytes32 id, bool active) external onlyOwner {
        features[id].active = active;
        emit FeatureUpdated(id, features[id].price, features[id].durationSeconds, active);
    }

    function buy(bytes32 featureId) public {
        _executePurchase(msg.sender, featureId);
    }

    // Direct caller permit: safe against front-running / already-submitted permits
    function buyWithPermit(
        bytes32 featureId,
        uint256 value,
        uint256 deadline,
        uint8 v,
        bytes32 r,
        bytes32 s
    ) external {
        Feature memory f = features[featureId];
        require(f.active, "Unknown or inactive feature");
        require(value >= f.price, "Permit value below price");

        // Try permit if current allowance is insufficient
        if (token.allowance(msg.sender, address(this)) < f.price) {
            try IERC20Permit(address(token)).permit(msg.sender, address(this), value, deadline, v, r, s) {}
            catch {}
        }

        _executePurchase(msg.sender, featureId);
    }

    // Optional: Backend Relayer gasless support (backend calls this, pays ETH gas, user only signs permit)
    function buyWithPermitFor(
        address user,
        bytes32 featureId,
        uint256 value,
        uint256 deadline,
        uint8 v,
        bytes32 r,
        bytes32 s
    ) external {
        Feature memory f = features[featureId];
        require(f.active, "Unknown or inactive feature");
        require(value >= f.price, "Permit value below price");

        if (token.allowance(user, address(this)) < f.price) {
            try IERC20Permit(address(token)).permit(user, address(this), value, deadline, v, r, s) {}
            catch {}
        }

        _executePurchase(user, featureId);
    }

    function _executePurchase(address user, bytes32 featureId) internal {
        Feature memory f = features[featureId];
        require(f.active, "Unknown or inactive feature");
        require(expiresAt[user][featureId] != type(uint64).max, "Already lifetime feature");

        token.safeTransferFrom(user, treasury, f.price);

        uint64 base = expiresAt[user][featureId] > block.timestamp
            ? expiresAt[user][featureId]
            : uint64(block.timestamp);

        uint64 newExpiry = f.durationSeconds == 0 ? type(uint64).max : base + f.durationSeconds;
        expiresAt[user][featureId] = newExpiry;

        emit Purchased(user, featureId, f.price, newExpiry);
    }

    function hasFeature(address user, bytes32 featureId) external view returns (bool) {
        return expiresAt[user][featureId] > block.timestamp;
    }
}
