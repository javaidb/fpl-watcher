# fpl-watcher

The Raspberry Pi's **Fantasy Premier League** watcher, next to edgar-watcher and dashpi-ops.
Before each gameweek it compiles my team, its fixtures and difficulty, and my leagues into one
snapshot. Later phases will turn that into suggestions (transfers, captain, bench) and send them to
the phone through dashpi-ops' ntfy.

**Phase 1 (now): the query side only.** No suggestions, no notifications, no systemd timer.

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
- Selling prices aren't public; `price` is the current price.

## Files

| File | Holds | Committed |
|---|---|---|
| `config.yaml` | behaviour: paths, API rate and cache, horizon. Template `config.example.yaml` | no |
| `me.yaml` | personal: `entry_id`, `leagues`, `rivals`. Template `me.example.yaml` | **never** |
| `data/` | `snapshots/`, `cache/` (bootstrap-static and fixtures, reused for 30 min) | no |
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
  report.py    snapshot -> plain text
tests/         fake FPL data in conftest.py; no real names or ids
```
