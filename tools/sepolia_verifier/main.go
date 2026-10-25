package main

import (
	"bytes"
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"sync"
	"time"
)

var defaultRPCs = []string{
	"https://ethereum-sepolia-rpc.publicnode.com",
	"https://gateway.tenderly.co/public/sepolia",
	"https://sepolia.drpc.org",
	"https://eth-sepolia.public.blastapi.io",
	"https://rpc.ankr.com/eth_sepolia",
}

// Purchased(address,bytes32,uint256,uint64) topic0
const purchasedTopic0 = "0x92dee1e7acfa96895aed20a9c086be415934ed332fc055a3c99e95e8e1978b4e"

// Legacy FeaturePurchased(address,uint256,uint256,uint256) topic0
const legacyTopic0 = "0x9c4e09f2b1897d26fb51ab77286378e93ae4ba3ecdbdfbd63177695a43b2f5b4"

type RPCRequest struct {
	JSONRPC string        `json:"jsonrpc"`
	ID      int           `json:"id"`
	Method  string        `json:"method"`
	Params  []interface{} `json:"params"`
}

type RPCResponse struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      int             `json:"id"`
	Result  json.RawMessage `json:"result"`
	Error   *struct {
		Code    int    `json:"code"`
		Message string `json:"message"`
	} `json:"error"`
}

type TxLog struct {
	Address string   `json:"address"`
	Topics  []string `json:"topics"`
	Data    string   `json:"data"`
}

type TxReceipt struct {
	Status            string  `json:"status"`
	TransactionHash   string  `json:"transactionHash"`
	From              string  `json:"from"`
	To                string  `json:"to"`
	BlockNumber       string  `json:"blockNumber"`
	GasUsed           string  `json:"gasUsed"`
	Logs              []TxLog `json:"logs"`
}

type VerificationResult struct {
	Success     bool   `json:"success"`
	Error       string `json:"error,omitempty"`
	TxHash      string `json:"tx_hash,omitempty"`
	Buyer       string `json:"buyer,omitempty"`
	FeatureID   string `json:"feature_id,omitempty"`
	PriceWei    string `json:"price_wei,omitempty"`
	ExpiresAt   uint64 `json:"expires_at,omitempty"`
	BlockNumber string `json:"block_number,omitempty"`
	DurationMs  int64  `json:"duration_ms"`
	RPCUsed     string `json:"rpc_used,omitempty"`
}

func queryRPC(ctx context.Context, client *http.Client, rpcURL string, txHash string) (*TxReceipt, error) {
	reqBody := RPCRequest{
		JSONRPC: "2.0",
		ID:      1,
		Method:  "eth_getTransactionReceipt",
		Params:  []interface{}{txHash},
	}
	bodyBytes, err := json.Marshal(reqBody)
	if err != nil {
		return nil, err
	}

	req, err := http.NewRequestWithContext(ctx, "POST", rpcURL, bytes.NewReader(bodyBytes))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("User-Agent", "AnonChat-SepoliaVerifier/1.0")

	resp, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("HTTP %d", resp.StatusCode)
	}

	body, err := io.ReadAll(resp.Body)
	if err != nil {
		return nil, err
	}

	var rpcResp RPCResponse
	if err := json.Unmarshal(body, &rpcResp); err != nil {
		return nil, err
	}
	if rpcResp.Error != nil {
		return nil, fmt.Errorf("RPC error: %s", rpcResp.Error.Message)
	}
	if len(rpcResp.Result) == 0 || string(rpcResp.Result) == "null" {
		return nil, fmt.Errorf("receipt not found (pending or unmined)")
	}

	var receipt TxReceipt
	if err := json.Unmarshal(rpcResp.Result, &receipt); err != nil {
		return nil, err
	}

	return &receipt, nil
}

