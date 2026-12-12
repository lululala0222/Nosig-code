"""Regenerate NoSig manuscript timing products from the supplied Codex audit exports.
Run at any location with Python 3, pandas, NumPy, and Matplotlib.
The CSVs are unchanged audit outputs, not new measurements or raw JSONL.
Memory historical Serial observations are mismatched; do not plot its ratios.
"""
import json
import re
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import ScalarFormatter, LogLocator, FuncFormatter, NullFormatter
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
GEN = ROOT / "generated"
TIM = pd.read_csv(ROOT / "audit/audit_timing_points.csv")
E4 = pd.read_csv(ROOT / "audit/audit_e4.csv")
PHASE = pd.read_csv(ROOT / "audit/audit_worker_phases.csv")
TIM["times"] = TIM["wall_s_by_rep"].map(json.loads)
assert (TIM.reps == 5).all()
for r in TIM.itertuples():
    assert len(r.times) == 5 and np.isclose(np.mean(r.times), r.mean_wall_s)
    assert np.isclose(np.std(r.times, ddof=1), r.sd_wall_s)
    if r.engine == "parallel":
        assert np.isclose(r.serial_mean_s / r.mean_wall_s, r.speedup)
        assert np.isclose(r.serial_mean_s / max(r.times), r.speedup_min)
        assert np.isclose(r.serial_mean_s / min(r.times), r.speedup_max)
        assert np.isclose(r.speedup/r.cores, r.efficiency)
        serial = TIM[(TIM.sweep == r.sweep) & (TIM.config == r.config) & (TIM.engine == "serial")]
        assert len(serial) == 1 and np.isclose(serial.iloc[0].mean_wall_s, r.serial_mean_s)
        assert serial.iloc[0].events == r.events

for mode, m in E4.groupby("mode"):
    one = m[m.workers == 1].set_index("rep").wall_s
    for r in m.itertuples():
        assert np.isclose(one[r.rep]/r.wall_s, r.paired_efficiency)
wp_sums = PHASE.groupby(["sweep", "config", "store", "sched", "workers", "rep"]).worker_share.sum()
assert np.allclose(wp_sums, 1)
STORES = [
    ("orderfree", "NoSig", "#0072B2", "o"),
    ("central", "Central", "#D55E00", "s"),
    ("sharded", "Sharded", "#009E73", "^"),
    ("globallock", "Global lock", "#E69F00", "D"),
]
# v10 template compliance: all axis/tick/legend labels are 9 PDF points at native print size.
# The larger type also keeps the single-column figure above 8 pt after minor unit conversion.
# v15: use body-size 10 pt text in the three regenerated experimental plots.
plt.rcParams.update({"font.family": "serif", "font.size": 10, "axes.labelsize": 10,
                     "axes.titlesize": 10, "xtick.labelsize": 10, "ytick.labelsize": 10,
                     "legend.fontsize": 10, "pdf.fonttype": 42,
                     "axes.spines.top": False, "axes.spines.right": False})
# Direct = matched ratio of mean times. Memory = absolute timings, no Serial ratios.
# v15: enlarge the scaling panels vertically to leave room for 10 pt axis labels and ticks;
# keep native widths, plotted values, ranges, symbols and statistical definitions unchanged.
fig, ax = plt.subplots(2, 3, figsize=(7, 4.15), sharex=True,
                       gridspec_kw={"hspace": .32, "wspace": .35})
for i, (c, name) in enumerate([("S", "C144"), ("M", "C528"), ("L", "C1584")]):
    for j, mode in enumerate(["direct", "memory"]):
        a = ax[j, i]
        data = TIM.query("sweep == 'E3' and config == @cfg and engine == 'parallel'",
                         local_dict={"cfg": c + "_" + mode})
        for store, label, color, mk in STORES:
            t = data[data.store == store].sort_values("cores")
            if mode == "direct":
                vals = t.speedup.to_numpy()
                lo, hi = t.speedup_min.to_numpy(), t.speedup_max.to_numpy()
            else:
                vals = t.mean_wall_s.to_numpy()
                lo = t.times.map(min).to_numpy()
                hi = t.times.map(max).to_numpy()
            a.errorbar(t.cores, vals, yerr=[np.maximum(0, vals-lo), np.maximum(0, hi-vals)],
                       color=color, marker=mk, lw=1.15, markersize=3.5, capsize=1.5,
                       elinewidth=.7, label=label)
        a.set_xscale("log", base=2)
        a.set_yscale("log")
        # Decimal decade ticks avoid Matplotlib's sub-8pt mathtext exponent glyphs.
        # This changes labels only, not limits, scale, plotted values or uncertainty.
        a.yaxis.set_major_locator(LogLocator(base=10, subs=(1.0,)))
        a.yaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{x:g}"))
        a.yaxis.set_minor_formatter(NullFormatter())
        a.set_xlim(.93, 17.4)
        a.set_xticks([1,2,4,8,16], [1,2,4,8,16])
        a.grid(axis="y", which="major", alpha=.16, lw=.5)
        if j == 0:
            a.plot([1,16], [1,16], ":", color="#777777", lw=.9, zorder=0)
            a.axhline(1, lw=.65, color="#9b9b9b", zorder=0)
            a.set_ylim(.075, 21)
            a.set_title(name, fontweight="semibold")
            if i == 0: a.set_ylabel("Direct: speedup\nvs. Serial")  # v15: wrap to avoid clipping at 10 pt
        else:
            if i == 0: a.set_ylabel("Memory: wall time (s)")
            # Each column has its own absolute runtime range; ticks show that range.
            # Common label below the lower row.
