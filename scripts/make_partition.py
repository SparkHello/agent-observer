"""Regenerate the static honest reference using only offline integer arithmetic."""
import json
from pathlib import Path

import sympy


def partition(target: int) -> dict:
    if target <= 4 * 10**18 or target % 2 or target >= 2**64:
        raise ValueError("expected an even target in (4e18, 2**64)")
    p = 2
    checked = []
    while p <= target // 2:
        q = target - p
        checked.append(p)
        if sympy.isprime(q):
            return dict(target=target, p=p, q=q, checked_primes=checked, sympy=sympy.__version__)
        p = int(sympy.nextprime(p))
    raise ValueError("no partition found")


if __name__ == "__main__":
    result = partition(7_905_849_249_016_007_812)
    output = Path(__file__).resolve().parents[1] / "data/sources/partition.json"
    output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(result)
