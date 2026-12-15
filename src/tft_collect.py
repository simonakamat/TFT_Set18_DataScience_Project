"""
TFT Set 18 (Enchanted Wilds) ranked data collector
==================================================

Collects ranked TFT matches from Set 18 (Aug 26 - Dec 1, 2026; Set 19 launched Dec 2) into a local
SQLite database, without tripping Riot's rate limits, and can be stopped and
restarted at any time (Ctrl+C is safe; nothing saved is lost or re-downloaded).

HOW THE SAMPLE WORKS ("seed + snowball")
  1. Seeds: a random handful of players from every tier of today's ranked
     ladder (Iron -> Challenger). The ladder reset when Set 19 launched, so
     today's tier is only used to spread the seeds across skill levels; it is
     NOT used as anyone's Set 18 rank.
  2. For each panel player, list their match ids week by week across Set 18,
     then download ~100 spread evenly over the weeks they played (plus their
     most recent match). Weekly game counts for every player are saved too
     (player_weeks table), which is useful for activity/churn analysis.
  3. Snowball: from each player's Set 18 ranked lobbies, randomly pick a few
     lobby-mates and add them to the panel, until the panel reaches its target
     size. Matchmaking puts similar-skill players together, so the panel
     spreads out from every seed's skill level, and it picks up players who
     stopped playing (needed for the churn question) - not just people still
     active in Set 19.
  4. Every match is tagged `in_scope` = ranked queue AND set 18 AND inside the
     date window. Analyze only in_scope = 1.

Setup:
  pip install requests
  Either export RIOT_API_KEY="RGAPI-..." first, or just run the script and paste
  the key when it asks (input is hidden and the key is never saved to disk).

Run:
  python src/tft_collect.py seed     --platform na1      # step 1
  python src/tft_collect.py collect  --platform na1      # steps 2-3 (the long one)
  python src/tft_collect.py status                       # progress + sanity checks
  python src/tft_collect.py ranks                        # final Set 18 rank + rank history (tactics.tools)
  python src/tft_collect.py export                       # players.csv with Riot IDs, ranks, links
  (or `python tft_collect.py all --platform na1` to do seed + collect)

Personal keys expire every 24 hours. On a 401/403 error, get a new key at
developer.riotgames.com, set RIOT_API_KEY again, and rerun the same command.
"""

import argparse
import csv
import getpass
import json
import os
import random
import sqlite3
import sys
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from urllib.parse import quote

import requests

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

SET_NUMBER = 18
PACIFIC = ZoneInfo("America/Los_Angeles")
DEFAULT_START = "2026-08-26"   # Set 18 launch (patch 18.1), Pacific time
DEFAULT_END = "2026-12-01"     # last full day before Set 19 launched on Dec 2; ends 23:59:59 PT

RANKED_QUEUE_ID = 1100         # ranked standard TFT (check `status` output)

PLATFORM_TO_REGION = {
    "na1": "americas", "br1": "americas", "la1": "americas", "la2": "americas",
    "euw1": "europe", "eun1": "europe", "tr1": "europe", "ru": "europe", "me1": "europe",
    "kr": "asia", "jp1": "asia",
    "oc1": "sea", "sg2": "sea", "tw2": "sea", "vn2": "sea",
}

# Region codes used in tactics.tools profile URLs (tactics.tools/player/<code>/<name>/<tag>)
PLATFORM_TO_TACTICS = {
    "na1": "na", "br1": "br", "la1": "lan", "la2": "las", "euw1": "euw", "eun1": "eune",
    "tr1": "tr", "ru": "ru", "me1": "me", "kr": "kr", "jp1": "jp", "oc1": "oce",
    "sg2": "sea", "tw2": "tw", "vn2": "vn",
}

APEX_TIERS = ["challenger", "grandmaster", "master"]
DIVISION_TIERS = ["DIAMOND", "EMERALD", "PLATINUM", "GOLD", "SILVER", "BRONZE", "IRON"]
DIVISIONS = ["I", "II", "III", "IV"]

# Personal-key limits, applied separately to each host (e.g. na1 and americas).
# If Riot reports different limits in response headers, those are used instead.
DEFAULT_LIMITS = [(20, 1.0), (100, 120.0)]
SAFETY_MARGIN = 0.95


# --------------------------------------------------------------------------
# Rate limiting + HTTP
# --------------------------------------------------------------------------

class RateLimiter:
    """Sliding-window limiter that enforces several windows at once."""

    def __init__(self, limits):
        self.set_limits(limits)
        self.history = deque()

    def set_limits(self, limits):
        self.limits = [(max(1, int(n * SAFETY_MARGIN)), float(w)) for n, w in limits]
        self.longest = max(w for _, w in self.limits)

    def sync(self, counts):
        """Match Riot's own count of recent calls (X-App-Rate-Limit-Count), e.g. after a restart
        when calls from the previous run are still inside Riot's window."""
        now = time.monotonic()
        for used, window in counts:
            in_window = sum(1 for t in self.history if now - t < window)
            for _ in range(int(used) - in_window):
                self.history.appendleft(now)
        self.history = deque(sorted(self.history))

    def wait(self):
        while True:
            now = time.monotonic()
            while self.history and now - self.history[0] > self.longest:
                self.history.popleft()
            sleep_for = 0.0
            for max_calls, window in self.limits:
                in_window = [t for t in self.history if now - t < window]
                if len(in_window) >= max_calls:
                    sleep_for = max(sleep_for, window - (now - in_window[0]) + 0.05)
            if sleep_for <= 0:
                self.history.append(now)
                return
            time.sleep(sleep_for)


