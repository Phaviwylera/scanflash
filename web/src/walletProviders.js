// EIP-6963 avoids the window.ethereum collision between wallet extensions.
// Wallet identity is supplied by the extension, not cryptographically attested.
export function legacyMetaMask(target) {
  const root = target.ethereum;
  const providers = Array.isArray(root?.providers) ? root.providers : [root];
  return providers.find(provider => provider && typeof provider.request === "function"
    && provider.isMetaMask === true && !provider.isCoinbaseWallet
    && !provider.isRabby && !provider.isBraveWallet && !provider.isTrust) ?? null;
}

export function watchMetaMask(target, onProvider, fallbackDelay = 500) {
  let disposed = false;
  let announced = false;
  let selected = null;
  const select = provider => {
    if (disposed || selected === provider) return;
    selected = provider;
    onProvider(provider);
  };
  const announce = event => {
    const detail = event.detail;
    if (!detail || detail.info?.rdns !== "io.metamask" || typeof detail.provider?.request !== "function") return;
    // Prefer the explicitly announced MetaMask instance over a legacy proxy.
    if (!announced) {
      announced = true;
      select(detail.provider);
    }
  };
  const fallback = () => {
    if (!announced) {
      const provider = legacyMetaMask(target);
      if (provider) select(provider);
    }
  };
  target.addEventListener("eip6963:announceProvider", announce);
  target.addEventListener("ethereum#initialized", fallback);
  target.dispatchEvent(new Event("eip6963:requestProvider"));
  const timer = target.setTimeout(fallback, fallbackDelay);
  return () => {
    disposed = true;
    target.clearTimeout(timer);
    target.removeEventListener("eip6963:announceProvider", announce);
    target.removeEventListener("ethereum#initialized", fallback);
  };
}
