// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/*//////////////////////////////////////////////////////////////
                        INTERFACES
//////////////////////////////////////////////////////////////*/

/// @notice Minimal ERC-20 interface (subset used by this contract).
interface IERC20 {
    function transfer(address to, uint256 amount) external returns (bool);
    function transferFrom(address from, address to, uint256 amount) external returns (bool);
    function approve(address spender, uint256 amount) external returns (bool);
    function balanceOf(address account) external view returns (uint256);
    function decimals() external view returns (uint8);
}

/// @notice Aave V3 Pool — only the flash-loan entry point is used.
/// @dev Aave V3 is deployed independently per chain. Resolve the Pool
///      address from the chain's PoolAddressesProvider at deploy time.
///      Ethereum mainnet:
///        PoolAddressesProvider 0x2f39d218133AFaB8F2B819B1066c7E434Ad94E9e
///        Pool                  0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2
///      Polygon:
///        PoolAddressesProvider 0xa97684ead0e402dC232d5A977953DF7ECBaB3CDb
interface IPool {
    function flashLoan(
        address receiverAddress,
        address[] calldata assets,
        uint256[] calldata amounts,
        uint256[] calldata modes,
        address onBehalfOf,
        bytes calldata params,
        uint16 referralCode
    ) external;
}

/// @notice Aave V3 flash-loan receiver callback.
/// @dev Only the Aave Pool may call this. `premiums` is the exact
///      flash-loan fee owed on top of `amounts`; the fee is market- and
///      governance-configurable, so it is never hard-coded by the bot.
interface IFlashLoanReceiver {
    function executeOperation(
        address[] calldata assets,
        uint256[] calldata amounts,
        uint256[] calldata premiums,
        address initiator,
        bytes calldata params
    ) external returns (bool);
}

/// @notice Generic DEX adapter interface.
/// @dev Every supported DEX is wrapped in an adapter that exposes this
///      single function, so the bot never needs to know whether the
///      underlying venue is Uniswap V2, V3, SushiSwap, Curve, etc.
///      `data` is venue-specific calldata (e.g. a V3 swap path, or an
///      abi-encoded V2 path array) supplied by the off-chain keeper.
///      The adapter must send the output tokens to `msg.sender` (the bot).
interface IArbitrageDexAdapter {
    function swapExactIn(
        address tokenIn,
        address tokenOut,
        uint256 amountIn,
        uint256 minAmountOut,
        bytes calldata data
    ) external returns (uint256 amountOut);
}

/// @notice WETH9 interface (used only for ETH wrap/unwrap helpers).
interface IWETH {
    function deposit() external payable;
    function withdraw(uint256 amount) external;
}

/*//////////////////////////////////////////////////////////////
                        ARBITRAGE BOT
//////////////////////////////////////////////////////////////*/

