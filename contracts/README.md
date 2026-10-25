# AfterClass Token ($AFTER) - Free Testnet Smart Contract

$AFTER is a zero-value ERC-20 utility token tailored for AfterClass campus chat. It allows students and users to:
1. **Connect MetaMask**: Link their anonymous identity without compromising privacy.
2. **Claim Free Testnet Tokens**: In-app faucet grants 100 free $AFTER every 10 minutes on Ethereum Sepolia or Base Sepolia.
3. **Tip Other Posts**: Send direct on-chain testnet tips to witty, insightful, or helpful posts.
4. **Unlock Premium Perks**: Verified Web3 VIP Gold badge, golden message glow, and post spotlights.

---

## 🚀 60-Second Deployment Guide (Remix IDE)

You can deploy this contract completely free on **Ethereum Sepolia** or **Base Sepolia**:

1. **Open Remix IDE**: Go to [https://remix.ethereum.org](https://remix.ethereum.org) in your browser.
2. **Create File**: Click **contracts/** in the file explorer and create `AfterClassToken.sol`.
3. **Paste Code**: Copy the entire code from `AfterClassToken.sol` and paste it into Remix.
4. **Compile**:
   - In Remix left sidebar, click the **Solidity Compiler** tab (icon 3).
   - Select compiler version `0.8.20` or higher.
   - Click **Compile AfterClassToken.sol**.
5. **Deploy**:
   - Click the **Deploy & Run Transactions** tab (icon 4).
   - In the **ENVIRONMENT** dropdown, select **Injected Provider - MetaMask**.
   - Make sure your MetaMask is connected to **Sepolia** (Chain ID `11155111`) or **Base Sepolia** (Chain ID `84532`).
   - Click **Deploy** (orange button) and confirm the zero-cost transaction in MetaMask.
6. **Copy Contract Address**:
   - Under **Deployed Contracts** at the bottom left, click the copy icon next to `AfterClassToken`.
   - Paste the address into your host console or `.env`:
     ```env
     TOKEN_CONTRACT_ADDRESS=0xYourDeployedAddressHere
     ```
   - Done! Users on your website can now interact with this live testnet contract!

---

## 🚰 Free Testnet Gas Faucets (Sepolia & Base Sepolia)

To deploy or claim on testnets, you only need free testnet gas:
- **Google Cloud Sepolia Faucet**: [cloud.google.com/application/web3/faucet/ethereum/sepolia](https://cloud.google.com/application/web3/faucet/ethereum/sepolia) (instant free SepoliaETH)
- **Alchemy Sepolia Faucet**: [sepoliafaucet.com](https://sepoliafaucet.com)
- **Base Sepolia Faucet**: [faucets.chain.link/base-sepolia](https://faucets.chain.link/base-sepolia) or [superchainfaucet.com](https://superchainfaucet.com)

---

## 🦊 Adding $AFTER to MetaMask

Once deployed, click **Import Tokens** in MetaMask, enter the Contract Address, and MetaMask will automatically detect:
- **Token Symbol**: `AFTER`
- **Token Decimals**: `18`
