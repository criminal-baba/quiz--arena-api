from typing import Any

from app.rooms.rules import QUESTIONS_PER_GAME, max_winners
from app.scoring import draw
from app.scoring.ranking import is_winning_place, points_for, skill_key


def check_draw(results: dict[str, Any], seen_code: str | None = None) -> list[str]:
    try:
        return _problems(results, seen_code)
    except KeyError, TypeError, ValueError, AttributeError:
        return ["The result file is incomplete or damaged."]


def _problems(results: dict[str, Any], seen_code: str | None) -> list[str]:
    proof = results.get("draw")
    if not proof:
        return ["This game has no draw details to check."]
    problems: list[str] = []
    code = proof["fairness_code"]
    if seen_code is not None and seen_code.strip().lower() != code:
        problems.append("The fairness code is not the one shown before the game.")
    seed = bytes.fromhex(proof["secret_key"])
    if draw.fairness_code(seed) != code:
        problems.append("The revealed key does not match the fairness code.")

    rows = results["results"]
    size = results["size"]
    fingerprint = draw.results_fingerprint(
        (row["entry_id"], row["correct_count"], row["wrong_count"], row["total_time_ms"])
        for row in rows
    )
    if fingerprint != proof["results_fingerprint"]:
        problems.append("The results do not match the results fingerprint.")
    winner_places = results["winner_places"]
    if len(rows) != size or not 1 <= winner_places <= max_winners(size):
        problems.append("The room size or winning places are wrong.")
    if [row["rank"] for row in rows] != list(range(1, len(rows) + 1)):
        problems.append("The places are not in order.")

    for row in rows:
        expected = draw.draw_number(seed, results["room_id"], row["entry_id"], fingerprint)
        correct, wrong = row["correct_count"], row["wrong_count"]
        if row["draw_number"] != expected:
            problems.append(f"Place {row['rank']}: the draw number is wrong.")
        if correct < 0 or wrong < 0 or correct + wrong > QUESTIONS_PER_GAME:
            problems.append(f"Place {row['rank']}: the answer counts are impossible.")
        if row["score"] != points_for(correct, wrong):
            problems.append(f"Place {row['rank']}: the points are wrong.")
        if row["is_winner"] != is_winning_place(row["rank"], correct, winner_places):
            problems.append(f"Place {row['rank']}: the winner mark is wrong.")

    ordered = sorted(
        rows,
        key=lambda row: (
            skill_key(row["correct_count"], row["wrong_count"], row["total_time_ms"]),
            row["draw_number"],
        ),
    )
    if [row["entry_id"] for row in ordered] != [row["entry_id"] for row in rows]:
        problems.append("The ranking order does not follow the rules.")
    return problems
