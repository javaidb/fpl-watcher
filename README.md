# fpl-watcher

The Raspberry Pi's **Fantasy Premier League** watcher, next to edgar-watcher and dashpi-ops.
Before each gameweek it compiles my team, its fixtures and difficulty, and my leagues into one
snapshot, then suggests transfers, a lineup and a captain, and queues a phone summary that
dashpi-ops sends through ntfy.

**Phase 1:** the query side: the snapshot. **Phase 2:** suggestions: transfers (or roll),
lineup, captain and rival notes. **Phase 3:** running on the Pi: an hourly timer that acts near each
deadline, phone-sized messages, and an outbox for dashpi-ops (see *On the Pi*).

**Public repo, no personal data in it.** The team id, leagues and rivals live in `me.yaml`, which is
gitignored (see *Personal file*).

## What a snapshot holds

`data/snapshots/gwNN.json`, NN = the gameweek being prepared for:

| | |
|---|---|
| `manager` | team, overall rank and points, last GW points/rank/hit, bank, squad value, **free transfers (estimate)**, chips used and still available in the current chip window |
| `squad` | the 15 players: position, price, status/chance/news, form, FPL's expected points (`ep_next`), xG/xA, ownership, starting/bench, captain, and each GW's fixtures over the horizon (opponent, H/A, FDR) with the average FDR, blanks and doubles |
| `flags` | facts for the suggestion step: unavailable/doubtful players, blanks and doubles next GW, starting-XI and bench expected points, players per club |
| `teams_fdr` | every club's run of fixtures over the horizon, easiest first |
| `leagues` | per league: my rank and movement, points behind the leader, gaps to the teams just above and below, the top N |
| `rivals` | each rival's points gap, captain, and the players only they / only I have |

### Limits of the public API

Only endpoints anyone can read are used, no login. So:

- The squad is the one **picked at the last deadline**: transfers made since then don't show. After a
  Free Hit week the squad before it is used, since that's the one that comes back.
- **Free transfers are estimated** from the transfer history (+1 a week, at most 5 banked, kept over a
  Wildcard or Free Hit). One-off top-ups FPL gives everyone aren't known to it.
- Selling prices aren't public: the suggestions work them out from your transfer history (see
  *Suggestions*); the squad list shows current prices.

## Team form and match odds

`teams.py` builds a small team model from free FPL data, match by match:

- **Matches**: every played fixture's score (`fixtures/`), and each team's xG and xG against, summed
  from its players' stats in `event/{gw}/live/` (one request per gameweek; finished gameweeks are
  cached for good in `data/cache/live/`). In a double gameweek FPL gives one xG per player for the
  week, so it is split across the two matches by goals scored, and those rows are marked
  `xg_estimated`.
- **Form**: per team, the last 5 and 10 matches (results, points per game, goals and xG for and
  against), home and away, and a rising/falling marker (last 5 vs the season).
- **Ratings**: attack and defence strength, 1.0 = league average, from 60% xG and 40% goals per match,
  adjusted for the opponents faced, with recent matches counting more (half-life 6 matches), and
  steadied toward average early in the season.
- **Odds**: for any fixture, each side's expected goals (attack × opposing defence × league average,
  with the home edge measured this season), then the chance of a win, draw or loss and of a clean
  sheet. Scores are treated as independent Poisson, which slightly underrates draws.

The snapshot gets `teams` (form and ratings) and every fixture gets `win`, `draw`, `loss`, `cs`,
`xg_for` and `xg_against`. The summary shows fixtures as `MUN(H)70/34` (win % / clean-sheet %),
the best runs to attack and to defend, and a team form table.

## Suggestions

Added to the snapshot as `suggestions` and shown at the top of the summary
(`--no-suggest` skips them). All the knobs are under `suggest:` in `config.yaml`.

**Projected points** (`projection.py`), per player per gameweek over the horizon:

- Points per appearance: a blend of form (30%), points per game (20%) and underlying numbers
  (60%): appearance, xG and xA by position, clean-sheet chance from xG conceded, keeper saves,
  bonus per start. Form and points per game are pulled toward the position average as if 8 more
  matches had been played at it, so a hot first few weeks don't dominate.
- Each fixture adds or takes away points the way FPL scores them, against an average fixture:
  the player's goal-and-assist rate scaled by his team's expected goals, clean-sheet points times
  the change in clean-sheet chance, and the goals-conceded penalty for keepers and defenders
  (`fixture_model: ratings`). `fixture_model: fdr` uses FPL's difficulty instead (FDR 1 ×1.25 …
  5 ×0.75, home ×1.05 / away ×0.95).
