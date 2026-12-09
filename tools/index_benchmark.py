"""Benchmark the index on `transaction` and write the data behind
docs/Index Analysis/index-analysis.tex.

Three index configurations on the same loaded database (ddl + seed + views):
  A  fk_only    (portfolio_id)                                   what InnoDB would
                                                                  build for the FK alone
  B  composite  (portfolio_id, ticker)                           the previous ddl.sql
  C  covering   (portfolio_id, ticker, transaction_type,         the current ddl.sql
                 quantity, price)

Design
  * Every configuration is measured in R rounds; the order of configurations is
    shuffled in each round, and so is the order of workloads inside a round, so
    slow drift (caches, thermal, background load) spreads over all three.
    Many short rounds, because the primary test compares configurations within
    a round (paired by round); pooled tests across rounds are reported too.
  * Each (configuration, workload) cell gets W untimed warm-up runs per round,
    then K timed runs per round: R*K samples in total.
  * Write workloads run inside a transaction that is rolled back, so the data
    is identical for every run.
  * Results of every read workload are hashed and must match across
    configurations: the index may change speed, never answers.

Usage (database already loaded with ddl.sql, a seed and views.sql):
  Docker (docker compose up -d --wait publishes MySQL on 127.0.0.1:3307):
    py tools/index_benchmark.py --out "docs/Index Analysis/data"
  A local server over a Unix socket:
    python3 tools/index_benchmark.py --socket ~/csc370-bench/mysql.sock \
        --out "docs/Index Analysis/data"
Needs: pip install -r tools/requirements-analysis.txt
"""

import argparse
import hashlib
import json
import os
import random
import statistics
import time

import numpy as np
import pymysql
from scipy import stats

CONFIGS = {
    "A": ("fk_only", "(`portfolio_id`)"),
    "B": ("composite", "(`portfolio_id`, `ticker`)"),
    "C": ("covering", "(`portfolio_id`, `ticker`, `transaction_type`, `quantity`, `price`)"),
}
IDX = "idx_transaction_portfolio_ticker"

