import test from "node:test";
import assert from "node:assert/strict";
import { legacyMetaMask, watchMetaMask } from "../src/walletProviders.js";

const provider = flags => ({ request: async () => [], ...flags });
function windowMock(ethereum) {
  const target = new EventTarget();
  target.ethereum = ethereum;
  target.setTimeout = setTimeout;
  target.clearTimeout = clearTimeout;
  return target;
}
function announce(target, rdns, value) {
  const event = new Event("eip6963:announceProvider");
  event.detail = { info: { rdns }, provider: value };
  target.dispatchEvent(event);
}

test("Coinbase occupying window.ethereum never becomes the MetaMask provider", () => {
  assert.equal(legacyMetaMask(windowMock(provider({ isMetaMask: true, isCoinbaseWallet: true }))), null);
});

test("legacy provider array finds MetaMask even with Coinbase first", () => {
  const metamask = provider({ isMetaMask: true });
  const coinbase = provider({ isMetaMask: true, isCoinbaseWallet: true });
  assert.equal(legacyMetaMask(windowMock({ providers: [coinbase, metamask] })), metamask);
});

test("EIP-6963 selects MetaMask without any window.ethereum global", () => {
  const target = windowMock();
  const metamask = provider({});
  const selected = [];
  target.addEventListener("eip6963:requestProvider", () => {
    announce(target, "com.coinbase.wallet", provider({ isMetaMask: true }));
    announce(target, "io.metamask", metamask);
  });
  const stop = watchMetaMask(target, value => selected.push(value));
  assert.deepEqual(selected, [metamask]);
  stop();
});

test("explicit MetaMask announcement wins over root Coinbase and ignores repeats", async () => {
  const target = windowMock(provider({ isCoinbaseWallet: true, isMetaMask: true }));
  const selected = [];
  const metamask = provider({});
  const stop = watchMetaMask(target, value => selected.push(value), 0);
  announce(target, "io.metamask", metamask);
  announce(target, "io.metamask", metamask);
  await new Promise(resolve => setTimeout(resolve, 5));
  assert.deepEqual(selected, [metamask]);
  stop();
});

test("legacy MetaMask fallback works and upgrades to an explicit announcement", async () => {
  const legacy = provider({ isMetaMask: true });
  const explicit = provider({});
  const target = windowMock(legacy);
  const selected = [];
  const stop = watchMetaMask(target, value => selected.push(value), 0);
  await new Promise(resolve => setTimeout(resolve, 5));
  announce(target, "io.metamask", explicit);
  assert.deepEqual(selected, [legacy, explicit]);
  stop();
});

test("cleanup prevents late announcements and timers updating React", async () => {
  const target = windowMock(provider({ isMetaMask: true }));
  const selected = [];
  const stop = watchMetaMask(target, value => selected.push(value), 0);
  stop();
  announce(target, "io.metamask", provider({}));
  await new Promise(resolve => setTimeout(resolve, 5));
  assert.deepEqual(selected, []);
});

test("malformed announcements and other wallets are ignored", () => {
  const target = windowMock();
  const selected = [];
  const stop = watchMetaMask(target, value => selected.push(value));
  announce(target, "io.metamask", {});
  announce(target, "io.rabby", provider({ isMetaMask: true }));
  assert.deepEqual(selected, []);
  stop();
});
