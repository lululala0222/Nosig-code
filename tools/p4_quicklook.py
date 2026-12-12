#!/usr/bin/env python3
"""Quick look at E2's 100 ms imbalance, showing all three physical-core counts."""
import argparse
import csv
from collections import defaultdict
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input',type=Path,default=Path('results/analysis/E2_imbalance.csv'))
    parser.add_argument('--out',type=Path,default=Path('results/analysis/E2_imbalance.png'))
    args=parser.parse_args()
    values=defaultdict(list)
    with args.input.open() as source:
        for row in csv.DictReader(source):
            if row['placement'] in ['static-geo','static-oracle']:
                values[int(row['thread_count']),row['placement']].append((float(row['start_ms'])/1000,float(row['max_mean'])))
    fig,axes=plt.subplots(3,1,figsize=(10,7),sharex=True,layout='constrained')
    for ax,threads in zip(axes,[4,8,16]):
        for placement,color in [('static-geo','#0072B2'),('static-oracle','#D55E00')]:
            points=values[threads,placement]
            ax.plot([x for x,_ in points],[y for _,y in points],lw=.7,label=placement,color=color,alpha=.85)
        ax.set_ylabel(f'{threads} threads\nmax / mean'); ax.set_ylim(bottom=1); ax.grid(alpha=.2)
    axes[0].legend(ncol=2,frameon=False); axes[0].set_title('C528, 600 s pilot: event imbalance in consecutive 100 ms bins')
    axes[-1].set_xlabel('Simulation time (s)')
    fig.savefig(args.out,dpi=150)
if __name__=='__main__': main()