# Read workloads: label -> (description, sql). Taken from sql/views.sql and sql/queries.sql.
READS = {
    "v_holdings": ("SELECT * FROM v_holdings (all positions)",
                   "SELECT * FROM v_holdings"),
    "holds": ("SELECT * FROM holds (display view)",
              "SELECT * FROM holds"),
    "Q1": ("Q1 current holdings per portfolio", """
        SELECT u.name, p.portfolio_name, v.ticker, s.company_name, v.shares,
               ROUND(v.cost_basis, 2), v.latest_price, ROUND(v.market_value, 2),
               ROUND(v.unrealized_gain, 2)
        FROM v_position_value AS v
        JOIN portfolio AS p ON p.portfolio_id = v.portfolio_id
        JOIN `user` AS u ON u.user_id = v.user_id
        JOIN stock AS s ON s.ticker = v.ticker
        ORDER BY u.user_id, p.portfolio_name, v.ticker LIMIT 15"""),
    "Q3": ("Q3 leaderboard", """
        SELECT RANK() OVER (ORDER BY u.cash_balance + COALESCE(pv.market_value, 0) DESC) AS place,
               u.name, u.cash_balance, ROUND(COALESCE(pv.market_value, 0), 2)
        FROM `user` AS u
        LEFT JOIN (SELECT user_id, SUM(market_value) AS market_value
                   FROM v_position_value GROUP BY user_id) AS pv ON pv.user_id = u.user_id
        ORDER BY place LIMIT 10"""),
    "Q4": ("Q4 trading activity per stock", """
        SELECT s.ticker, COUNT(t.transaction_id),
               COALESCE(SUM(CASE WHEN t.transaction_type = 'buy' THEN 1 END), 0),
               COALESCE(SUM(CASE WHEN t.transaction_type = 'sell' THEN 1 END), 0),
               COALESCE(SUM(t.quantity), 0), ROUND(COALESCE(SUM(t.quantity * t.price), 0), 2),
               COUNT(DISTINCT t.portfolio_id)
        FROM stock AS s LEFT JOIN `transaction` AS t ON t.ticker = s.ticker
        GROUP BY s.ticker ORDER BY 2 DESC, 1"""),
    "Q5": ("Q5 cash balance consistency", """
        SELECT u.user_id
        FROM `user` AS u
        LEFT JOIN (SELECT p.user_id,
                          SUM(CASE WHEN t.transaction_type = 'buy' THEN ROUND(t.quantity * t.price, 2) END) AS spent,
                          SUM(CASE WHEN t.transaction_type = 'sell' THEN ROUND(t.quantity * t.price, 2) END) AS received
                   FROM portfolio AS p JOIN `transaction` AS t ON t.portfolio_id = p.portfolio_id
                   GROUP BY p.user_id) AS l ON l.user_id = u.user_id
        WHERE u.cash_balance <> 100000.00 - COALESCE(l.spent, 0) + COALESCE(l.received, 0)"""),
    "Q6": ("Q6 users with no trades", """
        SELECT u.name, u.email,
               (SELECT COUNT(*) FROM portfolio AS p WHERE p.user_id = u.user_id)
        FROM `user` AS u
        WHERE NOT EXISTS (SELECT 1 FROM portfolio AS p
                          JOIN `transaction` AS t ON t.portfolio_id = p.portfolio_id
                          WHERE p.user_id = u.user_id)
        ORDER BY u.name"""),
    "Q8": ("Q8 running holdings never negative", """
        SELECT * FROM (SELECT t.transaction_id,
                   SUM(CASE WHEN t.transaction_type = 'buy' THEN t.quantity ELSE -t.quantity END)
                     OVER (PARTITION BY t.portfolio_id, t.ticker
                           ORDER BY t.executed_at, t.transaction_id) AS running_shares
                FROM `transaction` AS t) AS r
        WHERE r.running_shares < 0"""),
    "Q10": ("Q10 daily movers (control: no transaction access)", """
        SELECT d.ticker, d.previous_close, d.closing_price
        FROM (SELECT h.ticker, h.price_date, h.closing_price,
                     LAG(h.closing_price) OVER (PARTITION BY h.ticker ORDER BY h.price_date) AS previous_close
              FROM stock_price_history AS h) AS d
        JOIN v_latest_price AS lp ON lp.ticker = d.ticker AND lp.price_date = d.price_date
        ORDER BY d.ticker"""),
    "Q11": ("Q11 most active traders", """
        SELECT u.name, COUNT(*), SUM(t.quantity), COUNT(DISTINCT t.ticker), COUNT(DISTINCT t.portfolio_id)
        FROM `user` AS u
        JOIN portfolio AS p ON p.user_id = u.user_id
        JOIN `transaction` AS t ON t.portfolio_id = p.portfolio_id
        GROUP BY u.user_id, u.name HAVING COUNT(*) > 220 ORDER BY 2 DESC, 1"""),
}

SELL_CHECK_SQL = """SELECT COALESCE(SUM(IF(t.transaction_type = 'buy', t.quantity, -t.quantity)), 0)
FROM `transaction` AS t WHERE t.portfolio_id = %s AND t.ticker = %s"""
PORTFOLIO_HOLDINGS_SQL = "SELECT * FROM v_holdings WHERE portfolio_id = %s"
BATCH = 200  # point lookups / inserts per timed sample


def connect(a):
    if a.socket:
        return pymysql.connect(unix_socket=a.socket, user="root", database="stock_trading",
                               autocommit=True)
    return pymysql.connect(host=a.host, port=a.port, user="root", password=a.password,
                           database="stock_trading", autocommit=True)


def set_config(cur, key):
    cols = CONFIGS[key][1]
    # One statement, so the FK on portfolio_id always has a supporting index.
    cur.execute(f"ALTER TABLE `transaction` DROP INDEX `{IDX}`, ADD INDEX `{IDX}` {cols}")
    cur.execute("ANALYZE TABLE `transaction`")
    cur.fetchall()


