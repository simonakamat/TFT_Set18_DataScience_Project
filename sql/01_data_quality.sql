-- 01_data_quality.sql
-- What was downloaded, what is in scope, and which ranked matches are incomplete.
-- in_scope = ranked queue (1100) AND Set 18 AND inside Aug 26 - Dec 1, 2026 (Pacific).

-- (a) Matches by set / queue / scope
SELECT tft_set_number AS set_number,
       queue_id,
       is_ranked,
       in_scope,
       COUNT(*) AS matches
FROM matches
GROUP BY tft_set_number, queue_id, is_ranked, in_scope
ORDER BY matches DESC;

-- (b) In-scope matches with bots -> excluded from analysis.
-- Riot marks bot seats with the id 'BOT'. Older collector versions stored every bot in a match
-- as one 'BOT' row (so those matches show fewer than 8 rows), while newer ones store BOT_1, BOT_2, ...
SELECT bots, COUNT(*) AS matches
FROM (
    SELECT pa.match_id,
           8 - SUM(NOT (pa.puuid = 'BOT' OR pa.puuid GLOB 'BOT_[0-9]')) AS bots
    FROM participants pa
    JOIN matches m ON m.match_id = pa.match_id AND m.in_scope = 1
    GROUP BY pa.match_id
    HAVING SUM((pa.puuid = 'BOT' OR pa.puuid GLOB 'BOT_[0-9]')) > 0 OR COUNT(*) <> 8
)
GROUP BY bots
ORDER BY bots;
