# TFT Set 18: Do Vertical Players Climb Higher, and Who Quits Mid-Set?

An end-to-end analytics project on **Teamfight Tactics (TFT) ranked data**: collecting about 20,000 matches through the Riot Games API, testing whether committing to "vertical" traits helps players climb, and building a **churn model that flags players likely to stop playing before they leave**.

**Tools:** Python (pandas, scikit-learn, statsmodels) · SQL (SQLite, CTEs, window functions) · Excel (targeting what-if calculator) · Tableau (3 dashboards)

**Dashboards:** [`tableau/TFT_Set18_Dashboards.twbx`](tableau/) (opens in Tableau Desktop or the free Tableau Public app)

---

## Business problem

Riot's live-game teams care about two things this project addresses:

1. **Meta health.** If committing to one *vertical* trait (a deep breakpoint of a single trait, such as 5 Invoker or 7 Riftbeast) reliably climbs higher than adapting, ranked rewards repetition over adaptation, and balance changes hit some players much harder than others.
2. **Engagement.** Activity collapses over a set: in this data, weekly games fell from ~13,000 to ~800, and 66% of players stopped at least two weeks before the set ended. Spotting at-risk players early makes re-engagement possible.

## Key results

### 1. Playstyle vs rank (263 players with a final Set 18 rank)

**Short answer: no.** Among players with a similar number of games, the more vertical ones finished slightly *lower* and the more flexible ones finished *higher*. How much someone played mattered far more than either.

- **Vertical boards place better** (4.01 average placement vs 4.64, 59% vs 48% top 4), but partly because of survival bias: players knocked out early rarely have enough units to finish a 5–6 unit vertical.
- **Going vertical more often doesn't help.** Holding games played and flexibility constant, a 10-point higher vertical rate went with a final rank about 0.64 divisions lower (p = 0.02; p = 0.05 with robust standard errors). The effect is negative under all three definitions of "vertical" tested.
- **Flexible players finished higher** (p < 0.001; p = 0.008 with robust standard errors).
- **Games played is the biggest driver of final rank** (Spearman 0.77). Playstyle adds only a few points of explained variance on top of it (R² 0.59 → 0.63).
- **For climbing during the set** (rank change after game 20), neither playstyle measure was significant with robust standard errors.
- **Verticals weren't equal.** 5 Lunar (2.96 average placement) and 5 Hunter (3.31) placed best but were rarely played. Riftbeast was a third of all vertical boards with only average results, and Coven was weakest.
- **The meta narrowed late in the set:** vertical boards rose from 17% to 27% of boards while comp diversity fell.

![Playstyle vs Rank dashboard](reports/figures/dashboard_playstyle.png)
![Meta Health by Patch dashboard](reports/figures/dashboard_meta.png)

### 2. Churn model (1,931 weekly player snapshots, tested on two later weeks the model never saw)

Churn here means no TFT for the next 21 days. The model scores every active player at the start of a week.

| Model | Test ROC-AUC | Test PR-AUC | Churners reached in riskiest 20% |
|---|---|---|---|
| Rule: fewer games last week | 0.823 | 0.418 | 57% |
| Logistic regression (activity only) | 0.838 | 0.448 | 57% |
| **Random forest (27 features)** | **0.861** | **0.522** | **61%** |

- **Contacting the riskiest 20% reaches 61% of churners** (41 of 67), at 46% precision vs a 15% base rate: about 3× better than picking players at random. The lower-risk half of players held only 4 of the 67 churners.
- **The random forest beats the simple rule by a small but reliable margin.** A player-level bootstrap gives +0.04 ROC-AUC (95% CI 0.01–0.06) and +0.11 PR-AUC (0.04–0.18). Most of the value comes from targeting by activity at all.
- **Players slow down before they leave.** Days since the last ranked game, a falling activity trend and fewer games last week are the top three features by a wide margin. Rank, losing streaks and playstyle add little once activity is known.
- **Data leakage caught and removed.** A feature created by the sampling design (sampled games before the cutoff) encoded future activity and pushed test ROC-AUC to 0.91. Section 4 of the churn notebook explains it.

![Churn Early Warning dashboard](reports/figures/dashboard_churn.png)

## Recommendations

1. **Protect adaptive play.** Flexible players finish higher, a sign ranked isn't solved by forcing one comp. Balance changes that keep several comps viable each patch keep it that way.
2. **Look at the extremes of the vertical meta.** Riftbeast was by far the most-played vertical with only average results, and Coven was weakest: candidates for tuning or clearer in-game signals. 5 Lunar and 5 Hunter placed best but were rarely played, so check whether they're hard to complete or just under-discovered.
3. **Run a weekly early-warning score** on active players and contact the riskiest 20%. A simple "played less last week" rule is a good first version; the model adds a small, dependable gain.
4. **Aim outreach at the main warning sign, a slowdown in play** (patch previews, events, missions), and put most of the effort into the second half of the set, when the churn rate rose from about 5% to 18%.
5. **Test any intervention with an A/B test.** The model finds *who* is at risk, not what will keep them playing.

## Data

