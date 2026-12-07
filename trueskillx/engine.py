"""Evaluation arena replay with an initial rating preview."""

import math


DEFAULTS = {
    "mu": 25.0, "sigma": 25.0 / 3, "beta": 25.0 / 6,
    "tau": 25.0 / 300, "draw_probability": 0.10, "k": 3.0,
}


class RatingError(ValueError):
    """An input cannot be replayed."""


def settings_for(fixture):
    overrides = fixture.get("settings", {})
    if not isinstance(overrides, dict):
        raise RatingError("INVALID_FIXTURE")
    return {**DEFAULTS, **overrides}


def rated(mu, sigma):
    return {"mu": round(mu, 6), "sigma": round(sigma, 6)}


def initial_ratings(players, settings):
    if not isinstance(players, dict):
        raise RatingError("INVALID_FIXTURE")
    ratings = {}
    for player, data in players.items():
        if not isinstance(data, dict):
            raise RatingError("INVALID_PLAYER")
        mu = data.get("mu", settings["mu"])
        sigma = data.get("sigma", settings["sigma"])
        if not isinstance(mu, (int, float)) or not isinstance(sigma, (int, float)):
            raise RatingError("INVALID_PLAYER")
        ratings[player] = mu, sigma
    return ratings


def leaderboard(ratings, k):
    rows = []
    for player, (mu, sigma) in ratings.items():
        rows.append((mu - k * sigma, player, mu, sigma))
    rows.sort(key=lambda row: (-row[0], row[1]))
    return [dict(player_id=player, conservative=round(score, 6), **rated(mu, sigma))
            for score, player, mu, sigma in rows]


def pair(event, ratings):
    teams = event.get("teams")
    if not isinstance(teams, list) or len(teams) != 2:
        raise RatingError("INVALID_TEAMS")
    if any(not isinstance(team, list) or len(team) != 1 for team in teams):
        raise RatingError("INVALID_TEAMS")
    players = [team[0] for team in teams]
    if any(not isinstance(player, str) or player not in ratings for player in players):
        raise RatingError("UNKNOWN_PLAYER")
    return players


def preview_match(event, ratings, beta):
    players = pair(event, ratings)
    ranks = event.get("ranks")
    if not isinstance(ranks, list) or len(ranks) != 2:
        raise RatingError("INVALID_RANKS")
    snapshots = {}
    for player, rank, other_rank in zip(players, ranks, reversed(ranks)):
        mu, sigma = ratings[player]
        direction = (other_rank > rank) - (other_rank < rank)
        ratings[player] = mu + beta * direction / 2, sigma
        snapshots[player] = rated(*ratings[player])
    return snapshots


def preview_quality(event, ratings, beta):
    left, right = (ratings[p] for p in pair(event, ratings))
    diff = abs(left[0] - right[0])
    return round(math.exp(-diff / max(beta, 1.0)), 6)


def replay(fixture):
    if not isinstance(fixture, dict) or not isinstance(fixture.get("events"), list):
        raise RatingError("INVALID_FIXTURE")
    settings = settings_for(fixture)
    ratings = initial_ratings(fixture.get("players"), settings)
    events = []
    for event in fixture["events"]:
        if not isinstance(event, dict):
            raise RatingError("INVALID_EVENT")
        kind = event.get("kind")
        if kind == "match":
            change = preview_match(event, ratings, settings["beta"])
            events.append({"kind": kind, "ratings": change})
        elif kind == "quality":
            quality = preview_quality(event, ratings, settings["beta"])
            events.append({"kind": kind, "match_quality": quality})
        else:
            raise RatingError("INVALID_EVENT")
    return {"events": events, "leaderboard": leaderboard(ratings, settings["k"]), "error": None}
