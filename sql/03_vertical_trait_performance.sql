-- 03_vertical_trait_performance.sql
-- How every vertical trait performed: popularity, average placement, top-4 rate, win rate.
-- Board-level, all clean ranked Set 18 lobbies. No minimum: every vertical trait is listed.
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
)
SELECT vt.name                              AS vertical_trait,
       MIN(vt.units_needed)                 AS units_needed,
       COUNT(*)                             AS boards,
       ROUND(AVG(pa.placement), 3)          AS avg_placement,
       ROUND(AVG(pa.placement <= 4), 3)     AS top4_rate,
       ROUND(AVG(pa.placement = 1), 3)      AS win_rate
FROM vertical_traits vt
JOIN participants pa ON pa.match_id = vt.match_id AND pa.puuid = vt.puuid
WHERE vt.rn = 1
GROUP BY vt.name
ORDER BY avg_placement;