handles = [Line2D([0],[0], color=color, marker=mk, lw=1.2, markersize=4, label=label)
           for _,label,color,mk in STORES]
fig.legend(handles=handles, loc="lower center", bbox_to_anchor=(.5, .005), ncol=4, frameon=False)
fig.supxlabel("Total physical cores", fontsize=10, y=.085)
fig.subplots_adjust(left=.15, right=.985, bottom=.225, top=.94)
fig.savefig(GEN/"fig_e3_scale.pdf")
plt.close(fig)

fig, a = plt.subplots(figsize=(10/3, 2.08))  # 3.333 in: native single-column print width
for mode,color,mk,ls in [("direct","#0072B2","o","-"),("memory","#009E73","s","--")]:
    d = E4[E4["mode"] == mode].groupby("workers").paired_efficiency.agg(["mean","min","max"]).sort_index()
    a.errorbar(d.index,d["mean"],yerr=[d["mean"]-d["min"], d["max"]-d["mean"]],
               color=color, marker=mk, ls=ls,lw=1.2,markersize=3.6,capsize=1.5,label=mode.title())
a.axhline(1,color="#777777",ls=":",lw=.85)
a.set(xlabel="Workers", ylabel="Efficiency", xlim=(.94,17.2), ylim=(0,1.06))
a.set_xscale("log",base=2)
a.set_xticks([1,2,4,8,16],[1,2,4,8,16])
a.set_yticks([0,.25,.5,.75,1])
a.legend(loc="lower left",fontsize=10,frameon=False,ncol=2)
a.grid(axis="y",alpha=.16,lw=.5)
fig.subplots_adjust(left=.24,right=.975,top=.95,bottom=.25)
fig.savefig(GEN/"fig_e4_weak.pdf")
plt.close(fig)

def point(sweep, config, store, cores, sched="dynamic"):
    q = TIM[(TIM.sweep==sweep)&(TIM.config==config)&(TIM.store==store)&
            (TIM.cores==cores)&(TIM.sched==sched)]
    assert len(q)==1, (sweep,config,store,cores,sched,len(q))
    return q.iloc[0]

# E5 rows in the audit CSV are the manuscript's independent E6 factorial cohort.
scheds = ["static-geo","static-sa","static-oracle","dynamic","dynamic-claim"]
rows = [r"\begin{tabular}{@{}lrrrrr@{}}",r"\toprule",
        r"Store & Geo & SA & Oracle & Sticky & Claim \\",r"\midrule"]
for store,label,_,_ in [STORES[1],STORES[2],STORES[3],STORES[0]]:
    style = "Order-free" if store=="orderfree" else label
    cells = []
    for sched in scheds:
        x = point("E5","L_direct",store,16,sched)
        cell = f"{x.speedup:.2f} [{x.speedup_min:.2f}--{x.speedup_max:.2f}]"
        if store=="orderfree" and sched=="dynamic":
            cell = r"\textbf{"+cell+"}"
        cells.append(cell)
    rows.append(" & ".join([style]+cells) + r" \\")
rows += [r"\bottomrule",r"\end{tabular}"]
(GEN/"tab_e6_ablation.tex").write_text("% Regenerated from audit_timing_points.csv (E5 factorial).\n"+"\n".join(rows)+"\n")

rows = [r"\begin{tabular}{@{}llrrrrr@{}}",r"\toprule",
        r"Sweep & Mode & Events (M) & Serial (s) & Central (s) & NoSig (s) & Serial (M/s) \\",r"\midrule"]