| Source | What | Scale |
|---|---|---|
| Riot Games API (TFT match-v1, league-v1) | Ranked matches, boards, traits, units, items | 22,630 matches downloaded, **19,777 clean ranked Set 18 matches**, 158,216 player-boards |
| Riot match lists | Weekly game counts per player (all modes) | 300 players × 14 weeks |
| tactics.tools | Final Set 18 rank and per-game rank history | 282 players, 91,000 rank updates |

**Sampling: seed + snowball.**
1. **Seeds:** random players from every tier of the ladder.
2. **Snowball:** random lobby-mates from their Set 18 ranked games are added until there are 300 players.
3. **Per player:** about 100 ranked games, spread evenly across the weeks they played, so early and late set are both covered.

The collector (`src/tft_collect.py`) respects both API rate-limit windows (and syncs with Riot's own counters), retries on errors, and can stop and resume at any time. The full run took about 26,000 API calls.

**Scope:**
- **Included:** ranked queue, Set 18 only, Aug 26 – Dec 1, 2026.
- **Excluded:** normals, other modes, Set 17 (playable alongside Set 18), Set 19, and 84 matches with bots or missing players.

## Methods

- **SQL:** data-quality checks, board-level vertical flags (`ROW_NUMBER()` over each board's traits), churn labels with `LAG` and window sums, and losing streaks via gaps-and-islands. See [`sql/`](sql/). The SQL churn label reproduces the Python pipeline exactly (1,931 rows, 176 churn events).
- **Playstyle analysis** ([notebook 01](notebooks/01_playstyle_vs_rank.ipynb)):
  - **Vertical rate:** share of a player's boards that reach a gold or prismatic breakpoint of one trait that needs 5+ units (e.g. 5 Invoker, 6 Vanguard, 7 Riftbeast), judged by each trait's own breakpoints.
  - **Flexibility:** normalized entropy of a player's primary traits.
  - **Models:** OLS regressions controlling for games played, with robust (HC3) standard errors, robustness checks across three vertical definitions, and patch-level comparisons (patches assigned from Riot's published schedule).
- **Churn modeling** ([notebook 02](notebooks/02_churn_model.ipynb)):
  - **Snapshots:** weekly, where features use only data before the cutoff and the label is "no TFT for the next 21 days". The last cutoff is Nov 4, so the end-of-set drop-off isn't counted as churn.
  - **Validation:** a temporal holdout (train Sep 16 – Oct 21, test Oct 28 & Nov 4) plus grouped 5-fold cross-validation by player.
  - **Analysis:** a rule baseline vs logistic regression, gradient boosting and random forest; permutation importance; feature-group ablation; a cluster bootstrap for uncertainty; calibration check.
- **Excel** (`reports/tft_set18_analysis.xlsx`): a targeting what-if calculator (pick a share of players to contact and see churners reached, precision and lift), plus the model comparison, feature importance, vertical-by-patch matrix and player table. Everything runs on formulas.
- **Tableau** (`tableau/TFT_Set18_Dashboards.twbx`): three dashboards: Playstyle vs Rank, Meta Health by Patch, and Churn Early Warning (with a feature selector and a click-to-filter at-risk list).

## Limitations

- **The sample skews toward committed, high-ranked players** (57% finished Master+). Results may not generalize to casual players.
- **Results are correlational.** Flexibility may be a *symptom* of skill rather than its cause.
- **The churn test set is small:** risk scores for 235 players across two weeks (452 player-weeks) with 67 churn events, hence the bootstrap intervals.
- **One set, one region (NA).** Rank history comes from a third-party tracker, and churn scores are rankings, not calibrated probabilities.

## Repository structure

```
tft-set18-project/
├── README.md
├── requirements.txt
├── src/
│   ├── tft_collect.py          # Riot API + tactics.tools collector (rate-limited, resumable)
│   └── churn_features.py       # weekly churn snapshots + feature engineering
├── sql/                        # standalone analysis queries (SQLite)
├── notebooks/
│   ├── 01_playstyle_vs_rank.ipynb
│   └── 02_churn_model.ipynb
├── data/
│   └── processed/              # anonymized analysis tables (CSV) used by Excel and Tableau
├── reports/
│   ├── figures/                # notebook charts and dashboard screenshots
│   └── tft_set18_analysis.xlsx # Excel summary + targeting what-if calculator
├── tableau/
│   └── TFT_Set18_Dashboards.twbx
└── docs/
    └── data_dictionary.md
```

The raw SQLite database (1.5 GB, contains Riot IDs) is not included; `src/tft_collect.py` rebuilds it.

## Reproduce

```bash
pip install -r requirements.txt
export RIOT_API_KEY="RGAPI-..."                          # free development key from developer.riotgames.com
python src/tft_collect.py all --platform na1             # Riot data (several hours; resumable)
python src/tft_collect.py ranks                          # final ranks + rank history from tactics.tools
jupyter notebook notebooks/01_playstyle_vs_rank.ipynb    # then 02_churn_model.ipynb
```

## Data use and privacy

- **No Riot IDs are published.** Players in `data/processed/` are labeled Player 001–300, and the labels can't be traced back to an account. The raw database, which contains Riot IDs, is not included.
- **Non-commercial use.** Data comes from the public Riot Games API under a personal development key, and public tactics.tools profiles, used for a non-commercial portfolio project.
- *This project isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties.*
