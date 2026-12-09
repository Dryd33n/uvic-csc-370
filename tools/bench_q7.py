#!/usr/bin/env python3
"""Check and time the three versions of Q7 in sql/q7_rewrites.sql.

Final sprint, goal 3 (query rewriting). For each data size it:
  1. loads sql/ddl.sql, the seed and sql/views.sql, then runs ANALYZE TABLE
  2. runs each version and hashes its rows (SHA-256): all three must match
  3. repeats that with two stocks tied for one user's top value, inside a
     transaction that is rolled back: each version must pick the same ticker
  4. times each version: one warm-up run, then --runs timed runs in rotating
     order, using the server's execution time from performance_schema
  5. runs EXPLAIN ANALYZE --runs times per version and saves the last plan

Data sizes:
  committed  sql/seed.sql as committed (41,671 trades)
  large      the committed seed's options with --trades 150 (207,637 trades)

Needs the Docker database from docker-compose.yml (docker compose up -d --wait)
and Python 3.9+, no packages. Run from the repo root:

  py tools/bench_q7.py                     # both sizes, 30 timed runs each
  py tools/bench_q7.py --runs 10           # quicker, noisier
  py tools/bench_q7.py --sizes committed

It reloads the database, so changes you made to it by hand are lost. At the
end it loads the committed seed again. Results go to
docs/Query Rewriting/results.md and docs/Query Rewriting/plans/.
"""

import argparse
import hashlib
import platform
import re
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SQL_DIR = REPO_ROOT / "sql"
OUT_DIR = REPO_ROOT / "docs" / "Query Rewriting"
VERSIONS_FILE = SQL_DIR / "q7_rewrites.sql"

NAMES = {
    "Q7a": "correlated subquery",
    "Q7b": "join with GROUP BY",
    "Q7c": "window function",
}

# The committed seed's options (first lines of sql/seed.sql), with 5x the trades
LARGE_SEED_ARGS = ["--seed", "370", "--users", "420", "--days", "60", "--end-date", "2026-09-30",
                   "--trades", "150", "--max-portfolios", "6", "--max-watch", "5",
                   "--max-orders", "2", "--executed", "3"]

TABLES = ["`user`", "portfolio", "exchange", "stock", "stock_price_history",
          "watchlist", "`transaction`", "limit_order"]

# Two stocks tied for one user's top value. A new latest price makes AAPL and MSFT
# both 100.0000, and fixture user 9000 buys 10 of each (both worth 1000.0000).
# The ranking rule's tie-break keeps AAPL. Rolled back afterwards.
TIE_FIXTURE = """
START TRANSACTION;
INSERT INTO stock_price_history (ticker, price_date, opening_price, closing_price, high_price, low_price, volume)
VALUES ('AAPL', '2026-10-01', 100, 100, 100, 100, 0),
       ('MSFT', '2026-10-01', 100, 100, 100, 100, 0);
INSERT INTO `user` (user_id, name, email) VALUES (9000, 'Tie Test', 'tie.test@example.com');
INSERT INTO portfolio (portfolio_id, user_id, portfolio_name) VALUES (9000, 9000, 'Tie');
INSERT INTO `transaction` (portfolio_id, ticker, transaction_type, quantity, price)
VALUES (9000, 'MSFT', 'buy', 10, 100), (9000, 'AAPL', 'buy', 10, 100);
"""
TIE_USER, TIE_TICKER = "9000", "AAPL"

# Execution time of this session's last Q7 statement, in picoseconds
LAST_TIME = """SELECT CONCAT('#T ', TIMER_WAIT)
FROM performance_schema.events_statements_history
WHERE THREAD_ID = PS_CURRENT_THREAD_ID() AND SQL_TEXT LIKE 'WITH user_position%'
ORDER BY EVENT_ID DESC LIMIT 1;"""


