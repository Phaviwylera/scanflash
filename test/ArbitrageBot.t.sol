// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "forge-std/Test.sol";
import "../contracts/ArbitrageBot.sol";
import "../contracts/mocks/MockERC20.sol";
import "../contracts/mocks/MockAavePool.sol";
import "../contracts/mocks/MockDexAdapter.sol";

contract ArbitrageBotTest is Test {
    ArbitrageBot bot;
    MockERC20 usdc; // tokenIn (flash-loan asset)
    MockERC20 weth; // tokenOut (intermediate asset)
    MockAavePool pool;
    MockDexAdapter dexA; // cheap venue: 1 USDC -> 1 WETH
    MockDexAdapter dexB; // dear venue:  1 WETH -> 1.01 USDC

    address owner = address(this);

    uint256 constant LOAN = 1_000_000; // 1 USDC (6 decimals)

    function setUp() public {
        usdc = new MockERC20("USD Coin", "USDC", 6);
        weth = new MockERC20("Wrapped Ether", "WETH", 18);
        pool = new MockAavePool();

        // Mock rates use raw token units (USDC has 6 decimals, WETH 18):
        // 1 USDC (1e6) -> 1 WETH (1e18), then 1 WETH -> 1.01 USDC (1.01e6).
        dexA = new MockDexAdapter(1e12, 1);
        dexB = new MockDexAdapter(1_010_000, 1e18);

        // Fund the mock pool + dex inventories.
        usdc.mint(address(pool), 100_000_000);
        weth.mint(address(dexA), 100 ether);
        usdc.mint(address(dexB), 100_000_000);

        bot = new ArbitrageBot(address(pool), address(0));
        bot.configureRoute(bot.routeKey(_params(1)),10_000_000,1,true);
    }

    function _params(uint256 minProfit) internal view returns (ArbitrageBot.ArbParams memory) {
        return ArbitrageBot.ArbParams({
            tokenIn: address(usdc),
            tokenOut: address(weth),
            dexA: address(dexA),
            dexB: address(dexB),
            amount: LOAN,
            minOutA: 1 ether, // exactly what A should give
            minOutB: 1_010_000, // exactly what B should give
            minProfit: minProfit,
            deadline: block.timestamp + 30,
            dexAData: "",
            dexBData: ""
        });
    }

    function testProfitableArbitrage() public {
        // Loan 1,000,000 -> A gives 1 WETH -> B gives 1,010,000.
        // Premium = 1,000,000 * 9 / 10000 = 900. Owed = 1,000,900.
        // Profit = 1,010,000 - 1,000,900 = 9,100.
        uint256 ownerBefore = usdc.balanceOf(owner);

        bot.executeArbitrage(_params(1_000)); // require >= 1,000 profit

        assertEq(usdc.balanceOf(owner), ownerBefore + 9_100, "profit swept to owner");
        assertEq(usdc.balanceOf(address(bot)), 0, "bot holds no inventory");
        assertEq(usdc.balanceOf(address(pool)), 100_000_000 - LOAN + 1_000_900, "pool repaid + fee");
        assertEq(usdc.allowance(address(bot), address(dexA)), 0, "Exchange A allowance cleared");
        assertEq(weth.allowance(address(bot), address(dexB)), 0, "Exchange B allowance cleared");
    }

    function testRevertsWhenUnprofitable() public {
        // Demand more profit than the spread provides (9,100 available).
        vm.expectRevert(
            abi.encodeWithSelector(ArbitrageBot.InsufficientProfit.selector, 1_010_000, 1_000_900 + 50_000)
        );
        bot.executeArbitrage(_params(50_000));
    }

    function testRevertsWhenMinOutNotMet() public {
        // Slippage floor above what Exchange A can deliver.
        ArbitrageBot.ArbParams memory p = _params(1);
        p.minOutA = 2 ether;
        vm.expectRevert();
        bot.executeArbitrage(p);
    }

    function testOnlyKeeper() public {
        vm.prank(address(0xBEEF));
        vm.expectRevert(ArbitrageBot.NotKeeper.selector);
        bot.executeArbitrage(_params(1));
    }

    function testOnlyPoolCallback() public {
        address[] memory assets = new address[](1);
        assets[0] = address(usdc);
        uint256[] memory amounts = new uint256[](1);
        amounts[0] = LOAN;
        uint256[] memory premiums = new uint256[](1);
        premiums[0] = 900;

        vm.expectRevert(ArbitrageBot.NotPool.selector);
        bot.executeOperation(assets, amounts, premiums, msg.sender, abi.encode(_params(1)));
    }

    function testPaused() public {
        bot.setPaused(true);
        vm.expectRevert(ArbitrageBot.Paused.selector);
        bot.executeArbitrage(_params(1));
    }

    function testExpiredDeadline() public {
        ArbitrageBot.ArbParams memory p = _params(1);
        p.deadline = 0;
        vm.expectRevert(ArbitrageBot.InvalidDeadline.selector);
        bot.executeArbitrage(p);
    }

    function testSameDexReverts() public {
        ArbitrageBot.ArbParams memory p = _params(1);
        p.dexB = p.dexA;
        vm.expectRevert(ArbitrageBot.PolicyDenied.selector);
        bot.executeArbitrage(p);
    }

    function testKeeperManagement() public {
        bot.setKeeper(address(0xBEEF), true);
        assertTrue(bot.isKeeper(address(0xBEEF)));

        vm.prank(address(0xBEEF));
        vm.expectRevert(ArbitrageBot.PolicyDenied.selector);
        bot.executeArbitrage(_params(1)); // keeper requires independently authorized path

        bot.setKeeper(address(0xBEEF), false);
        assertFalse(bot.isKeeper(address(0xBEEF)));
    }

    function testProfitRecipient() public {
        address recipient = address(0xCAFE);
        bot.setProfitRecipient(recipient);
        bot.executeArbitrage(_params(1));
        assertEq(usdc.balanceOf(recipient), 9_100, "profit to custom recipient");
    }

    function testOwnershipTransferRevokesFormerOwnerKeeper() public {
        address newOwner = address(0xCAFE);
        bot.transferOwnership(newOwner);

        assertEq(bot.owner(), newOwner);
        assertFalse(bot.isKeeper(owner));
        vm.prank(owner);
        vm.expectRevert(ArbitrageBot.NotKeeper.selector);
        bot.executeArbitrage(_params(1));
    }

    function testAuthorizedIntentExecutesAndCannotReplay() public {
        uint256 key=0x12345;
        address signer=vm.addr(key);
        bytes32 version=keccak256("mandate");
        bytes32 intent=keccak256("intent");
        bot.configurePolicy(version,signer,address(0xBEEF),30);
        bot.setKeeper(signer,true);
        bot.setPaused(false);
        ArbitrageBot.ArbParams memory p=_params(1);
        bytes32 digest=keccak256(abi.encodePacked("\x19Ethereum Signed Message:\n32",bot.authorizationDigest(p,intent,version)));
        (uint8 v,bytes32 r,bytes32 ss)=vm.sign(key,digest);
        bytes memory sig=abi.encodePacked(r,ss,v);
        uint256 beforeBalance=usdc.balanceOf(address(this));
        vm.prank(signer);
        bot.executeAuthorized(p,intent,version,sig);
        assertGt(usdc.balanceOf(address(this)),beforeBalance);
        vm.prank(signer);
        vm.expectRevert(ArbitrageBot.PolicyDenied.selector);
        bot.executeAuthorized(p,intent,version,sig);
    }

    function testAuthorizationRejectsModifiedAmountAndLegacyBypass() public {
        uint256 key=0x12345;
        address signer=vm.addr(key);
        bytes32 version=keccak256("mandate");
        bytes32 intent=keccak256("intent");
        bot.configurePolicy(version,signer,address(0xBEEF),30);
        bot.setKeeper(signer,true); bot.setPaused(false);
        ArbitrageBot.ArbParams memory p=_params(1);
        bytes32 digest=keccak256(abi.encodePacked("\x19Ethereum Signed Message:\n32",bot.authorizationDigest(p,intent,version)));
        (uint8 v,bytes32 r,bytes32 ss)=vm.sign(key,digest);
        p.amount++;
        vm.prank(signer); vm.expectRevert(ArbitrageBot.PolicyDenied.selector);
        bot.executeAuthorized(p,intent,version,abi.encodePacked(r,ss,v));
        vm.expectRevert(ArbitrageBot.PolicyDenied.selector);
        bot.executeArbitrage(p);
    }

    function testGuardianCanPauseButCannotResumeOrWithdraw() public {
        address guardian=address(0xBEEF);
        bot.configurePolicy(keccak256("v"),address(0xCAFE),guardian,30);
        bot.setPaused(false);
        vm.prank(guardian); bot.emergencyPause();
        assertTrue(bot.paused());
        vm.prank(guardian); vm.expectRevert(ArbitrageBot.NotOwner.selector);
        bot.setPaused(false);
        vm.prank(guardian); vm.expectRevert(ArbitrageBot.NotOwner.selector);
        bot.rescueERC20(address(usdc),guardian,1);
    }

    function testRouteCapAndLongExpiryRejectBeforeLoan() public {
        ArbitrageBot.ArbParams memory p=_params(1);
        p.amount=10_000_001;
        vm.expectRevert(ArbitrageBot.PolicyDenied.selector); bot.executeArbitrage(p);
        p=_params(1); p.deadline=block.timestamp+31;
        vm.expectRevert(ArbitrageBot.InvalidDeadline.selector); bot.executeArbitrage(p);
    }
}