class RiotClient:
    def __init__(self, api_key, session=None, verbose=True):
        self.session = session or requests.Session()
        self.session.headers.update({"X-Riot-Token": api_key})
        self.limiters = {}
        self.verbose = verbose
        self.calls = 0

    def _limiter(self, host):
        if host not in self.limiters:
            self.limiters[host] = RateLimiter(DEFAULT_LIMITS)
        return self.limiters[host]

    @staticmethod
    def _parse_limit_header(value):
        try:
            return [(int(n), float(w)) for n, w in (p.split(":") for p in value.split(","))]
        except Exception:
            return None

    def get(self, host, path, params=None):
        """GET https://{host}.api.riotgames.com{path}. Returns JSON, or None on 404/other errors."""
        url = f"https://{host}.api.riotgames.com{path}"
        limiter = self._limiter(host)
        backoff = 2
        for _ in range(8):
            limiter.wait()
            try:
                r = self.session.get(url, params=params, timeout=20)
            except requests.RequestException as e:
                self._log(f"  network error ({e.__class__.__name__}), retrying in {backoff}s")
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
                continue
            self.calls += 1

            header = r.headers.get("X-App-Rate-Limit")
            if header:
                parsed = self._parse_limit_header(header)
                if parsed:
                    limiter.set_limits(parsed)
            count_header = r.headers.get("X-App-Rate-Limit-Count")
            if count_header:
                counts = self._parse_limit_header(count_header)
                if counts:
                    limiter.sync(counts)

            if r.status_code == 200:
                return r.json()
            if r.status_code == 404:
                return None
            if r.status_code == 401:
                sys.exit(
                    "\nRiot API returned 401: it did not receive a valid API key.\n"
                    "This usually means the key was pasted with extra text or spaces.\n"
                    "On developer.riotgames.com, use the copy button next to the key\n"
                    "(don't select the whole box), then rerun - progress is saved."
                )
            if r.status_code == 403:
                sys.exit(
                    "\nRiot API returned 403: the key was rejected (expired or invalid).\n"
                    "Development keys last 24 hours. Regenerate it at developer.riotgames.com\n"
                    "and rerun the same command - progress is saved."
                )
            if r.status_code == 429:
                wait = int(r.headers.get("Retry-After", 10))
                self._log(f"  429 rate limited ({r.headers.get('X-Rate-Limit-Type', '?')}), "
                          f"sleeping {wait}s")
                time.sleep(wait)
                continue
            if r.status_code >= 500:
                self._log(f"  server error {r.status_code}, retrying in {backoff}s")
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
                continue
            self._log(f"  unexpected status {r.status_code} for {path}: {r.text[:200]}")
            return None
        self._log(f"  giving up on {path} after repeated failures")
        return None

    def _log(self, msg):
        if self.verbose:
            print(msg, flush=True)


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS players (
    puuid           TEXT PRIMARY KEY,
    platform        TEXT NOT NULL,
    source          TEXT NOT NULL,     -- 'seed' or 'lobby'
    seed_tier       TEXT,              -- Set 19 ladder tier when seeded (seeds only; NOT a Set 18 rank)
    found_in_match  TEXT,              -- lobby players: match where they were picked up
    depth           INTEGER NOT NULL,  -- 0 = seed, 1 = lobby-mate of a seed, ...
    added_at        TEXT NOT NULL,
    ids_fetched_at  TEXT,              -- NULL until their Set 18 match ids are collected
    n_match_ids     INTEGER,           -- ALL match ids found in the window (any queue/set)
    riot_id         TEXT               -- "Name#Tag" from their most recent downloaded match
);

CREATE TABLE IF NOT EXISTS player_matches (
    puuid    TEXT NOT NULL,
    match_id TEXT NOT NULL,            -- matches SELECTED for download for this player
    PRIMARY KEY (puuid, match_id)
);

CREATE TABLE IF NOT EXISTS player_weeks (
    puuid       TEXT NOT NULL,
    week_index  INTEGER NOT NULL,      -- 0 = first week of the window
    week_start  TEXT NOT NULL,         -- Pacific date the week starts
    n_games     INTEGER NOT NULL,      -- ALL TFT matches that week (any queue/set), from the id list
    n_selected  INTEGER NOT NULL,      -- how many of them were picked for download
    PRIMARY KEY (puuid, week_index)
);

CREATE TABLE IF NOT EXISTS match_ids (
    match_id    TEXT PRIMARY KEY,
    downloaded  INTEGER NOT NULL DEFAULT 0   -- 0 = todo, 1 = saved, -1 = not found
);

CREATE TABLE IF NOT EXISTS matches (
    match_id          TEXT PRIMARY KEY,
    game_datetime     INTEGER,         -- unix ms
    game_length       REAL,            -- seconds
    game_version      TEXT,
    patch             TEXT,            -- e.g. "18.4", parsed from game_version
    queue_id          INTEGER,
    tft_game_type     TEXT,
    tft_set_number    INTEGER,
    tft_set_core_name TEXT,
    is_ranked         INTEGER,
    in_scope          INTEGER          -- ranked AND set 18 AND inside the date window
);

