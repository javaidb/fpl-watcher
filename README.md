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

**Lineup** (`lineup.py`): the best legal XI each GW (1 GK, 3–5 DEF, 2–5 MID, 1–3 FWD). Bench:
spare keeper, then outfielders best first. **Captain**: the top projection, plus up to 3 points for
the elites' choice (`elite_captain_weight`). A player gets the full 3 when all of them captained him
at the last deadline and all own him: half for the captaincy, half for the ownership. Vice: the
next by the same measure. **One keeper** starts every week of the horizon (the one with more points
over it). Two keepers rotate only when that beats the single keeper by 2+ points
(`keeper_rotation_margin`). Otherwise taking the better of two noisy projections each week makes a
second playing keeper look worth buying.

**Transfers** (`transfers.py`): every option, from rolling to 3 transfers, gets one score:

    points gained   the best XI's points over the horizon (GW i counts 0.85^i); bench outfielders
                    count 20%, the backup keeper 2% (the elites' is a £4.0m non-player)
  + money           0.4 points per £1m left in the bank: it pays for a later upgrade
  + elite backing   6 points for a player all the elite managers own (and more if they're buying,
                    less if selling), scaled by how many do; 0 without elites
  − 4 per transfer beyond your free ones
  + 2.5 per free transfer carried to next week

The best score wins, but **each transfer must raise it by at least 1** over one fewer
(`min_transfer_gain`). A transfer that costs a hit must raise it by 4 after the hit
(`min_hit_gain`). So a move has to beat what it costs by a clear margin, and a near-tie means
roll. The summary says why it stopped where it did, for example *another transfer adds +2.7
against the free transfer it uses, worth 2.5: +0.2 net, short of the +1*. It also shows each
option's score in parts. Nothing has to use the whole budget or every free transfer.

Buys searched: each position's 15 best projected, its 5 best points per £, its 3 cheapest and
every elite-backed player. They must fit the budget (real **selling prices**: your purchase price
from the transfer history, keeping half of any rise) and 3 per club. 1 and 2 transfers are searched
exhaustively, 3 greedily.

**Tuned to the elites** (`fpl-watcher elite-study`, GW2–15, each week's advice replayed with the
elite signal as it stood at that deadline):

| setting | tried | transfers' net | chosen |
|---|---|---|---|
| `elite_weight` | 0 / 3 / 6 / 10 | +79 / +115 / +157 / +172 | 6 (with the bench below, 6 beat 10) |
| `bench_weight` | 0.02 / 0.1 / 0.2 / 0.3 | +115 / +146 / +192 / +183 | 0.2: the elites keep a bench that plays |
| `elite_captain_weight` | 0 / 1.5 / 2–4 | captain 63 / 61 / 76 points | 3 |
| `min_hit_gain` | 1 / 4 / 8 | +128 / +115 / +104 | 4: fewer hits, like the elites |

Together they give +206 against +115 before. The sample is 13 weeks, and the backtest credits a
bought player's points even on weeks he'd sit on the bench, so read these as directions, not exact
values. The backtest can't credit what money in the bank later buys: `money_value` is a judgement.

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
- **Leans the transfer score** toward players they own and are buying (`elite_weight`), and the
  captain toward their choice (`elite_captain_weight`).
- **Weights each manager by track record**, recomputed at every compile, so it moves each gameweek.
  The measure is what their own transfers have gained this season: in-player minus out-player
  actual points over the transfer's GW and the next 2, minus hits. Wildcard and Free Hit weeks are
  left out. It's scored against the group and pulled toward 0 while few transfers are judged.
  Weight = 1 + 0.5 × that score (`track_record`), clipped to 0.25–2 and scaled so the 10 average 1.
  Only the scoring uses it; the counts shown ("owned 7/10") stay head counts. Each manager's
  weight is in the report. Tested on the replay: weighting by this season's points did worse (+172
  against +206 equal), and past seasons' ranks and the transfer record made no difference (+203 to
  +205). The ten mostly agree, so reweighting them changes little. The transfer record is on because
  it costs nothing and follows who is picking well now; set `track_record: 0` to count everyone
  equally, or use `track_season_share` and `track_past_share` for the other measures.
- **Suggests their picks you don't have**: owned by 3+ of them (`min_owners`) or net-bought by 2+
  (`min_net_buys`), up to 6. Each gets the best single swap from your squad after the planned
  transfers, scored like any transfer (points, money, elite backing).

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

## Elite study

`fpl-watcher elite-study` backfills the elite managers' whole season: their history, their
transfers and their picks for every past gameweek. That is about 17 requests a manager the first
time. Past picks are cached for good, so later runs need about 2. It then analyses how they use
transfers, with you alongside, and saves the study to `data/backtest/<season>-elites.json`:

