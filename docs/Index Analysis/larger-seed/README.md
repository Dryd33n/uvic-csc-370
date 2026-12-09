# Index analysis at two data sizes

Goal 1's success criterion asked for results at 41,671 and about 200,000 trades. The [index analysis](../index-analysis.pdf) measures the committed seed only. This folder runs the same benchmark at both sizes on one machine, so the two sizes can be compared directly.

| Size | Seed | Trades | Folder |
|------|------|-------:|--------|
| committed | `sql/seed.sql` | 41,671 | [committed/](committed/) |
| large | `py tools/generate_seed.py --seed 370 --users 420 --days 60 --end-date 2026-09-30 --trades 150 --max-portfolios 6 --max-watch 5 --max-orders 2 --executed 3` | 207,637 | [large/](large/) |

The large seed is the committed seed's options with 5× the trades per portfolio. Goal 3 uses it too.

**Setup.** MySQL 8.0.46 in Docker on macOS, through `tools/index_benchmark.py` over TCP. The design is unchanged from the report:

- 24 rounds, each with 2 warm-up and 2 timed runs per workload, in random order.
- Before and after are compared within each round.
- Significance uses the Wilcoxon signed-rank test, Holm-corrected across 13 workloads.
- **Before** is `(portfolio_id)`, the foreign key's index only. **After** is the covering index in `sql/ddl.sql`.

Each folder holds the raw timings, query plans and the tables and figures `tools/index_report.py` builds from them.

## Results

The speed change is t<sub>before</sub> / t<sub>after</sub> − 1, so +100% means twice as fast. Brackets show the 95% CI. "n.s." means not significant after Holm correction.

| Workload | 41,671 trades | 207,637 trades |
|----------|--------------:|---------------:|
| C.7.8 sell check ×200 | +177% [+166%, +188%] | +231% [+214%, +249%] |
| 200 trade inserts through the triggers | +67% [+60%, +75%] | +88% [+78%, +99%] |
| v_holdings, 1 portfolio ×200 | +9% [−5%, +25%] n.s. | +18% [+9%, +28%] |
| v_holdings | +30% [+26%, +34%] | **+280%** [+275%, +285%] |
| holds | +23% [+20%, +27%] | **+245%** [+242%, +249%] |
| Q1 current holdings | +42% [+40%, +44%] | **+293%** [+291%, +294%] |
| Q3 leaderboard | +51% [+46%, +56%] | **+333%** [+330%, +335%] |
| Q5 cash consistency | +78% [+73%, +83%] | +115% [+111%, +118%] |
| Q11 most active traders | +60% [+58%, +62%] | +87% [+85%, +90%] |
| Q4 activity per stock | +1% [−1%, +2%] n.s. | −1% [−3%, +1%] n.s. |
| Q6 users with no trades | **−6%** [−11%, −1%] | **−10%** [−12%, −7%] |
| Q8 holdings never negative | 0% [0%, +1%] n.s. | −2% [−5%, +2%] n.s. |
| Q10 control: reads no trades | −6% [−15%, +4%] n.s. | −2% [−5%, +2%] n.s. |
| Index size (leaf pages) | 35 → 75 | 173 → 371 |

All 12 read workloads return identical results before and after, at both sizes.

## What changes with more data

**The gain on queries that total the ledger grows from about 1.2–1.5× to 3.5–4.3×.** `v_holdings`, `holds`, Q1 and Q3 all total the ledger per (portfolio, ticker). Their plans are in `plan_v_holdings.txt` in each folder:

- **Before:** MySQL reads the table and groups in a temporary table (`Aggregate using temporary table`). That step took 24 ms at 41,671 trades and 300 ms at 207,637: 12× the time for 5× the trades.
- **After:** the covering index returns rows already in (`portfolio_id`, `ticker`) order. MySQL totals each group as it scans, with no temporary table (`Group aggregate` over `Covering index scan`). That step took 14.5 ms and then 65 ms: 4.5× the time for 5× the trades.

The sorted scan grows in proportion to the data, but the temporary-table grouping grows faster. The bigger the ledger, the more the index is worth.

**The trade path gains more too.** The sell check goes from 2.8× to 3.3× as fast, and inserts through the triggers from 1.7× to 1.9×. Without our index, the sell check reads more entries as the ledger grows: 547,974 for 200 checks at 41,671 trades and 763,071 at 207,637. With the index it reads 708 and 2,537.

**One workload is slower at both sizes: Q6**, by 6% and 10%. Q6 reads the same 1,261 rows either way, but through an index with 2.1× the leaf pages. In the original run for the report it was −13% but not significant. Q6 takes a few milliseconds and isn't on the trade path, so this doesn't change the recommendation to keep the covering index.

**Compared with the report.** The direction and significance of every other workload agree with [the report](../index-analysis.pdf), which was measured on another machine (WSL2, over a Unix socket). The gains here are smaller, for example +177% vs +243% for the sell check, likely because each query's TCP round trip into Docker adds the same time before and after.

## How to reproduce

With the Docker database running and the packages from `tools/requirements-analysis.txt` installed, load each seed, run the benchmark, then build its tables. For the large size, write the seed first with the generator command in the table above, adding `-o seed_large.sql`, and use that file as `<seed file>`:

```
docker compose exec -T db sh -c "mysql -uroot -prootpassword" < sql/ddl.sql
docker compose exec -T db sh -c "mysql -uroot -prootpassword" < <seed file>
docker compose exec -T db sh -c "mysql -uroot -prootpassword" < sql/views.sql
py tools/index_benchmark.py --out "docs/Index Analysis/larger-seed/<size>"
py tools/index_report.py "docs/Index Analysis/larger-seed/<size>"
```

The committed seed's run takes about 3 minutes and the large seed's about 10. Afterwards, reload the committed seed with `docker compose down -v` and `docker compose up -d --wait`.
