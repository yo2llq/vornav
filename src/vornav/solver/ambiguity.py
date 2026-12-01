"""Choose which station each radial belongs to, and which radials to trust.

Frequencies are reused across Europe, so a frequency can map to several
stations ("candidates").  Every combination is solved; a combination is
accepted only if

* the fit converges with usable geometry,
* the residuals pass a chi-square consistency test (when there is redundancy),
* every station is within radio-horizon range of the solution, and
* the fix is plausible against the previous position (when one is known).

If more than one combination survives and the data cannot tell them apart, the
answer is "no fix" rather than a guess.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field
from typing import Optional

from ..common import geo
from ..common.config import NavCfg, SolverCfg
from ..common.messages import SetItem
from .lsq import Obs, Solution, chi2_threshold, solve


@dataclass
class Resolution:
    solution: Optional[Solution] = None
    used: list[Obs] = field(default_factory=list)
    excluded: list[Obs] = field(default_factory=list)  # a faulty radial that was isolated
    reason: str = ""
    n_items: int = 0  # radials that had at least one usable candidate


def build_options(items: list[SetItem], cfg: SolverCfg) -> tuple[list[list[Obs]], list[str]]:
    """One list of candidate observations per usable radial."""
    options: list[list[Obs]] = []
    notes: list[str] = []
    for it in items:
        cands: list[Obs] = []
        for st in it.candidates:
            rho = geo.true_radial(it.bearing_mag_deg, st.var_deg, st.aligned_true_north)
            if rho is None:
                notes.append(f"{st.ident}: unknown magnetic variation")
                continue
            sig = math.hypot(it.sigma_deg, cfg.sigma_sys_deg)
            cands.append(Obs(st.id, st.ident, st.freq_khz, st.lat, st.lon, st.elev_ft, rho, sig, it.sigma_deg, it.age_s, st.var_deg))
        if cands:
            options.append(cands)
    return options, notes


def _initial_guess(obs: list[Obs], prior: Optional[tuple[float, float]]) -> Optional[tuple[float, float]]:
    best = None
    best_sin = 0.0
    for a, b in itertools.combinations(range(len(obs)), 2):
        sep = math.sin(math.radians(abs(geo.wrap180(obs[a].radial_true_deg - obs[b].radial_true_deg))))
        if abs(sep) > best_sin:
            g = geo.intersect_radials(obs[a].lat, obs[a].lon, obs[a].radial_true_deg,
                                      obs[b].lat, obs[b].lon, obs[b].radial_true_deg)
            if g is not None:
                best, best_sin = g, abs(sep)
    return best or prior


def _acceptable(sol: Solution, obs: list[Obs], alt_ft: float, prior, solver: SolverCfg, nav: NavCfg) -> bool:
    if sol.sigma_major_m > solver.max_sigma_m:
        return False
    if sol.dof > 0 and sol.chi2 > chi2_threshold(solver.chi2_alpha, sol.dof):
        return False
    for o, d in zip(obs, sol.dist_m):
        reach_nm = geo.radio_horizon_nm(alt_ft, o.elev_ft) * 1.15 + nav.horizon_margin_nm
        if d / geo.NM > reach_nm:
            return False
    if prior is not None:
        if geo.inverse(prior[0], prior[1], sol.lat, sol.lon)[1] > solver.prior_radius_km * 1000.0:
            return False
    return True


def _enumerate(options: list[list[Obs]], max_combos: int):
    total = 1
    for o in options:
        total *= len(o)
    if total > max_combos:
        # keep the first (nearest-first from the database) candidates of each radial
        keep = max(1, int(max_combos ** (1.0 / len(options))))
        options = [o[:keep] for o in options]
    return itertools.product(*options)


def _solve_subset(options, prior, alt_ft, solver: SolverCfg, nav: NavCfg):
    """All acceptable solutions for one subset of radials."""
    out = []
    for combo in _enumerate(options, solver.max_combos):
        obs = list(combo)
        guess = _initial_guess(obs, prior)
        if guess is None:
            continue
        sol = solve(obs, guess, solver.motion_sigma_mps)
        if sol is None:
            continue
        if _acceptable(sol, obs, alt_ft, prior, solver, nav):
            out.append((sol, obs))
    return out


def _pick(cands, prior, solver: SolverCfg):
    """Return (solution, obs) or (None, reason) when the data cannot decide."""
    if len(cands) == 1:
        return cands[0], ""

    def prior_dist(c):
        return geo.inverse(prior[0], prior[1], c[0].lat, c[0].lon)[1] if prior else 0.0

    cands = sorted(cands, key=lambda c: (c[0].chi2 if c[0].dof > 0 else 0.0, prior_dist(c)))
    best, second = cands[0], cands[1]
    sep = geo.inverse(best[0].lat, best[0].lon, second[0].lat, second[0].lon)[1]
    if sep < max(10_000.0, 3.0 * best[0].sigma_major_m):
        return best, ""  # same place, merely a different labelling
    if best[0].dof > 0 and second[0].chi2 - best[0].chi2 > 9.0:
        return best, ""  # decisively better fit
    if prior and prior_dist(best) < 0.5 * prior_dist(second) and prior_dist(second) > solver.prior_radius_km * 500.0:
        return best, ""
    return None, "ambiguous: several station assignments fit equally well"


def resolve(
    items: list[SetItem],
    prior: Optional[tuple[float, float]],
    alt_ft: float,
    solver: SolverCfg,
    nav: NavCfg,
) -> Resolution:
    options, notes = build_options(items, solver)
    n = len(options)
    res = Resolution(n_items=n)
    if n < max(2, solver.min_stations):
        res.reason = f"need {max(2, solver.min_stations)} usable stations, have {n}" + (f" ({'; '.join(notes)})" if notes else "")
        return res

    # 1) all radials together
    cands = _solve_subset(options, prior, alt_ft, solver, nav)
    if cands:
        chosen, why = _pick(cands, prior, solver)
        if chosen is None:
            res.reason = why
            return res
        res.solution, res.used = chosen
        return res

    # 2) fault exclusion: drop one radial, but only if three or more remain,
    #    otherwise there is no redundancy left to prove the rest consistent
    if n >= 4:
        survivors = []
        for drop in range(n):
            subset = [o for i, o in enumerate(options) if i != drop]
            for sol, obs in _solve_subset(subset, prior, alt_ft, solver, nav):
                survivors.append((sol, obs, drop))
        if survivors:
            if len({s[2] for s in survivors}) > 1:
                res.reason = "inconsistent radials: the faulty one cannot be isolated"
                return res
            chosen, why = _pick([(s[0], s[1]) for s in survivors], prior, solver)
            if chosen is None:
                res.reason = why
                return res
            res.solution, res.used = chosen
            dropped = survivors[0][2]
            res.excluded = [options[dropped][0]]
            return res
    res.reason = "radials are inconsistent" if n >= 3 else "no consistent station assignment"
    return res