- Multiplied by the share of the team's matches the player started and by the chance of playing
  (rising 25 points a GW after the next). A blank scores 0 and a double counts twice.
- Next GW is blended 20% with FPL's own `ep_next`.

The weights, shrinkage and team-model settings were tuned with the backtest: fitted on GW2–10 and
checked on GW11–15, which the search never saw. There, against the old settings, the captain picked
from your squads scored 28 vs 20 points (fdr) and 17 vs 11 (ratings), and the XI 240 vs 223 and
235 vs 221. On those held-out weeks FPL's difficulty ranked players better than the team model
(top 20 projected scored 4.64 vs 3.99 a week), but the backtest uses today's FDR values, which FPL
revises as the season goes, so FDR there has partly seen the results it is predicting.

**Lineup** (`lineup.py`): the best legal XI each GW (1 GK, 3–5 DEF, 2–5 MID, 1–3 FWD). The captain is
the top projection and the vice the second. Bench: spare keeper, then outfielders best first.

**Transfers** (`transfers.py`): a squad's worth is its best XI's points over the horizon (GW i counts
0.85^i). Moves are searched among the top 15 per position, within budget (real **selling prices**:
your purchase price from the transfer history, keeping half of any rise) and 3 per club. 1 and 2
transfers are searched exhaustively, 3 greedily. The option chosen maximises

    gain − 4 × transfers beyond your free ones + 1.5 × free transfers carried to next week

so it rolls when the gain is small, uses transfers that would otherwise be wasted at 5, and takes a
−4 only when it clearly pays.

**Rival notes**: for each player suggested in, and for the captain, which of your rivals own them
and which don't. Nothing is filtered by it.

**Elite managers** (`elites.py`, `elites:` in `config.yaml`): a second opinion from well-known
managers' public squads. The list is in `config.example.yaml` (public team ids). For each one it
reads the squad going into the deadline (the one before a Free Hit), the captain they actually chose
at the last deadline, and their transfers (3–4 requests each, about 30 s for 10). Then:

- **Checks your plan**: how many of them own and captain your captain, each player you'd buy and
  sell, and your squad after the transfers; the players you own that they've been selling; the ones
  only you have.
- **Shows what they're doing**: net buys and sales over the last 3 gameweeks (`recent_gws`; a player
  bought and sold again cancels, Free Hit weeks don't count).
- **Suggests their picks you don't have**: owned by 3+ of them (`min_owners`) or net-bought by 2+
  (`min_net_buys`), up to 6. Each gets the best single swap from your squad after the planned
  transfers, scored by your own projections over the horizon: `+0.9 (your model agrees)` or `-1.4`.
  It never changes the plan.

Their transfers for the coming deadline aren't public until it passes, so "buying" means the
weeks before. In the summary it is the *Elite managers* section; on the phone, one line in the
gameweek message (who owns your captain and buys) and an *elites* message of its own.

These are heuristics, not a model trained on outcomes: the summary shows the projections behind
every suggestion so you can judge them.

## Backtest

`fpl-watcher backtest [--from N] [--to N] [--no-transfers]` replays every past deadline of this
season using only the data that existed then, and scores the advice against what happened. It
saves `data/backtest/gwAA-gwBB.json` and prints a summary.

- **As of each deadline:** player numbers are rebuilt from the earlier gameweeks' `event/{gw}/live/`
  stats (points, minutes, starts, bonus, saves, xG, xA, xGC; form = points per team match over the
  last 4 GWs). Later matches are hidden from the team model, and prices come from each player's
  `element-summary/` history. Your squads come from your public picks.
- **Projection accuracy:** next-GW projections against actual points (mean error, bias, rank
  correlation, how the top 20 projected actually scored) for the team model (`ratings`), FPL
  difficulty (`fdr`) and two plain baselines (`ppg`, `form`), plus the bias by position for
  regular starters.
- **Captain and lineup:** our captain and XI from the squad you fielded, against yours, in actual
  points (no auto-subs or chips).
- **Transfers:** our advice from your real squad, bank and free transfers each week, against the
  transfers you made: the moved players' actual points over that GW and the next 2, minus hits.
  Each week starts again from your real squad, and rolling a transfer earns no credit, so this is
  the value of each week's advice on its own, not an alternative season.

Not known for past deadlines, so left out rather than guessed: injury news, chance of playing and
FPL's `ep_next`. FDR is today's, and players count for their current club. The first run looks up
the price history of about 200 players (a few minutes at 1 request a second); it is cached after.

