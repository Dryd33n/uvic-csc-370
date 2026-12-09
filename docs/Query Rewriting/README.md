# Query rewriting: Q7 three ways

Final sprint, goal 3. Q7 finds **each user's largest holding**: the stock with the highest market value, adding up shares of the same ticker across all of the user's portfolios. We wrote it three ways in [`sql/q7_rewrites.sql`](../../sql/q7_rewrites.sql), checked that the three return the same rows, and timed them at two data sizes.

| Version | How it picks each user's top row |
|---------|----------------------------------|
| Q7a correlated subquery | For every (user, ticker) row, a subquery sorts that user's rows and returns the top ticker |
| Q7b join with GROUP BY | `MAX(market_value)` per user, joined back to find the ticker; `MIN(ticker)` breaks a tie |
| Q7c window function | `ROW_NUMBER() OVER (PARTITION BY user_id ORDER BY market_value DESC, ticker)`, keep row 1 |

All three start from the same CTE, `user_position`: one row per (user, ticker) with total shares and market value, built on `v_position_value`. So they differ only in the top-1 step. All three use the same ranking rule: highest market value first, and on a tie the alphabetically first ticker. Without that rule the versions could disagree on a tie. The GROUP BY join would keep both tied rows, and the other two would each keep one, not necessarily the same one.

## Success criterion

From the Sprint 2 plan: *all three Q7 versions return identical rows (equal checksums), and we name the fastest with measured times at both data sizes.*

**Met.** The figures below come from [results.md](results.md) as committed. Rerunning the script gives slightly different times.

- **Identical rows.** The SHA-256 of the result is the same for all three versions at both sizes: 417 rows on the committed seed and 420 on the large one. We also ran a tie test that adds a user whose two largest holdings are worth exactly the same. All three return one row for that user, AAPL.
- **Fastest is Q7c, the window function, at both sizes.** Median server time over 30 runs:

| Version | 41,671 trades | 207,637 trades |
|---------|--------------:|---------------:|
| Q7a correlated subquery | 32.7 ms (1.27×) | 83.8 ms (1.11×) |
| Q7b join with GROUP BY | 27.3 ms (1.06×) | 77.4 ms (1.03×) |
| **Q7c window function** | **25.7 ms** | **75.5 ms** |

## How to reproduce

```
docker compose up -d --wait
py tools/bench_q7.py          # python3 on macOS/Linux; about 2 minutes
```

The script does the following:

1. Loads each data size and runs `ANALYZE TABLE`, so every version sees fresh statistics.
2. Hashes each version's rows and runs the tie test inside a transaction that is rolled back.
3. Times each version: one warm-up run, then 30 runs in rotating order. Times come from `performance_schema`.
4. Runs `EXPLAIN ANALYZE` 30 times per version to split the time between steps.
5. Rewrites [results.md](results.md) and [plans/](plans/), then reloads the committed seed.

The large size uses the committed seed's generator options with `--trades 150` instead of `30`, which gives 5× the trades per portfolio.

## How MySQL runs each version

The line numbers below refer to the plans in [plans/](plans/), committed seed. The hand estimates count row operations: index or temporary-table probes, and comparisons in sorts (*m* log₂ *m* to sort *m* rows). *n* is the number of (user, ticker) rows in `user_position` (4,453), *u* is the number of users with holdings (417), and *k = n / u ≈ 11* is the average number of rows per user.

### Q7a: correlated subquery

The subquery is **dependent**: it uses `up.user_id` from the outer row, so MySQL runs it once per outer row, 4,453 times (`loops=4453`, [committed-q7a.txt](plans/committed-q7a.txt), lines 22–25). This makes it a nested-loop join in disguise. Each run does two things:

- It looks up the user's ~11 rows through `<auto_key0>`. MySQL builds this index on the materialized CTE automatically.
- It sorts those rows to keep the top one (`limit input to 1 row(s)`).

**Hand estimate:** *n* × (1 probe + *k* log₂ *k*) ≈ 4,453 × 39 ≈ 174,000 operations, the most of the three.

**Measured:** 2.7 µs per run × 4,453 runs ≈ 11.8 ms, which is most of its 13.3 ms top-1 step.

Without the automatic index, each run would scan all of `user_position`: *n*² ≈ 19.8 million row reads.

### Q7b: join with GROUP BY

Q7b reads `user_position` three times:

1. A GROUP BY builds `top_value` (0.9 ms).
2. A join plus GROUP BY builds `top_ticker` (3.0 ms).
3. A final join gets shares and market value.

**Hand estimate:** sorting *n* rows for the final join (see below) plus about 4*n* probes: *n* log₂ *n* + 4*n* ≈ 54,000 + 18,000 ≈ 72,000 operations.

