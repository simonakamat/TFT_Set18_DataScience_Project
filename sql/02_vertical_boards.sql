-- 02_vertical_boards.sql
-- One row per player-board in clean ranked Set 18 matches, with:
--   primary_trait  : the active multi-tier trait with the most units (window function)
--   is_vertical    : the board reached a vertical breakpoint (definition below)
--   vertical_trait : the deepest vertical trait on the board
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
board_rank AS (
    SELECT t.match_id, t.puuid, t.name,
           ROW_NUMBER() OVER (PARTITION BY t.match_id, t.puuid
                              ORDER BY t.num_units DESC, t.style DESC) AS rn
    FROM traits t
    JOIN clean c ON c.match_id = t.match_id
    WHERE t.tier_total >= 2 AND t.style > 0
)
SELECT pa.match_id,
       pa.puuid,
       pa.placement,
       pa.placement <= 4                             AS top4,
       pa.level,
       datetime(m.game_datetime / 1000, 'unixepoch') AS played_at_utc,
       br.name                                       AS primary_trait,
       vt.name IS NOT NULL                           AS is_vertical,
       vt.name                                       AS vertical_trait
FROM participants pa
JOIN clean c                ON c.match_id = pa.match_id
JOIN matches m              ON m.match_id = pa.match_id
LEFT JOIN board_rank br     ON br.match_id = pa.match_id AND br.puuid = pa.puuid AND br.rn = 1
LEFT JOIN vertical_traits vt ON vt.match_id = pa.match_id AND vt.puuid = pa.puuid AND vt.rn = 1;
