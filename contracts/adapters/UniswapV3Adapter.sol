// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "../interfaces/IDexAdapter.sol";

/// @notice Minimal Uniswap V3 SwapRouter interface (exactInput only).
interface ISwapRouter {
    struct ExactInputParams {
        bytes path;
        address recipient;
        uint256 deadline;
        uint256 amountIn;
        uint256 amountOutMinimum;
    }

    function exactInput(ExactInputParams calldata params) external payable returns (uint256 amountOut);
}

/// @notice ERC-20 calls used by the adapter. Return values are handled
///         through low-level calls to support tokens that return no data.
interface IERC20V3Adapter {
    function transfer(address to, uint256 amount) external returns (bool);
    function transferFrom(address from, address to, uint256 amount) external returns (bool);
    function approve(address spender, uint256 amount) external returns (bool);
    function balanceOf(address account) external view returns (uint256);
}

/// @title UniswapV3Adapter
/// @notice Adapts Uniswap V3 (and V3 forks with the same SwapRouter ABI) to
///         the generic IDexAdapter interface.
/// @dev `data` must be a packed V3 path:
///      tokenIn(20 bytes) | fee(3) | token | fee(3) | ... | tokenOut(20).
///      The adapter checks the path endpoints, pulls the exact input from
///      the bot, grants the router a temporary exact allowance, and sends
///      swap output straight back to the caller.
/// @dev This adapter requires the legacy SwapRouter exactInput ABI whose
///      parameter tuple includes `deadline` (not SwapRouter02's different ABI).
///      Ethereum address (verify on the target chain before deployment):
///        SwapRouter: 0xE592427A0AEce92De3Edee1F18E0157C05861564
contract UniswapV3Adapter is IDexAdapter {
    error ZeroAddress();
    error InvalidToken();
    error InvalidAmount();
    error InvalidPath();
    error TransferFailed();
    error ApproveFailed();
    error ReentrantCall();
    error InsufficientOutput(uint256 actual, uint256 minimum);

    ISwapRouter public immutable router;

    uint256 private _status = 1;

    modifier nonReentrant() {
        if (_status != 1) revert ReentrantCall();
        _status = 2;
        _;
        _status = 1;
    }

    constructor(address _router) {
        if (_router == address(0)) revert ZeroAddress();
        router = ISwapRouter(_router);
    }

    /// @inheritdoc IDexAdapter
    function swapExactIn(
        address tokenIn,
        address tokenOut,
        uint256 amountIn,
        uint256 minAmountOut,
        bytes calldata data
    ) external nonReentrant returns (uint256 amountOut) {
        if (tokenIn == address(0) || tokenOut == address(0)) revert ZeroAddress();
        if (tokenIn == tokenOut) revert InvalidToken();
        if (amountIn == 0 || minAmountOut == 0) revert InvalidAmount();

        // A V3 path is 20 + 23*n bytes: token, then (3-byte fee + token) per hop.
        if (data.length < 43 || (data.length - 20) % 23 != 0) revert InvalidPath();

        address pathTokenIn;
        address pathTokenOut;
        assembly ("memory-safe") {
            pathTokenIn := shr(96, calldataload(data.offset))
            pathTokenOut := shr(96, calldataload(add(data.offset, sub(data.length, 20))))
        }
        if (pathTokenIn != tokenIn || pathTokenOut != tokenOut) revert InvalidPath();

        // Pull the input token from the bot (the adapter caller). Reject
        // fee-on-transfer input assets so router amounts and allowances stay exact.
        uint256 inputBalanceBefore = IERC20V3Adapter(tokenIn).balanceOf(address(this));
        _safeTransferFrom(tokenIn, msg.sender, address(this), amountIn);
        uint256 inputBalanceAfterPull = IERC20V3Adapter(tokenIn).balanceOf(address(this));
        if (
            inputBalanceAfterPull < inputBalanceBefore
                || inputBalanceAfterPull - inputBalanceBefore != amountIn
        ) revert TransferFailed();

        // Measure actual output received by the bot. This is safer than
        // trusting only the router's return value for unusual ERC-20 tokens.
        uint256 outputBalanceBefore = IERC20V3Adapter(tokenOut).balanceOf(msg.sender);

        // Allow the immutable router to spend only this call's input, then
        // revoke any residual allowance after the swap.
        _forceApprove(tokenIn, address(router), amountIn);
        router.exactInput(
            ISwapRouter.ExactInputParams({
                path: data,
                recipient: msg.sender,
                deadline: block.timestamp,
                amountIn: amountIn,
                amountOutMinimum: minAmountOut
            })
        );
        _forceApprove(tokenIn, address(router), 0);

        // Return any unspent input (and only this call's delta) to the caller;
        // never let the adapter accumulate user funds or spend old dust.
        uint256 inputBalanceAfterSwap = IERC20V3Adapter(tokenIn).balanceOf(address(this));
        if (inputBalanceAfterSwap < inputBalanceBefore) revert TransferFailed();
        uint256 unusedInput = inputBalanceAfterSwap - inputBalanceBefore;
        if (unusedInput > 0) _safeTransfer(tokenIn, msg.sender, unusedInput);

        amountOut = IERC20V3Adapter(tokenOut).balanceOf(msg.sender) - outputBalanceBefore;
        if (amountOut < minAmountOut) revert InsufficientOutput(amountOut, minAmountOut);
    }

    function _safeTransfer(address token, address to, uint256 amount) private {
        (bool ok, bytes memory result) =
            token.call(abi.encodeWithSelector(IERC20V3Adapter.transfer.selector, to, amount));
        if (!ok || !_returnedTrueOrEmpty(result)) revert TransferFailed();
    }

    function _safeTransferFrom(address token, address from, address to, uint256 amount) private {
        (bool ok, bytes memory result) = token.call(
            abi.encodeWithSelector(IERC20V3Adapter.transferFrom.selector, from, to, amount)
        );
        if (!ok || !_returnedTrueOrEmpty(result)) revert TransferFailed();
    }

    function _forceApprove(address token, address spender, uint256 amount) private {
        if (_tryApprove(token, spender, amount)) return;
        if (!_tryApprove(token, spender, 0)) revert ApproveFailed();
        if (amount == 0 || !_tryApprove(token, spender, amount)) revert ApproveFailed();
    }

    function _tryApprove(address token, address spender, uint256 amount) private returns (bool) {
        (bool ok, bytes memory result) =
            token.call(abi.encodeWithSelector(IERC20V3Adapter.approve.selector, spender, amount));
        return ok && _returnedTrueOrEmpty(result);
    }

    function _returnedTrueOrEmpty(bytes memory result) private pure returns (bool) {
        if (result.length == 0) return true;
        if (result.length < 32) return false;
        return abi.decode(result, (bool));
    }
}