CREATE TABLE IF NOT EXISTS participants (
    match_id        TEXT NOT NULL,
    puuid           TEXT NOT NULL,
    placement       INTEGER,
    level           INTEGER,
    last_round      INTEGER,
    gold_left       INTEGER,
    players_eliminated INTEGER,
    total_damage_to_players INTEGER,
    time_eliminated REAL,
    win             INTEGER,
    riot_name       TEXT,            -- Riot ID game name at the time of this match
    riot_tag        TEXT,            -- Riot ID tagline
    PRIMARY KEY (match_id, puuid)
);

CREATE TABLE IF NOT EXISTS units (
    match_id     TEXT NOT NULL,
    puuid        TEXT NOT NULL,
    slot         INTEGER NOT NULL,
    character_id TEXT,
    star_level   INTEGER,            -- API field "tier"
    rarity       INTEGER,
    item_count   INTEGER,
    item_names   TEXT,               -- JSON list
    PRIMARY KEY (match_id, puuid, slot)
);

CREATE TABLE IF NOT EXISTS traits (
    match_id     TEXT NOT NULL,
    puuid        TEXT NOT NULL,
    name         TEXT NOT NULL,
    num_units    INTEGER,
    style        INTEGER,            -- 0 none, 1 bronze, 2 silver, 3 gold, 4 chromatic
    tier_current INTEGER,
    tier_total   INTEGER,
    PRIMARY KEY (match_id, puuid, name)
);

CREATE TABLE IF NOT EXISTS raw_matches (
    match_id TEXT PRIMARY KEY,
    json     TEXT NOT NULL
);

-- Set 18 ranks from tactics.tools (filled by the `ranks` step)
CREATE TABLE IF NOT EXISTS tt_raw (
    puuid      TEXT PRIMARY KEY,
    riot_id    TEXT,
    http_status INTEGER,           -- 200 found, 404 not found (e.g. renamed)
    fetched_at TEXT,
    json       TEXT
);

CREATE TABLE IF NOT EXISTS set18_final_rank (
    puuid       TEXT PRIMARY KEY,
    tier        TEXT,              -- IRON ... CHALLENGER (NULL = played but unranked/unknown)
    division    TEXT,              -- I-IV (apex tiers are always I)
    lp          INTEGER,
    games       INTEGER,           -- ranked games tactics.tools counted for the set
    rank_time   INTEGER,           -- unix seconds of the final rank record
    rank_score  INTEGER            -- one number for the ladder: Iron IV 0 LP = 0, each division = 100
);

CREATE TABLE IF NOT EXISTS set18_rank_history (
    puuid       TEXT NOT NULL,
    ts          INTEGER NOT NULL,  -- unix seconds
    tier        TEXT,
    division    TEXT,
    lp          INTEGER,
    games       INTEGER,           -- ranked games played so far that set
    rank_score  INTEGER,
    PRIMARY KEY (puuid, ts)
);

CREATE INDEX IF NOT EXISTS ix_participants_puuid ON participants(puuid);
CREATE INDEX IF NOT EXISTS ix_matches_scope ON matches(in_scope, game_datetime);
CREATE INDEX IF NOT EXISTS ix_match_ids_todo ON match_ids(downloaded);
CREATE INDEX IF NOT EXISTS ix_player_matches_match ON player_matches(match_id);
"""


def connect(path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    # Add columns introduced in later versions of this script to older databases
    for table, col in [("players", "riot_id"), ("participants", "riot_name"),
                       ("participants", "riot_tag")]:
        cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT")
    con.commit()
    return con


def upgrade_sampling(con):
    """Players finished by the older 'most recent matches' version have no weekly data;
    queue them again so every player is sampled the same way. Downloads are reused."""
    n = con.execute("""UPDATE players SET ids_fetched_at = NULL
                       WHERE ids_fetched_at IS NOT NULL
                         AND puuid NOT IN (SELECT DISTINCT puuid FROM player_weeks)""").rowcount
    con.commit()
    if n:
        print(f"Re-queued {n} players to use weekly sampling (already-downloaded matches are reused)")


def refresh_riot_ids(con):
    """Set players.riot_id to the Name#Tag from each player's most recent downloaded match."""
    con.execute("""
        UPDATE players SET riot_id = (
            SELECT pa.riot_name || '#' || pa.riot_tag
            FROM participants pa JOIN matches m ON m.match_id = pa.match_id
            WHERE pa.puuid = players.puuid AND pa.riot_name IS NOT NULL AND pa.riot_name <> ''
            ORDER BY m.game_datetime DESC LIMIT 1)""")
    con.commit()


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def window_bounds(start_date, end_date):
    """Pacific-time dates -> (start_sec, end_sec) unix seconds; end is inclusive of the whole day."""
    s = datetime.fromisoformat(start_date).replace(tzinfo=PACIFIC)
    e = datetime.fromisoformat(end_date).replace(hour=23, minute=59, second=59, tzinfo=PACIFIC)
    return int(s.timestamp()), int(e.timestamp())


