import test from 'node:test';
import assert from 'node:assert/strict';
import { deploymentFees } from '../src/deploymentFees.js';
test('clips both wallet suggestions within the 75 cent creation budget', () => {
 const price=1500n*10n**8n, gas=900000n, base=150000000n;
 const fees=deploymentFees(75n,price,gas,base,2000000000n,1000000000n);
 assert.ok(fees.maxFeePerGas*gas*price <= 75n*10n**24n);
 assert.equal(base+fees.maxPriorityFeePerGas,fees.maxFeePerGas);
});
test('rejects unaffordable base fee and preserves affordable suggestions', () => {
 const args=[75n,1500n*10n**8n,900000n];
 assert.throws(()=>deploymentFees(...args,600000000n,2000000000n,10000000n),/base fee alone/);
 assert.deepEqual(deploymentFees(...args,100000000n,200000000n,10000000n),{maxFeePerGas:200000000n,maxPriorityFeePerGas:10000000n});
});
