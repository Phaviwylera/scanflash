"""Causal prediction records with fixed-window tail coverage checkpoints."""
import math
import time
from decimal import Decimal as D


def binomial_upper(k, n, probability=.05):
    # Exact upper-tail probability without a scipy runtime dependency.
    if k <= 0: return 1.0
    logs=[math.lgamma(n+1)-math.lgamma(j+1)-math.lgamma(n-j+1)
          +j*math.log(probability)+(n-j)*math.log1p(-probability) for j in range(k,n+1)]
    largest=max(logs)
    return min(1.0,math.exp(largest)*sum(math.exp(v-largest) for v in logs))


class ModelHealth:
    def __init__(self, store, window=100, alpha=.01):
        self.store,self.window,self.alpha=store,window,alpha

    def observe(self, strategy, snapshot):
        for item in self.store.forecasts(strategy,'QUOTE'):
            if item['outcome'] != 'PENDING' or snapshot['block'] <= item['block']: continue
            if snapshot['block'] == item['block']+1 and snapshot['parent_hash']==item['hash']:
                self.store.resolve_forecast(item['id'],snapshot['proceeds'],'OBSERVED')
            else:
                self.store.resolve_forecast(item['id'],None,'CENSORED_GAP_OR_REORG')

    def predict(self, strategy, snapshot, decision):
        if decision['samples'] < 30 or decision['risk_reserve'] is None: return
        self.store.forecast({'id':f"quote:{strategy}:{snapshot['hash']}", 'strategy':strategy,
            'scope':'QUOTE','block':snapshot['block'],'hash':snapshot['hash'],
            'lower_bound':str(D(snapshot['proceeds'])-D(decision['risk_reserve'])),
            'expected':snapshot['proceeds'],'model_version':'empirical-deterioration-v1',
            'horizon_blocks':1,'prediction_kind':'quote_proceeds_not_realized_profit'})

    def coverage(self, strategy, quantile):
        resolved = self.store.db.execute(
            """SELECT breach, lower_bound, actual FROM forecasts
               WHERE strategy=? AND scope='QUOTE' AND breach IS NOT NULL
               ORDER BY block DESC LIMIT 500""", (strategy,)).fetchall()
        excess = [D(lower)-D(actual) for breach,lower,actual in resolved if breach]
        return {'coverage_samples':len(resolved), 'coverage_breaches':len(excess),
                'breach_rate':float(D(len(excess))/len(resolved)) if resolved else None,
                'nominal_breach_rate':float(1-D(quantile)),
                'mean_breach_excess':str(sum(excess)/len(excess)) if excess else None}

    def status(self, strategy, scope='QUOTE'):
        count,breaches=self.store.db.execute('SELECT COUNT(*),COALESCE(SUM(breach),0) FROM forecasts WHERE strategy=? AND scope=? AND breach IS NOT NULL',(strategy,scope)).fetchone()
        # Blocks within the same opportunity are dependent. This checkpoint is
        # diagnostic; it is not independent evidence for authorizing capital.
        completed=count//self.window
        if not completed:
            return {'status':'INSUFFICIENT_DATA','scope':scope,'samples':count,'required':self.window,
                    'breaches':breaches,'p_value':None,'live_validated':False}
        batch=self.store.db.execute('SELECT breach FROM forecasts WHERE strategy=? AND scope=? AND breach IS NOT NULL ORDER BY block DESC LIMIT ? OFFSET ?', (strategy,scope,self.window,count%self.window)).fetchall()
        k=sum(r[0] for r in batch)
        p=binomial_upper(k,len(batch))
        # Conservative alpha spending across successive checkpoint tests.
        threshold=self.alpha/(completed*(completed+1))
        checkpoint=f'drift:{strategy}:{scope}:{completed}'
        if not self.store.db.execute('SELECT 1 FROM settings WHERE key=?',(checkpoint,)).fetchone():
            self.store.db.execute('INSERT INTO settings VALUES(?,?)',(checkpoint,str(p)))
            self.store.db.commit()
            self.store.event(time.time(),'DRIFT_CHECK',f'{strategy}:{scope}:n={len(batch)}:k={k}:p={p}')
        latch=f'drift_pause:{strategy}:{scope}'
        if p < threshold:
            self.store.db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',(latch,'1'))
            self.store.db.commit()
        paused=self.store.db.execute('SELECT 1 FROM settings WHERE key=?',(latch,)).fetchone()
        return {'status':'PAUSED' if paused else 'HEALTHY_DIAGNOSTIC','scope':scope,'samples':count,
                'breaches':k,'p_value':p,'alpha':threshold,'checkpoint':completed,'live_validated':False,
                'limitation':'Serial dependence and selection bias require independent validation'}