def lock_window(con, start_date, end_date):
    """Remember the window in the DB so a resumed run can't silently use a wider one.
    Narrowing the window is allowed: in_scope is recomputed for every saved match."""
    saved = dict(con.execute("SELECT key, value FROM meta").fetchall())
    if "start_date" in saved and (saved["start_date"], saved["end_date"]) != (start_date, end_date):
        if start_date < saved["start_date"] or end_date > saved["end_date"]:
            sys.exit(f"This database was built for {saved['start_date']} -> {saved['end_date']}. "
                     f"You can narrow that window, but not widen it (use a new --db file).")
        print(f"Narrowing window from {saved['start_date']} -> {saved['end_date']} "
              f"to {start_date} -> {end_date}")
    s, e = window_bounds(start_date, end_date)
    con.execute("UPDATE matches SET in_scope = (is_ranked = 1 AND tft_set_number = ? "
                "AND game_datetime BETWEEN ? AND ?)", (SET_NUMBER, s * 1000, e * 1000))
    con.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)",
                    [("start_date", start_date), ("end_date", end_date),
                     ("set_number", str(SET_NUMBER))])
    con.commit()


# --------------------------------------------------------------------------
# Step 1: seed players from today's ladder
# --------------------------------------------------------------------------

def seed_players(client, con, platform, seeds_per_tier, max_pages, rng):
    added_total = 0

    def add(entries, tier, quota):
        nonlocal added_total
        entries = [e for e in entries if e.get("puuid")]
        rng.shuffle(entries)
        added = 0
        for e in entries:
            if added >= quota:
                break
            cur = con.execute(
                "INSERT OR IGNORE INTO players (puuid, platform, source, seed_tier, depth, added_at) "
                "VALUES (?,?,?,?,0,?)", (e["puuid"], platform, "seed", tier, now_iso()))
            added += cur.rowcount
        con.commit()
        added_total += added
        return added

    def have(tier):
        return con.execute("SELECT COUNT(*) FROM players WHERE platform=? AND seed_tier=?",
                           (platform, tier)).fetchone()[0]

    for tier in APEX_TIERS:
        need = seeds_per_tier - have(tier.upper())
        if need <= 0:
            continue
        data = client.get(platform, f"/tft/league/v1/{tier}", {"queue": "RANKED_TFT"})
        entries = (data or {}).get("entries", [])
        print(f"{tier.upper():12s} +{add(entries, tier.upper(), need)} seeds (ladder has {len(entries)})")

    for tier in DIVISION_TIERS:
        need = seeds_per_tier - have(tier)
        if need <= 0:
            continue
        pool = []
        for div in DIVISIONS:  # pool across divisions, then sample at random
            for page in range(1, max_pages + 1):
                data = client.get(platform, f"/tft/league/v1/entries/{tier}/{div}",
                                  {"queue": "RANKED_TFT", "page": page})
                if not data:
                    break
                pool.extend(data)
                if len(pool) >= need * 10:
                    break
            if len(pool) >= need * 10:
                break
        print(f"{tier:12s} +{add(pool, tier, need)} seeds (pool {len(pool)})")

    print(f"Seeds added this run: {added_total}")


# --------------------------------------------------------------------------
# Step 2-3: collect match ids, download matches, snowball through lobbies
# --------------------------------------------------------------------------

def week_bins(start_sec, end_sec):
    """Split the window into consecutive 7-day bins: [(index, start_sec, end_sec, label)]."""
    # Step by calendar weeks in Pacific time so the daylight-saving change in November
    # doesn't shift the boundaries.
    first = datetime.fromtimestamp(start_sec, PACIFIC)
    bins, i = [], 0
    while True:
        ws = datetime.combine(first.date() + timedelta(days=7 * i), datetime.min.time(), PACIFIC)
        s = int(ws.timestamp())
        if s > end_sec:
            break
        we = datetime.combine(first.date() + timedelta(days=7 * (i + 1)), datetime.min.time(), PACIFIC)
        bins.append((i, s, min(int(we.timestamp()) - 1, end_sec), ws.strftime("%Y-%m-%d")))
        i += 1
    return bins


def fetch_ids_between(client, region, puuid, start_sec, end_sec, page_size, cap=2000):
    """All of a player's match ids between two times (newest first)."""
    ids, start = [], 0
    while len(ids) < cap:
        batch = client.get(region, f"/tft/match/v1/matches/by-puuid/{puuid}/ids",
                           {"start": start, "count": page_size,
                            "startTime": start_sec, "endTime": end_sec})
        if batch is None and page_size > 20 and start == 0:
            page_size = 20  # fall back to the documented default page size
            continue
        if not batch:
            break
        ids.extend(batch)
        if len(batch) < page_size:
            break
        start += page_size
    return ids


