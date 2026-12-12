#!/usr/bin/env python3
"""P6 experiment budgets and complete placement pilot serialization."""
import copy,json,sys,tempfile,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from exp import ROOT, Point, expand_points, preflight, run_campaign, read_spec
from placement_pilot import write_pilot
from count_invariance import counts_equal, counts_of

class P6(unittest.TestCase):
    def spec(self):
        return {'experiments':{'test':{'configs':['configs/M_memory.json'],
            'variants':[{'engine':'parallel','store':store,'sched':'dynamic'} for store in ('orderfree','central','sharded','globallock')],
            'obs':['deferred'],'thread_policy':'strong','threads':[],'seeds':[1],'repetitions':1}}}
    def test_manager_physical_core_budget(self):
        rows=expand_points(self.spec(),6)
        for store,maximum in [('orderfree',6),('central',5),('sharded',2),('globallock',6)]:
            threads=[r.threads for r in rows if r.store==store]
            self.assertEqual(max(threads),maximum)
            self.assertEqual(len(threads),len(set(threads)))
        with self.assertRaises(ValueError): expand_points(self.spec(),4)
    def test_pilot_keeps_zero_load_and_pair_weight(self):
        row={'seed':2,'config_hash':'hash','extra':{'lp_events':[0,7,0],
            'lp_memory_counts':[0,16,16],'station_pair_counts':[[1,2,3]]}}
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'pilot.csv';write_pilot(row,path)
            self.assertEqual(path.read_text(),'lp,events\n0,0\n1,7\n2,0\n')
            j=json.loads(Path(str(path)+'.sa.json').read_text())
            self.assertEqual(j['station_pair_counts'],[[1,2,3]])
            self.assertEqual(j['seed'],2)

    def test_real_preflight_and_tiny_campaign(self):
        # Exercise the real entry point and subprocess, including the placement
        # pilot, result append and resume; all output is outside results/raw/.
        binary=ROOT/'build/nosig'
        self.assertTrue(binary.is_file(), 'build Release before running script tests')
        idle=lambda _: (True, 'test owns the benchmark lock')
        sampler=lambda: {'external_cpu_cores':0.,
            'max_external_process_core_percent':0., 'external_process_count':0,
            'sample_seconds':0.}
        row=preflight(binary,'configs/S_memory.json',True,0,idle,sampler,seed=7)
        self.assertEqual(row['seed'],7)
        self.assertEqual(row['sim_time_s'],1e-9)
        points=[Point('tiny','configs/S_memory.json',engine,store,sched,
                      'deferred',1,7,1,False)
                for engine,store,sched in [('serial','serial','none'),
                                          ('parallel','orderfree','static-sa')]]
        with tempfile.TemporaryDirectory(prefix='nosig-campaign-test-') as tmp:
            raw=Path(tmp)/'raw'; analysis=Path(tmp)/'analysis'
            def run(horizon):
                return run_campaign(points,read_spec(),binary,raw,analysis,
                    True,0,idle,sampler,sim_time=horizon)
            self.assertEqual(run(.002),(2,0))
            self.assertEqual(run(.002),(0,2))
            rows=[json.loads(line) for path in raw.rglob('*.jsonl')
                  for line in path.read_text().splitlines()]
            self.assertEqual(len(rows),2)
            self.assertEqual({r['config_hash'] for r in rows}, {rows[0]['config_hash']})
            self.assertTrue(all(r['sim_time_s']==.002 and r['events']>0 for r in rows))
            self.assertTrue(counts_equal(counts_of(rows[0]),counts_of(rows[1])))
            self.assertEqual(run(.003),(2,0))
if __name__=='__main__':unittest.main()
