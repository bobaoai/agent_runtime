"""Mini business module with an intentional bug for example 03."""


def weighted_average(pairs: list[tuple[float, float]]) -> float:
    """Compute weighted average of (value, weight) pairs.

    BUG: divides by count instead of total weight, and does not reject non-positive total weight.
    """
    total = sum(value * weight for value, weight in pairs)
    return total / len(pairs)