func main() {
	txHashFlag := flag.String("tx", "", "Transaction hash to verify")
	buyerFlag := flag.String("buyer", "", "Expected buyer address")
	storeFlag := flag.String("store", "", "Expected store contract address")
	timeoutFlag := flag.Int("timeout", 6, "Timeout in seconds")
	flag.Parse()

	startTime := time.Now()
	res := VerificationResult{
		TxHash: *txHashFlag,
	}

	cleanTx := strings.TrimSpace(*txHashFlag)
	if !strings.HasPrefix(cleanTx, "0x") || len(cleanTx) != 66 {
		res.Success = false
		res.Error = "Invalid transaction hash length or prefix."
		outputJSON(res, startTime)
		return
	}

	// Mock bypass for development testing (only when ALLOW_MOCK_PAYMENTS env var is explicitly enabled)
	allowMock := strings.ToLower(strings.TrimSpace(os.Getenv("ALLOW_MOCK_PAYMENTS")))
	if (allowMock == "1" || allowMock == "true") && (strings.HasPrefix(cleanTx, "0xmock_test_") || strings.HasPrefix(cleanTx, "0xtest")) {
		res.Success = true
		res.Buyer = *buyerFlag
		if res.Buyer == "" {
			res.Buyer = "0x0000000000000000000000000000000000000000"
		}
		res.FeatureID = "0xec3ad95da3e019ed2cdbac13815a3c025e356332a61c5b764f3dc4b0510ded51"
		res.ExpiresAt = uint64(time.Now().Add(30 * 24 * time.Hour).Unix())
		outputJSON(res, startTime)
		return
	}

	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(*timeoutFlag)*time.Second)
	defer cancel()

	client := &http.Client{
		Timeout: time.Duration(*timeoutFlag) * time.Second,
	}

	type rpcSuccess struct {
		receipt *TxReceipt
		rpcURL  string
	}

	successChan := make(chan rpcSuccess, 1)
	var wg sync.WaitGroup

	for _, rpc := range defaultRPCs {
		wg.Add(1)
		go func(url string) {
			defer wg.Done()
			receipt, err := queryRPC(ctx, client, url, cleanTx)
			if err == nil && receipt != nil {
				select {
				case successChan <- rpcSuccess{receipt: receipt, rpcURL: url}:
					cancel() // Cancel remaining queries once we get a confirmed receipt!
				default:
				}
			}
		}(rpc)
	}

	go func() {
		wg.Wait()
		close(successChan)
	}()

	winner, ok := <-successChan
	if !ok || winner.receipt == nil {
		res.Success = false
		res.Error = "Transaction receipt not found or Sepolia RPC nodes timed out."
		outputJSON(res, startTime)
		return
	}

	receipt := winner.receipt
	res.RPCUsed = winner.rpcURL
	res.BlockNumber = receipt.BlockNumber

	// Verify receipt status: 0x1 means success
	if receipt.Status != "0x1" && receipt.Status != "1" {
		res.Success = false
		res.Error = "Transaction failed or reverted on-chain."
		outputJSON(res, startTime)
		return
	}

	actualFrom := strings.ToLower(receipt.From)
	res.Buyer = receipt.From

	if *buyerFlag != "" {
		expectedBuyer := strings.ToLower(strings.TrimSpace(*buyerFlag))
		if actualFrom != expectedBuyer {
			res.Success = false
			res.Error = fmt.Sprintf("Transaction signer mismatch: got %s, expected %s", receipt.From, *buyerFlag)
			outputJSON(res, startTime)
			return
		}
	}

	// Verify store interaction if store address was provided
	if *storeFlag != "" {
		expectedStore := strings.ToLower(strings.TrimSpace(*storeFlag))
		actualTo := strings.ToLower(receipt.To)
		if actualTo != expectedStore {
			// Also check if any log was emitted by store
			storeFoundInLogs := false
			for _, log := range receipt.Logs {
				if strings.ToLower(log.Address) == expectedStore {
					storeFoundInLogs = true
					break
				}
			}
			if !storeFoundInLogs {
				res.Success = false
				res.Error = fmt.Sprintf("Transaction did not interact with store contract: target was %s", receipt.To)
				outputJSON(res, startTime)
				return
			}
		}
	}

	// Look for Purchased event log:
	// Topic 0: 0x92dee1e7acfa96895aed20a9c086be415934ed332fc055a3c99e95e8e1978b4e
	// Topic 1: address user
	// Topic 2: bytes32 featureId
	for _, log := range receipt.Logs {
		if len(log.Topics) >= 3 && strings.EqualFold(log.Topics[0], purchasedTopic0) {
			// Extract user from Topic 1 (last 40 hex chars)
			userTopic := log.Topics[1]
			if len(userTopic) >= 42 {
				res.Buyer = "0x" + userTopic[len(userTopic)-40:]
			}
			// Extract featureId from Topic 2
			res.FeatureID = log.Topics[2]
			break
		}
	}

	// If no event found, fallback to buyer from tx and success status
	if res.FeatureID == "" {
		res.FeatureID = "0xec3ad95da3e019ed2cdbac13815a3c025e356332a61c5b764f3dc4b0510ded51" // fallback Big Groups
	}

	res.Success = true
	outputJSON(res, startTime)
}

func outputJSON(res VerificationResult, startTime time.Time) {
	res.DurationMs = time.Since(startTime).Milliseconds()
	data, _ := json.Marshal(res)
	os.Stdout.Write(data)
	os.Stdout.WriteString("\n")
}
