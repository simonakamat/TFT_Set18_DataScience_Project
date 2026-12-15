"""
Churn snapshot features for TFT Set 18
=====================================

Builds one row per (player, weekly cutoff). Every feature uses only information
from BEFORE the cutoff; the label looks at the 3 weeks AFTER it.

    churned = 1  if the player played no TFT at all (any queue) in the next 21 days

Eligible snapshots: the player played in the 2 weeks before the cutoff and had
played at least 10 games so far (an "active, established" player). Cutoffs run
weekly from week 3 (Sep 16) to week 10 (Nov 4) so the 3-week outcome window
never runs into the end of the set.

Feature groups
  activity   - weekly game counts from Riot's match list (player_weeks)
  rank/tilt  - per-game rank history from tactics.tools (set18_rank_history)
  playstyle  - sampled ranked boards (vertical rate, flexibility, placements)
  context    - how far into the set the cutoff is
"""

import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

PACIFIC = ZoneInfo("America/Los_Angeles")
HORIZON_WEEKS = 3
FIRST_CUTOFF_WEEK = 3
LAST_CUTOFF_WEEK = 10
MIN_GAMES_SO_FAR = 10

# A board is vertical if it reaches a gold-or-prismatic breakpoint (style >= 4) of a multi-tier
# trait that needs at least MIN_VERTICAL_UNITS units (e.g. 5 Invoker, 6 Vanguard, 7 Riftbeast).
MIN_VERTICAL_UNITS = 5


def load_tables(con):
    """Pull the three source tables the features need."""
    weeks = pd.read_sql_query(
        "SELECT puuid, week_index, week_start, n_games FROM player_weeks", con)

    history = pd.read_sql_query(
        """SELECT puuid, ts, games, rank_score
           FROM set18_rank_history
           WHERE rank_score IS NOT NULL
           ORDER BY puuid, ts""", con)

    boards = pd.read_sql_query(
        f"""WITH clean AS (
                SELECT pa.match_id
                FROM participants pa
                JOIN matches m ON m.match_id = pa.match_id AND m.in_scope = 1
                GROUP BY pa.match_id
                HAVING COUNT(*) = 8 AND SUM((pa.puuid = 'BOT' OR pa.puuid GLOB 'BOT_[0-9]')) = 0
            ),
            breakpoints AS (
                SELECT t.name, t.tier_current, MIN(t.num_units) AS units_needed
                FROM traits t JOIN clean c ON c.match_id = t.match_id
                WHERE t.tier_current > 0
                GROUP BY t.name, t.tier_current
            ),
            board_rank AS (
                SELECT t.match_id, t.puuid, t.name,
                       ROW_NUMBER() OVER (PARTITION BY t.match_id, t.puuid
                                          ORDER BY t.num_units DESC, t.style DESC) AS rn
                FROM traits t
                JOIN player_matches pm ON pm.match_id = t.match_id AND pm.puuid = t.puuid
                WHERE t.tier_total >= 2 AND t.style > 0
            ),
            vertical AS (
                SELECT t.match_id, t.puuid,
                       MAX(CASE WHEN t.tier_total >= 2 AND t.style >= 4
                                 AND bp.units_needed >= {MIN_VERTICAL_UNITS} THEN 1 ELSE 0 END) AS is_vertical
                FROM traits t
                JOIN player_matches pm ON pm.match_id = t.match_id AND pm.puuid = t.puuid
                JOIN breakpoints bp    ON bp.name = t.name AND bp.tier_current = t.tier_current
                GROUP BY t.match_id, t.puuid
            )
            SELECT pm.puuid, pm.match_id, m.game_datetime / 1000 AS ts,
                   pa.placement, pa.level,
                   br.name AS primary_trait,
                   COALESCE(v.is_vertical, 0) AS is_vertical
            FROM player_matches pm
            JOIN clean c         ON c.match_id = pm.match_id
            JOIN matches m       ON m.match_id = pm.match_id
            JOIN participants pa ON pa.match_id = pm.match_id AND pa.puuid = pm.puuid
            LEFT JOIN board_rank br ON br.match_id = pm.match_id AND br.puuid = pm.puuid AND br.rn = 1
            LEFT JOIN vertical v    ON v.match_id = pm.match_id AND v.puuid = pm.puuid""", con)
    return weeks, history, boards


def _norm_entropy(s):
    p = s.dropna().value_counts(normalize=True)
    return float(-(p * np.log(p)).sum() / np.log(len(p))) if len(p) > 1 else 0.0