class Database:
    def __init__(self, container: str, password: str):
        self.cmd = ["docker", "exec", "-i", "-e", f"MYSQL_PWD={password}", container,
                    "mysql", "-uroot", "--batch", "--skip-column-names"]

    def run(self, sql: str = None, path: Path = None, database: str = "stock_trading") -> str:
        """Runs SQL text or a file in one session and returns the output."""
        cmd = self.cmd + ([database] if database else [])
        if path:
            with open(path, "rb") as f:
                done = subprocess.run(cmd, stdin=f, capture_output=True)
        else:
            done = subprocess.run(cmd, input=sql.encode("utf-8"), capture_output=True)
        if done.returncode != 0:
            where = path.name if path else (sql.strip().splitlines() or [""])[0][:60]
            sys.exit(f"MySQL failed on {where}:\n{done.stderr.decode('utf-8', 'replace')}")
        return done.stdout.decode("utf-8")

    def load(self, seed: Path):
        # ddl.sql drops and recreates the database, so run it without one selected
        self.run(path=SQL_DIR / "ddl.sql", database="")
        self.run(path=seed)
        self.run(path=SQL_DIR / "views.sql")
        self.run(f"ANALYZE TABLE {', '.join(TABLES)};")


def read_versions() -> dict:
    """The three SELECT statements from sql/q7_rewrites.sql, keyed Q7a..Q7c."""
    versions = {}
    for statement in VERSIONS_FILE.read_text(encoding="utf-8").split(";\n"):
        label = re.search(r"^-- (Q7[abc]):", statement, re.M)
        if label:
            lines = [line for line in statement.splitlines() if not line.startswith("--")]
            versions[label.group(1)] = "\n".join(lines).strip() + ";"
    if sorted(versions) != sorted(NAMES):
        sys.exit(f"Expected Q7a, Q7b and Q7c in {VERSIONS_FILE}, found {sorted(versions)}")
    return versions


def split_marked(output: str) -> dict:
    """Splits output into result sets that follow a '#<label>' line."""
    sets, label = {}, None
    for line in output.splitlines():
        if line.startswith("#Q7"):
            label = line[1:]
            sets[label] = []
        elif label:
            sets[label].append(line)
    return sets


def digest(rows: list) -> str:
    return hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()


def check_same_rows(db: Database, versions: dict, fixture: str = "") -> dict:
    """Runs every version in one session (after `fixture`) and hashes its rows."""
    sql = fixture + "".join(f"SELECT '#{v}';\n{q}\n" for v, q in versions.items())
    if fixture:
        sql += "ROLLBACK;\n"
    sets = split_marked(db.run(sql))
    return {v: {"rows": sets[v], "sha256": digest(sets[v])} for v in versions}


def time_versions(db: Database, versions: dict, runs: int) -> dict:
    """Milliseconds per run for each version, all in one session."""
    labels = list(versions)
    order = labels[:]  # warm-up: one run each
    for i in range(runs):
        order += labels[i % len(labels):] + labels[:i % len(labels)]
    sql = "".join(f"SELECT '#{v}';\n{versions[v]}\n{LAST_TIME}\n" for v in order)
    times = {v: [] for v in labels}
    current = None
    for line in db.run(sql).splitlines():
        if line.startswith("#Q7"):
            current = line[1:]
        elif line.startswith("#T "):
            times[current].append(int(line[3:]) / 1e9)
    for v in labels:
        if len(times[v]) != runs + 1:
            sys.exit(f"Expected {runs + 1} timings for {v}, got {len(times[v])}")
        times[v] = times[v][1:]  # drop the warm-up run
    return times


def actual_ms(line: str) -> float:
    """Time until the last row, from an EXPLAIN ANALYZE line's 'actual time=a..b'."""
    found = re.search(r"actual time=[\d.e+-]+\.\.([\d.e+-]+)", line)
    return float(found.group(1)) if found else float("nan")


def explain(db: Database, versions: dict, size: str, runs: int, plan_dir: Path) -> dict:
    """Runs EXPLAIN ANALYZE `runs` times per version and saves the last plan.

    Returns the median total time and the median time spent building user_position.
    """
    found = {}
    for v, q in versions.items():
        # In batch mode each plan comes back as one line, with newlines escaped
        plans = [line.replace("\\n", "\n").replace("\\t", "\t")
                 for line in db.run(f"EXPLAIN ANALYZE {q}\n" * runs).splitlines()]
        (plan_dir / f"{size}-{v.lower()}.txt").write_text(plans[-1], encoding="utf-8")
        totals, builds = [], []
        for plan in plans:
            lines = plan.splitlines()
            build = next(l for l in lines if "Materialize CTE user_position" in l and "actual time" in l)
            totals.append(actual_ms(lines[0]))
            builds.append(actual_ms(build))
        found[v] = {"total": statistics.median(totals), "user_position": statistics.median(builds)}
    return found


