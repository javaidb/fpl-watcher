"""A tiny fake FPL world: 4 teams, a few gameweeks, one manager. No real names or ids."""
import pytest

TEAMS = [
    {"id": 1, "name": "Alpha FC", "short_name": "ALP"},
    {"id": 2, "name": "Bravo United", "short_name": "BRA"},
    {"id": 3, "name": "Charlie City", "short_name": "CHA"},
    {"id": 4, "name": "Delta Town", "short_name": "DEL"},
]
TYPES = [{"id": i, "singular_name_short": s} for i, s in enumerate(["GKP", "DEF", "MID", "FWD"], 1)]


def element(eid, team, etype=3, cost=55, status="a", chance=None, ep="4.0", news=""):
    return {"id": eid, "web_name": f"Player{eid}", "team": team, "element_type": etype, "now_cost": cost,
            "status": status, "chance_of_playing_next_round": chance, "news": news, "form": "3.5",
            "ep_next": ep, "points_per_game": "4.1", "total_points": 40, "minutes": 900,
            "selected_by_percent": "12.3", "expected_goals": "1.20", "expected_assists": "0.80",
            "transfers_in_event": 0, "transfers_out_event": 0, "starts": 4, "bonus": 2,
            "cost_change_start": 2, "expected_goals_per_90": "0.30", "expected_assists_per_90": "0.20",
            "expected_goals_conceded_per_90": "1.20", "saves_per_90": "0.0"}


def fixture(gw, h, a, fh, fa, ko="2026-12-20T15:00:00Z"):
    return {"id": hash((gw, h, a)) % 10_000, "event": gw, "team_h": h, "team_a": a, "team_h_difficulty": fh, "team_a_difficulty": fa,
            "kickoff_time": ko}


@pytest.fixture
def raw():
    elements = [element(i, (i % 4) + 1, etype=1 if i in (1, 2) else 3) for i in range(1, 21)]
    elements[2] = element(3, 4, status="d", chance=50, news="Knock")       # doubtful, team DEL
    events = [{"id": g, "deadline_time": f"2026-12-{10 + g}T11:00:00Z", "is_current": g == 4,
               "is_next": g == 5, "finished": g <= 4} for g in range(1, 9)]
    fixtures = [
        # GW5: ALP v BRA, CHA v ALP (ALP double), DEL blank
        fixture(5, 1, 2, 2, 4), fixture(5, 3, 1, 3, 3, ko="2026-12-21T15:00:00Z"),
        fixture(6, 1, 3, 2, 3), fixture(6, 2, 4, 3, 2),
        fixture(7, 4, 1, 5, 2), fixture(7, 3, 2, 3, 3),
        fixture(None, 1, 4, 2, 2),                                         # unscheduled
    ]
    picks = {"active_chip": None, "picks": [
        {"element": i, "position": pos, "multiplier": 2 if pos == 5 else (1 if pos <= 11 else 0),
         "is_captain": pos == 5, "is_vice_captain": pos == 6}
        for pos, i in enumerate(range(1, 16), 1)]}
    history = {
        "current": [
            {"event": 1, "points": 50, "rank": 100, "event_transfers": 0, "event_transfers_cost": 0, "bank": 5, "value": 1000},
            {"event": 2, "points": 60, "rank": 90, "event_transfers": 0, "event_transfers_cost": 0, "bank": 5, "value": 1001},
            {"event": 3, "points": 40, "rank": 80, "event_transfers": 1, "event_transfers_cost": 0, "bank": 5, "value": 1002},
            {"event": 4, "points": 70, "rank": 70, "event_transfers": 3, "event_transfers_cost": 4, "bank": 12, "value": 1005},
        ],
        "chips": [{"name": "wildcard", "event": 3}],
    }
    entry = {"id": 111, "name": "My Team", "player_first_name": "Test", "player_last_name": "Manager",
             "summary_overall_points": 220, "summary_overall_rank": 12345, "started_event": 1,
             "last_deadline_bank": 12, "last_deadline_value": 1005,
             "leagues": {"classic": [
                 {"id": 900, "name": "Mates", "league_type": "x", "entry_rank": 2, "entry_last_rank": 3},
                 {"id": 1, "name": "Overall", "league_type": "s", "entry_rank": 12345, "entry_last_rank": 13000},
             ]}}
    standings = {"league": {"id": 900, "name": "Mates"}, "standings": {"results": [
        {"entry": 222, "entry_name": "Leader", "player_name": "A", "rank": 1, "total": 240, "event_total": 60},
        {"entry": 111, "entry_name": "My Team", "player_name": "Me", "rank": 2, "total": 220, "event_total": 70},
        {"entry": 333, "entry_name": "Chaser", "player_name": "B", "rank": 3, "total": 215, "event_total": 50},
    ]}}
    rival_picks = {"active_chip": None, "picks": [
        {"element": i, "position": pos, "is_captain": pos == 1, "is_vice_captain": False}
        for pos, i in enumerate(list(range(1, 14)) + [19, 20], 1)]}
    boot = {"events": events, "teams": TEAMS, "element_types": TYPES, "elements": elements,
            "chips": [
                {"name": "wildcard", "number": 1, "start_event": 1, "stop_event": 19},
                {"name": "bboost", "number": 1, "start_event": 1, "stop_event": 19},
                {"name": "wildcard", "number": 1, "start_event": 20, "stop_event": 38},
            ]}
    fixtures += [{**fixture(g, 1 + (g % 2), 3 + (g % 2), 3, 3, ko=f"2026-12-0{g}T15:00:00Z"), "id": 100 + g,
                  "finished": True, "team_h_score": 2, "team_a_score": g % 2} for g in (1, 2, 3, 4)]
    my_transfers = [{"element_in": 5, "element_in_cost": 50, "element_out": 16, "event": 2, "time": "x"}]
    return {"my_transfers": my_transfers, "bootstrap": boot, "fixtures": fixtures, "target_gw": 5, "entry": entry, "history": history,
            "picks": picks, "picks_gw": 4, "leagues": {900: standings},
            "rivals": {222: {"entry": {"name": "Leader", "summary_overall_points": 240, "summary_overall_rank": 5000,
                                       "last_deadline_bank": 3},
                             "picks": rival_picks, "picks_gw": 4}}}
