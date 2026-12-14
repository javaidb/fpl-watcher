# fpl-watcher

The Raspberry Pi's **Fantasy Premier League** watcher, next to edgar-watcher and dashpi-ops.
Before each gameweek it compiles my team, its fixtures and difficulty, and my leagues into one
snapshot, then suggests transfers, a lineup and a captain. A later phase will send that to the
phone through dashpi-ops' ntfy.

**Phase 1:** the query side: the snapshot. **Phase 2:** suggestions: transfers (or roll),
lineup, captain and rival notes. Not yet: notifications and the systemd timer.

**Private repo, no personal data in it.** The team id, leagues and rivals live in `me.yaml`, which is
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

- Points per appearance: a blend of form (25%), points per game (40%) and underlying numbers
  (35%): appearance, xG and xA by position, clean-sheet chance from xG conceded, keeper saves,
  bonus per start.
- Multiplied by the share of the team's matches the player started, by the chance of playing
  (rising 25 points a GW after the next), and per fixture by the match odds: the attacking part of
  a player's points scales with his team's expected goals, the clean-sheet part with its
  clean-sheet chance, each against the average fixture (shares by position, e.g. a defender 30%
  attack / 50% clean sheet, a forward 90% / 0%). `fixture_model: fdr` uses FPL's difficulty
  instead (FDR 1 ×1.25 … 5 ×0.75, home ×1.05 / away ×0.95). A blank scores 0 and a double counts twice.
- Next GW is blended 20% with FPL's own `ep_next`.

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

These are heuristics, not a model trained on outcomes: the summary shows the projections behind
every suggestion so you can judge them.

## Files

| File | Holds | Committed |
|---|---|---|
| `config.yaml` | behaviour: paths, API rate and cache, horizon. Template `config.example.yaml` | no |
| `me.yaml` | personal: `entry_id`, `leagues`, `rivals`. Template `me.example.yaml` | **never** |
| `data/` | `snapshots/`, `cache/` (bootstrap-static and fixtures for 30 min; `live/` per gameweek, kept once final) | no |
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
python -m pytest -q
```

## Layout

```
fpl_watcher/
  cli.py       fpl-watcher compile | show
  config.py    config.yaml and the personal me.yaml
  api.py       public FPL API: rate limit, retries, on-disk cache
  compile.py   fetch (gather) and build the snapshot (build_snapshot, no network)
  teams.py     match rows, team form, attack/defence ratings, match odds
  projection.py  expected points per player per GW
  lineup.py    best legal XI, captain, bench; a squad's value over the horizon
  transfers.py selling prices; the transfer search; roll or use
  suggest.py   puts them together into snapshot["suggestions"], with rival notes
  report.py    snapshot -> plain text
tests/         fake FPL data in conftest.py; no real names or ids
```
