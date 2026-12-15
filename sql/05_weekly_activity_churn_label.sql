-- 05_weekly_activity_churn_label.sql
-- Churn label and activity features with window functions over each player's weekly games.
-- Snapshot at the start of each week (cutoff). Label: no games in the next 3 weeks.
-- Eligible: played in the 2 weeks before the cutoff and 10+ games so far.

WITH weekly AS (
    SELECT puuid, week_index, week_start, n_games,
           LAG(n_games, 1, 0) OVER w                                        AS games_last_week,
           LAG(n_games, 2, 0) OVER w                                        AS games_prev_week,
           SUM(n_games) OVER (PARTITION BY puuid ORDER BY week_index
                              ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS games_so_far,
           AVG(n_games) OVER (PARTITION BY puuid ORDER BY week_index
                              ROWS BETWEEN 4 PRECEDING AND 1 PRECEDING)       AS games_avg_4wk,
           SUM(n_games) OVER (PARTITION BY puuid ORDER BY week_index
                              ROWS BETWEEN CURRENT ROW AND 2 FOLLOWING)       AS games_next_3wk
    FROM player_weeks
    WINDOW w AS (PARTITION BY puuid ORDER BY week_index)
)
SELECT puuid,
       week_index        AS cutoff_week,
       week_start        AS cutoff_date,
       games_last_week,
       games_prev_week,
       ROUND(games_avg_4wk, 2) AS games_avg_4wk,
       games_so_far,
       games_next_3wk = 0 AS churned
FROM weekly
WHERE week_index BETWEEN 3 AND 10
  AND games_last_week + games_prev_week > 0
  AND games_so_far >= 10
ORDER BY cutoff_week, puuid;
