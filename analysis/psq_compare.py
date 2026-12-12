#!/usr/bin/env python3
"""Generate E17 speed and accuracy tables from one three-arm campaign."""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
from statistics import mean, median

ROOT = Path(__file__).resolve().parents[1]
ARMS = ("dynamic", "sequence", "frozen")
LABELS = {"S_memory": ("C144 memory", "COneFourFourMemory"),
          "S_direct": ("C144 direct", "COneFourFourDirect"),
          "M_memory": ("C528 memory", "CFiveTwoEightMemory")}
WORDS = {1: "One", 2: "Two", 4: "Four", 8: "Eight", 16: "Sixteen"}


def load_paths(args):
    if args.host:
        return {arm: args.input_dir / f"{args.host}-{arm}.jsonl" for arm in ARMS}
    candidates = sorted(args.input_dir.glob("*-dynamic.jsonl"))
    if len(candidates) != 1:
        raise ValueError("select --host when the input directory has zero or multiple host prefixes")
    host = candidates[0].name.removesuffix("-dynamic.jsonl")
    return {arm: args.input_dir / f"{host}-{arm}.jsonl" for arm in ARMS}


def load_campaign(paths, campaign):
    arms = {arm: [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
            for arm, path in paths.items()}
    ids = {row["extra"].get("campaign") for row in arms["dynamic"]
           if row["extra"].get("experiment") == "E17"}
    if campaign is None:
        if len(ids) != 1:
            raise ValueError("select exactly one E17 run with --campaign")
        campaign = ids.pop()
    groups = defaultdict(lambda: defaultdict(list))
    cohorts = set()
    revisions = set()
    for arm, rows in arms.items():
        for row in rows:
            extra = row["extra"]
            if extra.get("campaign") != campaign:
                continue
            if row["schema"] != 1 or extra.get("experiment") != "E17" or extra.get("arm") != arm:
                raise ValueError(f"invalid E17 row in {paths[arm]}")
            scenario = extra["scenario"]
            if scenario not in LABELS or row["mode"] != scenario.split("_")[1]:
                raise ValueError(f"invalid E17 scenario or mode: {scenario}")
            cohorts.add((row["hostname"].split(".")[0], row["seed"], row["sim_time_s"]))
            revisions.add(row["git_hash"])
            groups[scenario][arm].append(row)
    if len(cohorts) != 1 or not groups:
        raise ValueError("E17 arms must share a single host, seed and simulated horizon")
    if len(revisions) != 1:
        raise ValueError("E17 arms must share a NoSig revision")
    return campaign, cohorts.pop(), groups


def pilot_and_timings(rows, arm):
    pilots = [row for row in rows if row["extra"]["purpose"] == "accuracy"]
    timings = defaultdict(list)
    for row in rows:
        extra = row["extra"]
        if extra["purpose"] == "accuracy":
            continue
        if extra["purpose"] != "timing" or "station_pair_counts" in extra or row["wall_s"] <= 0:
            raise ValueError(f"invalid timing or a NoSig pilot mixed into the {arm} timing data")
        engines = {"sequence-parallel"} if arm == "sequence" else {"serial", "parallel"}
        if row["engine"] not in engines:
            raise ValueError(f"unexpected engine in the {arm} arm")
        if row["engine"] == "parallel" and (row["store"], row["sched"]) != ("orderfree", "dynamic"):
            raise ValueError(f"unexpected NoSig store or scheduler in the {arm} arm")
        timings[(row["engine"], row["threads"])].append(row)
    if arm == "sequence":
        if pilots:
            raise ValueError("native station counters must come from its regular measurements")
        return None, timings
    if len(pilots) != 1 or pilots[0]["engine"] != "serial":
        raise ValueError(f"expected exactly one serial accuracy pilot in the {arm} arm")
    pilot = pilots[0]
    counts = pilot["metrics"]["counts"]
    extra = pilot["extra"]
    if (sum(extra["station_measurements"]) != counts["measured"]
            or sum(count for _, _, count in extra["station_pair_counts"]) != counts["pairs_created"]):
        raise ValueError(f"inconsistent station or source counts in the {arm} pilot")
    for rows in timings.values():
        for row in rows:
            if (row["config_hash"], row["events"], row["metrics"]["counts"]) != (
                    pilot["config_hash"], pilot["events"], counts):
                raise ValueError(f"NoSig count or config invariance failed in the {arm} arm")
    return pilot, timings


def check_matrix(timings):
    dynamic = timings["dynamic"]
    workers = sorted(n for engine, n in dynamic if engine == "parallel")
    planned = {(row["extra"].get("suite_workers"), row["extra"].get("suite_reps"))
               for arm in timings.values() for runs in arm.values() for row in runs}
    if len(planned) != 1:
        raise ValueError("E17 rows disagree on the planned matrix")
    max_workers, planned_reps = planned.pop()
    if not workers or workers != [n for n in WORDS if n <= (max_workers or max(workers))]:
        raise ValueError("missing expected NoSig dynamic worker counts")
    expected = {"dynamic": {("serial", 1), *(("parallel", n) for n in workers)},
                "frozen": {("serial", 1), ("parallel", max(workers))},
                "sequence": {("sequence-parallel", n) for n in workers}}
    reps = planned_reps or len(dynamic.get(("serial", 1), []))
    budgets = defaultdict(set)
    for arm, keys in expected.items():
        if not reps or set(timings[arm]) != keys:
            raise ValueError(f"incomplete speed matrix for {arm}")
        for (_, n), runs in timings[arm].items():
            if sorted(r["extra"]["rep"] for r in runs) != list(range(1, reps+1)):
                raise ValueError(f"missing or repeated timing runs for {arm}")
            for row in runs:
                cpus = tuple(row["extra"]["cpu_budget"])
                if len(set(cpus)) != n:
                    raise ValueError(f"expected {n} distinct CPUs in the {arm} arm")
                budgets[n].add(cpus)
    if any(len(masks) != 1 for masks in budgets.values()):
        raise ValueError("E17 arms or repetitions disagree on the CPU mask")
    full = next(iter(budgets[max(workers)]))
    if any(next(iter(masks)) != full[:n] for n, masks in budgets.items()):
        raise ValueError("E17 CPU masks must be nested within the largest mask")


def distribution(counts):
    total = sum(counts)
    return [count / total for count in counts] if total else None


def moved_fraction(reference, candidate):
    if len(reference) != len(candidate):
        raise ValueError("station indices differ across arms")
    left, right = distribution(reference), distribution(candidate)
    if left is None or right is None:
        return None
    return sum(abs(a-b) for a, b in zip(left, right)) / 2


def offered_counts(pilot):
    station_count = len(pilot["extra"]["station_measurements"])
    offset = len(pilot["extra"]["lp_events"]) - station_count
    halves = [0] * station_count
    for a, b, pairs in pilot["extra"]["station_pair_counts"]:
        if not offset <= a < b < offset + station_count:
            raise ValueError("invalid station LP ID in NoSig source pilot")
        halves[a-offset] += pairs
        halves[b-offset] += pairs
    return halves


def summarize(groups):
    speed, accuracy = [], []
    for scenario in LABELS:
        if scenario not in groups:
            continue
        pilots, timings = {}, {}
        for arm in ARMS:
            pilots[arm], timings[arm] = pilot_and_timings(groups[scenario][arm], arm)
        check_matrix(timings)
        for arm, variants in timings.items():
            baseline = ("sequence-parallel", 1) if arm == "sequence" else ("serial", 1)
            base_s = median(row["wall_s"] for row in variants[baseline])
            for (engine, workers), runs in sorted(variants.items(), key=lambda item: (item[0][0] != "serial", item[0][1])):
                wall = median(row["wall_s"] for row in runs)
                speed.append({"scenario": scenario, "arm": arm, "engine": engine, "workers": workers,
                              "reps": len(runs), "wall": wall, "speedup": base_s / wall,
                              "events_per_s": median(row["events"] / row["wall_s"] for row in runs)})
        direct = scenario.endswith("direct")
        metric = "pairs_created" if direct else "delivered_pairs"
        ref = pilots["dynamic"]
        ref_count = ref["metrics"]["counts"][metric]
        ref_station = ref["extra"]["station_measurements"]
        reference_fidelity = ref["metrics"]["outcomes"]["fidelity_deferred_mean"]
        for arm in ("dynamic", "frozen"):
            pilot = pilots[arm]
            value = pilot["metrics"]["counts"][metric]
            measured = pilot["extra"]["station_measurements"]
            fidelity = pilot["metrics"]["outcomes"]["fidelity_deferred_mean"]
            accuracy.append({"scenario": scenario, "arm": arm, "workers": None, "count": value, "native_count": None,
                             "count_delta": value - ref_count,
                             "moved": moved_fraction(ref_station, measured),
                             "measurements": sum(measured), "served": sum(n > 0 for n in measured),
                             "station_shares": distribution(measured),
                             "fidelity": fidelity, "fidelity_delta": (fidelity-reference_fidelity
                                 if fidelity is not None and reference_fidelity is not None else None),
                             "offered_moved": moved_fraction(offered_counts(ref), offered_counts(pilot))})

        for (_, workers), runs in sorted(timings["sequence"].items()):
            vectors = [row["extra"]["station_measurements"] for row in runs]
            for row, measured in zip(runs, vectors):
                if sum(measured) != row["extra"]["delivered_halves"]:
                    raise ValueError("native station counts do not match measured halves")
            distances = [moved_fraction(ref_station, vector) for vector in vectors]
            shares = [distribution(vector) for vector in vectors]
            accuracy.append({"scenario": scenario, "arm": "sequence", "workers": workers,
                             "count": None, "count_delta": None,
                             "native_count": median(row["extra"]["delivered_pairs"] for row in runs),
                             "moved": median(distances) if all(value is not None for value in distances) else None,
                             "measurements": median(map(sum, vectors)),
                             "served": median(sum(n > 0 for n in vector) for vector in vectors),
                             "station_shares": [mean(station) for station in zip(*shares)]
                             if all(share is not None for share in shares) else None,
                             "fidelity": None, "fidelity_delta": None, "offered_moved": None})
    return speed, accuracy


def format_value(value, decimals=0, factor=1):
    return "n/a" if value is None else f"{value*factor:.{decimals}f}"


def format_seconds(value):
    """Wall time for prose: integer with separators from 100 s, two decimals from 1 s, else three significant digits."""
    if value is None:
        return "n/a"
    if value >= 100:
        return f"{value:,.0f}"
    if value >= 1:
        return f"{value:.2f}"
    return f"{value:.3g}"


def accuracy_values(row):
    return [format_value(row[key], places, factor) for key, places, factor in (
        ("count", 0, 1), ("count_delta", 0, 1), ("native_count", 1, 1),
        ("measurements", 1, 1), ("served", 1, 1), ("moved", 1, 100),
        ("offered_moved", 1, 100), ("fidelity", 4, 1), ("fidelity_delta", 4, 1))]


def render(campaign, cohort, speed, accuracy, c528_skipped=False):
    host, seed, horizon = cohort
    md = ["# E17 · Parallel SeQUeNCe and NoSig", "",
          f"Campaign `{campaign}` on `{host}`, seed {seed}, {horizon:g} simulated seconds in every arm.", ""]
    if horizon <= 1:
        md += ["**Pipeline validation only.** The horizon ends before any second contact sample.", ""]
    if c528_skipped:
        md += ["C528 is absent because its one-rank native admission did not complete successfully.",
               "The native failure sidecar records the attempt.", ""]
    md += ["Timing uses the median loop wall time and the median per-run event rate. Speedup is",
           "relative to that arm’s own baseline (NoSig Serial or native one-rank MPI). Native",
           "events are executed protocol callbacks. NoSig events include stale cutoff handlers.",
           "Native MPI ranks and the C++ manager share the listed physical-core budget.", "",
           "| Scenario | Arm | Engine | Workers | Reps | Wall (s) | Self speedup | Events/s |",
           "|---|---|---|---:|---:|---:|---:|---:|"]
    macros = ["% Generated by analysis/psq_compare.py.", f"% Campaign {campaign}, host {host}, seed {seed}.",
              rf"\newcommand{{\PSQHorizonSeconds}}{{{horizon:g}}}",
              rf"\newcommand{{\PSQIncludesContactUpdate}}{{{int(horizon > 1)}}}"]
    if horizon <= 1:
        macros.insert(2, "% Pipeline validation only. The run ends before the second contact sample.")
    for row in speed:
        scenario = LABELS[row["scenario"]]
        wall, speedup, rate = [format_value(row[key], places)
                               for key, places in (("wall", 4), ("speedup", 2), ("events_per_s", 0))]
        md.append(f"| {scenario[0]} | {row['arm']} | {row['engine']} | {row['workers']} | "
                  f"{row['reps']} | {wall} | {speedup} | {rate} |")
        variant = "Serial" if row["engine"] == "serial" else WORDS[row["workers"]]
        prefix = f"PSQ{scenario[1]}{row['arm'][:1].upper() + row['arm'][1:]}{variant}"
        macros.extend(rf"\newcommand{{\{prefix}{name}}}{{{value}}}"
                      for name, value in (("WallSeconds", format_seconds(row["wall"])),
                                          ("Speedup", speedup), ("EventsPerSecond", rate)))
    md += ["", "Accuracy compares the NoSig Serial pilots and native medians at each rank count. Station",
           "load counts terminal local measurements, including a half measured before its partner",
           "or before the horizon. Stations served have at least one such measurement.",
           "The misattributed load fraction is half the L1 distance between normalized shares.",
           "An arm with zero measurements has no load distribution. Native medians require a",
           "defined distribution in every repetition. Offered load counts each NoSig source",
           "coincidence at both intended endpoints, including photons still in flight.", "",
           "The comparable count is NoSig’s finalized delivered pairs in memory mode and",
           "source coincidences in direct mode. Native initiator callbacks describe heralded",
           "entanglement consumption. They do not establish both-end completion, NoSig’s",
           "terminal finalization, or a satellite source coincidence. Comparable native count",
           "and count delta are therefore n/a. Native reported fidelity is protocol metadata",
           "and lacks NoSig’s terminal density-matrix semantics. Its comparable fidelity is n/a.",
           "NoSig reports delivered fidelity for memory mode when deliveries exist.", "",
           "| Scenario | Arm | MPI ranks | NoSig pairs | Pair delta vs dynamic | Native callbacks | Measured halves | Stations served | Measured load moved (%) | Source load moved (%) | Delivered fidelity | Fidelity delta |",
           "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for row in accuracy:
        scenario = LABELS[row["scenario"]]
        values = accuracy_values(row)
        workers = row["workers"]
        md.append("| " + " | ".join([scenario[0], row["arm"], str(workers) if workers else "—", *values]) + " |")
        prefix = f"PSQ{scenario[1]}{row['arm'].capitalize()}"
        prefixes = [prefix + WORDS[workers]] if workers is not None else [prefix]
        if workers == 1:
            prefixes.append(prefix)
        for name, value in zip(("ComparablePairs", "PairDelta", "NativeCallbacks", "MeasuredHalves",
                                "StationsServed", "LoadMovedPercent", "SourceLoadMovedPercent",
                                "DeliveredFidelity", "FidelityDelta"), values):
            rendered = r"\textnormal{n/a}" if value == "n/a" else value
            macros.extend(rf"\newcommand{{\{key}{name}}}{{{rendered}}}" for key in prefixes)
    md += ["", "<details>", "<summary>Per-station shares of measured load</summary>", "",
           "Shares are percentages indexed by ground station. The native column averages",
           "normalized one-rank shares across repetitions when every repetition has measurements.",
           "Stations with zero share in all defined columns are omitted.", "",
           "| Scenario | Station | Dynamic (%) | Frozen (%) | Native (%) |",
           "|---|---:|---:|---:|---:|"]
    for scenario, (label, _) in LABELS.items():
        shares = {row["arm"]: row["station_shares"] for row in accuracy
                  if row["scenario"] == scenario and row["workers"] in (None, 1)}
        if not shares:
            continue
        defined = [vector for vector in shares.values() if vector is not None]
        for station, station_shares in enumerate(zip(*defined)):
            if any(station_shares):
                values = [format_value(shares[arm][station] if shares[arm] is not None else None, 1, 100)
                          for arm in ("dynamic", "frozen", "sequence")]
                md.append("| " + " | ".join([label, str(station), *values]) + " |")
    md += ["", "</details>"]
    md += ["", "Dynamic versus frozen NoSig isolates the effect of holding geometry and source",
           "assignments at t=0. The native snapshot also uses a different generation and delivery",
           "protocol, so this control does not assign the native accuracy gap to dynamics alone.",
           "See [PSQ_FEATURES.md](PSQ_FEATURES.md) for the protocol and execution differences."]
    return "\n".join(md) + "\n", "\n".join(macros) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, default=ROOT / "results/raw/e17")
    parser.add_argument("--host", help="the output filename prefix, required if there is more than one host")
    parser.add_argument("--campaign", help="required if the input has more than one campaign")
    parser.add_argument("--out", type=Path, default=ROOT / "paper_figs/rebuttal")
    args = parser.parse_args()
    try:
        paths = load_paths(args)
        campaign, cohort, groups = load_campaign(paths, args.campaign)
        speed, accuracy = summarize(groups)
    except (OSError, KeyError, ValueError) as error:
        parser.exit(2, f"E17 analysis: {error}\n")
    failures = paths["sequence"].with_suffix(".failures.jsonl")
    c528_skipped = ("M_memory" not in groups and failures.exists()
                    and any(row.get("campaign") == campaign and row.get("scenario") == "M_memory"
                            for row in map(json.loads, failures.read_text().splitlines())))
    markdown, latex = render(campaign, cohort, speed, accuracy, c528_skipped)
    docs = (ROOT / "docs/PSQ_SATELLITE.md").read_text()
    feature_table = docs.split("## Feature-gap table\n", 1)[1].split("\n## ", 1)[0]
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "PSQ_COMPARE.md").write_text(markdown)
    (args.out / "numbers_psq.tex").write_text(latex)
    (args.out / "PSQ_FEATURES.md").write_text("# E17 feature support\n" + feature_table)


if __name__ == "__main__":
    main()
