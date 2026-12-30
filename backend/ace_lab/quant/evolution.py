"""Offline search allocation, diversity archive and discrete settings tuning."""

import hashlib
import math
import random
from collections import Counter, defaultdict
from itertools import product

TURNOVER_THRESHOLD = 0.18


class ThompsonBandit:
    def __init__(self, arms, *, seed=None, floor=0.05, cap=0.5):
        self.posterior = {arm: [1, 1] for arm in arms}
        if not self.posterior or not 0 <= floor <= cap <= 1:
            raise ValueError("Invalid bandit")
        self.floor, self.cap = floor, cap
        self.rng = random.Random(seed)

    def update(self, arm, success):
        if arm in self.posterior:
            self.posterior[arm][0 if success else 1] += 1

    def allocate(self, count):
        arms = list(self.posterior)
        self.rng.shuffle(arms)
        minimum = min(count // len(arms), math.ceil(self.floor * count))
        maximum = max(math.ceil(count / len(arms)), math.ceil(self.cap * count))
        shares = dict.fromkeys(arms, minimum)
        for _ in range(count - sum(shares.values())):
            eligible = (a for a in arms if shares[a] < maximum)
            winner = max(eligible, key=lambda a: self.rng.betavariate(*self.posterior[a]))
            shares[winner] += 1
        return shares


def _corr(row):
    return row["prod_corr"] if row.get("prod_corr") is not None else 1.0


class MapElitesArchive:
    shape = (6, 5)

    def __init__(self):
        self.grids = defaultdict(dict)

    def add(self, row):
        grid = self.grids[row["region"], row["dataset_id"]]
        turnover_dim = sum((row.get("turnover") or 0) >= t for t in (0.05, 0.1, 0.2, 0.4, 0.6))
        family_dim = int(hashlib.sha256(row["family"].encode()).hexdigest(), 16) % 5
        cell = turnover_dim, family_dim
        old = grid.get(cell)
        if old is None or (row["sharpe"], -_corr(row)) > (old["sharpe"], -_corr(old)):
            grid[cell] = row
            return True
        return False

    def pole_pairs(self, region, dataset_id):
        elites = self.grids[region, dataset_id].values()
        pairs = []
        seen = set()
        for a in sorted(elites, key=lambda r: -r["sharpe"]):
            for b in sorted(elites, key=lambda r: (_corr(r), r["family"] == a["family"])):
                key = frozenset((a["expression"], b["expression"]))
                if len(key) == 2 and key not in seen:
                    pairs.append((a, b))
                    seen.add(key)
                    break
        return pairs


def rescue_tuner(rows):
    return sorted(
        (
            r
            for r in rows
            if r["sharpe"] >= 1.25
            or r["sharpe"] <= -1.2
            or (r.get("turnover") or 0) > TURNOVER_THRESHOLD
        ),
        key=lambda r: (r["sharpe"] >= 1.58 and _corr(r) <= 0.74, abs(r["sharpe"])),
        reverse=True,
    )


class TPEConfigurator:
    priors = (("INDUSTRY", 8, 0.08), ("STATISTICAL", 6, 0.08))
    keys = ("neutralization", "decay", "truncation")
    defaults = (
        ("INDUSTRY", "STATISTICAL", "SUBINDUSTRY", "SECTOR", "MARKET", "NONE"),
        (8, 6, 4, 2, 0, 10),
        (0.08, 0.05, 0.1),
    )

    def __init__(self, settings_space=None):
        space = settings_space or {}
        axes = []
        for name, default in zip(self.keys, self.defaults):
            axis = space.get(name, space.get(name + "s", default))
            if not isinstance(axis, (tuple, list)) or not axis:
                raise ValueError(f"Expected a non-empty list for {name}")
            axes.append(tuple(dict.fromkeys(axis)))
        self.options = list(
            dict.fromkeys(
                (n.upper(), d, float(t))
                for n, d, t in product(*axes)
                if isinstance(n, str)
                and n.upper()
                in (
                    *self.defaults[0],
                    "COUNTRY",
                    "FAST",
                    "SLOW",
                    "FAST_AND_SLOW",
                    "CROWDING",
                    "INDUSTRY_AND_SIZE",
                )
                and type(d) is int
                and 0 <= d <= 512
                and type(t) in (int, float)
                and 0 <= t <= 1
            )
        )
        if not self.options:
            raise ValueError("No legal settings")

    def rank(self, evidence=(), seen=()):
        """Laplace-smoothed good/bad marginal density ratio for each legal tuple."""
        good, bad = Counter(), Counter()
        for row in evidence:
            counts = good if row["sharpe"] >= 1.25 else bad
            counts.update((k, row["settings"][k]) for k in self.keys if k in row["settings"])

        def score(option):
            prior = 2 if option in self.priors else 1
            return prior * math.prod(
                (1 + good[k, v]) / (1 + bad[k, v]) for k, v in zip(self.keys, option)
            )

        excluded = set(seen)
        return sorted((o for o in self.options if o not in excluded), key=score, reverse=True)
