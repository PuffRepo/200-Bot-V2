"""Exact MMR balancing for a 12-player mogi; no database or randomness."""
from itertools import combinations


def balanced_teams(roster: list[int], team_size: int, ratings: dict[int, int]) -> list[list[int]]:
    """Partition 12 players into equal teams using their effective integer MMR.

    Minimize the range of team totals, then the sum of their squares (equivalent
    to minimizing variance because the total MMR is fixed). The input should
    already be shuffled. Its order breaks ties between optimal partitions and
    is preserved within each team. FFA simply returns the given order.
    """
    if team_size == 1:
        return [[player] for player in roster]
    if team_size not in (2, 3, 4) or len(roster) != 12 or len(set(roster)) != 12:
        raise ValueError('Expected 12 distinct players and a team size of 2, 3 or 4.')

    values = [ratings[player] for player in roster]
    bits = [1 << index for index in range(12)]
    candidates = [[] for _ in roster]
    for group in combinations(range(12), team_size):
        mask = sum(bits[index] for index in group)
        total = sum(values[index] for index in group)
        candidates[group[0]].append((mask, group, total))

    best_score = None
    best_groups = []
    path = []

    def search(remaining, low, high, squares):
        nonlocal best_score, best_groups
        # The team containing the first remaining player is determined only
        # once, so permutations of the same set of teams are never evaluated.
        first = (remaining & -remaining).bit_length() - 1
        for mask, group, total in candidates[first]:
            if mask & remaining != mask:
                continue
            next_low = min(low, total) if path else total
            next_high = max(high, total) if path else total
            spread = next_high - next_low
            next_squares = squares + total * total
            if best_score is not None and (spread, next_squares) >= best_score:
                # Neither part of this lower bound can decrease as teams are added.
                continue
            path.append(group)
            left = remaining ^ mask
            if left:
                if search(left, next_low, next_high, next_squares):
                    return True
            else:
                best_score = (spread, next_squares)
                best_groups = path.copy()
                if spread == 0:
                    return True  # Equal totals attain both objectives.
            path.pop()
        return False

    search((1 << 12) - 1, 0, 0, 0)
    return [[roster[index] for index in group] for group in best_groups]
