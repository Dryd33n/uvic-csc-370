-- Q7 written three ways (final sprint, goal 3: query rewriting)
--   Each user's largest holding: for every user who holds shares, the stock
--   with the highest market value, adding up shares of the same ticker across
--   all of their portfolios. Columns: user_id, name, ticker, shares,
--   market_value. One row per user, ordered by user_id.
--
--   Ranking rule, the same in all three versions: highest market value first;
--   if two stocks tie, the ticker that comes first alphabetically wins.
--   Without the tie-break the versions could disagree on a tie: the GROUP BY
--   join would keep both tied rows, and the other two would each keep one,
--   not necessarily the same one.
--
--   All three start from the same per-(user, ticker) totals, the CTE
--   user_position built on v_position_value, so they differ only in how they
--   pick each user's top row:
--     Q7a  correlated subquery  look up the user's top ticker for every row
--     Q7b  join with GROUP BY   MAX(market_value) per user, joined back
--     Q7c  window function      ROW_NUMBER() per user, keep row 1
--
--   tools/bench_q7.py checks that the three return identical rows and times
--   them; the results and analysis are in docs/Query Rewriting/.
--   Run after ddl.sql, seed.sql and views.sql. Read-only.
--   Expected with the committed seed: 417 rows from each version (2 users
--   never traded and 1 has sold everything).

USE stock_trading;

-- -----------------------------------------------------
-- Q7a: correlated subquery
-- -----------------------------------------------------
-- The subquery refers to the outer row (up.user_id), so it runs once per
-- (user, ticker) row: it sorts that user's rows by the ranking rule and
-- returns the top ticker. The outer row is kept if it is that ticker.
WITH user_position AS (
    SELECT user_id,
           ticker,
           SUM(shares)       AS shares,
           SUM(market_value) AS market_value
    FROM v_position_value
    GROUP BY user_id, ticker
)
SELECT up.user_id,
       u.name,
       up.ticker,
       up.shares,
       ROUND(up.market_value, 2) AS market_value
FROM user_position AS up
JOIN `user`        AS u ON u.user_id = up.user_id
WHERE up.ticker = (SELECT b.ticker
                   FROM user_position AS b
                   WHERE b.user_id = up.user_id
                   ORDER BY b.market_value DESC, b.ticker
                   LIMIT 1)
ORDER BY up.user_id;

-- -----------------------------------------------------
-- Q7b: join with GROUP BY
-- -----------------------------------------------------
-- top_value:  each user's highest market value (GROUP BY user_id).
-- top_ticker: the tickers at that value; MIN(ticker) breaks a tie.
-- The last join goes back to user_position for shares and market value.
WITH user_position AS (
    SELECT user_id,
           ticker,
           SUM(shares)       AS shares,
           SUM(market_value) AS market_value
    FROM v_position_value
    GROUP BY user_id, ticker
),
top_value AS (
    SELECT user_id, MAX(market_value) AS market_value
    FROM user_position
    GROUP BY user_id
),
top_ticker AS (
    SELECT up.user_id, MIN(up.ticker) AS ticker
    FROM user_position AS up
    JOIN top_value     AS tv ON tv.user_id      = up.user_id
                            AND tv.market_value = up.market_value
    GROUP BY up.user_id
)
SELECT up.user_id,
       u.name,
       up.ticker,
       up.shares,
       ROUND(up.market_value, 2) AS market_value
FROM top_ticker    AS tt
JOIN user_position AS up ON up.user_id = tt.user_id AND up.ticker = tt.ticker
JOIN `user`        AS u  ON u.user_id  = tt.user_id
ORDER BY up.user_id;

-- -----------------------------------------------------
-- Q7c: window function
-- -----------------------------------------------------
-- ROW_NUMBER() numbers each user's rows in ranking-rule order, so the top
-- row is number 1. The window is computed in one sort of user_position.
WITH user_position AS (
    SELECT user_id,
           ticker,
           SUM(shares)       AS shares,
           SUM(market_value) AS market_value
    FROM v_position_value
    GROUP BY user_id, ticker
),
ranked AS (
    SELECT up.user_id,
           up.ticker,
           up.shares,
           up.market_value,
           ROW_NUMBER() OVER (PARTITION BY up.user_id
                              ORDER BY up.market_value DESC, up.ticker) AS place
    FROM user_position AS up
)
SELECT r.user_id,
       u.name,
       r.ticker,
       r.shares,
       ROUND(r.market_value, 2) AS market_value
FROM ranked AS r
JOIN `user` AS u ON u.user_id = r.user_id
WHERE r.place = 1
ORDER BY r.user_id;
