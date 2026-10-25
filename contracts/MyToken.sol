// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import "@openzeppelin/contracts/access/Ownable.sol";

/**
 * @title AfterClassToken (ACT)
 * @dev Educational and in-app utility token for the AfterClass anonymous campus platform.
 * Total Fixed Supply: 1,000,000 ACT (18 decimals).
 * Initial supply minted entirely to deployer on Ethereum Sepolia Testnet.
 */
contract AfterClassToken is ERC20, Ownable {
    uint256 public constant TOTAL_SUPPLY = 1_000_000 * 10**18;

    constructor() ERC20("AfterClass Token", "ACT") Ownable(msg.sender) {
        _mint(msg.sender, TOTAL_SUPPLY);
    }

    /**
     * @dev Convenience helper to check token balance in human-readable whole tokens.
     */
    function balanceInWholeTokens(address account) external view returns (uint256) {
        return balanceOf(account) / 10**18;
    }
}
