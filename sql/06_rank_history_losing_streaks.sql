-- 06_rank_history_losing_streaks.sql
-- Losing streaks from the per-game rank history (gaps-and-islands with window functions).
-- A "loss" is a game after which the player's rank_score went down.

WITH steps AS (
    SELECT puuid, ts, games, rank_score,
           rank_score - LAG(rank_score) OVER (PARTITION BY puuid ORDER BY ts) AS change
    FROM set18_rank_history
    WHERE rank_score IS NOT NULL
),
flagged AS (
    SELECT *,
           CASE WHEN change < 0 THEN 1 ELSE 0 END AS is_loss,
           -- running count of non-losses: constant within a run of consecutive losses
           SUM(CASE WHEN change < 0 THEN 0 ELSE 1 END)
               OVER (PARTITION BY puuid ORDER BY ts ROWS UNBOUNDED PRECEDING) AS streak_group
    FROM steps
),
streaks AS (
    SELECT puuid, streak_group,
           COUNT(*)                             AS streak_length,
           MIN(datetime(ts, 'unixepoch'))       AS started_utc,
           SUM(change)                          AS rank_score_lost
    FROM flagged
    WHERE is_loss = 1
    GROUP BY puuid, streak_group
)
SELECT puuid,
       COUNT(*)                        AS losing_streaks,
       MAX(streak_length)              AS longest_streak,
       ROUND(AVG(streak_length), 2)    AS avg_streak_length,
       MIN(rank_score_lost)            AS worst_streak_rank_loss
FROM streaks
GROUP BY puuid
ORDER BY longest_streak DESC;