def _rank_features(h, cutoff_ts):
    """Rank / tilt features from one player's rank history before the cutoff."""
    h = h[h.ts < cutoff_ts]
    out = {"has_rank_history": int(len(h) > 0)}
    if h.empty:
        return out
    now = h.rank_score.iloc[-1]
    steps = h.rank_score.diff().dropna()

    def score_at(ts):
        before = h[h.ts <= ts]
        return before.rank_score.iloc[-1] if len(before) else h.rank_score.iloc[0]

    # losing streak at the cutoff (consecutive games that lost rank score)
    streak = 0
    for d in steps.iloc[::-1]:
        if d < 0:
            streak += 1
        else:
            break
    # longest losing streak in the last 14 days
    recent = steps[h.ts.iloc[1:].values >= cutoff_ts - 14 * 86400]
    longest, run = 0, 0
    for d in recent:
        run = run + 1 if d < 0 else 0
        longest = max(longest, run)
    # last promotion: rank score crossed into a higher division / apex 100-LP band
    bands = (h.rank_score // 100).values
    promo_idx = [i for i in range(1, len(bands)) if bands[i] > bands[i - 1]]
    last_promo_ts = h.ts.iloc[promo_idx[-1]] if promo_idx else h.ts.iloc[0]

    out.update({
        "rank_score": now,
        "peak_rank_score": h.rank_score.max(),
        "below_peak": h.rank_score.max() - now,
        "rank_change_7d": now - score_at(cutoff_ts - 7 * 86400),
        "rank_change_14d": now - score_at(cutoff_ts - 14 * 86400),
        "ranked_games_7d": int((h.ts >= cutoff_ts - 7 * 86400).sum()),
        "days_since_last_ranked": (cutoff_ts - h.ts.iloc[-1]) / 86400,
        "days_since_promotion": (cutoff_ts - last_promo_ts) / 86400,
        "loss_streak_now": streak,
        "max_loss_streak_14d": longest,
        "loss_share_last20": float((steps.tail(20) < 0).mean()) if len(steps) else np.nan,
    })
    return out


def _playstyle_features(b, cutoff_ts):
    b = b[b.ts < cutoff_ts].sort_values("ts")
    out = {"sampled_games": len(b)}
    if b.empty:
        return out
    last10 = b.tail(10)
    out.update({
        "avg_placement": b.placement.mean(),
        "avg_placement_last10": last10.placement.mean(),
        "top4_rate": (b.placement <= 4).mean(),
        "vertical_rate": b.is_vertical.mean(),
        "flexibility": _norm_entropy(b.primary_trait),
        "avg_level": b.level.mean(),
    })
    return out


def build_snapshots(con):
    weeks, history, boards = load_tables(con)
    W = weeks.pivot(index="puuid", columns="week_index", values="n_games").fillna(0)
    week_start = weeks.drop_duplicates("week_index").set_index("week_index").week_start.sort_index()
    hist_by = dict(tuple(history.groupby("puuid")))
    boards_by = dict(tuple(boards.groupby("puuid")))

    rows = []
    for k in range(FIRST_CUTOFF_WEEK, LAST_CUTOFF_WEEK + 1):
        cutoff = datetime.fromisoformat(week_start[k]).replace(tzinfo=PACIFIC)
        cutoff_ts = int(cutoff.timestamp())
        past = W.loc[:, :k - 1]
        future = W.loc[:, k:k + HORIZON_WEEKS - 1]
        eligible = (W.loc[:, k - 2:k - 1].sum(axis=1) > 0) & (past.sum(axis=1) >= MIN_GAMES_SO_FAR)

        for puuid in W.index[eligible]:
            g = past.loc[puuid]
            active_weeks = g[g > 0]
            prev3 = W.loc[puuid, max(0, k - 4):k - 2].mean()
            row = {
                "puuid": puuid,
                "cutoff_week": k,
                "cutoff_date": week_start[k],
                # activity
                "games_last_week": g[k - 1],
                "games_prev_week": g[k - 2],
                "games_avg_4wk": W.loc[puuid, max(0, k - 4):k - 1].mean(),
                "games_total": g.sum(),
                "active_weeks": len(active_weeks),
                "active_week_share": len(active_weeks) / (k - active_weeks.index.min()) if len(active_weeks) else 0,
                "activity_trend": (g[k - 1] + 1) / (prev3 + 1),
                "weeks_since_first_game": k - active_weeks.index.min() if len(active_weeks) else 0,
            }
            row.update(_rank_features(hist_by.get(puuid, history.iloc[0:0]), cutoff_ts))
            row.update(_playstyle_features(boards_by.get(puuid, boards.iloc[0:0]), cutoff_ts))
            row["churned"] = int(future.loc[puuid].sum() == 0)
            rows.append(row)
    return pd.DataFrame(rows)


FEATURES = [
    # activity
    "games_last_week", "games_prev_week", "games_avg_4wk", "games_total", "active_weeks",
    "active_week_share", "activity_trend", "weeks_since_first_game",
    # rank / tilt
    "has_rank_history", "rank_score", "peak_rank_score", "below_peak", "rank_change_7d",
    "rank_change_14d", "ranked_games_7d", "days_since_last_ranked", "days_since_promotion",
    "loss_streak_now", "max_loss_streak_14d", "loss_share_last20",
    # playstyle  (NOTE: "sampled_games" is deliberately excluded - see LEAKY_FEATURES)
    "avg_placement", "avg_placement_last10", "top4_rate", "vertical_rate",
    "flexibility", "avg_level",
    # context
    "cutoff_week",
]

FEATURE_GROUPS = {
    "activity": FEATURES[:8],
    "rank_tilt": FEATURES[8:20],
    "playstyle": FEATURES[20:26],
    "context": FEATURES[26:],
}

# Features that look predictive only because of how the data was collected.
# Each player's ~100 sampled matches were spread over the weeks they were active
# across the WHOLE set, so players who quit early got more samples per week before
# quitting. The number of sampled games before a cutoff therefore encodes the future.
LEAKY_FEATURES = ["sampled_games"]


if __name__ == "__main__":
    import sys
    db = sys.argv[1] if len(sys.argv) > 1 else "data/tft_set18.db"
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    snaps = build_snapshots(con)
    print(snaps.shape, "churn rate", snaps.churned.mean().round(3))