## Files

| File | Holds | Committed |
|---|---|---|
| `config.yaml` | behaviour: paths, API rate and cache, horizon. Template `config.example.yaml` | no |
| `me.yaml` | personal: `entry_id`, `leagues`, `rivals`. Template `me.example.yaml` | **never** |
| `data/` | `state/` (`schedule.json`: what was done for which gameweek; `outbox.json`: the phone messages), `cache/` (bootstrap-static and fixtures for 30 min; under `seasons/2026-27/`: `live/` per gameweek, kept once final, and `picks/` and `players/` for the backtest; a new season's arrival removes the earlier seasons' folders, since gameweek numbers start again), `snapshots/` (earlier seasons' move into `snapshots/<season>/`), `backtest/` | no |
| `logs/` | `fpl-watcher.log`, rotated at 1 MB | no |

Lookup order: config: `-c`, `$FPL_WATCHER_CONFIG`, `/etc/fpl-watcher/config.yaml`, `./config.yaml`.
Profile: `--profile`, `$FPL_WATCHER_PROFILE`, `paths.profile` in the config,
`/etc/fpl-watcher/me.yaml`, `./me.yaml`.

### Personal file

```yaml
entry_id: 1234567        # the number in fantasy.premierleague.com/entry/<id>/event/<gw>
leagues:                 # optional; default: every private classic league you're in
  - id: 314
    label: Work league
rivals: [7654321]        # optional
```

## Use

```bash
pip install -e ".[dev]"
cp config.example.yaml config.yaml
cp me.example.yaml me.yaml          # then set entry_id
fpl-watcher compile                 # fetch, save data/snapshots/gwNN.json, print the summary
fpl-watcher compile --json          # print the snapshot instead
fpl-watcher compile --gw 20 --no-save --refresh
fpl-watcher show                    # the latest saved snapshot (or --gw N)
fpl-watcher -v compile              # with debug logging
fpl-watcher digest                  # the phone messages, from the snapshot if fresh (--refresh to compile)
fpl-watcher run                     # the timer's job (see On the Pi); --now 2026-12-18T12:00Z to try a time
fpl-watcher status                  # what was sent for which gameweek, and the outbox
python -m pytest -q
```

## On the Pi

### What runs when

`fpl-watcher.timer` runs `fpl-watcher run` every hour. FPL deadlines move (Friday evening, Saturday
morning, midweek), so it works from the next deadline in bootstrap-static rather than a fixed time:

| When | What `run` does |
|---|---|
| more than 24 h before the deadline | nothing: one cached API read, no compile |
| first run inside 24 h | compiles (fresh data), saves the snapshot, queues **three messages**: the gameweek (transfers, captain, XI, bench, flags, chips), the leagues (positions, rivals, who owns the suggested players) and the elites (their view of your plan, their picks you don't have; only with `elites.managers` set) |
| first run inside 2 h | compiles again and queues an **alert only if the advice moved**: a new injury flag or a change in one, a player fit again, different transfers, captain or vice, or XI |
| after that | nothing until the next gameweek |

If the Pi was off through the 24-hour window, the summary goes out on the first run inside 2 hours
and counts as the recheck too. `data/state/schedule.json` records what was done, so reruns never
repeat a message. The hours are `notify.preview_hours` and `notify.final_hours`.

### The contract with dashpi-ops

fpl-watcher never talks to ntfy. Like edgar-watcher, it queues; dashpi-ops sends. Both commands
below run as the `fpl-watcher` user (`runuser -u fpl-watcher -- /opt/fpl-watcher/.venv/bin/fpl-watcher ...`),
so the files stay theirs.

| Command | For | Prints |
|---|---|---|
| `fpl-watcher pending --json` | dashpi-fpl, every few minutes | `{"messages": [{id, gw, kind, key, title, message, priority, tags, attempts, ...}]}` |
| `fpl-watcher ack ID` / `ack ID --failed "error"` | dashpi-fpl, after each send | `ID sent`; a failed one is offered again, up to 5 tries within 48 h |
| `fpl-watcher digest --json [--part gameweek\|leagues\|elites] [--refresh]` | the phone command `fpl` | `{"generated_at", "messages": [...]}` now, without the outbox; recompiles if the saved snapshot isn't for the next deadline or is over 6 h old |

`title` may hold non-ASCII text (`·`, accented names): send it RFC 2047-encoded, as dashpi-edgar does.
Each `message` is under 3,800 bytes.

### Install

Run these one at a time. Assumes the Pi from dashpi-ops (Python 3.11+).

1. Code and its Python:
   ```bash
   sudo git clone https://github.com/javaidb/fpl-watcher.git /opt/fpl-watcher
   ```
   ```bash
   sudo python3 -m venv /opt/fpl-watcher/.venv
   ```
   ```bash
   sudo /opt/fpl-watcher/.venv/bin/pip install "/opt/fpl-watcher[dev]"
   ```
   ```bash
   sudo /opt/fpl-watcher/.venv/bin/python -m pytest -q -p no:cacheprovider /opt/fpl-watcher/tests
   ```
2. A user to run it:
   ```bash
   sudo useradd --system --no-create-home --shell /usr/sbin/nologin fpl-watcher
   ```
3. Settings. `me.yaml` never goes through git: copy it from the PC first (in PowerShell, from this
   folder, with the Pi's name or address):
   ```powershell
   scp me.yaml javai@<pi>:~/
   ```
   Then on the Pi:
   ```bash
   sudo install -d -m 750 -o root -g fpl-watcher /etc/fpl-watcher
   ```
   ```bash
   sudo install -m 640 -o root -g fpl-watcher /opt/fpl-watcher/config.example.yaml /etc/fpl-watcher/config.yaml
   ```
   ```bash
   sudo install -m 640 -o root -g fpl-watcher ~/me.yaml /etc/fpl-watcher/me.yaml && rm ~/me.yaml
   ```
   ```bash
   sudo nano /etc/fpl-watcher/config.yaml
   ```
   Under `paths:` set `data_dir: /var/lib/fpl-watcher` and `log_dir: /var/log/fpl-watcher`
   (`profile: me.yaml` already points at `/etc/fpl-watcher/me.yaml`).
4. Data and log folders (systemd also makes them, but the phone commands may run first):
   ```bash
   sudo install -d -m 750 -o fpl-watcher -g fpl-watcher /var/lib/fpl-watcher /var/log/fpl-watcher
   ```
5. Check it works as that user (about a minute: it fetches the season so far):
   ```bash
   sudo runuser -u fpl-watcher -- /opt/fpl-watcher/.venv/bin/fpl-watcher digest --refresh
   ```
6. The timer:
   ```bash
   sudo install -m 644 /opt/fpl-watcher/deploy/fpl-watcher.service /opt/fpl-watcher/deploy/fpl-watcher.timer /etc/systemd/system/
   ```
   ```bash
   sudo systemctl daemon-reload
   ```
   ```bash
   sudo systemctl enable --now fpl-watcher.timer
   ```
7. Delivery to the phone is dashpi-ops' part: once it has `dashpi-fpl` (`update-ops`), turn its timer on:
   ```bash
   sudo systemctl enable --now dashpi-fpl.timer
   ```
   Then send `fpl` from the phone. Later updates: `update-fpl` (or `update-all`).

### Checking on it

| Command | Shows |
|---|---|
| `systemctl list-timers fpl-watcher.timer` | the next run |
| `journalctl -u fpl-watcher -n 20` | the last runs: `GW16 waiting, next step at ...`, `preview, queued [1, 2]`, `unchanged` |
| `sudo runuser -u fpl-watcher -- /opt/fpl-watcher/.venv/bin/fpl-watcher status` | what was sent for which gameweek, and the outbox |
| `/var/log/fpl-watcher/fpl-watcher.log` | the detail, rotated at 1 MB |

## Layout

```
fpl_watcher/
  cli.py       fpl-watcher compile | show | backtest | run | digest | pending | ack | status
  config.py    config.yaml and the personal me.yaml
  api.py       public FPL API: rate limit, retries, on-disk cache
  compile.py   fetch (gather) and build the snapshot (build_snapshot, no network)
  teams.py     match rows, team form, attack/defence ratings, match odds
  projection.py  expected points per player per GW
  lineup.py    best legal XI, captain, bench; a squad's value over the horizon
  transfers.py selling prices; the transfer search; roll or use
  suggest.py   puts them together into snapshot["suggestions"], with rival notes
  elites.py    the elite managers' squads, captains and transfers against the plan
  report.py    snapshot -> plain text
  digest.py    snapshot -> phone messages; what changed in the advice
  runner.py    the compile pipeline, and `run`: what to do given the next deadline
  outbox.py    messages waiting for dashpi-ops, with acks and retries
  backtest.py  replays past deadlines and scores the advice
deploy/        fpl-watcher.service + .timer (hourly)
tests/         fake FPL data in conftest.py; no real names or ids
```
