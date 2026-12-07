// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "forge-std/Test.sol";
import "../contracts/adapters/UniswapV2Adapter.sol";
import "../contracts/adapters/UniswapV3Adapter.sol";
import "../contracts/mocks/MockERC20.sol";

interface IAdapterMockToken {
    function transfer(address to, uint256 amount) external returns (bool);
    function transferFrom(address from, address to, uint256 amount) external returns (bool);
}

/// @dev Test-only router implementing the exact Uniswap V3 SwapRouter ABI.
contract MockV3Router is ISwapRouter {
    address public immutable tokenIn;
    address public immutable tokenOut;
    uint256 public immutable numerator;
    uint256 public immutable denominator;

    constructor(address _tokenIn, address _tokenOut, uint256 _numerator, uint256 _denominator) {
        tokenIn = _tokenIn;
        tokenOut = _tokenOut;
        numerator = _numerator;
        denominator = _denominator;
    }

    function exactInput(ExactInputParams calldata params) external payable returns (uint256 amountOut) {
        require(block.timestamp <= params.deadline, "expired");
        require(
            IAdapterMockToken(tokenIn).transferFrom(msg.sender, address(this), params.amountIn),
            "input transfer"
        );
        amountOut = (params.amountIn * numerator) / denominator;
        require(amountOut >= params.amountOutMinimum, "min out");
        require(IAdapterMockToken(tokenOut).transfer(params.recipient, amountOut), "output transfer");
    }
}

/// @dev Test-only router implementing the Uniswap V2 Router02 swap ABI.
contract MockV2Router is IUniswapV2Router02 {
    address public immutable tokenIn;
    address public immutable tokenOut;
    uint256 public immutable numerator;
    uint256 public immutable denominator;

    constructor(address _tokenIn, address _tokenOut, uint256 _numerator, uint256 _denominator) {
        tokenIn = _tokenIn;
        tokenOut = _tokenOut;
        numerator = _numerator;
        denominator = _denominator;
    }

    function swapExactTokensForTokens(
        uint256 amountIn,
        uint256 amountOutMin,
        address[] calldata path,
        address to,
        uint256 deadline
    ) external returns (uint256[] memory amounts) {
        require(block.timestamp <= deadline, "expired");
        require(path.length >= 2 && path[0] == tokenIn && path[path.length - 1] == tokenOut, "path");
        require(IAdapterMockToken(tokenIn).transferFrom(msg.sender, address(this), amountIn), "input transfer");

        uint256 amountOut = (amountIn * numerator) / denominator;
        require(amountOut >= amountOutMin, "min out");
        require(IAdapterMockToken(tokenOut).transfer(to, amountOut), "output transfer");

        amounts = new uint256[](path.length);
        amounts[0] = amountIn;
        amounts[path.length - 1] = amountOut;
    }
}

contract AdaptersTest is Test {
    MockERC20 tokenIn;
    MockERC20 tokenOut;
    MockV3Router routerV3;
    MockV2Router routerV2;
    UniswapV3Adapter adapterV3;
    UniswapV2Adapter adapterV2;

    function setUp() public {
        tokenIn = new MockERC20("Input", "IN", 18);
        tokenOut = new MockERC20("Output", "OUT", 18);

        routerV3 = new MockV3Router(address(tokenIn), address(tokenOut), 2, 1);
        routerV2 = new MockV2Router(address(tokenIn), address(tokenOut), 3, 1);
        adapterV3 = new UniswapV3Adapter(address(routerV3));
        adapterV2 = new UniswapV2Adapter(address(routerV2));

        tokenIn.mint(address(this), 2_000);
        tokenOut.mint(address(routerV3), 10_000);
        tokenOut.mint(address(routerV2), 10_000);
    }

    function testV3AdapterSwapsAndClearsRouterAllowance() public {
        tokenIn.approve(address(adapterV3), 1_000);
        bytes memory path = abi.encodePacked(address(tokenIn), uint24(500), address(tokenOut));

        uint256 amountOut = adapterV3.swapExactIn(
            address(tokenIn), address(tokenOut), 1_000, 2_000, path
        );

        assertEq(amountOut, 2_000);
        assertEq(tokenOut.balanceOf(address(this)), 2_000);
        assertEq(tokenIn.balanceOf(address(adapterV3)), 0);
        assertEq(tokenIn.allowance(address(adapterV3), address(routerV3)), 0);
    }

    function testV3AdapterRejectsWrongPathEndpoints() public {
        tokenIn.approve(address(adapterV3), 1_000);
        bytes memory reversedPath = abi.encodePacked(address(tokenOut), uint24(500), address(tokenIn));

        vm.expectRevert(UniswapV3Adapter.InvalidPath.selector);
        adapterV3.swapExactIn(address(tokenIn), address(tokenOut), 1_000, 1, reversedPath);
    }

    function testV2AdapterSwapsAndClearsRouterAllowance() public {
        tokenIn.approve(address(adapterV2), 1_000);
        address[] memory path = new address[](2);
        path[0] = address(tokenIn);
        path[1] = address(tokenOut);

        uint256 amountOut = adapterV2.swapExactIn(
            address(tokenIn), address(tokenOut), 1_000, 3_000, abi.encode(path)
        );

        assertEq(amountOut, 3_000);
        assertEq(tokenOut.balanceOf(address(this)), 3_000);
        assertEq(tokenIn.balanceOf(address(adapterV2)), 0);
        assertEq(tokenIn.allowance(address(adapterV2), address(routerV2)), 0);
    }

    function testV2AdapterRejectsWrongPathEndpoints() public {
        tokenIn.approve(address(adapterV2), 1_000);
        address[] memory path = new address[](2);
        path[0] = address(tokenOut);
        path[1] = address(tokenIn);

        vm.expectRevert(UniswapV2Adapter.InvalidPath.selector);
        adapterV2.swapExactIn(address(tokenIn), address(tokenOut), 1_000, 1, abi.encode(path));
    }
}
