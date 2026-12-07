// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "../interfaces/IDexAdapter.sol";

/// @notice Minimal ERC-20 interface for mocks.
interface IERC20Mock {
    function transfer(address to, uint256 amount) external returns (bool);
    function transferFrom(address from, address to, uint256 amount) external returns (bool);
    function balanceOf(address account) external view returns (uint256);
}

/// @title MockDexAdapter — deterministic fake DEX for tests.
/// @notice Swaps at a fixed rate: out = in * numerator / denominator.
///         The mock must be pre-funded with output tokens (inventory).
///         Use a lossy rate for Exchange A and a profitable rate for
///         Exchange B to simulate a real arbitrage spread.
contract MockDexAdapter is IDexAdapter {
    uint256 public numerator;
    uint256 public denominator;

    error InsufficientOutput(uint256 actual, uint256 minimum);

    constructor(uint256 _numerator, uint256 _denominator) {
        numerator = _numerator;
        denominator = _denominator;
    }

    function swapExactIn(
        address tokenIn,
        address tokenOut,
        uint256 amountIn,
        uint256 minAmountOut,
        bytes calldata /* data */
    ) external returns (uint256 amountOut) {
        // Pull input from the bot.
        (bool ok, bytes memory ret) = tokenIn.call(
            abi.encodeWithSelector(
                IERC20Mock.transferFrom.selector, msg.sender, address(this), amountIn
            )
        );
        require(ok && (ret.length == 0 || abi.decode(ret, (bool))), "pull");

        amountOut = (amountIn * numerator) / denominator;
        if (amountOut < minAmountOut) revert InsufficientOutput(amountOut, minAmountOut);

        // Pay output from inventory.
        (bool ok2, bytes memory ret2) = tokenOut.call(
            abi.encodeWithSelector(IERC20Mock.transfer.selector, msg.sender, amountOut)
        );
        require(ok2 && (ret2.length == 0 || abi.decode(ret2, (bool))), "pay");
    }
}
