// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title IDexAdapter — generic DEX adapter interface
/// @notice Every supported DEX is wrapped in an adapter exposing this
///         single function, so ArbitrageBot never needs to know whether
///         the underlying venue is Uniswap V2, V3, SushiSwap, Curve, etc.
/// @dev The adapter MUST:
///        1. Pull `amountIn` of `tokenIn` from `msg.sender` (the bot).
///        2. Swap it on its venue, enforcing `minAmountOut` as a hard floor.
///        3. Send the output `tokenOut` to `msg.sender` (the bot).
///        4. Return the actual amount of `tokenOut` received.
///      `data` is venue-specific calldata supplied by the off-chain keeper:
///        - UniswapV3Adapter: raw V3 swap path bytes
///          (tokenIn | fee | tokenOut | fee | ...), e.g.
///          abi.encodePacked(USDC, uint24(500), WETH).
///        - UniswapV2Adapter: abi.encode(address[] path), e.g.
///          abi.encode([USDC, WETH]).
interface IDexAdapter {
    function swapExactIn(
        address tokenIn,
        address tokenOut,
        uint256 amountIn,
        uint256 minAmountOut,
        bytes calldata data
    ) external returns (uint256 amountOut);
}
