-- 04_player_playstyle.sql
-- Player-level vertical rate and results for panel players (their ~100 sampled ranked games),
-- joined to final Set 18 rank from tactics.tools.
-- Vertical = a board reaching a gold or prismatic breakpoint (style >= 4) of a multi-tier trait
--            that needs 5+ units: 5 Invoker/Hunter/Lunar/Rapidfire/Inferno, 6 Vanguard/Juggernaut/...,
--            7+ Riftbeast/Elderwood/Blossom/Sprykin/Coven. Small traits (max 4 units) never count.
-- Style codes in the new engine: 1 bronze, 2 silver, 3 unique, 4 gold, 5 prismatic.

WITH clean AS (               -- ranked Set 18 matches with 8 real players (no bots)
    SELECT pa.match_id
    FROM participants pa
    JOIN matches m ON m.match_id = pa.match_id AND m.in_scope = 1
    GROUP BY pa.match_id
    HAVING COUNT(*) = 8 AND SUM((pa.puuid = 'BOT' OR pa.puuid GLOB 'BOT_[0-9]')) = 0
),
breakpoints AS (              -- units each trait tier requires (smallest count seen at that tier)
    SELECT t.name, t.tier_current, MIN(t.num_units) AS units_needed
    FROM traits t
    JOIN clean c ON c.match_id = t.match_id
    WHERE t.tier_current > 0
    GROUP BY t.name, t.tier_current
),
vertical_traits AS (          -- active traits at a gold/prismatic breakpoint needing 5+ units
    SELECT t.match_id, t.puuid, t.name, t.num_units, bp.units_needed,
           ROW_NUMBER() OVER (PARTITION BY t.match_id, t.puuid
                              ORDER BY bp.units_needed DESC, t.num_units DESC) AS rn
    FROM traits t
    JOIN clean c        ON c.match_id = t.match_id
    JOIN breakpoints bp ON bp.name = t.name AND bp.tier_current = t.tier_current
    WHERE t.tier_total >= 2 AND t.style >= 4 AND bp.units_needed >= 5
),
panel_boards AS (
    SELECT pm.puuid, pm.match_id, pa.placement,
           vt.name IS NOT NULL AS is_vertical
    FROM player_matches pm
    JOIN clean c                 ON c.match_id = pm.match_id
    JOIN participants pa         ON pa.match_id = pm.match_id AND pa.puuid = pm.puuid
    LEFT JOIN vertical_traits vt ON vt.match_id = pm.match_id AND vt.puuid = pm.puuid AND vt.rn = 1
)
SELECT pb.puuid,
       COUNT(*)                          AS ranked_games_sampled,
       ROUND(AVG(pb.is_vertical), 3)     AS vertical_rate,
       ROUND(AVG(pb.placement), 3)       AS avg_placement,
       ROUND(AVG(pb.placement <= 4), 3)  AS top4_rate,
       fr.tier                           AS final_tier,
       fr.division                       AS final_division,
       fr.lp                             AS final_lp,
       fr.games                          AS ranked_games_total,
       fr.rank_score
FROM panel_boards pb
LEFT JOIN set18_final_rank fr ON fr.puuid = pb.puuid
GROUP BY pb.puuid
HAVING COUNT(*) >= 20
ORDER BY fr.rank_score DESC;