- **Activity:** transfers a week, weeks rolled, hits, and how many free transfers they held when
  they moved (do they bank?). Also which chips they played and when.
- **Outcomes:** each normal-week transfer's in-player minus out-player actual points over that GW
  and the next 2, and the share that gained. Wildcard and Free Hit weeks are left out.
- **Timing:** how many hours before the deadline they move.
- **Squad:** money in the bank, bench points (Bench Boost weeks left out), and what the bench and
  the backup keeper cost.
- **Captaincy:** their captain's points against the best in their XI.
- **Against our model:** where their buys ranked in our projection at the time, rebuilt as the
  backtest does. Also how each buy did against our top pick at the same position costing no more
  (+£0.5m).
- **Backtest with their signal:** your transfer advice replayed twice, without the elite signal and
  with it as it stood at each deadline. Only their squads, captains and transfers before that
  deadline count. The weeks where the advice differs are listed, with what each version returned.

It replays the backtest twice, so the first run takes a few minutes.

## Files

| File | Holds | Committed |
|---|---|---|
| `config.yaml` | behaviour: paths, API rate and cache, horizon. Template `config.example.yaml` | no |
| `me.yaml` | personal: `entry_id`, `leagues`, `rivals`. Template `me.example.yaml` | **never** |
| `data/` | `state/` (`schedule.json`: what was done for which gameweek; `outbox.json`: the phone messages), `cache/` (bootstrap-static and fixtures for 30 min; under `seasons/2026-27/`: `live/` per gameweek, kept once final, and `picks/` and `players/` for the backtest; a new season's arrival removes the earlier seasons' folders, since gameweek numbers start again), `cards/` (the pictures of the last 3 gameweeks), `snapshots/` (earlier seasons' move into `snapshots/<season>/`), `backtest/` | no |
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
fpl-watcher card                    # draw the phone's picture (--part leagues|elites for those); prints its path
fpl-watcher run                     # the timer's job (see On the Pi); --now 2026-12-18T12:00Z to try a time
fpl-watcher status                  # what was sent for which gameweek, and the outbox
fpl-watcher backtest                # replay past deadlines (see Backtest)
fpl-watcher elite-study             # the elite managers' season and transfer habits (see Elite study)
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
| `fpl-watcher pending --json` | dashpi-fpl, every few minutes | `{"messages": [{id, gw, kind, key, title, message, priority, tags, attempts, image?, caption?, ...}]}` |
| `fpl-watcher ack ID` / `ack ID --failed "error"` | dashpi-fpl, after each send | `ID sent`; a failed one is offered again, up to 5 tries within 48 h |
| `fpl-watcher digest --json [--part gameweek\|leagues\|elites] [--refresh]` | the phone command `fpl` | `{"generated_at", "messages": [...]}` now, without the outbox; recompiles if the saved snapshot isn't for the next deadline or is over 6 h old |

`title` may hold non-ASCII text (`·`, accented names): send it RFC 2047-encoded, as dashpi-edgar does.
Each `message` is under 3,800 bytes.

**The pictures.** Each message also has `image`, the path of a PNG in `data/cards/`, and `caption`, a
few lines to send with it:

- gameweek (and the late "advice changed" alert): the suggested transfers, a table of where each
  one's score comes from (projected points, money, elite backing, the free transfer or hit it
  costs), the XI and bench on a pitch, fitness, the elite managers and chips
- leagues: position and movement in each, the gaps above and below, and the rivals' differentials
- elites: who owns the players in the plan, what they buy and sell, their picks you don't have with
  the best swap for each, and every manager's captain, transfer record and weight

`message` is still the full text: send that if the picture can't be sent. If drawing fails there is
no `image`. Colours follow the FPL app; the shirts are plain ones in club colours and the font is
Poppins, since the app's kits, badges and font belong to the Premier League.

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
  cli.py       fpl-watcher compile | show | backtest | elite-study | run | digest | card | pending | ack | status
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
  card.py      snapshot -> the phone pictures (fonts/: Poppins, SIL Open Font License)
  runner.py    the compile pipeline, and `run`: what to do given the next deadline
  outbox.py    messages waiting for dashpi-ops, with acks and retries
  backtest.py  replays past deadlines and scores the advice (optionally with the elite signal)
  elite_history.py  the elite managers' backfilled season: transfer habits, outcomes, timing
deploy/        fpl-watcher.service + .timer (hourly)
tests/         fake FPL data in conftest.py; no real names or ids
```
