# Data dictionary

## SQLite database (`data/tft_set18.db`)

| Table | Grain | Key columns |
|---|---|---|
| `players` | panel player (300) | `puuid`, `platform`, `source` (seed/lobby), `depth` (snowball step), `seed_tier` (Set 19 tier when sampled; **not** a Set 18 rank), `riot_id`, `n_match_ids` (all games in window) |
| `player_weeks` | player × week (14 weeks) | `week_index` (0 = Aug 26), `week_start` (Pacific), `n_games` (all TFT games, any mode), `n_selected` (downloaded) |
| `player_matches` | match sampled for a panel player | `puuid`, `match_id` |
| `match_ids` | every match id seen | `downloaded` (1 saved, 0 to do, -1 not found) |
| `matches` | downloaded match | `game_datetime` (unix ms), `queue_id` (1100 = ranked), `tft_set_number`, `is_ranked`, **`in_scope`** (ranked + Set 18 + in window) |
| `participants` | player in a match | `placement` (1–8), `level`, `last_round`, `gold_left`, `riot_name`, `riot_tag` |
| `traits` | active trait on a board | `name`, `num_units`, `style` (1 bronze, 2 silver, 3 unique, 4 gold, 5 prismatic), `tier_current`, `tier_total` |
| `units` | unit on a board | `character_id`, `star_level`, `rarity`, `item_names` (JSON) |
| `raw_matches` | match | full API JSON, kept for re-parsing |
| `set18_final_rank` | player | `tier`, `division`, `lp`, `games`, `rank_score` |
| `set18_rank_history` | player × rank update (≈ per game) | `ts`, `tier`, `division`, `lp`, `games`, `rank_score` |
| `tt_raw` | player | raw tactics.tools response, `http_status` |

**rank_score:** one number for the whole ladder. Iron IV 0 LP = 0, +100 per division, Master and above = 2800 + LP (so Platinum II 0 LP = 1800).

## Processed files (`data/processed/`, anonymized)

Players are identified by `player_id` (Player 001–300). The labels are assigned in a fixed scrambled order and can't be traced back to a Riot account.

| File | Grain | Notes |
|---|---|---|
| `player_features.csv` | player (263) | playstyle (`vertical_rate`, `flexibility`, `top_trait_share`), results (`avg_placement`, `top4_rate`), final rank, `tt_games`, `score_at_20`, `climb` |
| `meta_by_patch.csv` | patch | vertical share, vertical advantage (placements), meta diversity |
| `vertical_trait_by_patch.csv` | trait × patch | average placement and number of boards |
| `vertical_traits_overall.csv` | trait | boards, average placement, top-4 rate |
| `churn_snapshots.csv` | player × weekly cutoff (1,931) | 27 model features + `sampled_games` (leaky, excluded) + `churned` |
| `churn_scores_test_weeks.csv` | player × test week (452) | features + `churn_risk_score`, `risk_tier`, `churned` |
| `model_comparison.csv` | model | CV and test metrics |
| `churn_feature_importance.csv` | feature | permutation importance on test weeks |

## Key definitions

- **Vertical board:** the board reaches a gold or prismatic breakpoint (`style >= 4`) of a multi-tier trait that needs 5+ units, judged by each trait's own breakpoints (units needed = the smallest unit count seen at that tier). Examples: 5 Invoker/Hunter/Lunar/Rapidfire/Inferno, 6 Vanguard/Juggernaut/Defender, 7+ Riftbeast/Elderwood/Blossom. Traits whose top breakpoint needs 4 or fewer units (Executioner, Adaptor, Primal, Fae, Summoner, Flora Fatalis) and unique traits never count.
- **Bots:** Riot marks bot seats with the id `BOT`. 84 ranked lobbies with bots are excluded. Older collector runs stored all bots in a match as one `BOT` row; the collector now stores `BOT_1`, `BOT_2`, …
- **Primary trait:** the active non-unique trait with the most units on a board.
- **Flexibility:** normalized entropy of a player's primary traits. 0 = always the same, 1 = evenly spread.
- **Churned:** the player played no TFT (any mode) in the 21 days after a weekly cutoff. Eligible snapshots are players active in the prior 2 weeks with 10+ games so far.
