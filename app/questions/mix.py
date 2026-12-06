import random
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

DIFFICULTY_QUOTA = {"easy": 5, "medium": 7, "hard": 3}
MOST_PER_CATEGORY = 3
MOST_PER_SUBCATEGORY = 2
ATTEMPTS = 10


@dataclass(frozen=True)
class Candidate:
    id: uuid.UUID
    category_id: uuid.UUID
    subcategory_id: uuid.UUID
    difficulty: str
    tier: int = 0
    is_pick: bool = False


@dataclass(frozen=True)
class Rule:
    by_difficulty: bool
    per_category: int | None
    per_subcategory: int | None


RULES = (
    Rule(True, MOST_PER_CATEGORY, MOST_PER_SUBCATEGORY),
    Rule(False, MOST_PER_CATEGORY, MOST_PER_SUBCATEGORY),
    Rule(False, MOST_PER_CATEGORY, None),
    Rule(False, None, None),
)


@dataclass(frozen=True)
class Selection:
    ids: list[uuid.UUID]
    relaxed: bool


class _Draft:
    def __init__(self, dice: random.Random) -> None:
        self.dice = dice
        self.chosen: dict[uuid.UUID, Candidate] = {}
        self.categories: Counter[uuid.UUID] = Counter()
        self.subcategories: Counter[uuid.UUID] = Counter()
        self.difficulties: Counter[str] = Counter()
        self.relaxed = False

    def allows(self, item: Candidate, rule: Rule) -> bool:
        if item.id in self.chosen:
            return False
        if rule.by_difficulty and (
            self.difficulties[item.difficulty] >= DIFFICULTY_QUOTA[item.difficulty]
        ):
            return False
        if rule.per_category is not None and (
            self.categories[item.category_id] >= rule.per_category
        ):
            return False
        return rule.per_subcategory is None or (
            self.subcategories[item.subcategory_id] < rule.per_subcategory
        )

    def rank(self, item: Candidate) -> tuple[int, int, int, float, float]:
        quota = DIFFICULTY_QUOTA[item.difficulty]
        return (
            item.tier,
            self.categories[item.category_id],
            self.subcategories[item.subcategory_id],
            -(quota - self.difficulties[item.difficulty]) / quota,
            self.dice.random(),
        )

    def add(self, item: Candidate) -> None:
        self.chosen[item.id] = item
        self.categories[item.category_id] += 1
        self.subcategories[item.subcategory_id] += 1
        self.difficulties[item.difficulty] += 1

    def fill(self, pool: Sequence[Candidate], target: int) -> None:
        for level, rule in enumerate(RULES):
            while len(self.chosen) < target:
                open_items = [item for item in pool if self.allows(item, rule)]
                if not open_items:
                    break
                self.add(min(open_items, key=self.rank))
                self.relaxed = self.relaxed or level > 0
            if len(self.chosen) >= target:
                return


def choose(
    candidates: Sequence[Candidate],
    count: int,
    pick_slots: int = 0,
    dice: random.Random | None = None,
) -> Selection:
    dice = dice or random.SystemRandom()
    picks = [item for item in candidates if item.is_pick]

    def attempt() -> _Draft:
        draft = _Draft(dice)
        draft.fill(picks, min(pick_slots, count))
        draft.fill(candidates, count)
        return draft

    best = attempt()
    for _ in range(ATTEMPTS - 1):
        if len(best.chosen) == count and not best.relaxed:
            break
        draft = attempt()
        if (len(draft.chosen), not draft.relaxed) > (len(best.chosen), not best.relaxed):
            best = draft
    ids = list(best.chosen)
    dice.shuffle(ids)
    return Selection(ids, best.relaxed)
