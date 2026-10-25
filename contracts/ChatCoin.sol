// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import "@openzeppelin/contracts/token/ERC20/extensions/ERC20Permit.sol";
import "@openzeppelin/contracts/access/Ownable.sol";

contract ChatCoin is ERC20, ERC20Permit, Ownable {
    constructor(address treasury)
        ERC20("ChatCoin", "CHAT")
        ERC20Permit("ChatCoin")
        Ownable(msg.sender)
    {
        _mint(treasury, 10_000_000 * 10 ** decimals()); // initial supply to treasury
    }

    function mint(address to, uint256 amount) external onlyOwner {
        _mint(to, amount);
    }
}