for sweep,mode,label in [("E3","direct","Scaling"),("E3","memory","Scaling"),("E5","direct","Ablation")]:
    x = point(sweep,"L_"+mode,"orderfree",16)
    y = point(sweep,"L_"+mode,"central",16)
    s = f"{x.serial_mean_s:.2f}"
    r = f"{x.events/x.serial_mean_s/1e6:.2f}"
    if mode=="memory":
        s+=r"$^\dagger$"; r="--"
    rows.append(" & ".join([label,mode,f"{x.events/1e6:.2f}",s,f"{y.mean_wall_s:.2f}",f"{x.mean_wall_s:.2f}",r])+r" \\")
rows += [r"\bottomrule",r"\end{tabular}"]
(GEN/"tab_timing.tex").write_text("% Regenerated from audited mean timings; historical memory Serial is marked.\n"+"\n".join(rows)+"\n")

# Phase breakdown direct figure, same four shown policies as v6, plus verified memory data in prose.
phase_labels = [("event","Events","#0072B2",""),("lock","Store wait","#D55E00","///"),
                ("barrier","Barriers","#E69F00","\\\\\\"),("drain","Exchange","#009E73","xx"),
                ("observe","Finalize","#CC79A7",".."),("sched","Schedule","#56B4E9","++")]
# v15: wrap Pair lock over two lines so adjacent 10 pt policy labels do not touch.
series = [("central","dynamic","Central\nSticky"),("orderfree","static-sa","Pair\nlock\nAnnealed"),
          ("orderfree","dynamic-claim","Pair\nlock\nClaim"),("orderfree","dynamic","Pair\nlock\nSticky")]
# v13: stack the two same-data panels vertically at the native single-column width.
# Share the category labels without scaling fonts; this removes the cross-column
# float dependency that left a half-empty page in the official v12 PDF.
fig, axes = plt.subplots(2,1,figsize=(10/3,3.45),sharex=True,sharey=True,
                         gridspec_kw={"hspace":.38})
for a,cfg,title in zip(axes,["M_direct","L_direct"],["C528","C1584"]):
    a.set_title(title)
    bottom=np.zeros(len(series))
    for phase,label,color,hatch in phase_labels:
        vals=[]
        for store,sched,_ in series:
            q=PHASE[(PHASE.sweep=="E5")&(PHASE.config==cfg)&(PHASE.store==store)&
                    (PHASE.sched==sched)&(PHASE.phase==phase)]
            assert len(q)==5
            vals.append(100*q.worker_share.mean())
        a.bar(range(len(series)),vals,bottom=bottom,color=color,edgecolor="black",
              linewidth=.35,hatch=hatch,label=label,width=.82)
        bottom+=vals
    assert np.allclose(bottom,100)
    a.set_xticks(range(len(series)),[t[2] for t in series],fontsize=10)
    a.set_ylim(0,100)
# v15: one shared y-axis label and two-row legend, enlarged to 10 pt at native print size.
fig.supylabel("Share of worker time (%)", x=.012, fontsize=10)
axes[0].tick_params(axis="x", which="both", bottom=False, labelbottom=False)
axes[1].tick_params(axis="x", length=2)
axes[0].set_yticks([0,50,100])
h,l=axes[0].get_legend_handles_labels()
fig.legend(h,l,loc="lower center",bbox_to_anchor=(.5,.005),ncol=3,
           frameon=False,fontsize=10,columnspacing=.65,handlelength=1.25,
           handletextpad=.4)
fig.subplots_adjust(left=.19,right=.99,top=.92,bottom=.35)
fig.savefig(GEN/"fig_e5_breakdown.pdf")
plt.close(fig)

# Update only timing/profiling macros derivable from the audit. Historical Serial-normalized
# memory macros are removed so they cannot silently be reused.
l=point("E3","L_direct","orderfree",16)
m=point("E3","M_direct","orderfree",16)
lc=point("E3","L_direct","central",16)
lm=point("E3","L_memory","orderfree",16)
lmc=point("E3","L_memory","central",16)
lmg=point("E3","L_memory","globallock",16)
lmem1=point("E3","L_memory","orderfree",1)
one=point("E3","M_direct","orderfree",1)
thr=TIM.query("sweep=='E7' and store=='orderfree' and cores==16").sort_values("source_rate_hz")
qual=[r for idx,r in thr.iterrows() if (thr[thr.source_rate_hz>=r.source_rate_hz].efficiency>=.5).all()]
assert qual
threshold=qual[0]
weak=E4.query("workers==16").groupby("mode").paired_efficiency.agg(["mean","min","max"])
def share(sweep,config,store,sched,phase):
    q=PHASE.query("sweep==@sweep and config==@config and store==@store and sched==@sched and phase==@phase")
    assert len(q)==5
    return q.worker_share.median()*100