**What went wrong:** the final join starts from the wrong side ([committed-q7b.txt](plans/committed-q7b.txt), lines 1–5 and 22–23). MySQL sorts all 4,453 `user_position` rows by `user_id`, looks up each user, and only then checks each row against `top_ticker`, which has 417 rows. Starting from `top_ticker` would need only 417 lookups and a sort of 417 rows. The optimizer can't tell which side is smaller because it estimates every materialized CTE at **0 rows** (`cost=2.5..2.5 rows=0`, line 4); CTEs are only filled at run time. Its top-1 step is 6.5 ms, twice Q7c's.

### Q7c: window function

Q7c makes one pass ([committed-q7c.txt](plans/committed-q7c.txt), lines 2–9):

1. Sort `user_position` once on (`user_id`, `market_value DESC`, `ticker`).
2. Number the rows in a single scan.
3. Keep row 1 of each user.

**Hand estimate:** *n* log₂ *n* + *n* ≈ 54,000 + 4,500 ≈ 58,000 operations, the least of the three.

**Measured:** the top-1 step takes 3.1 ms. Because the work doesn't depend on a join order, a bad row estimate can't slow it down.

The hand ranking, Q7c < Q7b < Q7a, matches the measured ranking at both sizes. The ratios don't match as well: the estimates are 1 : 1.2 : 3.0, but the measured top-1 steps are 1 : 2.1 : 4.3. Each subquery run and each temporary-table probe has a fixed setup cost that counting operations doesn't capture.

## Why the gap shrinks with more data

| | 41,671 trades | 207,637 trades | Growth |
|---|---:|---:|---:|
| Rows in `user_position` (*n*) | 4,453 | 4,826 | +8% |
| Building `user_position` | 27.2–27.9 ms | 82.9–84.0 ms | 3.0× |
| Top-1 step, Q7a / Q7b / Q7c | 13.3 / 6.5 / 3.1 ms | 15.4 / 7.1 / 3.5 ms | +9–16% |

**Building `user_position` grows with the number of trades.** It reads every trade through `v_holdings`, a scan of the whole ledger's index.

**The top-1 step grows with *n*, which barely changes.** *n* is capped at users × tradeable stocks, 420 × 12 = 5,040. Five times the trades still means the same 420 users holding at most 12 stocks each.

As a result, the shared build takes 68–90% of the time at 41,671 trades and 85–96% at 207,637. The gap between the slowest and fastest version shrinks from 27% to 11%. At the larger size, Q7c and Q7b are 3% apart. That gap is smaller than the run-to-run spread, so the clearer evidence is the step times above, where Q7c's top-1 step is about half of Q7b's at both sizes.

## Effect of goal 1's covering index

Goal 1 widened `idx_transaction_portfolio_ticker` from (`portfolio_id`, `ticker`) to a covering index that also holds `transaction_type`, `quantity` and `price`. The times above use the covering index. The first run of this benchmark used the old index ([results.md at commit 28125e5](https://github.com/Dryd33n/uvic-csc-370/blob/28125e5/docs/Query%20Rewriting/results.md)):

| Median time | Old index | Covering index | Faster by |
|---|---:|---:|---:|
| Q7c, 41,671 trades | 36.9 ms | 25.7 ms | 1.44× |
| Q7c, 207,637 trades | 132.6 ms | 75.5 ms | 1.76× |
| Building `user_position`, 41,671 trades | 37.5–40.9 ms | 27.2–27.9 ms | about 1.4× |
| Building `user_position`, 207,637 trades | 141–142.5 ms | 82.9–84.0 ms | about 1.7× |

`v_holdings` needs `transaction_type`, `quantity` and `price` for every trade. With the old index, each index entry needed one more lookup in the clustered index (the table rows) to get them. With the covering index, the plans show `Covering index scan on t`: no table rows are read. The gain is bigger at 207,637 trades because the ledger scan is a bigger share of the time there. The ranking of the three versions didn't change.

## Conclusion

**Use Q7c, the window function.** It is the fastest at both sizes and the shortest of the three. It also reads `user_position` once, so it doesn't depend on the optimizer guessing CTE sizes, which is what slows Q7b.

The bigger cost in Q7 is not the rewrite, though. It is rebuilding holdings from the whole ledger. The Q3 leaderboard pays the same cost on every run, which was the limitation we reported in Sprint 2. Goal 1's covering index made that rebuild 1.4–1.7× faster, more than any rewrite did.

## Limitations

- **One test setup.** All timings come from one machine (MySQL in Docker), with one user and a warm buffer pool.
- **We couldn't grow *n* much.** The seed generator allows at most 520 users, so we couldn't test whether the ranking holds at much larger *n*. In our cost estimates all three grow roughly in proportion to *n*; Q7a has the largest per-row cost.
- **Totals use `performance_schema`, not EXPLAIN ANALYZE.** EXPLAIN ANALYZE times every step, which adds overhead (its totals are 15–26% higher). So we use it only to split time between steps, and take the totals from `performance_schema`.
