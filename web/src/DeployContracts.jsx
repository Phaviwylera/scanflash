import { useState } from "react";
import { Contract, getCreateAddress, formatEther } from "ethers";
import { deploymentFees } from "./deploymentFees.js";
import plan from "./deployment-plan.json";

const owner = "0xe4754d8237c9528fc23e81f9bb8f0aee9b646bf8";
const feed = "0x5f4eC3Df9cbd43714FE2740f5E3616155c5b8419";
const feedAbi = ["function latestRoundData() view returns(uint80,int256,uint256,uint256,uint80)", "function decimals() view returns(uint8)"];
const caps = [75n, 75n, 200n]; // cents per creation; leave $1.50 for setup
const firstNonce = 4;

export default function DeployContracts({ provider, account }) {
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  async function deploy(index) {
    setBusy(true);
    try {
      if (!provider || account?.toLowerCase() !== owner) throw Error("Connect the designated deployment wallet.");
      if ((await provider.getNetwork()).chainId !== 1n) throw Error("Select Ethereum Mainnet.");
      const signer = await provider.getSigner();
      if ((await signer.getAddress()).toLowerCase() !== owner) throw Error("Wallet account changed.");
      const nonce = firstNonce + index;
      if (await provider.getTransactionCount(owner, "pending") !== nonce || await provider.getTransactionCount(owner, "latest") !== nonce)
        throw Error("This deployment nonce is pending or has changed. Check your wallet history before continuing.");
      for (let i = 0; i < index; i++) {
        const address = getCreateAddress({from: owner, nonce: firstNonce+i});
        const receiptHash = localStorage.getItem("scanflash-deploy-v1-"+i);
        const tx = receiptHash && await provider.getTransaction(receiptHash);
        const receipt = tx && await tx.wait(1);
        if (!tx || tx.from.toLowerCase()!==owner || tx.data!==plan.deployments[i].data || receipt?.status!==1 || receipt.contractAddress?.toLowerCase()!==address.toLowerCase())
          throw Error("A prior deployment has not been verified in this browser.");
      }
      const oracle = new Contract(feed, feedAbi, provider);
      const [round, decimals, block, fees] = await Promise.all([oracle.latestRoundData(), oracle.decimals(), provider.getBlock("latest"), provider.getFeeData()]);
      const age = BigInt(block.timestamp)-round[3];
      if (round[1]<=0n || age<0n || age>3600n || round[4]<round[0] || decimals!==8n) throw Error("Fresh ETH/USD valuation unavailable.");
      const data=plan.deployments[index].data;
      const gasLimit=(await provider.estimateGas({from:owner,data,value:0n}))*120n/100n;
      const boundedFees = deploymentFees(caps[index], round[1], gasLimit, block.baseFeePerGas, fees.maxFeePerGas, fees.maxPriorityFeePerGas);
      setMessage("Review the capped fee in MetaMask. A capped transaction may wait for inclusion.");
      const sent=await signer.sendTransaction({chainId:1,nonce,data,value:0n,gasLimit,...boundedFees});
      localStorage.setItem("scanflash-deploy-v1-"+index,sent.hash);
      setMessage("Submitted "+sent.hash+"; waiting for receipt.");
      const receipt=await sent.wait();
      setMessage("Deployed "+plan.deployments[index].contract+" at "+receipt.contractAddress+" · fee "+formatEther(receipt.fee)+" ETH.");
    } catch (error) { setMessage(error.shortMessage || error.message); }
    finally { setBusy(false); }
  }
  async function authorizeKeeper() {
    setBusy(true);
    try {
      const keeper = "0x45d1c3b578267d389c1f4acca6fc636bf7db67c5";
      const address = getCreateAddress({ from: owner, nonce: 6 });
      if (!provider || (await provider.getNetwork()).chainId !== 1n) throw Error("Select Ethereum Mainnet.");
      const signer = await provider.getSigner();
      const bot = new Contract(address, ["function owner() view returns(address)", "function isKeeper(address) view returns(bool)", "function setKeeper(address,bool)"], signer);
      if ((await signer.getAddress()).toLowerCase() !== owner || (await bot.owner()).toLowerCase() !== owner) throw Error("Connect the contract owner wallet ending in 6bF8.");
      if (await bot.isKeeper(keeper)) { setMessage("EC2 keeper is already authorized."); return; }
      const nonce = await provider.getTransactionCount(owner, "pending");
      if (nonce !== 7 || await provider.getTransactionCount(owner, "latest") !== nonce) throw Error("Wallet history changed or a transaction is pending. Check it before retrying.");
      const oracle = new Contract(feed, feedAbi, provider);
      const [round, decimals, block, fees, estimate] = await Promise.all([oracle.latestRoundData(), oracle.decimals(), provider.getBlock("latest"), provider.getFeeData(), bot.setKeeper.estimateGas(keeper, true)]);
      const age = BigInt(block.timestamp) - round[3];
      if (round[1] <= 0n || decimals !== 8n || age < 0n || age > 3600n || round[4] < round[0]) throw Error("Fresh ETH/USD valuation unavailable.");
      const gasLimit = (estimate * 120n + 99n) / 100n;
      const bounded = deploymentFees(25n, round[1], gasLimit, block.baseFeePerGas, fees.maxFeePerGas, fees.maxPriorityFeePerGas);
      const tx = await bot.setKeeper(keeper, true, { nonce, gasLimit, ...bounded, chainId: 1, value: 0n });
      setMessage("Waiting for keeper approval receipt: " + tx.hash);
      await tx.wait();
      if (!(await bot.isKeeper(keeper))) throw Error("Receipt received; keeper permission has not yet been verified.");
      setMessage("EC2 keeper authorized. Transaction: " + tx.hash);
    } catch (error) { setMessage(error.shortMessage || error.message); }
    finally { setBusy(false); }
  }
  return <section id="deploy-contracts" className="agent-extension"><h3>Mainnet contract deployment</h3>
    <p>Deploy in order from the wallet ending in 6bF8. Maximum deployment fees total $3.50 at signing prices, leaving $1.50 of your $5 budget for setup. A failed creation consumes its assigned nonce and requires review.</p>
    {plan.deployments.map((d,i)=><button key={d.contract} disabled={busy || account?.toLowerCase()!==owner} onClick={()=>deploy(i)}>Review {d.contract} deployment</button>)}
    <h3 id="keeper-setup">Keeper setup</h3>
    <p>Authorize the EC2 keeper ending in 67C5. Sends 0 ETH. Maximum gas $0.25 from the setup budget.</p>
    <button disabled={busy || account?.toLowerCase()!==owner} onClick={authorizeKeeper}>Review keeper approval</button>
    <p role="status">{message || "Connect the designated MetaMask account to review each transaction."}</p></section>
}