def run_size(db: Database, versions: dict, size: str, seed: Path, runs: int, plan_dir: Path) -> dict:
    print(f"[{size}] loading {seed.name} ...", flush=True)
    db.load(seed)
    counts = db.run("""SELECT COUNT(*) FROM `transaction`;
        SELECT COUNT(*), COUNT(DISTINCT user_id)
        FROM (SELECT user_id, ticker FROM v_position_value GROUP BY user_id, ticker) AS p;""").split()
    result = {"size": size, "trades": int(counts[0]), "positions": int(counts[1]), "users": int(counts[2])}

    print(f"[{size}] checking that the versions return the same rows ...", flush=True)
    same = check_same_rows(db, versions)
    tie = check_same_rows(db, versions, TIE_FIXTURE)
    tie_rows = {v: [r for r in tie[v]["rows"] if r.split("\t")[0] == TIE_USER] for v in versions}
    result["same"] = same
    result["same_ok"] = len({s["sha256"] for s in same.values()}) == 1
    result["tie"] = tie
    result["tie_ok"] = (len({s["sha256"] for s in tie.values()}) == 1
                        and all(len(r) == 1 and r[0].split("\t")[2] == TIE_TICKER
                                for r in tie_rows.values()))
    if not (result["same_ok"] and result["tie_ok"]):
        print(f"[{size}] WARNING: the versions do not return identical rows", file=sys.stderr)

    print(f"[{size}] timing {runs} runs per version ...", flush=True)
    result["times"] = time_versions(db, versions, runs)
    result["plans"] = explain(db, versions, size, runs, plan_dir)
    return result


def fmt(n) -> str:
    return f"{n:,}"


