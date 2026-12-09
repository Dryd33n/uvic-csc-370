"""Build the figures and LaTeX tables for docs/Index Analysis/index-analysis.tex
from the output of tools/index_benchmark.py.

The report is a before/after comparison:
  Before  configuration A, (portfolio_id): no declared index, only the one InnoDB
          creates for fk_transaction_portfolio
  After   configuration C, the covering index in sql/ddl.sql
The benchmark also times an intermediate index (B); it is not reported. Holm
correction is recomputed over the 13 before/after tests only.

Usage: python3 tools/index_report.py "docs/Index Analysis/data"
Writes into that folder: fig_forest.pdf, fig_box.pdf, table_*.tex, plan_*.txt, macros.tex.
Needs: pip install -r tools/requirements-analysis.txt
"""

import csv
import json
import os
import sys
from collections import defaultdict

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.ticker  # noqa: E402,F401

d = sys.argv[1]
r = json.load(open(os.path.join(d, "results.json")))
S = r["summary"]
BEFORE, AFTER = "A", "C"
cmp = {x["workload"]: x for x in r["comparisons"] if x["base"] == BEFORE and x["new"] == AFTER}
COLORS = {BEFORE: "#8c8c8c", AFTER: "#dd8452"}
NAMES = {BEFORE: "Before", AFTER: "After"}
PLAIN = {"pf_holdings": "v_holdings, 1 portfolio ×200", "sell_check": "C.7.8 sell check ×200",
         "trades": "200 trade inserts"}
LABEL = {"v_holdings": "v\\_holdings", "pf_holdings": "v\\_holdings, 1 portfolio $\\times$200",
         "sell_check": "C.7.8 sell check $\\times$200", "trades": "200 trade inserts"}
order = ["sell_check", "trades", "pf_holdings", "v_holdings", "holds", "Q1", "Q3", "Q5", "Q11",
         "Q4", "Q6", "Q8", "Q10"]
assert set(order) == set(r["workloads"]) == set(cmp)


def holm(key):
    ws = sorted(cmp, key=lambda w: cmp[w][key])
    m, running, out = len(ws), 0.0, {}
    for rank, w in enumerate(ws):
        running = max(running, min(1.0, (m - rank) * cmp[w][key]))
        out[w] = running
    return out


p_paired = holm("paired_wilcoxon_p")
p_pooled = holm("mw_p")


def speed(ratio):
    """Speed change in percent from a time ratio after/before: before/after - 1."""
    return (1.0 / ratio - 1.0) * 100.0


def speed_tex(v):
    if round(v) == 0:
        return "0\\%"
    return f"{v:+.0f}\\%".replace("-", "$-$")


def p_fmt(p):
    if p >= 0.995:
        return "1"
    if p < 1e-3:
        m, e = f"{p:.1e}".split("e")
        return f"${m}\\times10^{{{int(e)}}}$"
    return f"{p:.3f}" if p < 0.1 else f"{p:.2f}"


def tex_label(w):
    return LABEL.get(w, w)


def num(n):
    return f"{n:,}".replace(",", "{,}")


# ---------------- forest plot ----------------
fig, ax = plt.subplots(figsize=(7.2, 4.6))
y = list(range(len(order)))[::-1]
for yi, w in zip(y, order):
    x = cmp[w]
    f = 1 / x["paired_gm_ratio"]
    lo, hi = 1 / x["paired_ci"][1], 1 / x["paired_ci"][0]
    sig = p_paired[w] < 0.05
    ax.errorbar(f, yi, xerr=[[f - lo], [hi - f]], fmt="o", ms=5, capsize=2, lw=1.3,
                color=COLORS[AFTER] if sig else "#8c8c8c")
ax.axvline(1.0, color="black", lw=0.8)
ax.set_xscale("log")
ticks = [0.8, 1.0, 1.5, 2, 3, 4]
ax.set_xticks(ticks)
ax.set_xticklabels([f"{(t - 1) * 100:+.0f}%" if t != 1 else "0%" for t in ticks])
ax.xaxis.set_minor_formatter(matplotlib.ticker.NullFormatter())
ax.set_yticks(y)
ax.set_yticklabels([PLAIN.get(w, w) for w in order])
ax.set_xlabel("Speed change, after vs. before (95% CI)\n+100% = twice as fast; < 0% = slower")
ax.grid(axis="x", alpha=0.3)
ax.legend([plt.Line2D([], [], color=COLORS[AFTER], marker="o"), plt.Line2D([], [], color="#8c8c8c", marker="o")],
          ["significant", "not significant"], loc="lower center", bbox_to_anchor=(0.5, 1.0), ncol=2,
          fontsize=8, frameon=False)
