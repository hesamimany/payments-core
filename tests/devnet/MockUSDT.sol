// SPDX-License-Identifier: MIT
pragma solidity 0.8.24;

/// @notice Throwaway USDT for a local devnet. Worthless by construction.
/// @dev `decimals_` is the only constructor argument, so the same bytecode
///      stands in for 6-decimal USDT (Tron/Ethereum/Polygon) and 18-decimal
///      BEP20 USDT (BSC) — the exact pair of behaviours the payment core must
///      not confuse. Fixed-size constructor arguments also keep the deploy
///      calldata trivial to build from a test without an ABI encoder.
contract MockUSDT {
    string public constant name = "Tether USD";
    string public constant symbol = "USDT";
    uint8 public immutable decimals;
    uint256 public totalSupply;

    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;

    event Transfer(address indexed from, address indexed to, uint256 value);
    event Approval(address indexed owner, address indexed spender, uint256 value);

    constructor(uint8 decimals_) {
        decimals = decimals_;
    }

    /// @notice Open mint: anyone can create supply, which is why this is only
    ///         ever deployed on a devnet.
    function mint(address to, uint256 amount) external {
        totalSupply += amount;
        balanceOf[to] += amount;
        emit Transfer(address(0), to, amount);
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        _move(msg.sender, to, amount);
        return true;
    }

    function transferFrom(address from, address to, uint256 amount) external returns (bool) {
        uint256 allowed = allowance[from][msg.sender];
        require(allowed >= amount, "insufficient allowance");
        if (allowed != type(uint256).max) {
            allowance[from][msg.sender] = allowed - amount;
        }
        _move(from, to, amount);
        return true;
    }

    /// @notice Two transfers in one transaction: the batch-payment shape a bot
    ///         produces when a user pays two invoices at once. Both emit their
    ///         own Transfer log, at different log indexes in the same tx — the
    ///         case `log_index` exists to keep distinct.
    function transferTwo(address toA, uint256 amountA, address toB, uint256 amountB)
        external
        returns (bool)
    {
        _move(msg.sender, toA, amountA);
        _move(msg.sender, toB, amountB);
        return true;
    }

    function approve(address spender, uint256 amount) external returns (bool) {
        allowance[msg.sender][spender] = amount;
        emit Approval(msg.sender, spender, amount);
        return true;
    }

    function _move(address from, address to, uint256 amount) internal {
        require(balanceOf[from] >= amount, "insufficient balance");
        balanceOf[from] -= amount;
        balanceOf[to] += amount;
        emit Transfer(from, to, amount);
    }
}
