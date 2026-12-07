// Price is USD per ETH with 8 decimals. All divisions round down to protect the cap.
export function deploymentFees(cents, price, gasLimit, base, suggestedFee, suggestedTip) {
  if (price <= 0n || gasLimit <= 0n || base == null || base < 0n || suggestedFee == null || suggestedFee <= 0n || suggestedTip == null || suggestedTip < 0n) {
    throw Error("Ethereum fee data is unavailable. Refresh before reviewing the deployment.");
  }
  const ceiling = cents * 10n ** 24n / price / gasLimit;
  if (ceiling <= base) {
    const neededCents = (gasLimit * base * price + 10n ** 24n - 1n) / 10n ** 24n;
    throw Error(`The current base fee alone needs about $${(Number(neededCents)/100).toFixed(2)} at the buffered gas limit. This deployment allows $${(Number(cents)/100).toFixed(2)}. Wait for lower fees.`);
  }
  const proposed = suggestedFee > base ? suggestedFee : base + 1n;
  const maxFeePerGas = proposed < ceiling ? proposed : ceiling;
  const room = maxFeePerGas - base;
  return { maxFeePerGas, maxPriorityFeePerGas: suggestedTip < room ? suggestedTip : room };
}