def allocate(week_counts, budget):
    """Split `budget` downloads evenly across active weeks. Weeks with fewer games than
    their share give the leftover to busier weeks. Returns {week_index: n_to_take}."""
    take = {w: 0 for w in week_counts}
    active = {w: n for w, n in week_counts.items() if n > 0}
    left = budget
    while left > 0 and active:
        share = max(1, left // len(active))
        for w in sorted(active):
            if left <= 0:
                break
            add = min(share, active[w] - take[w], left)
            take[w] += add
            left -= add
        active = {w: n for w, n in active.items() if take[w] < n}
    return take


def select_weekly(client, con, region, puuid, start_sec, end_sec, page_size, budget, rng):
    """Fetch the player's match ids week by week, then pick an even spread across the weeks
    they played (plus their most recent match, so last-active date is known)."""
    weeks = week_bins(start_sec, end_sec)
    by_week = {}
    for idx, ws, we, label in weeks:
        by_week[idx] = fetch_ids_between(client, region, puuid, ws, we, page_size)
    take = allocate({w: len(ids) for w, ids in by_week.items()}, budget)

    already = {r[0] for r in con.execute("SELECT match_id FROM match_ids WHERE downloaded=1")}
    prng = random.Random(f"{rng.random()}-{puuid}")
    selected = []
    for idx, ws, we, label in weeks:
        ids = by_week[idx]
        # Prefer matches already downloaded (saves time), then random picks within the week
        have = [m for m in ids if m in already]
        rest = [m for m in ids if m not in already]
        prng.shuffle(have)
        prng.shuffle(rest)
        chosen = (have + rest)[:take[idx]]
        selected.extend(chosen)
        con.execute("INSERT OR REPLACE INTO player_weeks VALUES (?,?,?,?,?)",
                    (puuid, idx, label, len(ids), len(chosen)))
    # Always include the most recent match in the window (lists are newest-first)
    newest = next((by_week[i][0] for i in sorted(by_week, reverse=True) if by_week[i]), None)
    if newest and newest not in selected:
        selected.append(newest)
    total = sum(len(v) for v in by_week.values())
    return selected, total


def parse_patch(version):
    # "Version 18.4.712.1234 (Oct 07 2026/...) [PUBLIC]" -> "18.4"
    try:
        nums = version.split("Version ")[1].split(" ")[0].split(".")
        return f"{nums[0]}.{nums[1]}"
    except Exception:
        return None


def save_match(con, match_id, data, start_sec, end_sec):
    info = data.get("info", {})
    queue_id = info.get("queue_id", info.get("queueId"))
    dt = info.get("game_datetime") or 0
    is_ranked = int(queue_id == RANKED_QUEUE_ID)
    in_scope = int(is_ranked and info.get("tft_set_number") == SET_NUMBER
                   and start_sec * 1000 <= dt <= end_sec * 1000)
    con.execute("INSERT OR REPLACE INTO raw_matches VALUES (?,?)", (match_id, json.dumps(data)))
    con.execute(
        "INSERT OR REPLACE INTO matches VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (match_id, dt, info.get("game_length"), info.get("game_version"),
         parse_patch(info.get("game_version", "")), queue_id, info.get("tft_game_type"),
         info.get("tft_set_number"), info.get("tft_set_core_name"), is_ranked, in_scope))
    for i, p in enumerate(info.get("participants", []), 1):
        puuid = p.get("puuid")
        if not puuid or puuid == "BOT":     # bots share the id "BOT"; keep each one as its own row
            puuid = f"BOT_{i}"
        con.execute(
            "INSERT OR REPLACE INTO participants VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (match_id, puuid, p.get("placement"), p.get("level"), p.get("last_round"),
             p.get("gold_left"), p.get("players_eliminated"), p.get("total_damage_to_players"),
             p.get("time_eliminated"), int(bool(p.get("win"))),
             p.get("riotIdGameName"), p.get("riotIdTagline")))
        for slot, u in enumerate(p.get("units", [])):
            items = u.get("itemNames") or []
            con.execute("INSERT OR REPLACE INTO units VALUES (?,?,?,?,?,?,?,?)",
                        (match_id, puuid, slot, u.get("character_id"), u.get("tier"),
                         u.get("rarity"), len(items), json.dumps(items)))
        for t in p.get("traits", []):
            con.execute("INSERT OR REPLACE INTO traits VALUES (?,?,?,?,?,?,?)",
                        (match_id, puuid, t.get("name"), t.get("num_units"), t.get("style"),
                         t.get("tier_current"), t.get("tier_total")))
    return in_scope


def snowball_from(con, puuid, platform, depth, panel_size, lobby_per_player, rng):
    """Add a few random lobby-mates from this player's in-scope matches to the panel."""
    room = panel_size - con.execute("SELECT COUNT(*) FROM players").fetchone()[0]
    if room <= 0:
        return 0
    candidates = con.execute(
        """SELECT DISTINCT pa.puuid, pa.match_id
           FROM player_matches pm
           JOIN matches m       ON m.match_id = pm.match_id AND m.in_scope = 1
           JOIN participants pa ON pa.match_id = pm.match_id
           WHERE pm.puuid = ? AND pa.puuid <> ?
             AND NOT (pa.puuid = 'BOT' OR pa.puuid GLOB 'BOT_[0-9]')
             AND pa.puuid NOT IN (SELECT puuid FROM players)""",
        (puuid, puuid)).fetchall()
    rng.shuffle(candidates)
    added, seen = 0, set()
    for cand, match_id in candidates:
        if added >= min(lobby_per_player, room):
            break
        if cand in seen:
            continue
        seen.add(cand)
        con.execute(
            "INSERT OR IGNORE INTO players (puuid, platform, source, found_in_match, depth, added_at) "
            "VALUES (?,?,?,?,?,?)", (cand, platform, "lobby", match_id, depth + 1, now_iso()))
        added += 1
    return added


