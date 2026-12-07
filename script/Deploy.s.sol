// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "forge-std/Script.sol";
import "../contracts/ArbitrageBot.sol";
import "../contracts/adapters/UniswapV3Adapter.sol";
import "../contracts/adapters/UniswapV2Adapter.sol";

/// @notice Minimal Aave PoolAddressesProvider interface used to resolve the
///         current Pool on Polygon when AAVE_POOL is not explicitly set.
interface IPoolAddressesProviderDeploy {
    function getPool() external view returns (address);
}

/// @title Deploy — deploy the bot and the two router adapters.
/// @notice Example (Ethereum mainnet):
///   forge script script/Deploy.s.sol --rpc-url $ETH_RPC_URL \
///     --private-key $PRIVATE_KEY --broadcast --verify
///   Override addresses through environment variables where necessary.
///   Verify chain ID and every address before broadcasting.
contract Deploy is Script {
    error MissingNetworkConfiguration(uint256 chainId);

    function run() external {
        // Aave Pool is resolved for the active chain. Ethereum's known Pool
        // is the default; Polygon uses its PoolAddressesProvider. For any
        // other chain, set AAVE_POOL explicitly.
        address aavePool = vm.envOr("AAVE_POOL", address(0));
        if (aavePool == address(0)) {
            if (block.chainid == 1) {
                aavePool = 0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2;
            } else if (block.chainid == 137) {
                address provider = vm.envOr(
                    "AAVE_POOL_ADDRESSES_PROVIDER",
                    0xa97684ead0e402dC232d5A977953DF7ECBaB3CDb
                );
                aavePool = IPoolAddressesProviderDeploy(provider).getPool();
            }
        }
        if (aavePool == address(0)) revert MissingNetworkConfiguration(block.chainid);

        address weth = vm.envOr("WETH", _defaultWeth(block.chainid));
        address v3Router = vm.envOr("UNISWAP_V3_ROUTER", _defaultV3Router(block.chainid));
        address v2Router = vm.envOr("UNISWAP_V2_ROUTER", _defaultV2Router(block.chainid));
        if (weth == address(0) || v3Router == address(0) || v2Router == address(0)) {
            revert MissingNetworkConfiguration(block.chainid);
        }

        vm.startBroadcast();

        UniswapV3Adapter v3Adapter = new UniswapV3Adapter(v3Router);
        UniswapV2Adapter v2Adapter = new UniswapV2Adapter(v2Router);
        ArbitrageBot bot = new ArbitrageBot(aavePool, weth);

        vm.stopBroadcast();

        console.log("Chain ID:         ", block.chainid);
        console.log("Aave V3 Pool:     ", aavePool);
        console.log("WETH:             ", weth);
        console.log("Uniswap V3 Router:", v3Router);
        console.log("Uniswap V2 Router:", v2Router);
        console.log("UniswapV3Adapter:", address(v3Adapter));
        console.log("UniswapV2Adapter:", address(v2Adapter));
        console.log("ArbitrageBot:    ", address(bot));
        console.log("Owner:           ", bot.owner());
    }

    function _defaultWeth(uint256 chainId) private pure returns (address) {
        if (chainId == 1) return 0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2;
        if (chainId == 137) return 0x7ceB23fD6bC0adD59E62ac25578270cFf1b9f619;
        return address(0);
    }

    function _defaultV3Router(uint256 chainId) private pure returns (address) {
        if (chainId == 1 || chainId == 137) {
            return 0xE592427A0AEce92De3Edee1F18E0157C05861564;
        }
        return address(0);
    }

    function _defaultV2Router(uint256 chainId) private pure returns (address) {
        if (chainId == 1) return 0x7a250d5630B4cF539739dF2C5dAcb4c659F2488D;
        if (chainId == 137) return 0xa5E0829CaCEd8fFDD4De3c43696c57F7D7A678ff;
        return address(0);
    }
}
