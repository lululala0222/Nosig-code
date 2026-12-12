#!/usr/bin/env python3
"""Small hand-computed traces validate E1 coupling and E2 placement/bin arithmetic."""
import csv
import gzip
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
BINARY = Path(sys.argv.pop(1))

def write_gzip(path, header, rows):
    with gzip.open(path, 'wt') as out:
        writer = csv.writer(out, lineterminator='\n'); writer.writerow(header.split(',')); writer.writerows(rows)

def read(path):
    with path.open() as source:
        return list(csv.DictReader(source))

class Tools(unittest.TestCase):
    def test_strict_bound(self):
        with tempfile.TemporaryDirectory(prefix='nosig-e1-test-') as scratch:
            root = Path(scratch)
            (root/'trace.json').write_text(json.dumps(dict(lookahead_ns=10, ops_end_ns=50, num_lps=4)))
            write_gzip(root/'ops.csv.gz', 'time_ns,lp,op,uid,uid2,uid3', [
                (0,0,'apply',0,0,0),(1,1,'apply',0,0,0),
                (10,0,'bsm',10,20,30),(11,1,'apply',10,0,0),(12,2,'apply',20,0,0),(13,3,'apply',30,0,0),
                (20,0,'apply',77,0,0),(21,1,'apply',88,0,0)])
            write_gzip(root/'window_bins.csv.gz', 'lp,window,events', [
                (0,0,3),(1,0,2),(2,0,1),(3,0,4),
                (0,1,1),(1,1,2),(2,1,3),(3,1,4),(0,2,2),(1,2,3),(2,3,5)])
            result = subprocess.check_output([str(BINARY/'strict_bound'),str(root),str(root/'out.csv'),'C144','memory'],text=True)
            rows = read(root/'out.csv')
            self.assertEqual(len(rows),5)
            self.assertEqual([int(r['largest_component_events']) for r in rows],[5,10,3,5,0])
            self.assertEqual([int(r['largest_component_lps']) for r in rows],[2,4,1,1,0])
            self.assertEqual(rows[4]['largest_component_id'],'')
            self.assertEqual([r['largest_component_id'] for r in rows[:4]],['0','0','1','2'])
            self.assertAlmostEqual(json.loads(result)['event_weighted_mean_bound'],(20+10+25/3+5)/30)

    def test_strict_bound_partial_window_is_retained_but_excluded(self):
        with tempfile.TemporaryDirectory(prefix='nosig-e1-partial-') as scratch:
            root=Path(scratch)
            (root/'trace.json').write_text(json.dumps(dict(lookahead_ns=10,ops_end_ns=15,num_lps=2)))
            write_gzip(root/'ops.csv.gz','time_ns,lp,op,uid,uid2,uid3',[])
            write_gzip(root/'window_bins.csv.gz','lp,window,events',[(0,0,2),(1,0,2),(0,1,100)])
            result=json.loads(subprocess.check_output([str(BINARY/'strict_bound'),str(root),str(root/'out.csv'),'C144','direct'],text=True))
            rows=read(root/'out.csv')
            self.assertEqual([r['partial'] for r in rows],['0','1'])
            self.assertEqual(int(rows[1]['window_events']),100)
            self.assertEqual(result['events'],4)
            self.assertEqual(result['event_weighted_mean_bound'],2)

    def test_imbalance(self):
        with tempfile.TemporaryDirectory(prefix='nosig-e2-test-') as scratch:
            root = Path(scratch); n=18
            (root/'trace.json').write_text(json.dumps(dict(num_lps=n, bin_ns=10_000_000, sim_time_ns=300_000_000)))
            with (root/'lps.csv').open('w') as out:
                writer=csv.writer(out,lineterminator='\n'); writer.writerow('lp,kind,region,index_in_region,lat_deg,lon_deg,role'.split(','))
                for lp in range(n): writer.writerow([lp,'station',lp%3,lp//3,0,-lp,'direct'])
            source=[(lp,bin,(lp+1)*(bin+1)) for bin in [0,9,10,29] for lp in range(n-1)]
            write_gzip(root/'lp_bins.csv.gz','lp,bin,events',source)
            subprocess.check_output([str(BINARY/'imbalance'),str(root),str(root/'result')])
            rows=read(root/'result/E2_M_long.csv'); totals=read(root/'result/E2_M_long_oracle_load.csv')
            self.assertEqual(len(rows),len(source)*3)
            self.assertEqual(len(totals),n); self.assertEqual(totals[-1]['events'],'0')
            by_lp={lp:sum(events for who,_,events in source if who==lp) for lp in range(n)}
            self.assertEqual({int(r['lp']):int(r['events']) for r in totals},by_lp)
            for threads in [4,8,16]:
                group=[r for r in rows if int(r['thread_count'])==threads]
                geo={int(r['lp']):int(r['thread_geo']) for r in group}
                order=sorted(range(n),key=lambda lp:(lp%3,-lp,lp))
                for t in range(threads):
                    for lp in order[t*n//threads:(t+1)*n//threads]:
                        if lp in geo: self.assertEqual(geo[lp],t)
                load=[0]*threads; oracle={}
                for lp in sorted(range(n),key=lambda lp:(-by_lp[lp],lp)):
                    t=min(range(threads),key=lambda t:(load[t],t)); oracle[lp]=t; load[t]+=by_lp[lp]
                self.assertTrue(all(int(r['thread_oracle'])==oracle[int(r['lp'])] for r in group))
            summary=read(root/'result/E2_imbalance.csv')
            self.assertEqual(len(summary),3*3*3)
            for row in summary:
                b=int(row['bin']); threads=int(row['thread_count']); field={'static-geo':'thread_geo','static-sa':'thread_sa','static-oracle':'thread_oracle'}[row['placement']]
                loads=[0]*threads
                for r in rows:
                    if int(r['thread_count'])==threads and int(r['bin'])//10==b: loads[int(r[field])]+=int(r['events'])
                self.assertEqual(int(row['events']),sum(loads))
                self.assertAlmostEqual(float(row['max_mean']),max(loads)*threads/sum(loads),places=9)
if __name__ == '__main__': unittest.main()
