# Join algorithms: Q1 and Q3

Final sprint, goal 2. For one join in each of Q1 and Q3, we estimated the cost of five join algorithms by hand, forced MySQL to run each algorithm it supports, and compared the estimated ranking with the measured one. The queries are in [`sql/join_algorithms.sql`](../../sql/join_algorithms.sql) and one full run's plans are in [plans.txt](plans.txt).

| Query               | Join costed                    | Outer R               | Inner S                       |
| ------------------- | ------------------------------ | --------------------- | ----------------------------- |
| Q1 current holdings | holdings ⋈ portfolio           | holdings, 10,221 rows | portfolio, 1,459 rows         |
| Q3 leaderboard      | holdings ⋈ stock_price_history | holdings, 10,221 rows | stock_price_history, 840 rows |

Holdings is `v_holdings`: the ledger grouped per (portfolio, ticker). Q3 also joins `user` to the per-user totals, but that join can't be forced to another algorithm, because MySQL always gives the derived table its own index. Its price lookup can be forced, so that's the join we costed.

## Success criterion

From the Sprint 2 plan: _for Q1 and Q3, our hand cost estimate for each join algorithm sits next to its measured time. Our ranking matches the measured one, or we explain each difference._

**Met.** Every algorithm has an estimate. The three that MySQL can run have a measured time next to it, and the one difference in ranking is explained below. Block nested loop and sort-merge have estimates only, because MySQL 8.0 can't run them.

## Inputs

| Relation            | T (rows) | B (pages) |
| ------------------- | -------: | --------: |
| holdings (R)        |   10,221 |        40 |
| portfolio           |    1,459 |         6 |
| stock_price_history |      840 |         6 |

- T is `COUNT(*)`. B is `data_length / 16384` from `information_schema.tables` (16 KB InnoDB pages).
- Holdings is a view, so it has no pages of its own. Its rows are about as wide as a trade, so we scaled from `transaction`: 161 × 10,221 / 41,671 = 39.5, rounded up to 40.
- M = 16 pages, MySQL's 256 KB `join_buffer_size`.
- **Statistics were stale at first.** Right after loading the seed, `information_schema` reported 1 page for `transaction`. After `ANALYZE TABLE` it reported 161. Goal 1 studies this effect.

## Hand estimates

Costs in disk I/Os, with the formulas from the course. Both inner tables are 6 pages, which fits in M − 1 = 15, so the one-pass versions apply.

| Algorithm                    | Formula         |         Q1 |        Q3 |
| ---------------------------- | --------------- | ---------: | --------: |
| Hash join (one pass)         | B(R) + B(S)     |         46 |        46 |
| Block nested loop (one pass) | B(R) + B(S)     |         46 |        46 |
| Sort-merge                   | 3 (B(R) + B(S)) |        138 |       138 |
| Index nested loop            | B(R) + T(R) × 1 |     10,261 |    10,261 |
| Tuple nested loop            | T(R) × T(S)     | 14,912,439 | 8,585,640 |

**Estimated ranking, both queries:** hash = block nested loop < sort-merge < index nested loop < tuple nested loop.

## Measured times

Median of 5 runs, in ms: the total time on the top line of each `EXPLAIN ANALYZE`. Building holdings takes **13.3 ms** in every version (Part 2 of the SQL file).

| Algorithm         | Q1 estimate | Q1 measured | Q3 estimate | Q3 measured |
| ----------------- | ----------: | ----------: | ----------: | ----------: |
| Index nested loop |      10,261 |    **51.3** |      10,261 |    **31.3** |
| Hash join         |          46 |        57.1 |          46 |        33.6 |
| Tuple nested loop |  14,912,439 |       2,334 |   8,585,640 |       1,399 |
| Block nested loop |          46 |   can't run |          46 |   can't run |
| Sort-merge        |         138 |   can't run |         138 |   can't run |

**Measured ranking, both queries:** index nested loop < hash join < tuple nested loop.

## How we forced each algorithm

Optimizer hints can't reach tables inside a view, so the SQL file writes Q1 and Q3 with the views expanded inline. **Part 1** checks that the expanded versions return the same rows as the originals: the same row count (10,221 and 420) and the same checksum over every column. `JOIN_ORDER` puts holdings first in every version, so only the algorithm changes.