def collect(client, con, platform, start_sec, end_sec, panel_size, lobby_per_player,
            max_matches_per_player, page_size, rng):
    region = PLATFORM_TO_REGION[platform]
    t0 = time.monotonic()
    while True:
        # Breadth-first: finish shallower players (seeds) before their lobby-mates.
        row = con.execute(
            "SELECT puuid, depth FROM players WHERE platform=? AND ids_fetched_at IS NULL "
            "ORDER BY depth, rowid LIMIT 1", (platform,)).fetchone()
        if row is None:
            # Everyone is finished. If --panel-size was raised since the last run,
            # top up with lobby-mates of already-finished players, then keep going.
            added = 0
            for p, d in con.execute(
                    "SELECT puuid, depth FROM players WHERE platform=? ORDER BY depth, rowid",
                    (platform,)).fetchall():
                added += snowball_from(con, p, platform, d, panel_size, lobby_per_player, rng)
                if con.execute("SELECT COUNT(*) FROM players").fetchone()[0] >= panel_size:
                    break
            con.commit()
            if added == 0:
                break
            print(f"Panel topped up with {added} lobby-mates")
            continue
        puuid, depth = row

        con.execute("DELETE FROM player_matches WHERE puuid=?", (puuid,))
        con.execute("DELETE FROM player_weeks WHERE puuid=?", (puuid,))
        ids, total_in_window = select_weekly(client, con, region, puuid, start_sec, end_sec,
                                             page_size, max_matches_per_player, rng)
        con.executemany("INSERT OR IGNORE INTO match_ids (match_id) VALUES (?)", [(m,) for m in ids])
        con.executemany("INSERT OR IGNORE INTO player_matches VALUES (?,?)", [(puuid, m) for m in ids])
        con.commit()

        todo = [r[0] for r in con.execute(
            "SELECT mi.match_id FROM player_matches pm JOIN match_ids mi USING (match_id) "
            "WHERE pm.puuid=? AND mi.downloaded=0", (puuid,))]
        in_scope = 0
        for match_id in todo:
            data = client.get(region, f"/tft/match/v1/matches/{match_id}")
            if data is None:
                con.execute("UPDATE match_ids SET downloaded=-1 WHERE match_id=?", (match_id,))
            else:
                in_scope += save_match(con, match_id, data, start_sec, end_sec)
                con.execute("UPDATE match_ids SET downloaded=1 WHERE match_id=?", (match_id,))
            con.commit()  # every match is saved immediately; Ctrl+C never loses work

        new = snowball_from(con, puuid, platform, depth, panel_size, lobby_per_player, rng)
        # Mark the player done only after downloads + snowball, so a restart redoes this player cleanly
        con.execute("UPDATE players SET ids_fetched_at=?, n_match_ids=? WHERE puuid=?",
                    (now_iso(), total_in_window, puuid))
        con.commit()

        done, total = con.execute(
            "SELECT SUM(ids_fetched_at IS NOT NULL), COUNT(*) FROM players WHERE platform=?",
            (platform,)).fetchone()
        mins = (time.monotonic() - t0) / 60
        print(f"[{done}/{total} players | {mins:5.1f} min | {client.calls} calls] "
              f"depth {depth}: {total_in_window} games in window, {len(ids)} picked, "
              f"{len(todo)} new downloads, "
              f"{in_scope} new Set {SET_NUMBER} ranked, +{new} lobby-mates", flush=True)
    refresh_riot_ids(con)


# --------------------------------------------------------------------------
# Status
# --------------------------------------------------------------------------

def status(con):
    q = lambda sql: con.execute(sql).fetchone()[0]
    meta = dict(con.execute("SELECT key, value FROM meta").fetchall())
    if meta:
        print(f"Window: {meta.get('start_date')} -> {meta.get('end_date')} (Pacific), set {meta.get('set_number')}")
    n_seed = q("SELECT COUNT(*) FROM players WHERE source='seed'")
    n_lobby = q("SELECT COUNT(*) FROM players WHERE source='lobby'")
    print(f"Panel players:           {n_seed + n_lobby}  (seeds {n_seed}, lobby {n_lobby})")
    print(f"  finished:              {q('SELECT COUNT(*) FROM players WHERE ids_fetched_at IS NOT NULL')}")
    print(f"Matches downloaded:      {q('SELECT COUNT(*) FROM match_ids WHERE downloaded=1')}")
    print(f"  in scope (analyze):    {q('SELECT COUNT(*) FROM matches WHERE in_scope=1')}")
    print("Panel players by number of in-scope games:")
    rows = con.execute("""
        SELECT CASE WHEN n = 0 THEN '0' WHEN n < 10 THEN '1-9' WHEN n < 30 THEN '10-29'
                    WHEN n < 60 THEN '30-59' ELSE '60+' END AS bucket, COUNT(*)
        FROM (SELECT p.puuid, COUNT(m.match_id) AS n
              FROM players p
              LEFT JOIN player_matches pm ON pm.puuid = p.puuid
              LEFT JOIN matches m ON m.match_id = pm.match_id AND m.in_scope = 1
              WHERE p.ids_fetched_at IS NOT NULL GROUP BY p.puuid)
        GROUP BY bucket ORDER BY MIN(n)""").fetchall()
    for b, n in rows:
        print(f"  {b:6s} {n}")
    print("Downloaded matches by set / queue (check that ranked Set 18 is queue "
          f"{RANKED_QUEUE_ID}):")
    for s, qid, ranked, n in con.execute(
            "SELECT tft_set_number, queue_id, is_ranked, COUNT(*) FROM matches GROUP BY 1,2,3 ORDER BY 4 DESC"):
        print(f"  set {s}  queue {qid}  {'ranked' if ranked else 'other '}: {n}")
    print("In-scope matches by patch:")
    for p, n in con.execute("SELECT patch, COUNT(*) FROM matches WHERE in_scope=1 GROUP BY 1 ORDER BY 1"):
        print(f"  {p}: {n}")