def digest(rows):
    h = hashlib.sha256()
    for r in sorted(rows, key=repr):
        h.update(repr(r).encode())
    return h.hexdigest()[:16]


def handler_delta(cur, fn):
    """Server-side work for one run: InnoDB row reads and handler calls."""
    names = ("Handler_read_first", "Handler_read_key", "Handler_read_next",
             "Handler_read_rnd_next", "Innodb_rows_read")

    def snap():
        cur.execute("SHOW SESSION STATUS WHERE Variable_name IN (%s)" % ",".join(["%s"] * len(names)), names)
        s = {k: int(v) for k, v in cur.fetchall()}
        cur.execute("SHOW GLOBAL STATUS LIKE 'Innodb_rows_read'")
        s["Innodb_rows_read"] = int(cur.fetchone()[1])
        return s

    before = snap()
    fn()
    after = snap()
    return {k: after[k] - before[k] for k in names}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket", help="Unix socket of a local server; overrides --host and --port")
    ap.add_argument("--host", default="127.0.0.1", help="default: 127.0.0.1 (Docker)")
    ap.add_argument("--port", type=int, default=3307, help="default: 3307, the port docker-compose.yml publishes")
    ap.add_argument("--password", default="rootpassword", help="root password (default: Docker's)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--rounds", type=int, default=24)
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--warmup", type=int, default=2)
    ap.add_argument("--seed", type=int, default=370)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    rng = random.Random(a.seed)

    conn = connect(a)
    cur = conn.cursor()
    cur.execute("SELECT VERSION()")
    version = cur.fetchone()[0]

    # Fixed inputs, identical for every configuration.
    cur.execute("SELECT DISTINCT portfolio_id, ticker FROM `transaction` ORDER BY 1, 2")
    pairs = cur.fetchall()
    lookup_pairs = [rng.choice(pairs) for _ in range(BATCH)]
    cur.execute("SELECT DISTINCT portfolio_id FROM `transaction` ORDER BY 1")
    pids = [r[0] for r in cur.fetchall()]
    lookup_pids = [rng.choice(pids) for _ in range(BATCH)]
    cur.execute("""SELECT h.portfolio_id, h.ticker FROM v_holdings h
                   JOIN portfolio p ON p.portfolio_id = h.portfolio_id
                   JOIN `user` u ON u.user_id = p.user_id
                   WHERE u.cash_balance > 5000 ORDER BY 1, 2""")
    held = cur.fetchall()
    trade_pairs = [rng.choice(held) for _ in range(BATCH // 2)]

    def run_read(sql):
        def f():
            cur.execute(sql)
            return cur.fetchall()
        return f

    def run_sell_checks():
        out = []
        for p, t in lookup_pairs:
            cur.execute(SELL_CHECK_SQL, (p, t))
            out.append(cur.fetchone())
        return out

    def run_portfolio_holdings():
        out = []
        for p in lookup_pids:
            cur.execute(PORTFOLIO_HOLDINGS_SQL, (p,))
            out.extend(cur.fetchall())
        return out

    def run_trades():
        # 100 buys + 100 one-share sells through both transaction triggers, rolled back.
        conn.begin()
        try:
            for p, t in trade_pairs:
                cur.execute("INSERT INTO `transaction` (portfolio_id, ticker, transaction_type, quantity, price)"
                            " VALUES (%s, %s, 'buy', 1, 1.0000)", (p, t))
                cur.execute("INSERT INTO `transaction` (portfolio_id, ticker, transaction_type, quantity, price)"
                            " VALUES (%s, %s, 'sell', 1, 1.0000)", (p, t))
        finally:
            conn.rollback()
        return []

    workloads = {k: (d, run_read(s)) for k, (d, s) in READS.items()}
    workloads["sell_check"] = (f"C.7.8 sell-check lookup x{BATCH} (trigger query)", run_sell_checks)
    workloads["pf_holdings"] = (f"v_holdings for one portfolio x{BATCH}", run_portfolio_holdings)
    workloads["trades"] = (f"{BATCH} inserts through the triggers (rolled back)", run_trades)

    samples = {c: {w: [] for w in workloads} for c in CONFIGS}
    rounds_of = {c: {w: [] for w in workloads} for c in CONFIGS}
    digests = {c: {} for c in CONFIGS}
    handlers = {c: {} for c in CONFIGS}
    explains = {c: {} for c in CONFIGS}
    sizes = {}

    explain_targets = {
        "sell_check": SELL_CHECK_SQL % (lookup_pairs[0][0], f"'{lookup_pairs[0][1]}'"),
        "v_holdings": READS["v_holdings"][1],
        "pf_holdings": PORTFOLIO_HOLDINGS_SQL % lookup_pids[0],
        "Q5": READS["Q5"][1],
        "Q8": READS["Q8"][1],
    }

    for rnd in range(a.rounds):
        order = list(CONFIGS)
        rng.shuffle(order)
        print(f"round {rnd + 1}/{a.rounds}: configs {order}", flush=True)
        for c in order:
            set_config(cur, c)
            if rnd == 0:
                # Once per configuration: answers, plans, sizes and row counts.
                # 'size' is pages allocated (small segments reserve a fixed minimum),
                # n_leaf_pages is pages actually holding entries.
                cur.execute("""SELECT stat_name, stat_value FROM mysql.innodb_index_stats
                               WHERE database_name = 'stock_trading' AND table_name = 'transaction'
                                 AND index_name = %s AND stat_name IN ('size', 'n_leaf_pages')""", (IDX,))
                sizes[c] = {k: int(v) for k, v in cur.fetchall()}
                cur.execute("SELECT @@innodb_page_size")
                sizes[c]["page_size"] = int(cur.fetchone()[0])
                for w, (_, fn) in workloads.items():
                    fn()  # warm
                    if w != "trades":
                        digests[c][w] = digest(fn())
                    handlers[c][w] = handler_delta(cur, fn)
                for w, sql in explain_targets.items():
                    cur.execute("EXPLAIN FORMAT=TREE " + sql)
                    explains[c][w] = {"tree": cur.fetchone()[0]}
                    cur.execute("EXPLAIN ANALYZE " + sql)
                    explains[c][w]["analyze"] = cur.fetchone()[0]
            wl = list(workloads)
            rng.shuffle(wl)
            for w in wl:
                fn = workloads[w][1]
                for _ in range(a.warmup):
                    fn()
                for _ in range(a.reps):
                    t0 = time.perf_counter()
                    fn()
                    samples[c][w].append((time.perf_counter() - t0) * 1000.0)
                    rounds_of[c][w].append(rnd)

    set_config(cur, "C")  # leave the database as ddl.sql defines it
    conn.close()

    # ---------------- statistics ----------------
    def bootstrap_ratio_ci(x, y, n=10000):
        """95% percentile CI for median(x)/median(y)."""
        brng = np.random.default_rng(a.seed)
        x, y = np.asarray(x), np.asarray(y)
        bx = np.median(brng.choice(x, (n, len(x))), axis=1)
        by = np.median(brng.choice(y, (n, len(y))), axis=1)
        r = bx / by
        return float(np.percentile(r, 2.5)), float(np.percentile(r, 97.5))

    def cliffs_delta(x, y):
        x, y = np.asarray(x)[:, None], np.asarray(y)[None, :]
        return float(((x > y).sum() - (x < y).sum()) / (x.size * y.size))

    summary = {}
    for c in CONFIGS:
        summary[c] = {}
        for w in workloads:
            x = np.asarray(samples[c][w])
            q1, q3 = np.percentile(x, [25, 75])
            sw = stats.shapiro(x)
            kw = stats.kruskal(*[x[np.asarray(rounds_of[c][w]) == r] for r in range(a.rounds)])
            summary[c][w] = {
                "n": int(x.size), "mean": float(x.mean()), "sd": float(x.std(ddof=1)),
                "median": float(np.median(x)), "q1": float(q1), "q3": float(q3),
                "min": float(x.min()), "max": float(x.max()),
                "cv": float(x.std(ddof=1) / x.mean()),
                "ci_mean": [float(v) for v in stats.t.interval(0.95, x.size - 1, loc=x.mean(),
                                                               scale=stats.sem(x))],
                "shapiro_p": float(sw.pvalue), "round_kruskal_p": float(kw.pvalue),
            }

    comparisons = []
    for base, new in (("A", "B"), ("B", "C"), ("A", "C")):
        for w in workloads:
            x, y = samples[new][w], samples[base][w]
            mw = stats.mannwhitneyu(x, y, alternative="two-sided")
            wt = stats.ttest_ind(np.log(x), np.log(y), equal_var=False)
            lo, hi = bootstrap_ratio_ci(x, y)
            comparisons.append({
                "base": base, "new": new, "workload": w,
                "ratio": statistics.median(x) / statistics.median(y),
                "ratio_ci": [lo, hi],
                "speedup": statistics.median(y) / statistics.median(x),
                "mw_U": float(mw.statistic), "mw_p": float(mw.pvalue),
                "welch_log_t": float(wt.statistic), "welch_log_p": float(wt.pvalue),
                "cliffs_delta": cliffs_delta(x, y),
            })
            # Primary analysis, blocked by round: the three configurations of one round
            # ran minutes apart, so a per-round ratio cancels drift between rounds.
            xr, yr = np.asarray(rounds_of[new][w]), np.asarray(rounds_of[base][w])
            lr = np.array([np.log(np.median(np.asarray(x)[xr == r]) / np.median(np.asarray(y)[yr == r]))
                           for r in range(a.rounds)])
            ci = stats.t.interval(0.95, lr.size - 1, loc=lr.mean(), scale=stats.sem(lr))
            comparisons[-1].update({
                "paired_gm_ratio": float(np.exp(lr.mean())),
                "paired_ci": [float(np.exp(ci[0])), float(np.exp(ci[1]))],
                "paired_wilcoxon_p": float(stats.wilcoxon(lr).pvalue),
                "paired_t_p": float(stats.ttest_1samp(lr, 0.0).pvalue),
                "rounds_faster": int((lr < 0).sum()),
            })

    def holm(key, out):
        order = sorted(range(len(comparisons)), key=lambda i: comparisons[i][key])
        m, running = len(order), 0.0
        for rank, i in enumerate(order):
            running = max(running, min(1.0, (m - rank) * comparisons[i][key]))
            comparisons[i][out] = running

    holm("mw_p", "mw_p_holm")
    holm("paired_wilcoxon_p", "paired_wilcoxon_p_holm")

    # Kruskal-Wallis across all three configurations per workload.
    omnibus = {w: float(stats.kruskal(*[samples[c][w] for c in CONFIGS]).pvalue) for w in workloads}

    answers_match = {w: len({digests[c][w] for c in CONFIGS}) == 1 for w in workloads if w != "trades"}

    result = {
        "mysql_version": version, "rounds": a.rounds, "reps": a.reps, "warmup": a.warmup,
        "seed": a.seed, "batch": BATCH,
        "configs": {k: {"name": v[0], "columns": v[1]} for k, v in CONFIGS.items()},
        "workloads": {w: d for w, (d, _) in workloads.items()},
        "index_size_bytes": sizes, "answers_match": answers_match,
        "summary": summary, "comparisons": comparisons, "omnibus_kruskal_p": omnibus,
        "handlers": handlers, "explains": explains,
    }
    with open(os.path.join(a.out, "results.json"), "w") as f:
        json.dump(result, f, indent=1)
    with open(os.path.join(a.out, "samples.csv"), "w") as f:
        f.write("config,workload,round,ms\n")
        for c in CONFIGS:
            for w in workloads:
                for r, v in zip(rounds_of[c][w], samples[c][w]):
                    f.write(f"{c},{w},{r},{v:.4f}\n")
    print("done", flush=True)


if __name__ == "__main__":
    main()