def write_results(results: list, runs: int, mysql_version: str, large_command: str):
    medians = {r["size"]: {v: statistics.median(t) for v, t in r["times"].items()} for r in results}
    out = [
        "# Q7 rewrites: results",
        "",
        f"Generated by `tools/bench_q7.py`: MySQL {mysql_version} in Docker "
        f"on {platform.system()} {platform.machine()}. Run the script again to regenerate; "
        "don't edit by hand. The queries are in [`sql/q7_rewrites.sql`](../../sql/q7_rewrites.sql) "
        "and the analysis in [README.md](README.md).",
        "",
        "## Data sizes",
        "",
        "| Size | Seed | Trades | (user, ticker) positions | Users with holdings |",
        "|------|------|-------:|-------------------------:|--------------------:|",
    ]
    seeds = {"committed": "`sql/seed.sql` as committed", "large": f"`{large_command}`"}
    for r in results:
        out.append(f"| {r['size']} | {seeds[r['size']]} | {fmt(r['trades'])} | {fmt(r['positions'])} "
                   f"| {fmt(r['users'])} |")
    out += [
        "",
        "## Same rows",
        "",
        "SHA-256 of each version's rows, as the mysql client prints them (first 16 hex digits). "
        "The tie test adds a user whose two largest holdings, AAPL and MSFT, are worth exactly the "
        "same; every version must return one row for that user, AAPL. It runs in a transaction "
        "that is rolled back.",
        "",
        "| Check | Rows | " + " | ".join(f"{v} {NAMES[v]}" for v in NAMES) + " | Identical |",
        "|-------|-----:|" + "-----|" * len(NAMES) + "-----------|",
    ]
    for r in results:
        for key, label, ok in (("same", f"{r['size']} seed", r["same_ok"]),
                               ("tie", f"{r['size']} seed + tie test", r["tie_ok"])):
            sets = r[key]
            rows = fmt(len(next(iter(sets.values()))["rows"]))
            out.append(f"| {label} | {rows} | " + " | ".join(f"`{sets[v]['sha256'][:16]}`" for v in NAMES)
                       + f" | {'yes' if ok else '**NO**'} |")
    out += [
        "",
        "## Execution time",
        "",
        f"Milliseconds per run: median of {runs} runs after one warm-up run, with the fastest and "
        "slowest run in brackets. The versions take turns in a rotating order. Times are the "
        "server's execution time from `performance_schema.events_statements_history`, so they "
        "don't include the overhead EXPLAIN ANALYZE adds.",
        "",
        "| Version | " + " | ".join(f"{r['size']} ({fmt(r['trades'])} trades)" for r in results) + " |",
        "|---------|" + "------:|" * len(results),
    ]
    for v in NAMES:
        cells = []
        for r in results:
            t = r["times"][v]
            cells.append(f"{statistics.median(t):.1f} ({min(t):.1f}–{max(t):.1f})")
        out.append(f"| {v} {NAMES[v]} | " + " | ".join(cells) + " |")
    out.append("")
    for r in results:
        m = medians[r["size"]]
        ranked = sorted(m, key=m.get)
        out.append(f"- **{r['size']}:** fastest is {ranked[0]} ({NAMES[ranked[0]]}); "
                   + "; ".join(f"{v} takes {m[v] / m[ranked[0]]:.2f}× as long" for v in ranked[1:]) + ".")
    out += [
        "",
        "## Where the time goes (EXPLAIN ANALYZE)",
        "",
        f"Median of {runs} EXPLAIN ANALYZE runs of each version: the total time, and the part spent "
        "building `user_position` (the per-(user, ticker) totals all three versions share, which reads "
        "every trade through `v_holdings`). The rest is each version's own top-1 step. EXPLAIN ANALYZE "
        "times every step, which adds overhead, so totals are higher than above. The last plan of each "
        "is in [`plans/`](plans/).",
        "",
        "| Version | " + " | ".join(f"{r['size']}: total / user_position / rest (ms)" for r in results) + " |",
        "|---------|" + "------:|" * len(results),
    ]
    for v in NAMES:
        cells = []
        for r in results:
            p = r["plans"][v]
            cells.append(f"{p['total']:.1f} / {p['user_position']:.1f} / {p['total'] - p['user_position']:.1f}")
        out.append(f"| {v} {NAMES[v]} | " + " | ".join(cells) + " |")
    out.append("")
    (OUT_DIR / "results.md").write_text("\n".join(out), encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check and time the three versions of Q7.")
    parser.add_argument("--runs", type=int, default=30, help="timed runs per version (default: 30)")
    parser.add_argument("--sizes", nargs="+", choices=["committed", "large"], default=["committed", "large"],
                        help="data sizes to run (default: both)")
    parser.add_argument("--container", default="papertrade-db", help="Docker container (default: papertrade-db)")
    parser.add_argument("--password", default="rootpassword", help="MySQL root password (default: rootpassword)")
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")

    db = Database(args.container, args.password)
    versions = read_versions()
    plan_dir = OUT_DIR / "plans"
    plan_dir.mkdir(parents=True, exist_ok=True)
    mysql_version = db.run("SELECT VERSION();", database="").strip()
    large_command = "py tools/generate_seed.py " + " ".join(LARGE_SEED_ARGS)

    results = []
    with tempfile.TemporaryDirectory() as tmp:
        try:
            for size in args.sizes:
                if size == "committed":
                    seed = SQL_DIR / "seed.sql"
                else:
                    seed = Path(tmp) / "seed_large.sql"
                    print(f"[large] generating {large_command}", flush=True)
                    done = subprocess.run([sys.executable, str(REPO_ROOT / "tools" / "generate_seed.py"),
                                           *LARGE_SEED_ARGS, "-o", str(seed)], capture_output=True, text=True)
                    if done.returncode != 0:
                        sys.exit(f"generate_seed.py failed:\n{done.stderr}")
                results.append(run_size(db, versions, size, seed, args.runs, plan_dir))
        finally:
            if not results or results[-1]["size"] != "committed":
                print("Reloading the committed seed ...", flush=True)
                db.load(SQL_DIR / "seed.sql")

    write_results(results, args.runs, mysql_version, large_command)
    print(f"Wrote {(OUT_DIR / 'results.md').relative_to(REPO_ROOT)}")
    if not all(r["same_ok"] and r["tie_ok"] for r in results):
        sys.exit("The three versions do not return identical rows: see results.md")


if __name__ == "__main__":
    main()