| Version             | Hints                   | Plan shows                                                  |
| ------------------- | ----------------------- | ----------------------------------------------------------- |
| A index nested loop | none (MySQL's default)  | `Single-row index lookup on p using PRIMARY`, `loops=10221` |
| B hash join         | `NO_INDEX(p) BNL(p)`    | `Inner hash join (p.portfolio_id = h.portfolio_id)`         |
| C tuple nested loop | `NO_INDEX(p) NO_BNL(p)` | `Table scan on p … rows=1459 loops=10221`                   |

Q3 uses the same hints on `lp`, its `stock_price_history`. Since MySQL 8.0.20 the `BNL` hint means hash join.

## Rankings compared

Among the three algorithms MySQL can run, there is **one difference, the same in both queries: index nested loop measured fastest, but the estimate ranks it behind hash join.**

**1. Everything is in memory.** The index estimate charges one disk read per lookup, 10,221 in all. But the whole database fits in MySQL's 128 MB buffer pool, so no disk is read. Each primary-key lookup on `portfolio` took about 0.00015 ms (`actual time=135e-6..154e-6`, `loops=10221`). The I/O model assumes disk, so it overcharges index nested loop.

**2. MySQL builds the hash table on the big side.** In the hash plans the `-> Hash` node is over the holdings side (10,221 rows), and the small table is scanned to probe it. The textbook builds on the smaller relation. Building a hash table over 10,221 rows costs more than looking each row up in a primary-key index that already exists, so hash is 5.8 ms slower in Q1 and 2.3 ms slower in Q3.

**3. Tuple nested loop matches its estimate.** Its cost over index nested loop is the scanning: 2,334 − 51.3 = 2,283 ms for 14.9 million row reads in Q1, and 1,399 − 31.3 = 1,368 ms for 8.6 million in Q3. Both come to about **0.15 µs per row read**. The measured Q1/Q3 ratio (1.67) is close to the estimated ratio (1.74), so T(R) × T(S) predicts this algorithm well.

## Not measurable in MySQL

- **Block nested loop:** MySQL 8.0.20 replaced it with hash join, and the `BNL` hint now asks for a hash join.
- **Sort-merge:** MySQL has no sort-merge join.

Their estimates still place them in the ranking: block nested loop ties with hash (46), and sort-merge (138) would come between hash and index nested loop if the data were on disk.

## How to reproduce

```
docker compose up -d --wait
docker compose exec db sh -c "mysql -uroot -prootpassword --raw stock_trading < /sql/join_algorithms.sql"
```

The file is read-only. It takes about 7 seconds and does the following:

1. Runs `ANALYZE TABLE`, so every run sees fresh statistics.
2. **Part 1:** prints the row count and checksum of each original and expanded query. Each pair must match.
3. **Part 2:** times building holdings on its own, the baseline.
4. **Parts 3 and 4:** run Q1 and Q3 three times each with `EXPLAIN ANALYZE`, once per algorithm. The comment above each version says which plan line proves the algorithm ran.

The time to read is the last number in `actual time=first..last` on each plan's top line. We ran the file 5 times and took the median. To print only those top lines:

```
for i in 1 2 3 4 5; do docker compose exec db sh -c "mysql -uroot -prootpassword --raw stock_trading < /sql/join_algorithms.sql" 2>/dev/null | grep '^->'; echo "--- end of run"; done
```

Each run prints 7 lines: baseline, Q1 A/B/C, Q3 A/B/C.

## Conclusion

**MySQL's default, index nested loop, is the right choice for these joins.** Hash join is close behind, within 11% in Q1 and 7% in Q3, and tuple nested loop is 40–45 times slower. The textbook I/O estimates rank index nested loop too low because they assume the data is on disk. Ours fits in memory, so an index lookup costs a fraction of a microsecond, not a disk read.

## Limitations

- **One test setup.** All timings come from one machine (MySQL 8.0 in Docker), a warm buffer pool and the committed seed (41,671 trades).
- **Times include EXPLAIN ANALYZE overhead.** It times every step, which adds a little to each total. All versions pay it, so the ranking holds.
- **One join forced per query.** The other joins in Q1 and Q3 stay on MySQL's default index lookups in every version.
- **The expanded Q1 joins portfolio once.** The original joins it twice: once inside `v_position_value` and again in Q1. Part 1's checksum shows both return the same rows.