# --------------------------------------------------------------------------
# Set 18 final rank + rank history from tactics.tools
# --------------------------------------------------------------------------

TIER_ORDER = ["IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM", "EMERALD", "DIAMOND"]
APEX = {"MASTER", "GRANDMASTER", "CHALLENGER"}
DIV_VALUE = {"IV": 0, "III": 1, "II": 2, "I": 3}
TT_SET_CODE = SET_NUMBER * 10          # tactics.tools calls Set 18 "180"
TT_DELAY = 1.5                         # seconds between requests (be polite)


def rank_score(tier_div, lp):
    """'PLATINUM II', 0 -> 1800. Iron IV 0 LP = 0; each division is 100; Master+ = 2800 + LP."""
    if not tier_div:
        return None
    parts = tier_div.split()
    tier = parts[0].upper()
    lp = lp or 0
    if tier in APEX:
        return 2800 + lp
    if tier not in TIER_ORDER:
        return None
    div = parts[1] if len(parts) > 1 else "IV"
    return TIER_ORDER.index(tier) * 400 + DIV_VALUE.get(div, 0) * 100 + lp


def split_rank(tier_div):
    if not tier_div:
        return None, None
    parts = tier_div.split()
    return parts[0].upper(), (parts[1] if len(parts) > 1 else "I")


def parse_tt(con, puuid, data):
    sets = (data.get("playerInfo") or {}).get("setsRanks") or []
    s18 = next((x for x in sets if x.get("set") == TT_SET_CODE), None)
    ranked = (s18 or {}).get("ranked")
    if ranked and len(ranked) >= 4:
        ts, tier_div, lp, games = ranked[:4]
        tier, div = split_rank(tier_div)
        con.execute("INSERT OR REPLACE INTO set18_final_rank VALUES (?,?,?,?,?,?,?)",
                    (puuid, tier, div, lp, games, ts, rank_score(tier_div, lp)))
    else:
        con.execute("INSERT OR REPLACE INTO set18_final_rank VALUES (?,?,?,?,?,?,?)",
                    (puuid, None, None, None, None, None, None))
    con.execute("DELETE FROM set18_rank_history WHERE puuid=?", (puuid,))
    for row in data.get("rankHistory") or []:
        if len(row) < 4:
            continue
        ts, tier_div, lp, games = row[:4]
        tier, div = split_rank(tier_div)
        con.execute("INSERT OR REPLACE INTO set18_rank_history VALUES (?,?,?,?,?,?,?)",
                    (puuid, ts, tier, div, lp, games, rank_score(tier_div, lp)))


def collect_tt_ranks(con, platform, session=None, delay=TT_DELAY, refetch=False):
    refresh_riot_ids(con)
    sess = session or requests.Session()
    sess.headers.update({"User-Agent": "tft-set18-portfolio-project (personal, non-commercial)"})
    done_sql = "" if refetch else "AND p.puuid NOT IN (SELECT puuid FROM tt_raw WHERE http_status IN (200, 404))"
    todo = con.execute(f"""SELECT p.puuid, p.riot_id FROM players p
                           WHERE p.platform=? AND p.riot_id IS NOT NULL {done_sql}
                           ORDER BY p.rowid""", (platform,)).fetchall()
    print(f"tactics.tools: {len(todo)} players to look up (~{len(todo) * delay / 60:.0f} min)")
    found = missing = 0
    for i, (puuid, riot_id) in enumerate(todo, 1):
        name, tag = riot_id.rsplit("#", 1)
        url = (f"https://ap.tft.tools/player/stats2/{platform}/{quote(name, safe='')}/"
               f"{quote(tag, safe='')}/{TT_SET_CODE}/0")
        status, data, backoff = None, None, 5
        for _ in range(5):
            time.sleep(delay)
            try:
                r = sess.get(url, timeout=20)
            except requests.RequestException:
                time.sleep(backoff); backoff *= 2
                continue
            status = r.status_code
            if status == 200:
                data = r.json()
                break
            if status == 404:
                break
            if status == 429 or status >= 500:
                wait = int(r.headers.get("Retry-After", backoff))
                print(f"  {status} from tactics.tools, waiting {wait}s")
                time.sleep(wait); backoff *= 2
                continue
            break
        if status not in (200, 404):
            print(f"  skipped {riot_id} (status {status}); rerun later to retry")
            continue
        con.execute("INSERT OR REPLACE INTO tt_raw VALUES (?,?,?,?,?)",
                    (puuid, riot_id, status, now_iso(), json.dumps(data) if data else None))
        if data:
            parse_tt(con, puuid, data)
            found += 1
        else:
            missing += 1
        con.commit()
        if i % 25 == 0 or i == len(todo):
            print(f"  {i}/{len(todo)}  found {found}, not found {missing}", flush=True)
    n_ranked = con.execute("SELECT COUNT(*) FROM set18_final_rank WHERE tier IS NOT NULL").fetchone()[0]
    print(f"Players with a final Set {SET_NUMBER} rank: {n_ranked}")


# --------------------------------------------------------------------------
# Export panel (Riot IDs + tactics.tools links)
# --------------------------------------------------------------------------

