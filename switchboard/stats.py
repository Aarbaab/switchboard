"""Small, dependency-free statistics for A/B tests on proportions."""
from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist

_N = NormalDist()


def wilson_ci(successes: int, n: int, confidence: float = 0.95) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    z = _N.inv_cdf(1 - (1 - confidence) / 2)
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


@dataclass
class ProportionTest:
    x_a: int
    n_a: int
    x_b: int
    n_b: int
    rate_a: float
    rate_b: float
    diff: float              # rate_b - rate_a
    ci_low: float
    ci_high: float
    z: float
    p_value: float

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def two_proportion_test(x_a: int, n_a: int, x_b: int, n_b: int, confidence: float = 0.95) -> ProportionTest:
    """Two-sided z-test (pooled SE for the test, unpooled SE for the interval)."""
    if n_a == 0 or n_b == 0:
        return ProportionTest(x_a, n_a, x_b, n_b, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0)
    p_a, p_b = x_a / n_a, x_b / n_b
    pooled = (x_a + x_b) / (n_a + n_b)
    se_pooled = math.sqrt(pooled * (1 - pooled) * (1 / n_a + 1 / n_b))
    z = (p_b - p_a) / se_pooled if se_pooled > 0 else 0.0
    p_value = 2 * (1 - _N.cdf(abs(z)))
    se = math.sqrt(p_a * (1 - p_a) / n_a + p_b * (1 - p_b) / n_b)
    zc = _N.inv_cdf(1 - (1 - confidence) / 2)
    return ProportionTest(x_a, n_a, x_b, n_b, p_a, p_b, p_b - p_a, p_b - p_a - zc * se, p_b - p_a + zc * se, z, p_value)


def srm_p_value(n_a: int, n_b: int, expected_share_b: float = 0.5) -> float:
    """Sample-ratio-mismatch check: chi-square (1 df) on the arm split.
    A tiny p-value means assignment is broken and the test can't be trusted."""
    total = n_a + n_b
    if total == 0:
        return 1.0
    exp_b = total * expected_share_b
    exp_a = total - exp_b
    chi2 = (n_a - exp_a) ** 2 / exp_a + (n_b - exp_b) ** 2 / exp_b
    return math.erfc(math.sqrt(chi2 / 2))


def sample_size_per_arm(p_base: float, mde: float, alpha: float = 0.05, power: float = 0.8) -> int:
    """Calls needed in EACH arm to detect an absolute change of `mde`."""
    p2 = min(max(p_base + mde, 1e-6), 1 - 1e-6)
    z_a = _N.inv_cdf(1 - alpha / 2)
    z_b = _N.inv_cdf(power)
    p_bar = (p_base + p2) / 2
    num = (z_a * math.sqrt(2 * p_bar * (1 - p_bar)) + z_b * math.sqrt(p_base * (1 - p_base) + p2 * (1 - p2))) ** 2
    return math.ceil(num / (mde ** 2))