fig.tight_layout()
fig.savefig(os.path.join(d, "fig_forest.pdf"))

# ---------------- box plots ----------------
samples = defaultdict(list)
with open(os.path.join(d, "samples.csv")) as f:
    for row in csv.DictReader(f):
        samples[(row["config"], row["workload"])].append(float(row["ms"]))
fig, axes = plt.subplots(3, 5, figsize=(10, 6.4))
for ax, w in zip(axes.flat, order):
    bp = ax.boxplot([samples[(c, w)] for c in (BEFORE, AFTER)], widths=0.6, patch_artist=True,
                    flierprops={"ms": 2, "alpha": 0.5}, medianprops={"color": "black"})
    for patch, c in zip(bp["boxes"], (BEFORE, AFTER)):
        patch.set_facecolor(COLORS[c])
    ax.set_xticks([1, 2])
    ax.set_xticklabels([NAMES[BEFORE], NAMES[AFTER]])
    ax.set_title(PLAIN.get(w, w), fontsize=8)
    ax.set_ylim(bottom=0)
    ax.tick_params(labelsize=7)
for ax in axes.flat[len(order):]:
    ax.axis("off")
axes.flat[len(order)].legend(
    [plt.Rectangle((0, 0), 1, 1, fc=COLORS[c]) for c in (BEFORE, AFTER)],
    ["Before: InnoDB FK index", "After: covering index"], loc="center", fontsize=8)
fig.supylabel("Wall time per run (ms)", fontsize=9)
fig.tight_layout()
fig.savefig(os.path.join(d, "fig_box.pdf"))

# ---------------- macros ----------------
macros = {}
ps = r["index_size_bytes"]
for tag, c in (("before", BEFORE), ("after", AFTER)):
    macros[f"leaf{tag}"] = str(ps[c]["n_leaf_pages"])
    macros[f"leafkb{tag}"] = f"{ps[c]['n_leaf_pages'] * ps[c]['page_size'] / 1024:.0f}"
macros["allocpages"] = str(ps[AFTER]["size"])
macros["mysqlversion"] = r["mysql_version"].replace("_", "\\_")
for k in ("rounds", "reps", "warmup", "seed"):
    macros[k] = str(r[k])
macros["nsamples"] = str(r["rounds"] * r["reps"])
macros["ntests"] = str(len(cmp))
macros["nsig"] = str(sum(p < 0.05 for p in p_paired.values()))
DIG = str.maketrans({"0": "zero", "1": "one", "3": "three", "4": "four", "5": "five", "6": "six", "8": "eight"})
for w in order:
    key = w.replace("_", "").translate(DIG)
    x = cmp[w]
    macros[f"spd{key}"] = speed_tex(speed(x["paired_gm_ratio"]))
    macros[f"spdlo{key}"] = speed_tex(speed(x["paired_ci"][1]))
    macros[f"spdhi{key}"] = speed_tex(speed(x["paired_ci"][0]))
    macros[f"x{key}"] = f"{1 / x['paired_gm_ratio']:.1f}"
    macros[f"p{key}"] = p_fmt(p_paired[w])
    macros[f"f{key}"] = str(x["rounds_faster"])
    for tag, c in (("before", BEFORE), ("after", AFTER)):
        macros[f"med{tag}{key}"] = f"{S[c][w]['median']:.1f}"
        h = r["handlers"][c][w]
        macros[f"rows{tag}{key}"] = num(h["Innodb_rows_read"])
        macros[f"rnd{tag}{key}"] = num(h["Handler_read_rnd_next"])
open(os.path.join(d, "macros.tex"), "w").write(
    "\n".join(f"\\newcommand{{\\{k}}}{{{v}}}" for k, v in sorted(macros.items())) + "\n")

# ---------------- tables ----------------