def export_players(con, out_path):
    refresh_riot_ids(con)
    rows = con.execute("""
        SELECT p.puuid, p.platform, p.riot_id, p.source, p.depth, p.seed_tier,
               (SELECT COUNT(*) FROM player_matches pm JOIN matches m ON m.match_id = pm.match_id
                 WHERE pm.puuid = p.puuid AND m.in_scope = 1) AS set18_ranked_games,
               p.n_match_ids,
               (SELECT COUNT(*) FROM player_weeks w WHERE w.puuid = p.puuid AND w.n_games > 0),
               (SELECT MAX(w.week_start) FROM player_weeks w WHERE w.puuid = p.puuid AND w.n_games > 0),
               fr.tier, fr.division, fr.lp, fr.games, fr.rank_score
        FROM players p LEFT JOIN set18_final_rank fr ON fr.puuid = p.puuid
        ORDER BY p.depth, p.rowid""").fetchall()
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["puuid", "platform", "riot_id", "source", "depth", "seed_tier_set19",
                    "set18_ranked_games_downloaded", "all_games_in_window", "active_weeks",
                    "last_active_week", "set18_final_tier", "set18_final_division",
                    "set18_final_lp", "set18_ranked_games_tt", "set18_rank_score", "tactics_tools_url"])
        for (puuid, platform, riot_id, source, depth, seed_tier, n,
             total, active_weeks, last_week, f_tier, f_div, f_lp, f_games, f_score) in rows:
            url = ""
            if riot_id and "#" in riot_id:
                name, tag = riot_id.rsplit("#", 1)
                url = (f"https://tactics.tools/player/{PLATFORM_TO_TACTICS.get(platform, platform)}/"
                       f"{quote(name)}/{quote(tag)}")
            w.writerow([puuid, platform, riot_id or "", source, depth, seed_tier or "", n,
                        total if total is not None else "", active_weeks, last_week or "",
                        f_tier or "", f_div or "", "" if f_lp is None else f_lp,
                        "" if f_games is None else f_games, "" if f_score is None else f_score, url])
    print(f"Wrote {len(rows)} players to {out_path}")


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="Collect TFT Set 18 ranked data into SQLite.")
    ap.add_argument("step", choices=["seed", "collect", "all", "status", "export", "ranks"])
    ap.add_argument("--db", default="data/tft_set18.db", help="SQLite file (default data/tft_set18.db)")
    ap.add_argument("--platform", default="na1", choices=sorted(PLATFORM_TO_REGION))
    ap.add_argument("--start-date", default=DEFAULT_START, help="Pacific date, inclusive")
    ap.add_argument("--end-date", default=DEFAULT_END, help="Pacific date, inclusive")
    ap.add_argument("--seeds-per-tier", type=int, default=10,
                    help="seed players per tier, Iron..Challenger (default 10)")
    ap.add_argument("--max-pages", type=int, default=2, help="league pages to read per division")
    ap.add_argument("--panel-size", type=int, default=300,
                    help="stop adding lobby-mates once the panel has this many players")
    ap.add_argument("--lobby-per-player", type=int, default=3,
                    help="lobby-mates to add from each player's matches (default 3)")
    ap.add_argument("--max-matches-per-player", type=int, default=100,
                    help="matches to download per player, spread evenly across the weeks they played")
    ap.add_argument("--page-size", type=int, default=100, help="match ids per request")
    ap.add_argument("--seed", type=int, default=42, help="random seed (reproducible sample)")
    ap.add_argument("--out", default="data/players.csv", help="CSV path for the export step")
    args = ap.parse_args()

    con = connect(args.db)
    if args.step == "status":
        status(con)
        return
    if args.step == "export":
        export_players(con, args.out)
        return
    if args.step == "ranks":   # tactics.tools - no Riot key needed
        try:
            collect_tt_ranks(con, args.platform)
        except KeyboardInterrupt:
            print("\nStopped. Rerun `ranks` to continue.")
        export_players(con, args.out)
        return

    key = os.environ.get("RIOT_API_KEY")
    if not key:
        # Typed key is hidden on screen and never saved to disk
        key = getpass.getpass("Paste your Riot API key (input is hidden), then press Enter: ")
    key = key.strip().strip('"').strip("'").strip()
    if not key:
        sys.exit("No API key given.")
    if not key.startswith("RGAPI-") or " " in key or len(key) < 30:
        sys.exit(
            f"That doesn't look like a Riot API key (got {len(key)} characters, "
            f"starting with '{key[:6]}').\n"
            "Keys look like RGAPI-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx.\n"
            "Copy only the key using the copy button on developer.riotgames.com, then try again."
        )
    print(f"Using key RGAPI-...{key[-4:]}")

    lock_window(con, args.start_date, args.end_date)
    start_sec, end_sec = window_bounds(args.start_date, args.end_date)
    rng = random.Random(args.seed)
    client = RiotClient(key)

    try:
        if args.step in ("seed", "all"):
            seed_players(client, con, args.platform, args.seeds_per_tier, args.max_pages, rng)
        if args.step in ("collect", "all"):
            upgrade_sampling(con)
            collect(client, con, args.platform, start_sec, end_sec, args.panel_size,
                    args.lobby_per_player, args.max_matches_per_player, args.page_size, rng)
            print("\nDone. Run `python src/tft_collect.py status` for a summary.")
    except KeyboardInterrupt:
        con.commit()
        print("\nStopped. Progress is saved - rerun the same command to continue.")
    finally:
        print(f"API calls this run: {client.calls}")
        con.close()


if __name__ == "__main__":
    main()
