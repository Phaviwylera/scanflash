// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "../interfaces/IDexAdapter.sol";

/// @notice Minimal Uniswap V2 Router02 interface (exact-input swap only).
interface IUniswapV2Router02 {
    function swapExactTokensForTokens(
        uint256 amountIn,
        uint256 amountOutMin,
        address[] calldata path,
        address to,
        uint256 deadline
    ) external returns (uint256[] memory amounts);
}

/// @notice ERC-20 calls used by the adapter. Return values are handled
///         through low-level calls to support tokens that return no data.
interface IERC20V2Adapter {
    function transfer(address to, uint256 amount) external returns (bool);
    function transferFrom(address from, address to, uint256 amount) external returns (bool);
    function approve(address spender, uint256 amount) external returns (bool);
    function balanceOf(address account) external view returns (uint256);
}

/// @title UniswapV2Adapter
/// @notice Adapts Uniswap V2-style routers and compatible forks to the
///         generic IDexAdapter interface.
/// @dev `data` must be `abi.encode(address[] path)`. The adapter validates
///      endpoints, pulls the input from the bot, uses a temporary exact
///      router allowance, and measures actual output delivered to the bot.
/// @dev Known addresses (verify on the target chain before deployment):
///        Ethereum Uniswap V2 Router02: 0x7a250d5630B4cF539739dF2C5dAcb4c659F2488D
///        Polygon QuickSwap V2 Router:  0xa5e0829caced8ffdd4de3c43696c57f7d7a678ff
contract UniswapV2Adapter is IDexAdapter {
    error ZeroAddress();
    error InvalidToken();
    error InvalidAmount();
    error InvalidPath();
    error TransferFailed();
    error ApproveFailed();
    error ReentrantCall();
    error InsufficientOutput(uint256 actual, uint256 minimum);

    IUniswapV2Router02 public immutable router;

    uint256 private _status = 1;

    modifier nonReentrant() {
        if (_status != 1) revert ReentrantCall();
        _status = 2;
        _;
        _status = 1;
    }

    constructor(address _router) {
        if (_router == address(0)) revert ZeroAddress();
        router = IUniswapV2Router02(_router);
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

        address[] memory path = abi.decode(data, (address[]));
        if (path.length < 2 || path[0] != tokenIn || path[path.length - 1] != tokenOut) {
            revert InvalidPath();
        }
        for (uint256 i; i < path.length; ++i) {
            if (path[i] == address(0)) revert InvalidPath();
        }

        uint256 inputBalanceBefore = IERC20V2Adapter(tokenIn).balanceOf(address(this));
        _safeTransferFrom(tokenIn, msg.sender, address(this), amountIn);
        uint256 inputBalanceAfterPull = IERC20V2Adapter(tokenIn).balanceOf(address(this));
        if (
            inputBalanceAfterPull < inputBalanceBefore
                || inputBalanceAfterPull - inputBalanceBefore != amountIn
        ) revert TransferFailed();

        uint256 outputBalanceBefore = IERC20V2Adapter(tokenOut).balanceOf(msg.sender);

        _forceApprove(tokenIn, address(router), amountIn);
        router.swapExactTokensForTokens(
            amountIn,
            minAmountOut,
            path,
            msg.sender,
            block.timestamp
        );
        _forceApprove(tokenIn, address(router), 0);

        // Return any unspent input (and only this call's delta) to the caller;
        // never let the adapter accumulate user funds or spend old dust.
        uint256 inputBalanceAfterSwap = IERC20V2Adapter(tokenIn).balanceOf(address(this));
        if (inputBalanceAfterSwap < inputBalanceBefore) revert TransferFailed();
        uint256 unusedInput = inputBalanceAfterSwap - inputBalanceBefore;
        if (unusedInput > 0) _safeTransfer(tokenIn, msg.sender, unusedInput);

        amountOut = IERC20V2Adapter(tokenOut).balanceOf(msg.sender) - outputBalanceBefore;
        if (amountOut < minAmountOut) revert InsufficientOutput(amountOut, minAmountOut);
    }

    function _safeTransfer(address token, address to, uint256 amount) private {
        (bool ok, bytes memory result) =
            token.call(abi.encodeWithSelector(IERC20V2Adapter.transfer.selector, to, amount));
        if (!ok || !_returnedTrueOrEmpty(result)) revert TransferFailed();
    }

    function _safeTransferFrom(address token, address from, address to, uint256 amount) private {
        (bool ok, bytes memory result) = token.call(
            abi.encodeWithSelector(IERC20V2Adapter.transferFrom.selector, from, to, amount)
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
            token.call(abi.encodeWithSelector(IERC20V2Adapter.approve.selector, spender, amount));
        return ok && _returnedTrueOrEmpty(result);
    }

    function _returnedTrueOrEmpty(bytes memory result) private pure returns (bool) {
        if (result.length == 0) return true;
        if (result.length < 32) return false;
        return abi.decode(result, (bool));
    }
}
