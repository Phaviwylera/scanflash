// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "../ArbitrageBot.sol";

/// @title MockAavePool — Aave V3-shaped flash-loan mock for tests.
/// @notice Mirrors the relevant Aave V3 Pool.flashLoan ABI and behavior:
///         transfers the loan, calls executeOperation, then pulls principal
///         plus premium with transferFrom. The production pool's premium is
///         governance-configurable; this mock uses 9 bps for deterministic
///         unit tests and rounds like Aave's PercentageMath.percentMul.
contract MockAavePool {
    uint256 public constant PREMIUM_BPS = 9;
    uint256 public constant BPS = 10_000;
    uint256 private constant HALF_BPS = BPS / 2;

    error RepaymentFailed();

    function flashLoan(
        address receiverAddress,
        address[] calldata assets,
        uint256[] calldata amounts,
        uint256[] calldata modes,
        address /* onBehalfOf */,
        bytes calldata params,
        uint16 /* referralCode */
    ) external {
        require(modes.length == 1 && modes[0] == 0, "only mode 0");
        require(assets.length == 1 && amounts.length == 1, "single asset");
        _flashLoan(receiverAddress, assets[0], amounts[0], params);
    }

    function _flashLoan(address receiverAddress, address asset, uint256 amount, bytes calldata params)
        internal
    {
        // Matches Aave PercentageMath.percentMul's half-up rounding.
        uint256 premium = (amount * PREMIUM_BPS + HALF_BPS) / BPS;
        uint256 owed = amount + premium;

        // 1. Send the loan to the receiver.
        (bool ok, bytes memory ret) =
            asset.call(abi.encodeWithSelector(IERC20.transfer.selector, receiverAddress, amount));
        require(ok && (ret.length == 0 || abi.decode(ret, (bool))), "loan transfer");

        // 2. Call back into the receiver.
        _callback(receiverAddress, asset, amount, premium, params);

        // 3. Pull principal + premium (requires the receiver's approval).
        (bool ok2, bytes memory ret2) = asset.call(
            abi.encodeWithSelector(IERC20.transferFrom.selector, receiverAddress, address(this), owed)
        );
        if (!ok2 || (ret2.length > 0 && !abi.decode(ret2, (bool)))) revert RepaymentFailed();
    }

    function _callback(
        address receiverAddress,
        address asset,
        uint256 amount,
        uint256 premium,
        bytes calldata params
    ) internal {
        address[] memory assets = new address[](1);
        assets[0] = asset;
        uint256[] memory amounts = new uint256[](1);
        amounts[0] = amount;
        uint256[] memory premiums = new uint256[](1);
        premiums[0] = premium;

        bool success = IFlashLoanReceiver(receiverAddress).executeOperation(
            assets, amounts, premiums, msg.sender, params
        );
        require(success, "callback failed");
    }
}