/// @title ArbitrageBot — Aave V3 flash-loan arbitrage between two DEXs
/// @notice Flash-borrows `tokenIn` from Aave V3, buys `tokenOut` on the
///         cheaper DEX (Exchange A), sells it on the more expensive DEX
///         (Exchange B), repays the loan + fee, and sweeps the profit to
///         the deploying wallet. All steps happen atomically in one tx:
///         if any step (or the minimum-profit check) fails, the whole
///         transaction reverts and no capital is lost.
/// @dev Execution sequence (see executeOperation for steps 2–5):
///        1. Keeper calls executeArbitrage() with an off-chain quote.
///        2. Bot requests a flash loan of `amount` `tokenIn` from Aave V3.
///        3. Aave transfers the loan to this contract and calls back.
///        4. Bot swaps tokenIn -> tokenOut on Exchange A (buy cheap).
///        5. Bot swaps tokenOut -> tokenIn on Exchange B (sell dear).
///        6. Bot verifies profit >= minProfit, approves Aave repayment.
///        7. Aave pulls principal + premium; bot sweeps profit to owner.
/// @dev Price data / "AI" quotes are supplied off-chain by the keeper
///      (see keeper/arbKeeper.js). The contract trusts nothing: it
///      enforces minOutA / minOutB slippage floors and a hard
///      minimum-profit check on-chain, so a stale quote can only cause
///      a revert, never a loss.
/// @dev This contract is intentionally dependency-free (no OpenZeppelin /
///      Aave imports) so it compiles standalone in Foundry, Hardhat, or
///      Remix. For a mainnet launch, have it audited and consider
///      replacing the inlined guards with OpenZeppelin equivalents.
contract ArbitrageBot is IFlashLoanReceiver {
    /*//////////////////////////////////////////////////////////
                            ERRORS
    //////////////////////////////////////////////////////////*/

    error ZeroAddress();
    error NotOwner();
    error NotKeeper();
    error NotPool();
    error InvalidInitiator(address initiator);
    error InvalidFlashLoanArrays();
    error Paused();
    error ReentrantCall();
    error InvalidAmount();
    error InvalidDeadline();
    error SameDex();
    error SameToken();
    error InsufficientProfit(uint256 actual, uint256 required);
    error ProfitBelowMinimum(uint256 profit, uint256 minProfit);
    error TransferFailed(address token, address to, uint256 amount);
    error ApproveFailed(address token, address spender, uint256 amount);
    error UnexpectedAsset(address expected, address actual);
    error UnexpectedAmount(uint256 expected, uint256 actual);

    /*//////////////////////////////////////////////////////////
                            EVENTS
    //////////////////////////////////////////////////////////*/

    /// @notice Emitted when a flash loan is requested.
    event FlashLoanRequested(
        address indexed keeper,
        address indexed tokenIn,
        uint256 amount,
        address indexed dexA,
        address dexB
    );

    /// @notice Emitted inside the Aave callback after both swaps succeed.
    event ArbitrageExecuted(
        address indexed tokenIn,
        address indexed tokenOut,
        uint256 amountIn,
        uint256 amountOutA,
        uint256 amountOutB,
        uint256 premium,
        uint256 profit
    );

    /// @notice Emitted when profit is swept to the profit recipient.
    event ProfitSent(address indexed recipient, address indexed token, uint256 amount);

    event KeeperSet(address indexed keeper, bool allowed);
    event ProfitRecipientSet(address indexed recipient);
    event PausedSet(bool paused);
    event OwnershipTransferred(address indexed oldOwner, address indexed newOwner);
    event TokensRescued(address indexed token, address indexed to, uint256 amount);
    event EthRescued(address indexed to, uint256 amount);

    /*//////////////////////////////////////////////////////////
                        STRUCTS & STATE
    //////////////////////////////////////////////////////////*/

    /// @notice All parameters for one arbitrage execution.
    /// @param tokenIn      Flash-loan asset (e.g. USDC). Also the final
    ///                     profit asset: the round trip is tokenIn -> tokenOut -> tokenIn.
    /// @param tokenOut     Intermediate asset bought cheap / sold dear (e.g. WETH).
    /// @param dexA         Adapter for Exchange A (cheaper venue — buy here).
    /// @param dexB         Adapter for Exchange B (pricier venue — sell here).
    /// @param amount       Flash-loan amount of tokenIn.
    /// @param minOutA      Minimum tokenOut expected from Exchange A (slippage floor).
    /// @param minOutB      Minimum tokenIn expected from Exchange B (slippage floor).
    /// @param minProfit    Minimum net profit (in tokenIn) after loan + fee.
    /// @param deadline     Quote expiry timestamp; tx reverts after this.
    /// @param dexAData     Venue-specific data for Exchange A (e.g. V3 path bytes).
    /// @param dexBData     Venue-specific data for Exchange B (e.g. V3 path bytes).
    struct ArbParams {
        address tokenIn;
        address tokenOut;
        address dexA;
        address dexB;
        uint256 amount;
        uint256 minOutA;
        uint256 minOutB;
        uint256 minProfit;
        uint256 deadline;
        bytes dexAData;
        bytes dexBData;
    }

    /// @notice Aave V3 Pool (immutable — redeploy to change markets).
    IPool public immutable pool;

    /// @notice WETH9 address (immutable). Zero address disables ETH helpers.
    IWETH public immutable weth;

    /// @notice Contract owner (deployer). Can pause, manage keepers, rescue funds.
    address public owner;

    /// @notice Wallet that receives swept profit. Defaults to the owner.
    address public profitRecipient;

    /// @notice Emergency pause switch.
    bool public paused;

    /// @notice Addresses allowed to trigger arbitrage (keeper bots / EOAs).
    mapping(address => bool) public keepers;

    struct RouteLimit { uint256 maxAmount; uint256 minProfit; bool enabled; }
    mapping(bytes32 => RouteLimit) public routeLimits;
    mapping(bytes32 => bool) public usedIntents;
    address public policySigner;
    address public guardian;
    bytes32 public configVersion;
    uint256 public maxExpirySeconds = 30;
    error PolicyDenied();
    event PolicyConfigured(bytes32 indexed version, address indexed signer, address guardian);
    event RouteConfigured(bytes32 indexed route, uint256 maxAmount, uint256 minProfit, bool enabled);
    event IntentExecuted(bytes32 indexed intent, bytes32 indexed version);

    function routeKey(ArbParams memory p) public pure returns (bytes32) {
        return keccak256(abi.encode(p.tokenIn,p.tokenOut,p.dexA,p.dexB,keccak256(p.dexAData),keccak256(p.dexBData)));
    }

    function configurePolicy(bytes32 version, address signer, address emergencyGuardian, uint256 expiry) external onlyOwner {
        if (version == bytes32(0) || signer == address(0) || emergencyGuardian == address(0) || expiry == 0 || expiry > 60) revert PolicyDenied();
        configVersion=version; policySigner=signer; guardian=emergencyGuardian; maxExpirySeconds=expiry;
        paused=true;
        emit PolicyConfigured(version,signer,emergencyGuardian);
    }

    function configureRoute(bytes32 route, uint256 maximum, uint256 floor, bool enabled) external onlyOwner {
        if (maximum == 0 || floor == 0) revert PolicyDenied();
        routeLimits[route]=RouteLimit(maximum,floor,enabled);
        emit RouteConfigured(route,maximum,floor,enabled);
    }

    function emergencyPause() external {
        if (msg.sender != guardian && msg.sender != owner) revert NotOwner();
        paused=true; emit PausedSet(true);
    }

    function authorizationDigest(ArbParams memory p, bytes32 intent, bytes32 version) public view returns (bytes32) {
        return keccak256(abi.encode(block.chainid,address(this),keccak256(abi.encode(p)),intent,version));
    }

    function executeAuthorized(ArbParams calldata p, bytes32 intent, bytes32 version, bytes calldata signature)
        external onlyKeeper whenNotPaused nonReentrant
    {
        if (policySigner == address(0) || version != configVersion || intent == bytes32(0) || usedIntents[intent] || signature.length != 65) revert PolicyDenied();
        bytes32 r; bytes32 ss; uint8 v;
        assembly { r := calldataload(signature.offset) ss := calldataload(add(signature.offset,32)) v := byte(0,calldataload(add(signature.offset,64))) }
        if (uint256(ss) > 0x7fffffffffffffffffffffffffffffff5d576e7357a4501ddfe92f46681b20a0 || (v != 27 && v != 28)) revert PolicyDenied();
        bytes32 digest=keccak256(abi.encodePacked("\x19Ethereum Signed Message:\n32",authorizationDigest(p,intent,version)));
        if (ecrecover(digest,v,r,ss) != policySigner) revert PolicyDenied();
        usedIntents[intent]=true;
        _execute(p);
        emit IntentExecuted(intent,version);
    }

    // Reentrancy guard status (1 = unlocked, 2 = locked).
    uint256 private _status = 1;

    /*//////////////////////////////////////////////////////////
                          MODIFIERS
    //////////////////////////////////////////////////////////*/

    modifier onlyOwner() {
        if (msg.sender != owner) revert NotOwner();
        _;
    }

    modifier onlyKeeper() {
        if (msg.sender != owner && !keepers[msg.sender]) revert NotKeeper();
        _;
    }

    modifier whenNotPaused() {
        if (paused) revert Paused();
        _;
    }

    modifier nonReentrant() {
        if (_status == 2) revert ReentrantCall();
        _status = 2;
        _;
        _status = 1;
    }

    /*//////////////////////////////////////////////////////////
                        CONSTRUCTOR
    //////////////////////////////////////////////////////////*/

    /// @param _pool Aave V3 Pool address for the target chain.
    /// @param _weth WETH9 address for the target chain (address(0) to disable).
    constructor(address _pool, address _weth) {
        if (_pool == address(0)) revert ZeroAddress();
        pool = IPool(_pool);
        weth = IWETH(_weth);
        owner = msg.sender;
        profitRecipient = msg.sender;
        keepers[msg.sender] = true;
    }

    /*//////////////////////////////////////////////////////////
              STEP 1 — REQUEST FLASH LOAN FROM AAVE V3
    //////////////////////////////////////////////////////////*/

    /// @notice Entry point called by an authorized keeper with a fresh
    ///         off-chain quote. Requests the flash loan; Aave then calls
    ///         back into executeOperation() (steps 2–5); on return, the
    ///         profit is swept to `profitRecipient` (step 6).
    /// @param p Full arbitrage parameters (see ArbParams).
    function executeArbitrage(ArbParams calldata p) external onlyKeeper whenNotPaused nonReentrant {
        // Legacy owner-only test/deployment path; unavailable once policy is configured.
        if (policySigner != address(0) || msg.sender != owner) revert PolicyDenied();
        _execute(p);
    }

    function _execute(ArbParams memory p) internal {
        RouteLimit memory limit=routeLimits[routeKey(p)];
        if (!limit.enabled || p.amount > limit.maxAmount || p.minProfit < limit.minProfit) revert PolicyDenied();
        if (p.deadline > block.timestamp + maxExpirySeconds) revert InvalidDeadline();
        // ---- Validate inputs (fail fast, before touching Aave) ----
        if (p.tokenIn == address(0) || p.tokenOut == address(0)) revert ZeroAddress();
        if (p.dexA == address(0) || p.dexB == address(0)) revert ZeroAddress();
        if (p.tokenIn == p.tokenOut) revert SameToken();
        if (p.dexA == p.dexB) revert SameDex();
        if (p.amount == 0 || p.minOutA == 0 || p.minOutB == 0 || p.minProfit == 0) {
            revert InvalidAmount();
        }
        if (p.deadline < block.timestamp) revert InvalidDeadline();

        // Snapshot the pre-loan balance so profit can be measured exactly
        // after Aave pulls the repayment (any pre-existing balance is
        // never counted as profit and never swept).
        uint256 balanceBefore = IERC20(p.tokenIn).balanceOf(address(this));

        emit FlashLoanRequested(msg.sender, p.tokenIn, p.amount, p.dexA, p.dexB);

        // ---- Request the flash loan from Aave V3 ----
        // mode 0 = "no debt": the loan MUST be repaid within this same
        // transaction or the whole transaction reverts.
        address[] memory assets = new address[](1);
        assets[0] = p.tokenIn;
        uint256[] memory amounts = new uint256[](1);
        amounts[0] = p.amount;
        uint256[] memory modes = new uint256[](1);
        modes[0] = 0;

        // Aave transfers `amount` tokenIn to this contract, then calls
        // executeOperation() with the encoded params. When the callback
        // returns true, Aave pulls `amount + premium` back via
        // transferFrom — which is why executeOperation approves the Pool.
        pool.flashLoan(
            address(this), // receiverAddress: funds land here
            assets,
            amounts,
            modes,
            address(this), // onBehalfOf (unused for mode 0)
            abi.encode(p), // params forwarded to executeOperation
            0 // referralCode (none)
        );

        // ---- STEP 6 — RETURN NET PROFIT TO THE DEPLOYING WALLET ----
        // Aave has already pulled principal + premium at this point.
        // Whatever the balance grew by is pure profit.
        uint256 balanceAfter = IERC20(p.tokenIn).balanceOf(address(this));
        if (balanceAfter < balanceBefore) revert ProfitBelowMinimum(0, p.minProfit);
        uint256 profit = balanceAfter - balanceBefore;
        if (profit < p.minProfit) revert ProfitBelowMinimum(profit, p.minProfit);

        if (profit > 0) {
            _safeTransfer(p.tokenIn, profitRecipient, profit);
            emit ProfitSent(profitRecipient, p.tokenIn, profit);
        }
    }

    /*//////////////////////////////////////////////////////////
        STEPS 2–5 — AAVE CALLBACK: SWAP, SWAP, CHECK, REPAY
    //////////////////////////////////////////////////////////*/

    /// @notice Aave V3 callback. Only callable by the Aave Pool.
    /// @dev Step 2 (calculate ratios) is done off-chain by the keeper:
    ///      minOutA / minOutB / minProfit encode the quoted buy/sell
    ///      ratios with a slippage buffer. This function enforces them.
    function executeOperation(
        address[] calldata assets,
        uint256[] calldata amounts,
        uint256[] calldata premiums,
        address initiator,
        bytes calldata params
    ) external returns (bool) {
        if (msg.sender != address(pool)) revert NotPool();
        if (initiator != address(this)) revert InvalidInitiator(initiator);

        ArbParams memory p = abi.decode(params, (ArbParams));

        // Aave must return exactly the one asset/amount/premium we requested.
        if (assets.length != 1 || amounts.length != 1 || premiums.length != 1) {
            revert InvalidFlashLoanArrays();
        }
        if (assets[0] != p.tokenIn) revert UnexpectedAsset(p.tokenIn, assets[0]);
        if (amounts[0] != p.amount) revert UnexpectedAmount(p.amount, amounts[0]);
        if (p.deadline < block.timestamp) revert InvalidDeadline();

        uint256 premium = premiums[0];
        uint256 amountOwed = p.amount + premium; // principal + Aave fee

        // ---- STEP 3 — EXECUTE SWAP ON EXCHANGE A (BUY tokenOut CHEAP) ----
        // The adapter pulls its input via transferFrom, so grant it an exact,
        // transaction-scoped allowance. Clear it immediately after the call.
        _safeApprove(p.tokenIn, p.dexA, p.amount);
        uint256 amountOutA = IArbitrageDexAdapter(p.dexA).swapExactIn(
            p.tokenIn, p.tokenOut, p.amount, p.minOutA, p.dexAData
        );
        _safeApprove(p.tokenIn, p.dexA, 0);

        // ---- STEP 4 — EXECUTE SWAP ON EXCHANGE B (SELL tokenOut DEAR) ----
        // Approve only the amount actually received from Exchange A, then
        // sell it on the more expensive venue and clear any unused allowance.
        _safeApprove(p.tokenOut, p.dexB, amountOutA);
        uint256 amountOutB = IArbitrageDexAdapter(p.dexB).swapExactIn(
            p.tokenOut, p.tokenIn, amountOutA, p.minOutB, p.dexBData
        );
        _safeApprove(p.tokenOut, p.dexB, 0);

        // ---- STEP 5a — VERIFY PROFIT COVERS LOAN + FEE + MINIMUM ----
        // If the spread vanished (stale quote, frontrun, price move),
        // reverting here unwinds everything — including the flash loan —
        // at zero cost beyond gas.
        uint256 balance = IERC20(p.tokenIn).balanceOf(address(this));
        if (balance < amountOwed + p.minProfit) {
            revert InsufficientProfit(balance, amountOwed + p.minProfit);
        }
        uint256 profit = balance - amountOwed;

        emit ArbitrageExecuted(
            p.tokenIn, p.tokenOut, p.amount, amountOutA, amountOutB, premium, profit
        );

        // ---- STEP 5b — APPROVE AAVE TO PULL THE REPAYMENT ----
        // Aave V3 pulls `amount + premium` from this contract via
        // transferFrom after we return true. Approve exactly that amount.
        _safeApprove(p.tokenIn, address(pool), amountOwed);

        return true;
    }

    /*//////////////////////////////////////////////////////////
                        ADMIN FUNCTIONS
    //////////////////////////////////////////////////////////*/

    /// @notice Authorize / revoke a keeper (bot EOA or multisig).
    function setKeeper(address keeper, bool allowed) external onlyOwner {
        if (keeper == address(0)) revert ZeroAddress();
        keepers[keeper] = allowed;
        emit KeeperSet(keeper, allowed);
    }

    /// @notice Set where swept profit goes (default: owner/deployer).
    function setProfitRecipient(address recipient) external onlyOwner {
        if (recipient == address(0)) revert ZeroAddress();
        profitRecipient = recipient;
        emit ProfitRecipientSet(recipient);
    }

    /// @notice Pause / unpause arbitrage execution (emergency switch).
    function setPaused(bool _paused) external onlyOwner {
        paused = _paused;
        emit PausedSet(_paused);
    }

    /// @notice Transfer ownership (e.g. to a multisig before mainnet use).
    function transferOwnership(address newOwner) external onlyOwner {
        if (newOwner == address(0)) revert ZeroAddress();
        address oldOwner = owner;
        emit OwnershipTransferred(oldOwner, newOwner);
        owner = newOwner;

        // The deployer is initially recorded as a keeper. Revoke that
        // implicit keeper role on transfer so the former owner cannot keep
        // triggering arbitrage after ownership moves to a multisig.
        if (oldOwner != newOwner && keepers[oldOwner]) {
            keepers[oldOwner] = false;
            emit KeeperSet(oldOwner, false);
        }
    }

    /// @notice Rescue ERC-20 tokens accidentally sent to this contract.
    /// @dev Never use this to rescue the flash-loan asset mid-flight —
    ///      the contract holds no inventory by design (see README).
    function rescueERC20(address token, address to, uint256 amount) external onlyOwner {
        if (token == address(0) || to == address(0)) revert ZeroAddress();
        _safeTransfer(token, to, amount);
        emit TokensRescued(token, to, amount);
    }

    /// @notice Rescue ETH accidentally sent to this contract.
    function rescueETH(address to) external onlyOwner {
        if (to == address(0)) revert ZeroAddress();
        uint256 amount = address(this).balance;
        (bool ok, ) = to.call{value: amount}("");
        if (!ok) revert TransferFailed(address(0), to, amount);
        emit EthRescued(to, amount);
    }

    /*//////////////////////////////////////////////////////////
                        WETH HELPERS
    //////////////////////////////////////////////////////////*/

    /// @notice Wrap ETH held by this contract into WETH (owner only).
    function depositETH() external onlyOwner {
        if (address(weth) == address(0)) revert ZeroAddress();
        uint256 amount = address(this).balance;
        if (amount == 0) revert InvalidAmount();
        weth.deposit{value: amount}();
    }

    /// @notice Unwrap WETH into ETH (owner only).
    function withdrawETH(uint256 amount) external onlyOwner {
        if (address(weth) == address(0)) revert ZeroAddress();
        weth.withdraw(amount);
    }

    /// @notice Accept ETH (needed for WETH unwrap / accidental transfers).
    receive() external payable {}

    /*//////////////////////////////////////////////////////////
                        VIEW HELPERS
    //////////////////////////////////////////////////////////*/

    /// @notice Current token balance of this contract.
    function getBalance(address token) external view returns (uint256) {
        return IERC20(token).balanceOf(address(this));
    }

    /// @notice Whether `account` may trigger arbitrage.
    function isKeeper(address account) external view returns (bool) {
        return account == owner || keepers[account];
    }

    /*//////////////////////////////////////////////////////////
                    INTERNAL SAFE ERC-20 HELPERS
    //////////////////////////////////////////////////////////*/

    function _safeTransfer(address token, address to, uint256 amount) internal {
        (bool ok, bytes memory data) =
            token.call(abi.encodeWithSelector(IERC20.transfer.selector, to, amount));
        if (!ok || (data.length > 0 && !abi.decode(data, (bool)))) {
            revert TransferFailed(token, to, amount);
        }
    }

    function _safeApprove(address token, address spender, uint256 amount) internal {
        (bool ok, bytes memory data) =
            token.call(abi.encodeWithSelector(IERC20.approve.selector, spender, amount));
        if (!ok || (data.length > 0 && !abi.decode(data, (bool)))) {
            // Some tokens (e.g. USDT) require resetting to zero first.
            (bool okZero, bytes memory dataZero) =
                token.call(abi.encodeWithSelector(IERC20.approve.selector, spender, 0));
            if (!okZero || (dataZero.length > 0 && !abi.decode(dataZero, (bool)))) {
                revert ApproveFailed(token, spender, amount);
            }
            (bool okRetry, bytes memory dataRetry) =
                token.call(abi.encodeWithSelector(IERC20.approve.selector, spender, amount));
            if (!okRetry || (dataRetry.length > 0 && !abi.decode(dataRetry, (bool)))) {
                revert ApproveFailed(token, spender, amount);
            }
        }
    }
}