def write(name, lines):
    open(os.path.join(d, name), "w").write("\n".join(lines) + "\n")


t = [r"\begin{tabular}{l rr rr rr}", r"\toprule",
     r" & \multicolumn{2}{c}{Median (ms)} & \multicolumn{2}{c}{IQR (ms)} & \multicolumn{2}{c}{CV} \\",
     r"\cmidrule(lr){2-3}\cmidrule(lr){4-5}\cmidrule(lr){6-7}",
     r"Workload & Before & After & Before & After & Before & After \\", r"\midrule"]
for w in order:
    s0, s1 = S[BEFORE][w], S[AFTER][w]
    t.append(" & ".join([tex_label(w), f"{s0['median']:.1f}", f"{s1['median']:.1f}",
                         f"{s0['q3'] - s0['q1']:.1f}", f"{s1['q3'] - s1['q1']:.1f}",
                         f"{s0['cv']:.2f}", f"{s1['cv']:.2f}"]) + r" \\")
write("table_desc.tex", t + [r"\bottomrule", r"\end{tabular}"])

t = [r"\begin{tabular}{l rrrrr}", r"\toprule",
     r"Workload & Speed change & 95\% CI & Times as fast & Rounds faster & $p_\text{Holm}$ \\", r"\midrule"]
for w in order:
    x = cmp[w]
    sp = speed_tex(speed(x["paired_gm_ratio"]))
    t.append(" & ".join([tex_label(w), f"\\textbf{{{sp}}}" if p_paired[w] < 0.05 else sp,
                         f"[{speed_tex(speed(x['paired_ci'][1]))}, {speed_tex(speed(x['paired_ci'][0]))}]",
                         f"{1 / x['paired_gm_ratio']:.2f}$\\times$",
                         f"{x['rounds_faster']}/{r['rounds']}", p_fmt(p_paired[w])]) + r" \\")
write("table_paired.tex", t + [r"\bottomrule", r"\end{tabular}"])

t = [r"\begin{tabular}{l rrrr}", r"\toprule",
     r"Workload & Speed change (medians) & Bootstrap 95\% CI & Cliff's $\delta$ & $p_\text{Holm}$ \\", r"\midrule"]
for w in order:
    x = cmp[w]
    t.append(" & ".join([tex_label(w), speed_tex(speed(x["ratio"])),
                         f"[{speed_tex(speed(x['ratio_ci'][1]))}, {speed_tex(speed(x['ratio_ci'][0]))}]",
                         f"{x['cliffs_delta']:+.2f}".replace("-", "$-$"), p_fmt(p_pooled[w])]) + r" \\")
write("table_pooled.tex", t + [r"\bottomrule", r"\end{tabular}"])

t = [r"\begin{tabular}{l rr rr}", r"\toprule",
     r" & \multicolumn{2}{c}{\texttt{Innodb\_rows\_read}} & \multicolumn{2}{c}{\texttt{Handler\_read\_next}} \\",
     r"\cmidrule(lr){2-3}\cmidrule(lr){4-5}",
     r"Workload & Before & After & Before & After \\", r"\midrule"]
for w in order:
    h0, h1 = r["handlers"][BEFORE][w], r["handlers"][AFTER][w]
    t.append(" & ".join([tex_label(w), num(h0["Innodb_rows_read"]), num(h1["Innodb_rows_read"]),
                         num(h0["Handler_read_next"]), num(h1["Handler_read_next"])]) + r" \\")
write("table_handlers.tex", t + [r"\bottomrule", r"\end{tabular}"])

for w in ("sell_check", "v_holdings", "Q5"):
    with open(os.path.join(d, f"plan_{w}.txt"), "w") as f:
        for tag, c in (("Before: InnoDB FK index (portfolio_id)", BEFORE), ("After: covering index", AFTER)):
            f.write(f"-- {tag}\n" + r["explains"][c][w]["analyze"].rstrip() + "\n\n")

for stale in ("table_paired_bc.tex",):
    if os.path.exists(os.path.join(d, stale)):
        os.remove(os.path.join(d, stale))

print("significant (Holm over %d):" % len(cmp),
      {w: (round(speed(cmp[w]["paired_gm_ratio"])), round(p_paired[w], 4)) for w in order})
