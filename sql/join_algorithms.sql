-- Goal 2: join algorithms for Q1 and Q3
--   Run after ddl.sql, seed.sql and views.sql. Read-only: nothing here changes the data.
--   Run (Docker):
--     docker compose exec db sh -c "mysql -uroot -prootpassword --raw stock_trading < /sql/join_algorithms.sql"
--   --raw prints each EXPLAIN ANALYZE plan on several lines instead of one.
--
--   The join being costed:
--     Q1: holdings JOIN portfolio            (10,221 rows x 1,459 rows)
--     Q3: holdings JOIN stock_price_history  (10,221 rows x   840 rows)
--   Each query is run three times, forcing that one join to use a different algorithm:
--     A  index nested loop  (MySQL's default: a primary-key lookup per holdings row)
--     B  hash join          NO_INDEX + BNL hints (since MySQL 8.0.20, BNL means hash join)
--     C  plain nested loop  NO_INDEX + NO_BNL hints (a full scan of the table per holdings row)
--   Block nested loop and sort-merge can't be measured: MySQL 8.0.20+ replaced block
--   nested loop with hash join, and MySQL has no sort-merge join.
--
--   Optimizer hints can't reach tables inside a view, so Q1 and Q3 are written with the
--   views (v_holdings, v_latest_price, v_position_value) expanded inline. Part 1 checks
--   that the expanded versions return the same rows as the originals in queries.sql.
--   JOIN_ORDER puts holdings first in every version, so only the algorithm changes.
--
--   The time to read: the top line of each EXPLAIN ANALYZE, "actual time=first..last",
--   in milliseconds; "last" is the whole query's time. Run the file 5 times and take
--   the median of each.

USE stock_trading;

-- Fresh statistics, so every run sees the same row and page counts
ANALYZE TABLE `user`, portfolio, stock, stock_price_history, `transaction`;

-- -----------------------------------------------------
-- Part 1: the expanded queries return the same rows as Q1 and Q3
-- -----------------------------------------------------
-- Each row: number of rows and a checksum of every column. The original and the
-- expanded version must match.

SELECT 'Q1 original' AS version, COUNT(*) AS row_count,
       SUM(CRC32(CONCAT_WS('|', name, portfolio_name, ticker, company_name, shares,
                           cost_basis, latest_price, market_value, unrealized_gain))) AS checksum
FROM (SELECT u.name, p.portfolio_name, v.ticker, s.company_name, v.shares,
             ROUND(v.cost_basis, 2) AS cost_basis, v.latest_price,
             ROUND(v.market_value, 2) AS market_value, ROUND(v.unrealized_gain, 2) AS unrealized_gain
      FROM v_position_value AS v
      JOIN portfolio AS p ON p.portfolio_id = v.portfolio_id
      JOIN `user`    AS u ON u.user_id = v.user_id
      JOIN stock     AS s ON s.ticker = v.ticker) AS q
UNION ALL
SELECT 'Q1 expanded', COUNT(*),
       SUM(CRC32(CONCAT_WS('|', name, portfolio_name, ticker, company_name, shares,
                           cost_basis, latest_price, market_value, unrealized_gain)))
FROM (SELECT u.name, p.portfolio_name, h.ticker, s.company_name, h.shares,
             ROUND(h.cost_basis, 2) AS cost_basis, lp.closing_price AS latest_price,
             ROUND(h.shares * lp.closing_price, 2) AS market_value,
             ROUND((lp.closing_price - h.cost_basis) * h.shares, 2) AS unrealized_gain
      FROM (SELECT t.portfolio_id, t.ticker,
                   SUM(CASE WHEN t.transaction_type = 'buy' THEN t.quantity ELSE -t.quantity END) AS shares,
                   SUM(CASE WHEN t.transaction_type = 'buy' THEN t.quantity * t.price END)
                     / SUM(CASE WHEN t.transaction_type = 'buy' THEN t.quantity END) AS cost_basis
            FROM `transaction` AS t GROUP BY t.portfolio_id, t.ticker HAVING shares > 0) AS h
      JOIN (SELECT ticker, MAX(price_date) AS price_date FROM stock_price_history GROUP BY ticker) AS m
        ON m.ticker = h.ticker
      JOIN stock_price_history AS lp ON lp.ticker = m.ticker AND lp.price_date = m.price_date
      JOIN stock     AS s ON s.ticker = h.ticker
      JOIN portfolio AS p ON p.portfolio_id = h.portfolio_id
      JOIN `user`    AS u ON u.user_id = p.user_id) AS q
UNION ALL
SELECT 'Q3 original', COUNT(*),
       SUM(CRC32(CONCAT_WS('|', place, name, cash_balance, holdings_value, net_worth, gain)))
FROM (SELECT RANK() OVER (ORDER BY u.cash_balance + COALESCE(pv.market_value, 0) DESC) AS place,
             u.name, u.cash_balance,
             ROUND(COALESCE(pv.market_value, 0), 2) AS holdings_value,
             ROUND(u.cash_balance + COALESCE(pv.market_value, 0), 2) AS net_worth,
             ROUND(u.cash_balance + COALESCE(pv.market_value, 0) - 100000.00, 2) AS gain
      FROM `user` AS u
      LEFT JOIN (SELECT user_id, SUM(market_value) AS market_value
                 FROM v_position_value GROUP BY user_id) AS pv ON pv.user_id = u.user_id) AS q
UNION ALL
SELECT 'Q3 expanded', COUNT(*),
       SUM(CRC32(CONCAT_WS('|', place, name, cash_balance, holdings_value, net_worth, gain)))
FROM (SELECT RANK() OVER (ORDER BY u.cash_balance + COALESCE(pv.market_value, 0) DESC) AS place,
             u.name, u.cash_balance,
             ROUND(COALESCE(pv.market_value, 0), 2) AS holdings_value,
             ROUND(u.cash_balance + COALESCE(pv.market_value, 0), 2) AS net_worth,
             ROUND(u.cash_balance + COALESCE(pv.market_value, 0) - 100000.00, 2) AS gain
      FROM `user` AS u
      LEFT JOIN (SELECT p.user_id, SUM(h.shares * lp.closing_price) AS market_value
                 FROM (SELECT t.portfolio_id, t.ticker,
                              SUM(CASE WHEN t.transaction_type = 'buy' THEN t.quantity ELSE -t.quantity END) AS shares
                       FROM `transaction` AS t GROUP BY t.portfolio_id, t.ticker HAVING shares > 0) AS h
                 JOIN (SELECT ticker, MAX(price_date) AS price_date FROM stock_price_history GROUP BY ticker) AS m
                   ON m.ticker = h.ticker
                 JOIN stock_price_history AS lp ON lp.ticker = m.ticker AND lp.price_date = m.price_date
                 JOIN portfolio AS p ON p.portfolio_id = h.portfolio_id
                 GROUP BY p.user_id) AS pv ON pv.user_id = u.user_id) AS q;

-- -----------------------------------------------------
-- Part 2: baseline, building holdings without any join
-- -----------------------------------------------------
-- Grouping the 41,671 trades into 10,221 holdings is the same in every version below.
-- Subtract this time to see how much of each query is the join.
EXPLAIN ANALYZE
SELECT COUNT(*)
FROM (SELECT t.portfolio_id, t.ticker,
             SUM(CASE WHEN t.transaction_type = 'buy' THEN t.quantity ELSE -t.quantity END) AS shares
      FROM `transaction` AS t GROUP BY t.portfolio_id, t.ticker HAVING shares > 0) AS h;

-- -----------------------------------------------------
-- Part 3: Q1, holdings JOIN portfolio (p)
-- -----------------------------------------------------
-- Q1A index nested loop. Look for: Single-row index lookup on p using PRIMARY
EXPLAIN ANALYZE
SELECT /*+ JOIN_ORDER(h, m, lp, s, p, u) */
       u.name, p.portfolio_name, h.ticker, s.company_name, h.shares,
       ROUND(h.cost_basis, 2) AS cost_basis, lp.closing_price AS latest_price,
       ROUND(h.shares * lp.closing_price, 2) AS market_value,
       ROUND((lp.closing_price - h.cost_basis) * h.shares, 2) AS unrealized_gain
FROM (SELECT t.portfolio_id, t.ticker,
             SUM(CASE WHEN t.transaction_type = 'buy' THEN t.quantity ELSE -t.quantity END) AS shares,
             SUM(CASE WHEN t.transaction_type = 'buy' THEN t.quantity * t.price END)
               / SUM(CASE WHEN t.transaction_type = 'buy' THEN t.quantity END) AS cost_basis
      FROM `transaction` AS t GROUP BY t.portfolio_id, t.ticker HAVING shares > 0) AS h
JOIN (SELECT ticker, MAX(price_date) AS price_date FROM stock_price_history GROUP BY ticker) AS m
  ON m.ticker = h.ticker
JOIN stock_price_history AS lp ON lp.ticker = m.ticker AND lp.price_date = m.price_date
JOIN stock     AS s ON s.ticker = h.ticker
JOIN portfolio AS p ON p.portfolio_id = h.portfolio_id
JOIN `user`    AS u ON u.user_id = p.user_id
ORDER BY u.user_id, p.portfolio_name, h.ticker
LIMIT 15;

-- Q1B hash join. Look for: Inner hash join (p.portfolio_id = h.portfolio_id)
EXPLAIN ANALYZE
SELECT /*+ JOIN_ORDER(h, m, lp, s, p, u) NO_INDEX(p) BNL(p) */
       u.name, p.portfolio_name, h.ticker, s.company_name, h.shares,
       ROUND(h.cost_basis, 2) AS cost_basis, lp.closing_price AS latest_price,
       ROUND(h.shares * lp.closing_price, 2) AS market_value,
       ROUND((lp.closing_price - h.cost_basis) * h.shares, 2) AS unrealized_gain
FROM (SELECT t.portfolio_id, t.ticker,
             SUM(CASE WHEN t.transaction_type = 'buy' THEN t.quantity ELSE -t.quantity END) AS shares,
             SUM(CASE WHEN t.transaction_type = 'buy' THEN t.quantity * t.price END)
               / SUM(CASE WHEN t.transaction_type = 'buy' THEN t.quantity END) AS cost_basis
      FROM `transaction` AS t GROUP BY t.portfolio_id, t.ticker HAVING shares > 0) AS h
JOIN (SELECT ticker, MAX(price_date) AS price_date FROM stock_price_history GROUP BY ticker) AS m
  ON m.ticker = h.ticker
JOIN stock_price_history AS lp ON lp.ticker = m.ticker AND lp.price_date = m.price_date
JOIN stock     AS s ON s.ticker = h.ticker
JOIN portfolio AS p ON p.portfolio_id = h.portfolio_id
JOIN `user`    AS u ON u.user_id = p.user_id
ORDER BY u.user_id, p.portfolio_name, h.ticker
LIMIT 15;

-- Q1C plain nested loop. Look for: Table scan on p, under a Filter, loops=10221
EXPLAIN ANALYZE
SELECT /*+ JOIN_ORDER(h, m, lp, s, p, u) NO_INDEX(p) NO_BNL(p) */
       u.name, p.portfolio_name, h.ticker, s.company_name, h.shares,
       ROUND(h.cost_basis, 2) AS cost_basis, lp.closing_price AS latest_price,
       ROUND(h.shares * lp.closing_price, 2) AS market_value,
       ROUND((lp.closing_price - h.cost_basis) * h.shares, 2) AS unrealized_gain
FROM (SELECT t.portfolio_id, t.ticker,
             SUM(CASE WHEN t.transaction_type = 'buy' THEN t.quantity ELSE -t.quantity END) AS shares,
             SUM(CASE WHEN t.transaction_type = 'buy' THEN t.quantity * t.price END)
               / SUM(CASE WHEN t.transaction_type = 'buy' THEN t.quantity END) AS cost_basis
      FROM `transaction` AS t GROUP BY t.portfolio_id, t.ticker HAVING shares > 0) AS h
JOIN (SELECT ticker, MAX(price_date) AS price_date FROM stock_price_history GROUP BY ticker) AS m
  ON m.ticker = h.ticker
JOIN stock_price_history AS lp ON lp.ticker = m.ticker AND lp.price_date = m.price_date
JOIN stock     AS s ON s.ticker = h.ticker
JOIN portfolio AS p ON p.portfolio_id = h.portfolio_id
JOIN `user`    AS u ON u.user_id = p.user_id
ORDER BY u.user_id, p.portfolio_name, h.ticker
LIMIT 15;

-- -----------------------------------------------------
-- Part 4: Q3, holdings JOIN stock_price_history (lp)
-- -----------------------------------------------------
-- The hints sit in the inner SELECT, where the join happens.

-- Q3A index nested loop. Look for: Single-row index lookup on lp using PRIMARY
EXPLAIN ANALYZE
SELECT RANK() OVER (ORDER BY u.cash_balance + COALESCE(pv.market_value, 0) DESC) AS place,
       u.name, u.cash_balance,
       ROUND(COALESCE(pv.market_value, 0), 2) AS holdings_value,
       ROUND(u.cash_balance + COALESCE(pv.market_value, 0), 2) AS net_worth,
       ROUND(u.cash_balance + COALESCE(pv.market_value, 0) - 100000.00, 2) AS gain
FROM `user` AS u
LEFT JOIN (SELECT /*+ JOIN_ORDER(h, m, lp, p) */
                  p.user_id, SUM(h.shares * lp.closing_price) AS market_value
           FROM (SELECT t.portfolio_id, t.ticker,
                        SUM(CASE WHEN t.transaction_type = 'buy' THEN t.quantity ELSE -t.quantity END) AS shares
                 FROM `transaction` AS t GROUP BY t.portfolio_id, t.ticker HAVING shares > 0) AS h
           JOIN (SELECT ticker, MAX(price_date) AS price_date FROM stock_price_history GROUP BY ticker) AS m
             ON m.ticker = h.ticker
           JOIN stock_price_history AS lp ON lp.ticker = m.ticker AND lp.price_date = m.price_date
           JOIN portfolio AS p ON p.portfolio_id = h.portfolio_id
           GROUP BY p.user_id) AS pv ON pv.user_id = u.user_id
ORDER BY place
LIMIT 10;

-- Q3B hash join. Look for: Inner hash join (lp.price_date = m.price_date), (lp.ticker = h.ticker)
EXPLAIN ANALYZE
SELECT RANK() OVER (ORDER BY u.cash_balance + COALESCE(pv.market_value, 0) DESC) AS place,
       u.name, u.cash_balance,
       ROUND(COALESCE(pv.market_value, 0), 2) AS holdings_value,
       ROUND(u.cash_balance + COALESCE(pv.market_value, 0), 2) AS net_worth,
       ROUND(u.cash_balance + COALESCE(pv.market_value, 0) - 100000.00, 2) AS gain
FROM `user` AS u
LEFT JOIN (SELECT /*+ JOIN_ORDER(h, m, lp, p) NO_INDEX(lp) BNL(lp) */
                  p.user_id, SUM(h.shares * lp.closing_price) AS market_value
           FROM (SELECT t.portfolio_id, t.ticker,
                        SUM(CASE WHEN t.transaction_type = 'buy' THEN t.quantity ELSE -t.quantity END) AS shares
                 FROM `transaction` AS t GROUP BY t.portfolio_id, t.ticker HAVING shares > 0) AS h
           JOIN (SELECT ticker, MAX(price_date) AS price_date FROM stock_price_history GROUP BY ticker) AS m
             ON m.ticker = h.ticker
           JOIN stock_price_history AS lp ON lp.ticker = m.ticker AND lp.price_date = m.price_date
           JOIN portfolio AS p ON p.portfolio_id = h.portfolio_id
           GROUP BY p.user_id) AS pv ON pv.user_id = u.user_id
ORDER BY place
LIMIT 10;

-- Q3C plain nested loop. Look for: Table scan on lp, under a Filter, loops=10221
EXPLAIN ANALYZE
SELECT RANK() OVER (ORDER BY u.cash_balance + COALESCE(pv.market_value, 0) DESC) AS place,
       u.name, u.cash_balance,
       ROUND(COALESCE(pv.market_value, 0), 2) AS holdings_value,
       ROUND(u.cash_balance + COALESCE(pv.market_value, 0), 2) AS net_worth,
       ROUND(u.cash_balance + COALESCE(pv.market_value, 0) - 100000.00, 2) AS gain
FROM `user` AS u
LEFT JOIN (SELECT /*+ JOIN_ORDER(h, m, lp, p) NO_INDEX(lp) NO_BNL(lp) */
                  p.user_id, SUM(h.shares * lp.closing_price) AS market_value
           FROM (SELECT t.portfolio_id, t.ticker,
                        SUM(CASE WHEN t.transaction_type = 'buy' THEN t.quantity ELSE -t.quantity END) AS shares
                 FROM `transaction` AS t GROUP BY t.portfolio_id, t.ticker HAVING shares > 0) AS h
           JOIN (SELECT ticker, MAX(price_date) AS price_date FROM stock_price_history GROUP BY ticker) AS m
             ON m.ticker = h.ticker
           JOIN stock_price_history AS lp ON lp.ticker = m.ticker AND lp.price_date = m.price_date
           JOIN portfolio AS p ON p.portfolio_id = h.portfolio_id
           GROUP BY p.user_id) AS pv ON pv.user_id = u.user_id
ORDER BY place
LIMIT 10;