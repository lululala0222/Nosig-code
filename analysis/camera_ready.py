"""Camera-ready products from the gpu4 rebuttal campaign (commit 81aadce, strict idle host).

Writes camera_ready/generated/numbers_cr.tex and camera_ready/generated/fig_e3_scale.pdf.
Speedups follow the paper's definition: mean Serial wall time / mean parallel wall time,
with an observed range that varies only the parallel time. Serial for C528/C1584 memory
pools the E10 and E15 runs of the same config (ten runs).
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import csv  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402
from matplotlib.ticker import FuncFormatter, LogLocator, NullFormatter  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
HOST = "gpu4"
HASH = "81aadce"
WORDS = {1: "One", 2: "Two", 4: "Four", 8: "Eight", 16: "Sixteen"}


def load(experiment: str) -> list[dict]:
    path = ROOT / "results" / "raw" / experiment.lower() / f"{HOST}.jsonl"
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if not str(row.get("git_hash", "")).startswith(HASH):
            continue
        if str((row.get("extra") or {}).get("experiment", experiment)).upper() != experiment:
            continue
        if row.get("git_dirty"):
            raise SystemExit(f"dirty row in {path}")
        if row.get("hostname") != HOST or row.get("seed") != 1 or row.get("obs") != "deferred":
            raise SystemExit(f"unexpected host/seed/obs in {path}: {row.get('hostname')} {row.get('seed')} {row.get('obs')}")
        wall = float(row.get("wall_s", "nan"))
        if not (wall > 0 and wall == wall):
            raise SystemExit(f"invalid wall_s in {path}")
        row["_config"] = Path(str(row["config_file"])).stem
        rows.append(row)
    if not rows:
        raise SystemExit(f"no {HOST}/{HASH} rows for {experiment}")
    return rows


def walls(rows, config, engine, sched="dynamic", threads=1):
    sel = [r for r in rows if r["_config"] == config and r["engine"] == engine
           and (engine == "serial" or (r.get("sched") == sched and r["threads"] == threads
                                       and r.get("store") == "orderfree"))]
    hashes = {r.get("config_hash") for r in sel}
    reps = [(r.get("extra") or {}).get("rep") for r in sel]
    if len(hashes) > 1:
        raise SystemExit(f"{config}: several config hashes {hashes}")
    if len(set(reps)) != len(reps):
        raise SystemExit(f"{config} {engine} {sched} T={threads}: duplicate repetitions {reps}")
    return [float(r["wall_s"]) for r in sel]


def counts_match(all_rows):
    """Jointly over all experiments: runs of one workload (scheduler-parameter variants share
    their base workload), seed and horizon must report identical events and metrics.counts.
    Returns (groups, groups that include a Serial run)."""
    groups = defaultdict(set)
    serial = defaultdict(bool)
    for r in all_rows:
        counts = dict((r.get("metrics") or {}).get("counts") or {})
        counts.pop("naive_reads", None)
        if not counts or r.get("events") is None:
            raise SystemExit(f"missing counts/events in {r['_config']}")
        base = re.sub(r"_(slack|period)\d+$", "", r["_config"])
        key = (base, r.get("seed"), r.get("sim_time_s") or r.get("sim_time"))
        groups[key].add(json.dumps({"events": r["events"], **counts}, sort_keys=True))
        serial[key] |= r["engine"] == "serial"
    bad = [k for k, v in groups.items() if len(v) != 1]
    if bad:
        raise SystemExit(f"count mismatch: {bad}")
    return len(groups), sum(serial.values())


def speedup(serial, parallel):
    s = statistics.fmean(serial)
    return s / statistics.fmean(parallel), s / max(parallel), s / min(parallel)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=ROOT / "camera_ready" / "generated")
    args = parser.parse_args()
    macros: list[tuple[str, str]] = []

    def m(name: str, value: str) -> None:
        macros.append((name, value))

    data = {e: load(e) for e in ("E10", "E11", "E12", "E13", "E14", "E15", "E18", "E19")}
    groups, serial_groups = counts_match([r for rows in data.values() for r in rows])

    # E10 (+E15 Serial): memory strong scaling.
    mem = {}
    for key, config in (("S", "S_memory"), ("M", "M_memory"), ("L", "L_memory_15s")):
        serial = walls(data["E10"], config, "serial") + walls(data["E15"], config, "serial")
        m(f"crMemSerialRuns{key}", str(len(serial)))
        for t in (1, 2, 4, 8, 16):
            par = walls(data["E10"], config, "parallel", threads=t)
            assert len(par) == 5, (config, t, len(par))
            mem[(key, t)] = speedup(serial, par)
        sp = mem[(key, 16)][0]
        m(f"crMemSpeedup{key}Sixteen", f"{sp:.1f}")
        m(f"crMemEff{key}Sixteen", f"{100 * sp / 16:.1f}")
        m(f"crMemSerialMean{key}", f"{statistics.fmean(serial):.1f}")
        m(f"crMemParMean{key}Sixteen", f"{statistics.fmean(walls(data['E10'], config, 'parallel', threads=16)):.1f}")

    # E11: memory scheduler comparison on C528, Order-free fixed, 16 workers.
    serial = walls(data["E11"], "M_memory", "serial")
    for sched, word in (("static-geo", "Geo"), ("static-sa", "SA"), ("static-oracle", "Oracle"),
                        ("dynamic", "Sticky"), ("dynamic-claim", "Claim")):
        par = walls(data["E11"], "M_memory", "parallel", sched=sched, threads=16)
        assert len(par) == 5, (sched, len(par))
        mean, lo, hi = speedup(serial, par)
        m(f"crSched{word}", f"{mean:.1f}")
        m(f"crSched{word}Range", f"{lo:.1f}--{hi:.1f}")

    # E12: 5.9 MHz calibration-rate source.
    for config, word in (("M_direct_R5p9MHz", "Direct"), ("M_memory_R5p9MHz", "Memory")):
        serial = walls(data["E12"], config, "serial")
        for t in (4, 8, 16):
            par = walls(data["E12"], config, "parallel", threads=t)
            m(f"crLowRate{word}{WORDS[t]}", f"{speedup(serial, par)[0]:.2f}")
        row = next(r for r in data["E12"] if r["_config"] == config and r["engine"] == "parallel")
        m(f"crLowRateEventsPerWindow{word}", f"{row['events'] / row['windows']:.0f}")

    # E13: Sticky parameter sensitivity, relative to the default config of each size.
    for base, word in (("M_direct", "M"), ("L_direct_15s", "L")):
        default = statistics.fmean(walls(data["E13"], base, "parallel", threads=16))
        variants = {r["_config"] for r in data["E13"] if r["_config"].startswith(base + "_")}
        slack = {v: statistics.fmean(walls(data["E13"], v, "parallel", threads=16)) / default - 1
                 for v in variants if "_slack" in v}
        period = {v: statistics.fmean(walls(data["E13"], v, "parallel", threads=16)) / default - 1
                  for v in variants if "_period" in v}
        spread = max([0.0, *slack.values()]) - min([0.0, *slack.values()])
        m(f"crSlackSpread{word}", f"{100 * spread:.1f}")
        zero = [v for v in period if v.endswith("period0")]
        m(f"crPeriodZeroSlowdown{word}", f"{100 * period[zero[0]]:.1f}")
        moved = [float(r["extra"]["moved_lps_mean"]) for r in data["E13"]
                 if r["_config"] == base and r["engine"] == "parallel" and "moved_lps_mean" in r.get("extra", {})]
        reassign = [float(r["extra"]["reassignments"]) for r in data["E13"]
                    if r["_config"] == base and r["engine"] == "parallel" and "reassignments" in r.get("extra", {})]
        m(f"crMovedLPs{word}", f"{statistics.fmean(moved):.1f}")
        m(f"crReassignments{word}", f"{statistics.fmean(reassign):,.0f}")

    # E14/E18/E19: C1584 at 15, 60 and 600 simulated seconds (16 workers).
    for exp, config, name in (("E14", "L_direct_15s", "DirectFifteen"), ("E14", "L_direct", "DirectSixty"),
                              ("E14", "L_memory", "MemorySixty"), ("E18", "L_direct_600s", "DirectSixHundred"),
                              ("E19", "L_memory_600s", "MemorySixHundred")):
        serial = walls(data[exp], config, "serial")
        par = walls(data[exp], config, "parallel", threads=16)
        m(f"crLong{name}", f"{speedup(serial, par)[0]:.1f}")
        m(f"crLongRuns{name}", str(len(par)))

    # Direct vs memory work per event on C1584 15 s (same host): Serial event rate.
    for exp, config, word in (("E14", "L_direct_15s", "Direct"), ("E10", "L_memory_15s", "Memory")):
        rates = [r["events"] / r["wall_s"] / 1e6 for r in data[exp] if r["_config"] == config and r["engine"] == "serial"]
        m(f"crSerialRate{word}L", f"{statistics.fmean(rates):.1f}")
    # Submitted-paper strong-scaling numbers (historical pre-fix all-store sweep E3), from the audit CSV.
    with open(ROOT / "camera_ready" / "audit" / "audit_timing_points.csv", encoding="utf-8") as fh:
        e3rows = [r for r in csv.DictReader(fh) if r["sweep"] == "E3"]
    def e3(config, store, cores):
        hit = [r for r in e3rows if r["config"] == config and r["store"] == store and int(r["cores"]) == cores]
        assert len(hit) == 1, (config, store, cores)
        return hit[0]
    nosig_l = e3("L_direct", "orderfree", 16)
    m("auditEffDirectL", f"{100 * float(nosig_l['efficiency']):.1f}")
    m("auditSerialDirectL", f"{float(nosig_l['serial_mean_s']):.2f}")
    m("auditNoSigDirectL", f"{float(nosig_l['mean_wall_s']):.2f}")
    m("auditOneWorkerSpeedupM", f"{float(e3('M_direct', 'orderfree', 1)['speedup']):.2f}")
    m("auditCentralDirectL", f"{float(e3('L_direct', 'central', 16)['mean_wall_s']):.2f}")
    m("auditCentralMemoryL", f"{float(e3('L_memory', 'central', 16)['mean_wall_s']):.2f}")
    m("crCountGroups", str(groups))
    m("crCountSerialGroups", str(serial_groups))
    assert len(walls(data["E10"], "M_memory", "serial")) + len(walls(data["E15"], "M_memory", "serial")) == 10
    assert len(walls(data["E10"], "L_memory_15s", "serial")) + len(walls(data["E15"], "L_memory_15s", "serial")) == 10
    tables(data, mem, args.out)

    args.out.mkdir(parents=True, exist_ok=True)
    text = ["% Generated by analysis/camera_ready.py from results/raw/*/gpu4.jsonl at " + HASH + "."]
    text += [rf"\newcommand{{\{k}}}{{{v}}}" for k, v in macros]
    (args.out / "numbers_cr.tex").write_text("\n".join(text) + "\n", encoding="utf-8")
    figure(mem, args.out)
    print(f"wrote {len(macros)} macros; count invariance held in {groups} config groups")


def topology(seconds: int) -> dict[str, float]:
    fields: dict[str, float] = {}
    text = (ROOT / "results" / "raw" / "e18" / f"contacts_L_{seconds}s.txt").read_text(encoding="utf-8")
    for token in text.replace(":", " ").split():
        key, sep, value = token.partition("=")
        if sep:
            try:
                fields.setdefault(key, float(value))
            except ValueError:
                pass
    return fields


def tables(data, mem, out: Path) -> None:
    def mean16(exp, config, sched="dynamic"):
        return statistics.fmean(walls(data[exp], config, "parallel", sched=sched, threads=16))

    # Sticky parameter sensitivity (E13): wall-time change relative to the default parameters.
    rows = []
    for label, suffix in ((r"slack 0\%", "slack00"), (r"slack 1\%", "slack01"), (r"slack 5\%", "slack05"),
                          (r"slack 10\%", "slack10"), ("period 0 (every round)", "period0"),
                          ("period 4", "period4"), ("period 40", "period40")):
        cells = []
        for base in ("M_direct", "L_direct_15s"):
            change = 100 * (mean16("E13", f"{base}_{suffix}") / mean16("E13", base) - 1)
            cells.append(f"{change:+.1f}")
        rows.append(f"{label} & {cells[0]} & {cells[1]} \\\\")
    (out / "tab_cr_sticky.tex").write_text(
        "% Generated by analysis/camera_ready.py (E13, gpu4, five runs each).\n"
        "\\begin{tabular}{@{}lrr@{}}\n\\toprule\n"
        "Setting & C528 (\\%) & C1584 (\\%) \\\\\n\\midrule\n" + "\n".join(rows) +
        "\n\\bottomrule\n\\end{tabular}\n", encoding="utf-8")

    # Horizons and topology changes (C1584, 16 workers).
    spans = {15: ("E14", "L_direct_15s", "E10", "L_memory_15s"), 60: ("E14", "L_direct", "E14", "L_memory"),
             600: ("E18", "L_direct_600s", "E19", "L_memory_600s")}
    rows = []
    for seconds, (de, dc, me, mc) in spans.items():
        topo = topology(seconds)
        changes = topo["contact_starts"] + topo["contact_ends"]
        direct = speedup(walls(data[de], dc, "serial"), walls(data[de], dc, "parallel", threads=16))[0]
        mser = walls(data[me], mc, "serial") + (walls(data["E15"], mc, "serial") if me == "E10" else [])
        memory = speedup(mser, walls(data[me], mc, "parallel", threads=16))[0]
        runs = (f"{len(walls(data[de], dc, 'parallel', threads=16))}/"
                f"{len(walls(data[me], mc, 'parallel', threads=16))}")
        rows.append(f"{seconds}\\,s & {changes:,.0f} & {topo['satellite_visible_set_changes']:,.0f} & "
                    f"{direct:.1f} & {memory:.1f} & {runs} \\\\")
    (out / "tab_cr_horizon.tex").write_text(
        "% Generated by analysis/camera_ready.py (E10/E14/E15/E18/E19 on gpu4; nosig-contacts, seed 1).\n"
        "\\begin{tabular}{@{}lrrrrr@{}}\n\\toprule\n"
        "Horizon & Contact & Visible-set & Direct & Memory & NoSig runs \\\\\n"
        " & changes & changes & speedup & speedup & (dir./mem.) \\\\\n\\midrule\n" + "\n".join(rows) +
        "\n\\bottomrule\n\\end{tabular}\n", encoding="utf-8")

    # 5.9 MHz calibration-rate source (E12).
    rows = []
    for config, label in (("M_direct_R5p9MHz", "C528 direct"), ("M_memory_R5p9MHz", "C528 memory")):
        serial = walls(data["E12"], config, "serial")
        cells = [f"{speedup(serial, walls(data['E12'], config, 'parallel', threads=t))[0]:.2f}" for t in (4, 8, 16)]
        rows.append(f"{label} & " + " & ".join(cells) + " \\\\")
    (out / "tab_cr_lowrate.tex").write_text(
        "% Generated by analysis/camera_ready.py (E12, gpu4, five runs each).\n"
        "\\begin{tabular}{@{}lrrr@{}}\n\\toprule\n"
        "Workload & 4 cores & 8 cores & 16 cores \\\\\n\\midrule\n" + "\n".join(rows) +
        "\n\\bottomrule\n\\end{tabular}\n", encoding="utf-8")

    # Memory-mode scheduler comparison (E11) with observed ranges (one row per policy).
    serial = walls(data["E11"], "M_memory", "serial")
    rows = []
    for sched, label in (("static-geo", "Geo (static)"), ("static-sa", "SA (static)"),
                         ("static-oracle", "Oracle (static)"), ("dynamic-claim", "Claim (online)"),
                         ("dynamic", "Sticky (online)")):
        mean, lo, hi = speedup(serial, walls(data["E11"], "M_memory", "parallel", sched=sched, threads=16))
        rows.append(f"{label} & {mean:.1f} & {lo:.1f}--{hi:.1f} \\\\")
    (out / "tab_cr_sched.tex").write_text(
        "% Generated by analysis/camera_ready.py (E11, gpu4, five runs each).\n"
        "\\begin{tabular}{@{}lrr@{}}\n\\toprule\n"
        "Placement & Speedup & Range \\\\\n\\midrule\n" + "\n".join(rows) +
        "\n\\bottomrule\n\\end{tabular}\n", encoding="utf-8")

    # Provenance table (one row per reported result).
    with open(ROOT / "camera_ready" / "audit" / "audit_timing_points.csv", encoding="utf-8") as fh:
        audit = list(csv.DictReader(fh))
    def audit_reps(sweep):
        return {int(r["reps"]) for r in audit if r["sweep"] == sweep}
    def one(v):
        assert len(v) == 1, v
        return next(iter(v))
    def n(exp, config, engine, sched="dynamic", threads=16):
        return len(walls(data[exp], config, engine, sched=sched, threads=threads))
    e3, e5 = one(audit_reps("E3")), one(audit_reps("E5"))
    matched = [json.loads(line) for line in (ROOT / "results/raw/e3m_matched/gpu4.jsonl").read_text().splitlines() if line.strip()]
    m_ser = sum(1 for r in matched if r["config_name"] == "L_memory" and r["engine"] == "serial")
    m_par = sum(1 for r in matched if r["config_name"] == "L_memory" and r["engine"] == "parallel" and r["threads"] == 16)
    def psq_reps(mode):
        rows_ = [json.loads(line) for line in (ROOT / f"results/raw/e17/{HOST}-{mode}-sequence.jsonl").read_text().splitlines() if line.strip()]
        return one({(r.get("extra") or {}).get("suite_reps") for r in rows_ if (r.get("extra") or {}).get("campaign") == f"e17-{mode}-{HOST}"})
    rows = [
        ("Direct strong scaling (Fig.~\\ref{fig:scale}, top)", "Pre-fix all-store sweep (paper)", f"{e3}", f"{e3}, same sweep"),
        ("Store $\\times$ placement factorial (Table~\\ref{tab:ablation})", "Independent factorial cohort (paper)", f"{e5}", f"{e5}, same cohort"),
        ("Memory endpoints, 16 cores", "Post-fix matched cohort (paper)", f"{m_par}", f"{m_ser}, alternating order"),
        ("Memory strong scaling (Fig.~\\ref{fig:scale}, bottom)", "Later sweep, same host",
         f"{n('E10', 'L_memory_15s', 'parallel')}", f"{n('E10', 'L_memory_15s', 'serial') + n('E15', 'L_memory_15s', 'serial')} pooled (C144: {n('E10', 'S_memory', 'serial')})"),
        ("Memory placement (Table~\\ref{tab:cr-sched})", "Later campaign, C528 memory", f"{n('E11', 'M_memory', 'parallel')}", f"{n('E11', 'M_memory', 'serial')}"),
        ("Sticky parameters (Table~\\ref{tab:cr-sticky})", "Later campaign, direct", f"{n('E13', 'M_direct', 'parallel')}", "default parameters"),
        ("Horizons 15/60/600\\,s (Table~\\ref{tab:cr-horizon})", "Later campaign, C1584",
         f"{n('E14', 'L_direct_15s', 'parallel')}/{n('E14', 'L_direct', 'parallel')}/{n('E18', 'L_direct_600s', 'parallel')}",
         f"{n('E14', 'L_direct_15s', 'serial')}/{n('E14', 'L_direct', 'serial')}/{n('E18', 'L_direct_600s', 'serial')} (direct)"),
        ("Calibration-rate source (Table~\\ref{tab:cr-lowrate})", "Later campaign, C528 at 5.9\\,MHz", f"{n('E12', 'M_direct_R5p9MHz', 'parallel')}", f"{n('E12', 'M_direct_R5p9MHz', 'serial')}"),
        ("\\psq comparison (Table~\\ref{tab:cr-psq})", "Later campaign, C144 snapshot", f"{psq_reps('direct')} (direct), {psq_reps('memory')} (memory)", "median of own runs"),
        ("Frozen contact plan", "Serial accuracy study, development host", "--", "1 Serial run per plan"),
        ("Lock statistics", "Factorial cohort (paper)", f"{e5}", "--"),
    ]
    body = "\n".join(f"{a} & {b} & {c} & {d} \\\\" for a, b, c, d in rows)
    (out / "tab_cr_cohorts.tex").write_text(
        "% Generated by analysis/camera_ready.py (paper audit CSV and gpu4 rows).\n"
        "\\begin{tabular}{@{}p{0.29\\textwidth}p{0.28\\textwidth}lp{0.2\\textwidth}@{}}\n\\toprule\n"
        "Result & Cohort & NoSig runs & Serial runs \\\\\n\\midrule\n" + body +
        "\n\\bottomrule\n\\end{tabular}\n", encoding="utf-8")


def figure(mem, out: Path) -> None:
    """Figure 5: direct row from the paper's audited cohort, memory row from the gpu4 sweep."""
    with open(ROOT / "camera_ready" / "audit" / "audit_timing_points.csv", encoding="utf-8") as fh:
        tim = [r for r in csv.DictReader(fh) if r["sweep"] == "E3" and r["engine"] == "parallel"]
    stores = [("orderfree", "NoSig", "#0072B2", "o"), ("central", "Central", "#D55E00", "s"),
              ("sharded", "Sharded", "#009E73", "^"), ("globallock", "Global lock", "#E69F00", "D")]
    plt.rcParams.update({"font.family": "serif", "font.size": 10, "axes.labelsize": 10,
                         "axes.titlesize": 10, "xtick.labelsize": 10, "ytick.labelsize": 10,
                         "legend.fontsize": 10, "pdf.fonttype": 42,
                         "axes.spines.top": False, "axes.spines.right": False})
    fig, ax = plt.subplots(2, 3, figsize=(7, 4.15), sharex=True, sharey=True,
                           gridspec_kw={"hspace": .32, "wspace": .35})
    for i, (c, name) in enumerate([("S", "C144"), ("M", "C528"), ("L", "C1584")]):
        a = ax[0, i]
        for store, label, color, mk in stores:
            t = sorted((r for r in tim if r["config"] == c + "_direct" and r["store"] == store),
                       key=lambda r: int(r["cores"]))
            xs = [int(r["cores"]) for r in t]
            vals = np.array([float(r["speedup"]) for r in t])
            lo = np.array([float(r["speedup_min"]) for r in t])
            hi = np.array([float(r["speedup_max"]) for r in t])
            a.errorbar(xs, vals, yerr=[np.maximum(0, vals - lo), np.maximum(0, hi - vals)],
                       color=color, marker=mk, lw=1.15, markersize=3.5, capsize=1.5, elinewidth=.7)
        # Panel label placed where Matplotlib puts an axes title (6 pt above, baseline aligned).
        a.annotate(name, xy=(0.5, 1), xycoords="axes fraction", xytext=(0, 6), textcoords="offset points",
                   ha="center", va="baseline", fontsize=10, fontweight="semibold")
        b = ax[1, i]
        cores = [1, 2, 4, 8, 16]
        vals = np.array([mem[(c, t)][0] for t in cores])
        lo = np.array([mem[(c, t)][1] for t in cores])
        hi = np.array([mem[(c, t)][2] for t in cores])
        b.errorbar(cores, vals, yerr=[np.maximum(0, vals - lo), np.maximum(0, hi - vals)],
                   color=stores[0][2], marker="o", lw=1.15, markersize=3.5, capsize=1.5, elinewidth=.7)
        for a in (ax[0, i], b):
            a.set_xscale("log", base=2)
            a.set_yscale("log")
            a.yaxis.set_major_locator(LogLocator(base=10, subs=(1.0,)))
            a.yaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{x:g}"))
            a.yaxis.set_minor_formatter(NullFormatter())
            a.set_xlim(.93, 17.4)
            a.set_xticks(cores, cores)
            a.set_ylim(.075, 21)
            a.grid(axis="y", which="major", alpha=.16, lw=.5)
            a.plot([1, 16], [1, 16], ":", color="#777777", lw=.9, zorder=0)
            a.axhline(1, lw=.65, color="#9b9b9b", zorder=0)
    ax[0, 0].set_ylabel("Direct: speedup\nvs. Serial")
    ax[1, 0].set_ylabel("Memory: speedup\nvs. Serial")
    handles = [Line2D([0], [0], color=color, marker=mk, lw=1.2, markersize=4, label=label)
               for _, label, color, mk in stores]
    fig.legend(handles=handles, loc="lower center", bbox_to_anchor=(.5, .005), ncol=4, frameon=False)
    fig.supxlabel("Total physical cores", fontsize=10, y=.085)
    fig.subplots_adjust(left=.15, right=.985, bottom=.225, top=.94)
    fig.savefig(out / "fig_e3_scale.pdf")
    plt.close(fig)


if __name__ == "__main__":
    main()
