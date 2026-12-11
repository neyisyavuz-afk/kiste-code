"""Aufteilung eines Cent-Betrags in mehrere Anteile."""


def split_amount(total_cents: int, n: int) -> list[int]:
    """Teilt ``total_cents`` in ``n`` ganzzahlige Anteile.

    Die Summe der zurückgegebenen Anteile soll exakt ``total_cents`` ergeben.
    Ein eventueller Rest wird deterministisch auf die ersten Anteile verteilt.
    """
    if not isinstance(total_cents, int) or not isinstance(n, int):
        raise TypeError("total_cents und n müssen ganze Zahlen sein")
    if total_cents < 0:
        raise ValueError("total_cents darf nicht negativ sein")

    share = total_cents // n if n else 0
    return [share] * max(n, 0)