values={"speedupL":f"{l.speedup:.1f}","speedupM":f"{m.speedup:.1f}","speedupCentralL":f"{lc.speedup:.1f}",
        "gainOverCentralL":f"{lc.mean_wall_s/l.mean_wall_s:.1f}","effMaxL":f"{l.efficiency:.1f}",
        "gainOverCentralLMem":f"{lmc.mean_wall_s/lm.mean_wall_s:.1f}",
        "gainOverGlobalLMem":f"{lmg.mean_wall_s/lm.mean_wall_s:.1f}",
        "memoryWallL":f"{lm.mean_wall_s:.2f}","memoryWallLone":f"{lmem1.mean_wall_s:.2f}",
        "memorySlowLone":f"{max(lmem1.times):.3f}",
        "historicalSerialMemReads":"26{,}077{,}267",
        "historicalMemRatioL":f"{lm.speedup:.3f}",
        "historicalMemRatioLone":f"{lmem1.speedup:.3f}",
        "centralManagerWaitPct":f"{share('E5','L_direct','central','dynamic','lock'):.1f}",
        "orderfreeLockWaitPct":f"{share('E5','L_direct','orderfree','dynamic','lock'):.1f}",
        "centralMemoryWaitPct":f"{share('E3','L_memory','central','dynamic','lock'):.1f}",
        "orderfreeMemoryWaitPct":f"{share('E3','L_memory','orderfree','dynamic','lock'):.1f}",
        "eventsPerWindowHalfEffThreshold":f"{threshold.events_per_nominal_window:,.0f}".replace(",", "{,}"),
        "eventsPerWindowHalfEffSpeedup":f"{threshold.speedup:.1f}",
        "eventsPerWindowHalfEffSpeedupMin":f"{threshold.speedup_min:.1f}",
        "eventsPerWindowHalfEffSpeedupMax":f"{threshold.speedup_max:.1f}"}
static=PHASE.query("sweep=='E5' and config=='L_direct' and store=='orderfree' and phase=='barrier' and sched.str.startswith('static')",engine="python")
values["staticBarrierWaitPct"]=f"{100*static.groupby('rep').worker_share.mean().median():.1f}"
for tag,r in [("speedupL",l),("speedupM",m),("speedupCentralL",lc),("speedupOneThreadM",one)]:
    for suffix,col in [("", "speedup"),("Min","speedup_min"),("Max","speedup_max")]:
        values[tag+suffix]=f"{r[col]:.1f}"
for mode in ["direct","memory"]:
    for suffix,c in [("","mean"),("Min","min"),("Max","max")]:
        values["weakEff"+mode.title()+suffix]=f"{weak.loc[mode,c]:.2f}"
# exact paired matched per-repetition direct ratio (different parallel wall times under same rep).
for suf, f in [("Min",min),("Max",max)]:
    values["gainOverCentralL"+suf]=f"{f(a/b for a,b in zip(lc.times,l.times)):.1f}"
num=ROOT/"numbers.tex"
lines=num.read_text().splitlines()
remove=re.compile(r"^\\newcommand\{\\(?:speedup(?:L|M|CentralL|OneThreadM)Mem)(?:Min|Max)?\}")
out=[]
seen=set()
for line in lines:
    if remove.match(line): continue
    mt=re.match(r"^\\newcommand\{\\([A-Za-z]+)\}",line)
    if mt and mt[1] in values:
        key=mt[1];out.append(chr(92)+"newcommand{"+chr(92)+key+"}{"+values[key]+"}");seen.add(key)
    else: out.append(line)
for key,value in values.items():
    if key not in seen: out.append(chr(92)+"newcommand{"+chr(92)+key+"}{"+value+"}")
if not out[0].startswith("% v7"):
    out.insert(0,"% v7: audited timing macros regenerated by audit/regenerate_audited_results.py.")
num.write_text("\n".join(out)+"\n")
print("Timing table, factorial table, E3, E4, E5 figures and audited timing macros regenerated.")
print("Direct:",l.speedup,"Central/NoSig:",lc.mean_wall_s/l.mean_wall_s)
print("Memory: Central/NoSig",lmc.mean_wall_s/lm.mean_wall_s,"Global lock/NoSig",lmg.mean_wall_s/lm.mean_wall_s)
