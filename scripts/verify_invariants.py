"""Executable formal invariant verifier for AutoEpicSeven.

Verifies implicit mathematical, schema, concurrency, security, and protocol
invariants across four domains using only the Python standard library:
  1. tasks/dungeon/repeat.py & tasks/dungeon/prepare.py (I-R1 .. I-R5)
  2. Combat auto-gear-sort schema & slider geometry (I-C1 .. I-C3)
  3. module/local_api server/client concurrency & security (I-A1 .. I-A6)
  4. module/local_api/mcp_server & stdio channel hygiene (I-M1 .. I-M2)

Exit code:
  0 - all required invariants passed
  1 - at least one invariant failed (counterexample printed)
"""

from __future__ import annotations

import argparse
import ast
import concurrent.futures
import contextlib
import http.client
import io
import json
import logging
import os
import random
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


class InvariantFailure(AssertionError):
    """Raised when an invariant check finds a concrete counterexample."""


class _FakeConfig:
    """Minimal config stub for testing CombatRepeatMixin pure helpers."""

    def __init__(self, **kwargs: Any) -> None:
        for k, v in kwargs.items():
            setattr(self, k, v)


class _FakeManager:
    """Isolated ProcessManager double for local_api verification."""

    def __init__(self, config_name: str = "inv_tmp") -> None:
        self.config_name = config_name
        self.alive = False
        self.state = 2
        self.current_func = ""
        self.started_funcs: list[str] = []
        self.stop_calls = 0

    def start(self, func: str, ev: Any = None) -> None:
        self.alive = True
        self.state = 1
        self.current_func = func
        self.started_funcs.append(func)

    def stop(self) -> None:
        self.stop_calls += 1
        self.alive = False
        self.state = 2
        self.current_func = ""


def _build_repeat_harness(
    *,
    domain: str = "Hunt",
    grade: str = "Hell",
    burnout: bool = False,
    server_repeat: bool = True,
    **config_kwargs: Any,
) -> Any:
    from tasks.dungeon.prepare import CombatPrepare
    from tasks.dungeon.repeat import CombatRepeatMixin

    class _Harness(CombatRepeatMixin, CombatPrepare):
        def __init__(self) -> None:
            self.config = _FakeConfig(**config_kwargs)
            self._domain = domain
            self._grade = grade
            self._burnout = burnout
            self._server_repeat = server_repeat
            self._ocr_counter: tuple[int, int] = (1, 50)
            self._actions: list[tuple[Any, ...]] = []
            self.device = self

        def _uses_server_repeat_combat(self) -> bool:
            return self._server_repeat

        def _dungeon_domain(self) -> str:
            return self._domain

        def _combat_grade(self) -> str:
            return self._grade

        def _combat_burnout_enabled(self) -> bool:
            return self._burnout

        def _ocr_repeat_leif_counter(self) -> tuple[int, int]:
            return self._ocr_counter

        def appear_then_click(self, button: Any, interval: float = 0) -> bool:
            self._actions.append(("shortcut", getattr(button, "name", str(button))))
            return True

        def appear(self, button: Any, interval: float = 0) -> bool:
            return True

        def interval_is_reached(self, button: Any, interval: float = 0) -> bool:
            return True

        def interval_reset(self, button: Any, interval: float = 0) -> None:
            return None

        def multi_click(self, button: Any, n: int = 1, interval: Any = (0.2, 0.3)) -> None:
            self._actions.append(("multi_click", getattr(button, "name", str(button)), n))

    return _Harness()


# ---------------------------------------------------------------------------
# Domain 1: repeat.py & prepare.py invariants (I-R1 .. I-R5)
# ---------------------------------------------------------------------------


def verify_i_r1(rng: random.Random) -> str:
    """I-R1: Step alignment and dual budget bounds [s, 50*s] & s | out."""
    from tasks.dungeon.repeat import SERVER_REPEAT_LEIF_MAX

    edge_values: list[Any] = [
        None,
        "",
        "abc",
        "12",
        "-7",
        "0",
        "999",
        -1000,
        -1,
        0,
        1,
        2,
        3,
        49,
        50,
        51,
        99,
        100,
        101,
        200,
        10**6,
        3.9,
        True,
        False,
    ]
    random_values = [rng.randint(-500, 500) for _ in range(300)]
    checked = 0

    for domain, grade, expected_step in (
        ("Hunt", "Hell", 1),
        ("SpiritAltar", "Hell", 1),
        ("Episode4", "Normal", 1),
        ("Hunt", "Dimensional", 2),
    ):
        for raw in edge_values + random_values:
            h = _build_repeat_harness(
                domain=domain,
                grade=grade,
                Combat_RepeatCombatLeifCount=raw,
            )
            step = h._repeat_leif_step()
            if step != expected_step:
                raise InvariantFailure(f"step mismatch for {domain}/{grade}: {step} != {expected_step}")
            budget_max = h._repeat_leif_budget_max()
            if budget_max != SERVER_REPEAT_LEIF_MAX * step:
                raise InvariantFailure(f"budget_max mismatch: {budget_max} != {50 * step}")
            out = h._repeat_combat_leif_count()
            if not (step <= out <= 50 * step and out % step == 0):
                raise InvariantFailure(
                    f"I-R1 violated: domain={domain}/{grade} step={step} raw={raw!r} -> out={out}"
                )
            # Dimensional odd budget > 2 must round DOWN (never overshoot requested budget)
            if (
                step == 2
                and isinstance(raw, int)
                and not isinstance(raw, bool)
                and 3 <= raw <= 100
                and raw % 2 == 1
                and out != raw - 1
            ):
                raise InvariantFailure(f"Odd dimensional budget {raw} did not round down: got {out}")
            checked += 1

    # General s >= 1 algebraic verification for formula max(count, s) // s * s
    for s in range(1, 21):
        for count in range(1, 50 * s + 1):
            out = max(count, s) // s * s
            if not (s <= out <= 50 * s and out % s == 0):
                raise InvariantFailure(f"General s={s}, count={count} -> out={out}")
            checked += 1

    return f"checked {checked} cases (step in {{1,2}} + general s in [1..20])"


def verify_i_r2(rng: random.Random) -> str:
    """I-R2: Floor-alignment order preservation & target bounds in _ensure_repeat_leif_count."""
    checked = 0
    # Exhaustive check for step in {1, 2, 3, 5}
    for s in (1, 2, 3, 5):
        counter_max = 100 * s
        # Exhaustive over representative m values (including non-multiples of s)
        m_values = range(s, min(counter_max, 40 * s) + 1)
        for m in m_values:
            m_prime = m // s * s
            for c in range(s, m + 1, s):
                if not (s <= c <= m_prime <= m and m_prime % s == 0):
                    raise InvariantFailure(f"Order lost: s={s}, c={c}, m={m}, m'={m_prime}")
                for req in (-10, 0, 1, s, c, m_prime - 1, m_prime, m, counter_max + 50):
                    target = min(max(req, s), m_prime) // s * s
                    if not (s <= target <= m_prime and target % s == 0):
                        raise InvariantFailure(
                            f"Target invalid: s={s}, c={c}, m={m}, req={req} -> target={target}"
                        )
                    checked += 1

    # Direct execution against _ensure_repeat_leif_count for step=1 and step=2
    for domain, grade, s in (("Hunt", "Hell", 1), ("Hunt", "Dimensional", 2)):
        counter_max = 100 * s
        h = _build_repeat_harness(domain=domain, grade=grade)
        # Invalid OCR counters must be rejected with False and zero clicks
        invalid_pairs = [
            (0, 50),
            (-s, 50),
            (s, counter_max + 1),
            (10 * s, 9 * s),
        ]
        if s == 2:
            invalid_pairs.extend([(1, 74), (3, 100), (75, 200)])
        for c, m in invalid_pairs:
            h._ocr_counter = (c, m)
            h._actions.clear()
            if h._ensure_repeat_leif_count(requested=10 * s) is not False or h._actions:
                raise InvariantFailure(f"Invalid OCR ({c}/{m}, step={s}) was not rejected cleanly")
            checked += 1

        # Valid OCR counters with odd/even m: when c == target, returns True and records prepared count
        for _ in range(200):
            m = rng.randint(s, counter_max)
            m_prime = m // s * s
            c = rng.randrange(s, m_prime + 1, s)
            req = rng.randint(-5, counter_max + 20)
            expected_target = min(max(req, s), m_prime) // s * s
            h._ocr_counter = (c, m)
            h._actions.clear()
            done = h._ensure_repeat_leif_count(requested=req)
            if c == expected_target:
                if not done or h._repeat_combat_prepared_leif_count != expected_target:
                    raise InvariantFailure(f"Expected ready at c={c}, m={m}, req={req}")
            else:
                if done:
                    raise InvariantFailure(f"Premature ready at c={c} != target={expected_target}")
                if not h._actions:
                    raise InvariantFailure(f"No action emitted for c={c} -> target={expected_target}")
            checked += 1

    return f"checked {checked} algebraic + live _ensure_repeat_leif_count transitions"


def verify_i_r3(rng: random.Random) -> str:
    """I-R3: Shortcut router optimality, 2-phase termination, and step <= 0 guard."""
    from tasks.dungeon.repeat import plan_server_repeat_counter_action

    # Guard: step <= 0 must raise ValueError
    for bad_step in (-10, -2, -1, 0):
        try:
            plan_server_repeat_counter_action(2, 4, 10, step=bad_step)
        except ValueError:
            pass
        else:
            raise InvariantFailure(f"step={bad_step} did not raise ValueError")

    checked = 4
    # Exhaustive check for small grids + randomized large grids up to counter_max=200
    for s in (1, 2, 3):
        for k_max in (1, 2, 5, 10, 25):
            m = k_max * s
            for c in range(s, m + 1, s):
                for t in range(s, m + 1, s):
                    action = plan_server_repeat_counter_action(c, t, m, step=s)
                    costs = {
                        "adjust": abs(t - c) // s,
                        "minimum": 1 + (t - s) // s,
                        "maximum": 1 + (m - t) // s,
                    }
                    min_cost = min(costs.values())
                    if min_cost < 0 or costs[action] != min_cost:
                        raise InvariantFailure(
                            f"Non-optimal action {action} for c={c},t={t},m={m},s={s}: {costs}"
                        )
                    # Simulate state machine to verify <= 2 phases and exact optimal clicks
                    cur = c
                    total_clicks = 0
                    phases = 0
                    while cur != t:
                        phases += 1
                        if phases > 2:
                            raise InvariantFailure(
                                f"Oscillation / >2 phases for c={c},t={t},m={m},s={s}"
                            )
                        act = plan_server_repeat_counter_action(cur, t, m, step=s)
                        if act == "minimum":
                            cur = s
                            total_clicks += 1
                        elif act == "maximum":
                            cur = m
                            total_clicks += 1
                        else:
                            total_clicks += abs(t - cur) // s
                            cur = t
                    if total_clicks != min_cost:
                        raise InvariantFailure(
                            f"Simulated clicks {total_clicks} != min_cost {min_cost} for c={c},t={t},m={m},s={s}"
                        )
                    checked += 1

    for _ in range(1000):
        s = rng.choice((1, 2, 4, 5))
        m = rng.randint(1, 100) * s
        c = rng.randrange(s, m + 1, s)
        t = rng.randrange(s, m + 1, s)
        act = plan_server_repeat_counter_action(c, t, m, step=s)
        costs = {
            "adjust": abs(t - c) // s,
            "minimum": 1 + (t - s) // s,
            "maximum": 1 + (m - t) // s,
        }
        if costs[act] != min(costs.values()):
            raise InvariantFailure(f"Random counterexample: c={c},t={t},m={m},s={s} -> {act}")
        checked += 1

    return f"checked {checked} exhaustive + simulated 2-phase trajectories (step <= 0 guarded)"


def verify_i_r4(rng: random.Random) -> str:
    """I-R4: Stamina conservation, negative maximum fix, and dimensional zero-deduction."""
    from tasks.dungeon.burnout import SERVER_REPEAT_LEIF_STAMINA
    from tasks.dungeon.repeat import (
        calculate_server_repeat_leif_count,
        calculate_server_repeat_stamina_budget,
    )

    checked = 0
    # Negative maximum counterexample regression check
    for stam in (-500, -1, 0, 79, 80, 160, 5000):
        for mx in (-100, -1, 0, 1, 50, 100):
            leifs = calculate_server_repeat_leif_count(stam, maximum=mx)
            if leifs < 0 or leifs > max(mx, 0) or leifs * SERVER_REPEAT_LEIF_STAMINA > max(stam, 0):
                raise InvariantFailure(
                    f"calculate_server_repeat_leif_count({stam}, {mx}) = {leifs} violated bounds"
                )
            checked += 1

    # Conservation law: reserved + fast == max(stamina, 0)
    for _ in range(500):
        stam = rng.randint(-200, 10000)
        leif_count = rng.randint(-20, 200)
        for prio in (False, True):
            reserved, fast = calculate_server_repeat_stamina_budget(stam, leif_count, prio)
            expected_total = max(stam, 0)
            if reserved < 0 or fast < 0 or reserved + fast != expected_total:
                raise InvariantFailure(
                    f"Conservation violated: stam={stam}, leifs={leif_count}, prio={prio} -> ({reserved}, {fast})"
                )
            if not prio and reserved != 0:
                raise InvariantFailure(f"Non-zero reserve when prioritize_stamina=False: {reserved}")
            checked += 1

    # Dimensional Hunt (step=2) NEVER reserves ordinary stamina
    dim_harness = _build_repeat_harness(domain="Hunt", grade="Dimensional", Combat_RepeatCombatLeifCount=100)
    for stam in (-10, 0, 80, 320, 4000):
        for leif_count in (0, 2, 50, 100):
            for prio in (False, True):
                reserved, fast = dim_harness._server_repeat_stamina_budget(stam, leif_count, prio)
                if reserved != 0 or fast != max(stam, 0):
                    raise InvariantFailure(
                        f"Dimensional reserved stamina! stam={stam}, leifs={leif_count}, prio={prio} -> ({reserved}, {fast})"
                    )
                checked += 1

    # _server_repeat_target_leif_count on Dimensional ignores stamina & burnout
    dim_burnout = _build_repeat_harness(
        domain="Hunt",
        grade="Dimensional",
        burnout=True,
        Combat_RepeatCombatLeifCount=37,
    )
    if dim_burnout._server_repeat_target_leif_count(stamina=0) != 36:
        raise InvariantFailure("Dimensional target unexpectedly depended on burnout/stamina")
    checked += 1

    return f"checked {checked} budget conservation & dimensional non-deduction cases"


def verify_i_r5(_rng: random.Random) -> str:
    """I-R5: Dual-ceiling invariant (budget=50*step vs OCR counter=100*step)."""
    from tasks.dungeon.repeat import (
        SERVER_REPEAT_COUNTER_MAX_PER_STEP,
        SERVER_REPEAT_LEIF_MAX,
    )

    if SERVER_REPEAT_LEIF_MAX != 50 or SERVER_REPEAT_COUNTER_MAX_PER_STEP != 100:
        raise InvariantFailure(
            f"Unexpected constants: LEIF_MAX={SERVER_REPEAT_LEIF_MAX}, COUNTER_MAX_PER_STEP={SERVER_REPEAT_COUNTER_MAX_PER_STEP}"
        )

    normal = _build_repeat_harness(domain="Hunt", grade="Hell", Combat_RepeatCombatLeifCount=999)
    dim = _build_repeat_harness(domain="Hunt", grade="Dimensional", Combat_RepeatCombatLeifCount=999)
    if (normal._repeat_leif_budget_max(), normal._repeat_leif_counter_max()) != (50, 100):
        raise InvariantFailure("Normal step=1 ceilings mismatch")
    if (dim._repeat_leif_budget_max(), dim._repeat_leif_counter_max()) != (100, 200):
        raise InvariantFailure("Dimensional step=2 ceilings mismatch")

    # Dimensional Hunt must NEVER falsely reject legitimate maximums 74, 100, 150, 200 (or odd 75 -> 74)
    checked = 0
    for maximum in (74, 75, 100, 150, 199, 200):
        aligned_max = maximum // 2 * 2
        dim._ocr_counter = (aligned_max, maximum)
        dim._actions.clear()
        if not dim._ensure_repeat_leif_count(requested=aligned_max):
            raise InvariantFailure(f"Dimensional falsely rejected legitimate counter {aligned_max}/{maximum}")
        if dim._repeat_combat_prepared_leif_count != aligned_max:
            raise InvariantFailure(f"Unexpected prepared count for {aligned_max}/{maximum}")
        checked += 1

    # Over-ceiling OCR misreads (e.g. missed slash 2/200 -> 2200, or 202 > 200) must be rejected
    for bad_max in (201, 202, 2200):
        dim._ocr_counter = (2, bad_max)
        dim._actions.clear()
        if dim._ensure_repeat_leif_count(requested=2) is not False or dim._actions:
            raise InvariantFailure(f"Dimensional accepted over-ceiling OCR 2/{bad_max}")
        checked += 1

    return f"checked dual ceilings (50/100 for s=1; 100/200 for s=2) and {checked} Dimensional OCR cases"


# ---------------------------------------------------------------------------
# Domain 2: Combat auto-gear-sort schema & geometry invariants (I-C1 .. I-C3)
# ---------------------------------------------------------------------------


def verify_i_c1(_rng: random.Random) -> str:
    """I-C1: 1-to-1 bijection of all 10 RepeatCombat* keys across args.json, config_generated, and repeat.py."""
    args_path = ROOT_DIR / "module" / "config" / "argument" / "args.json"
    args_json = json.loads(args_path.read_text(encoding="utf-8"))
    combat_group = args_json["Combat"]["Combat"]
    repeat_keys = {k: v for k, v in combat_group.items() if k.startswith("RepeatCombat")}

    expected_keys = {
        "RepeatCombatLeifCount",
        "RepeatCombatPrioritizeStamina",
        "RepeatCombatGearMode",
        "RepeatCombatEquipmentScore",
        "RepeatCombatHeroSpeedFilter",
        "RepeatCombatHeroSpeed",
        "RepeatCombatLegendarySpeedFilter",
        "RepeatCombatLegendarySpeed",
        "RepeatCombatFlatMainStatExceptSpeed",
        "RepeatCombatExcludeOtherworldLegendary",
    }
    if set(repeat_keys.keys()) != expected_keys:
        raise InvariantFailure(
            f"RepeatCombat* key drift: actual={sorted(repeat_keys.keys())} vs expected={sorted(expected_keys)}"
        )

    # Verify config_generated.py defaults match args.json exactly
    from module.config.config_generated import GeneratedConfig

    for key, spec in repeat_keys.items():
        attr = f"Combat_{key}"
        if not hasattr(GeneratedConfig, attr):
            raise InvariantFailure(f"GeneratedConfig missing {attr}")
        gen_val = getattr(GeneratedConfig, attr)
        if gen_val != spec["value"] or type(gen_val) is not type(spec["value"]):
            raise InvariantFailure(f"Default mismatch on {attr}: generated={gen_val!r} vs args.json={spec['value']!r}")
        if "option" in spec and spec["value"] not in spec["option"]:
            raise InvariantFailure(f"Default {spec['value']!r} not in options {spec['option']!r} for {key}")

    # Verify every key is referenced in tasks/dungeon/repeat.py and defaults match runtime getters
    repeat_src = (ROOT_DIR / "tasks" / "dungeon" / "repeat.py").read_text(encoding="utf-8")
    for key in expected_keys:
        if key not in repeat_src:
            raise InvariantFailure(f"Key {key} not referenced in tasks/dungeon/repeat.py")

    h = _build_repeat_harness(domain="Hunt", grade="Hell", burnout=False)
    runtime_defaults = {
        "RepeatCombatLeifCount": h._repeat_combat_leif_count(),
        "RepeatCombatPrioritizeStamina": h._repeat_prioritize_stamina(),
        "RepeatCombatGearMode": h._repeat_gear_mode(),
        "RepeatCombatEquipmentScore": h._repeat_equipment_score(),
        "RepeatCombatHeroSpeed": h._repeat_hero_speed(),
        "RepeatCombatLegendarySpeed": h._repeat_legendary_speed(),
    }
    for key, val in runtime_defaults.items():
        if val != repeat_keys[key]["value"]:
            raise InvariantFailure(f"Runtime fallback mismatch for {key}: {val!r} != {repeat_keys[key]['value']!r}")

    return f"verified all {len(expected_keys)} RepeatCombat* keys across args.json, GeneratedConfig, and repeat.py"


def verify_i_c2(_rng: random.Random) -> str:
    """I-C2: REPEAT_SLIDER_GEOMETRY stop counts (6/3/4) match args.json options & click boxes stay in-bounds."""
    from tasks.dungeon.assets.assets_dungeon_repeat_gear import (
        HERO_SPEED_FILTER_OFF,
        HERO_SPEED_FILTER_ON,
        LEGENDARY_SPEED_FILTER_OFF,
        LEGENDARY_SPEED_FILTER_ON,
    )
    from tasks.dungeon.repeat import CombatRepeatMixin

    args_json = json.loads((ROOT_DIR / "module" / "config" / "argument" / "args.json").read_text(encoding="utf-8"))
    combat_group = args_json["Combat"]["Combat"]

    slider_to_arg = {
        "equipment_score": ("RepeatCombatEquipmentScore", 6, ()),
        "hero_speed": ("RepeatCombatHeroSpeed", 3, (HERO_SPEED_FILTER_ON, HERO_SPEED_FILTER_OFF)),
        "legendary_speed": ("RepeatCombatLegendarySpeed", 4, (LEGENDARY_SPEED_FILTER_ON, LEGENDARY_SPEED_FILTER_OFF)),
    }
    if set(CombatRepeatMixin.REPEAT_SLIDER_GEOMETRY.keys()) != set(slider_to_arg.keys()):
        raise InvariantFailure("REPEAT_SLIDER_GEOMETRY keys drifted from audited set")

    for slider_key, (arg_name, expected_len, forbidden_toggles) in slider_to_arg.items():
        slider, left_inset, right_inset, count = CombatRepeatMixin.REPEAT_SLIDER_GEOMETRY[slider_key]
        options = combat_group[arg_name]["option"]
        if count != expected_len or len(options) != count:
            raise InvariantFailure(
                f"Slider {slider_key} count={count} vs {arg_name} len(option)={len(options)} (expected {expected_len})"
            )
        points = CombatRepeatMixin._repeat_slider_points(slider_key)
        if len(points) != count:
            raise InvariantFailure(f"_repeat_slider_points({slider_key}) returned {len(points)} != {count}")
        sx1, sy1, sx2, sy2 = slider.area
        prev_x = -1
        for idx, pt in enumerate(points):
            px1, py1, px2, py2 = pt.area
            cx = (px1 + px2) // 2
            if cx <= prev_x:
                raise InvariantFailure(f"Slider {slider_key} point {idx} not strictly monotonic: {cx} <= {prev_x}")
            prev_x = cx
            if not (sx1 <= px1 and px2 <= sx2 and sy1 <= py1 and py2 <= sy2):
                raise InvariantFailure(
                    f"Slider {slider_key} point {idx} box {pt.area} spills outside track {slider.area}"
                )
            for toggle in forbidden_toggles:
                tx1, ty1, tx2, ty2 = toggle.area
                if px1 < tx2 and tx1 < px2 and py1 < ty2 and ty1 < py2:
                    raise InvariantFailure(
                        f"Slider {slider_key} point {idx} overlaps filter toggle {toggle.name}"
                    )
        # Endpoint exactness check
        if points[0].area[0] + 2 != sx1 + left_inset or points[-1].area[0] + 2 != sx2 - right_inset:
            raise InvariantFailure(f"Slider {slider_key} endpoints do not match exact insets")

    # Also verify RepeatCombatGearMode options match _repeat_gear_mode allowed set
    gear_options = set(combat_group["RepeatCombatGearMode"]["option"])
    if gear_options != {"Sell", "Extract"}:
        raise InvariantFailure(f"GearMode options drifted: {gear_options}")

    return "verified slider cardinalities (6/3/4 == args.json), strict monotonicity, and zero filter-toggle overlap"


def verify_i_c3(_rng: random.Random) -> str:
    """I-C3: Config-layer vs runtime-layer validation boundary for RepeatCombat* keys."""
    from module.local_api.server import _load_meta, _prepare_config_updates

    args_json = _load_meta(ROOT_DIR / "module" / "config" / "argument" / "args.json")

    # Select fields must reject out-of-option values at config layer
    invalid_selects = [
        {"Combat.Combat.RepeatCombatGearMode": "Destroy"},
        {"Combat.Combat.RepeatCombatEquipmentScore": 29},
        {"Combat.Combat.RepeatCombatHeroSpeed": 5},
        {"Combat.Combat.RepeatCombatLegendarySpeed": 6},
    ]
    for payload in invalid_selects:
        try:
            _prepare_config_updates(payload, args_json)
        except ValueError:
            pass
        else:
            raise InvariantFailure(f"Config layer accepted invalid select payload: {payload}")

    # RepeatCombatLeifCount is type=input without min/max: config layer accepts any int, rejects non-int
    for bad in ("abc", True, 1.5, None):
        try:
            _prepare_config_updates({"Combat.Combat.RepeatCombatLeifCount": bad}, args_json)
        except ValueError:
            pass
        else:
            raise InvariantFailure(f"Config layer accepted non-int RepeatCombatLeifCount={bad!r}")

    for extreme in (-5, 0, 150):
        prepared = _prepare_config_updates({"Combat.Combat.RepeatCombatLeifCount": extreme}, args_json)
        if prepared[0][1] != extreme:
            raise InvariantFailure(f"Unexpected coercion for RepeatCombatLeifCount={extreme}")
        # Runtime layer MUST clamp and step-align any config-layer extreme safely
        for domain, grade, step in (("Hunt", "Hell", 1), ("Hunt", "Dimensional", 2)):
            h = _build_repeat_harness(domain=domain, grade=grade, Combat_RepeatCombatLeifCount=extreme)
            out = h._repeat_combat_leif_count()
            if not (step <= out <= 50 * step and out % step == 0):
                raise InvariantFailure(f"Runtime failed to clamp extreme={extreme} (step={step}) -> {out}")

    # Runtime fallback for corrupted manually-edited GearMode / Speed
    h_bad = _build_repeat_harness(
        Combat_RepeatCombatGearMode="InvalidMode",
        Combat_RepeatCombatEquipmentScore="bad",
        Combat_RepeatCombatHeroSpeed="bad",
        Combat_RepeatCombatLegendarySpeed="bad",
    )
    if (
        h_bad._repeat_gear_mode() != "Extract"
        or h_bad._repeat_equipment_score() != 28
        or h_bad._repeat_hero_speed() != 4
        or h_bad._repeat_legendary_speed() != 4
    ):
        raise InvariantFailure("Runtime fallback failed on corrupted config values")

    return "verified config-layer select enforcement, input boundary (-5/0/150) runtime clamping, and fallbacks"


# ---------------------------------------------------------------------------
# Domain 3: module/local_api invariants (I-A1 .. I-A6)
# ---------------------------------------------------------------------------


def _raw_http_request(host: str, port: int, method: str, path: str, headers: dict[str, str], body: bytes = b"") -> int:
    conn = http.client.HTTPConnection(host, port, timeout=5.0)
    try:
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for k, v in headers.items():
            conn.putheader(k, v)
        if body:
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        resp = conn.getresponse()
        resp.read()
        return resp.status
    finally:
        conn.close()


def verify_i_a1(_rng: random.Random) -> str:
    """I-A1: Loopback bind isolation, proxy header rejection, Host check, constant-time Bearer token."""
    from module.local_api.server import LocalApiServer

    token = "inv-secret-token-0123456789abcdef"
    for bad_host in ("0.0.0.0", "::", "192.168.1.10", "example.com", ""):
        try:
            LocalApiServer(host=bad_host, port=0, token=token)
        except ValueError:
            pass
        else:
            raise InvariantFailure(f"LocalApiServer allowed non-loopback host {bad_host!r}")

    for bad_token in ("", "   "):
        try:
            LocalApiServer(host="127.0.0.1", port=0, token=bad_token)
        except ValueError:
            pass
        else:
            raise InvariantFailure(f"LocalApiServer allowed empty token {bad_token!r}")

    # Static AST check: ensure hmac.compare_digest is used in _check_auth
    srv_src = (ROOT_DIR / "module" / "local_api" / "server.py").read_text(encoding="utf-8")
    if "hmac.compare_digest" not in srv_src:
        raise InvariantFailure("server.py does not use hmac.compare_digest for token comparison")

    srv = LocalApiServer(host="127.0.0.1", port=0, token=token)
    srv.start()
    try:
        host, port = srv.address
        # Valid request -> 200
        if _raw_http_request(host, port, "GET", "/api/v1/health", {"Host": f"127.0.0.1:{port}", "Authorization": f"Bearer {token}"}) != 200:
            raise InvariantFailure("Valid loopback request did not return 200")
        if _raw_http_request(host, port, "GET", "/api/v1/health", {"Host": f"[::1]:{port}", "Authorization": f"Bearer {token}"}) != 200:
            raise InvariantFailure("Valid IPv6 Host header did not return 200")
        # Missing / empty Host -> 403
        for bad_hdrs in (
            {"Authorization": f"Bearer {token}"},
            {"Host": "", "Authorization": f"Bearer {token}"},
            {"Host": "evil.example:22670", "Authorization": f"Bearer {token}"},
            {"Host": f"127.0.0.1:{port}", "Authorization": f"Bearer {token}", "X-Forwarded-For": "1.2.3.4"},
            {"Host": f"127.0.0.1:{port}", "Authorization": f"Bearer {token}", "X-Forwarded-Host": "evil.com"},
            {"Host": f"127.0.0.1:{port}", "Authorization": f"Bearer {token}", "X-Real-IP": "1.2.3.4"},
            {"Host": f"127.0.0.1:{port}", "Authorization": f"Bearer {token}", "Forwarded": "for=1.2.3.4"},
        ):
            code = _raw_http_request(host, port, "GET", "/api/v1/health", bad_hdrs)
            if code != 403:
                raise InvariantFailure(f"Expected 403 for headers={bad_hdrs}, got {code}")
        # Missing / wrong Bearer token -> 401
        for bad_auth in (
            {"Host": f"127.0.0.1:{port}"},
            {"Host": f"127.0.0.1:{port}", "Authorization": "Basic dXNlcjpwYXNz"},
            {"Host": f"127.0.0.1:{port}", "Authorization": "Bearer wrong-token"},
        ):
            code = _raw_http_request(host, port, "GET", "/api/v1/health", bad_auth)
            if code != 401:
                raise InvariantFailure(f"Expected 401 for auth headers={bad_auth}, got {code}")
    finally:
        srv.stop()

    return "verified loopback bind, 4 proxy headers, empty/spoofed Host 403, and hmac.compare_digest 401"


def verify_i_a2(_rng: random.Random) -> str:
    """I-A2: Static AST lock partial-order / DAG verification (deadlock freedom)."""
    srv_path = ROOT_DIR / "module" / "local_api" / "server.py"
    tree = ast.parse(srv_path.read_text(encoding="utf-8"), filename=str(srv_path))

    # Build function -> directly acquired locks & direct calls inside each lock scope
    known_locks = {"_SERVER_LOCK", "_CONFIG_LOCK", "_RUN_LOCK", "_CACHE_LOCK"}
    func_locks: dict[str, set[str]] = {}
    lock_edges: set[tuple[str, str]] = set()
    calls_under_lock: dict[str, set[str]] = {lk: set() for lk in known_locks}

    def _with_lock_names(node: ast.With) -> list[str]:
        found: list[str] = []
        for item in node.items:
            if isinstance(item.context_expr, ast.Name) and item.context_expr.id in known_locks:
                found.append(item.context_expr.id)
        return found

    def _visit(node: ast.AST, fn_name: str, active_locks: list[str]) -> None:
        if isinstance(node, ast.With):
            entered = _with_lock_names(node)
            for outer in active_locks:
                for inner in entered:
                    lock_edges.add((outer, inner))
            for lk in entered:
                func_locks.setdefault(fn_name, set()).add(lk)
            next_locks = active_locks + entered
            for child in node.body:
                _visit(child, fn_name, next_locks)
            return
        if isinstance(node, ast.Call) and active_locks:
            callee = None
            if isinstance(node.func, ast.Name):
                callee = node.func.id
            elif isinstance(node.func, ast.Attribute):
                callee = node.func.attr
            if callee:
                for lk in active_locks:
                    calls_under_lock[lk].add(callee)
        for child in ast.iter_child_nodes(node):
            _visit(child, fn_name, active_locks)

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _visit(node, node.name, [])
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    _visit(item, f"{node.name}.{item.name}", [])

    # Expand transitive lock edges through helper function calls inside lock scopes
    for lk, callees in calls_under_lock.items():
        for callee in callees:
            for nested_lk in func_locks.get(callee, ()):
                lock_edges.add((lk, nested_lk))

    # Cycle detection (DFS 3-color)
    color: dict[str, int] = {lk: 0 for lk in known_locks}

    def _has_cycle(u: str) -> bool:
        color[u] = 1
        for a, b in lock_edges:
            if a != u:
                continue
            if color[b] == 1 or (color[b] == 0 and _has_cycle(b)):
                return True
        color[u] = 2
        return False

    for lk in known_locks:
        if color[lk] == 0 and _has_cycle(lk):
            raise InvariantFailure(f"Cycle detected in lock graph: edges={sorted(lock_edges)}")

    if lock_edges != {("_RUN_LOCK", "_CONFIG_LOCK")}:
        raise InvariantFailure(f"Unexpected lock acquisition edges: {sorted(lock_edges)}")

    return f"verified strict lock DAG: edges={sorted(lock_edges)}, leaf locks={{_CONFIG_LOCK, _CACHE_LOCK, _SERVER_LOCK}}"


def verify_i_a3(_rng: random.Random) -> str:
    """I-A3: Atomic config write/read under concurrency, empty nested rejection, pre-validation before stop, idempotency."""
    from module.local_api.server import (
        _apply_prepared_updates,
        _load_meta,
        _prepare_config_updates,
        run_task_action,
        update_config_data,
    )
    from module.webui.process_manager import ProcessManager

    args_json = _load_meta(ROOT_DIR / "module" / "config" / "argument" / "args.json")

    # Empty dict and empty nested dict rejected
    for bad in ({}, {"Combat": {}}, {"Combat": {"Combat": {}}}, {"Combat..RepeatCombatLeifCount": 2}, {"A.B": 1}):
        try:
            _prepare_config_updates(bad, args_json)
        except ValueError:
            pass
        else:
            raise InvariantFailure(f"_prepare_config_updates accepted malformed payload: {bad!r}")

    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = Path(tmpdir) / "inv_cfg.json"
        template = json.loads((ROOT_DIR / "config" / "template.json").read_text(encoding="utf-8"))
        cfg_path.write_text(json.dumps(template), encoding="utf-8")

        fake_mgr = _FakeManager("inv_cfg")
        fake_mgr.start("Episode")

        with (
            patch("module.local_api.server._list_instances", return_value=["inv_cfg"]),
            patch("module.local_api.server.filepath_config", return_value=str(cfg_path)),
            patch.object(ProcessManager, "get_manager", return_value=fake_mgr),
            patch.dict(ProcessManager._processes, {"inv_cfg": fake_mgr}, clear=True),
        ):
            # Pre-validation before mgr.stop(): bad updates must NOT stop running task
            for bad_upd in ({}, {"Combat": {}}, {"NoSuch.Group.Arg": 1}):
                try:
                    run_task_action("inv_cfg", "Arena", replace_running=True, updates=bad_upd)
                except ValueError:
                    pass
                else:
                    raise InvariantFailure(f"run_task_action accepted invalid updates={bad_upd!r}")
                if not fake_mgr.alive or fake_mgr.stop_calls != 0:
                    raise InvariantFailure("Invalid updates stopped the running manager!")

            # Idempotency: applying identical updates twice yields identical persisted JSON
            upd = {"Combat.Combat.RepeatCombatGearMode": "Sell", "Combat.Combat.RepeatCombatEquipmentScore": 30}
            r1 = update_config_data("inv_cfg", upd)
            snap1 = cfg_path.read_text(encoding="utf-8")
            r2 = update_config_data("inv_cfg", upd)
            snap2 = cfg_path.read_text(encoding="utf-8")
            if r1 != r2 or snap1 != snap2:
                raise InvariantFailure("Config update is not idempotent")

            # Concurrency stress: parallel writers + readers never observe torn JSON or PermissionError
            stop_evt = threading.Event()
            read_errors: list[Exception] = []

            def _reader() -> None:
                from module.local_api.server import _read_config_raw

                while not stop_evt.is_set():
                    try:
                        data = _read_config_raw("inv_cfg")
                        if not isinstance(data, dict) or "Combat" not in data:
                            read_errors.append(RuntimeError("Corrupted config snapshot"))
                    except Exception as exc:  # noqa: BLE001
                        read_errors.append(exc)

            def _writer(val: int) -> None:
                prep = _prepare_config_updates({"Combat.Combat.RepeatCombatLeifCount": val}, args_json)
                _apply_prepared_updates("inv_cfg", prep)

            reader_t = threading.Thread(target=_reader, daemon=True)
            reader_t.start()
            try:
                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                    futs = [pool.submit(_writer, i) for i in range(1, 25)]
                    for fut in futs:
                        fut.result()
            finally:
                stop_evt.set()
                reader_t.join(timeout=2)

            if read_errors:
                raise InvariantFailure(f"Concurrent atomic read/write errors: {read_errors[:3]}")
            final_val = json.loads(cfg_path.read_text(encoding="utf-8"))["Combat"]["Combat"]["RepeatCombatLeifCount"]
            if not (1 <= final_val <= 24):
                raise InvariantFailure(f"Unexpected final value after concurrent writes: {final_val}")

    return "verified empty-nested rejection, pre-stop validation, idempotency, and 24-write concurrent atomic R/W"


def verify_i_a4(_rng: random.Random) -> str:
    """I-A4: client.run_task(updates={}) pass-through consistency & parse_kv_pairs type hygiene."""
    from module.local_api.client import LocalApiClient, LocalApiError, parse_kv_pairs
    from module.local_api.server import LocalApiServer
    from module.webui.process_manager import ProcessManager

    parsed = parse_kv_pairs(
        [
            "A.B.Int=42",
            "A.B.Neg=-7",
            "A.B.Zero=0",
            "A.B.LeadingZero=007",
            "A.B.Nan=nan",
            "A.B.Inf=inf",
            "A.B.DoubleDash=--1",
            "A.B.BoolT=true",
            "A.B.BoolF=false",
            "A.B.Empty=",
        ]
    )
    expected = {
        "A.B.Int": 42,
        "A.B.Neg": -7,
        "A.B.Zero": 0,
        "A.B.LeadingZero": "007",
        "A.B.Nan": "nan",
        "A.B.Inf": "inf",
        "A.B.DoubleDash": "--1",
        "A.B.BoolT": True,
        "A.B.BoolF": False,
        "A.B.Empty": "",
    }
    if parsed != expected:
        raise InvariantFailure(f"parse_kv_pairs mismatch: {parsed!r} != {expected!r}")

    token = "inv-client-token-0123456789abcdef"
    srv = LocalApiServer(host="127.0.0.1", port=0, token=token)
    srv.start()
    fake_mgr = _FakeManager("e7_global")
    try:
        client = LocalApiClient(base_url=srv.url, token=token)
        with (
            patch.object(ProcessManager, "get_manager", return_value=fake_mgr),
            patch.dict(ProcessManager._processes, {"e7_global": fake_mgr}, clear=True),
            patch("module.local_api.server._list_instances", return_value=["e7_global"]),
        ):
            # updates={} MUST be forwarded (not dropped as falsy) and rejected with 400
            try:
                client.run_task("Episode", config="e7_global", updates={})
            except LocalApiError as exc:
                if exc.status != 400:
                    raise InvariantFailure(f"Expected 400 for client.run_task(updates={{}}), got {exc.status}") from exc
            else:
                raise InvariantFailure("client.run_task(updates={}) silently succeeded instead of returning 400")
            if fake_mgr.started_funcs:
                raise InvariantFailure("client.run_task(updates={}) started task despite empty updates")
        client.close()
    finally:
        srv.stop()

    return "verified client.run_task(updates={}) -> 400 pass-through and parse_kv_pairs edge-case preservation"


def verify_i_a5(_rng: random.Random) -> str:
    """I-A5: Path traversal defense, body size/type limits, and log lines [1, 500] clamping."""
    from module.local_api.client import LocalApiClient, LocalApiError
    from module.local_api.server import LocalApiServer, _read_tail_lines

    token = "inv-sec-token-0123456789abcdef01"
    srv = LocalApiServer(host="127.0.0.1", port=0, token=token)
    srv.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        client = LocalApiClient(base_url=srv.url, token=token)
        # Path traversal & oversized config names -> 400
        for bad_cfg in ("../deploy", "..\\deploy", "a/b", "e7.json", "x" * 65, "a b"):
            try:
                client.get_config(config=bad_cfg)
            except LocalApiError as exc:
                if exc.status != 400:
                    raise InvariantFailure(f"Expected 400 for bad config {bad_cfg!r}, got {exc.status}") from exc
            else:
                raise InvariantFailure(f"Path traversal config {bad_cfg!r} was not rejected")

        # Non-object JSON body -> 400
        req_arr = urllib.request.Request(
            f"{srv.url}/api/v1/config",
            data=b"[1, 2, 3]",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            method="PATCH",
        )
        try:
            opener.open(req_arr)
        except urllib.error.HTTPError as exc:
            if exc.code != 400:
                raise InvariantFailure(f"Expected 400 for array body, got {exc.code}") from exc
        else:
            raise InvariantFailure("Array JSON body accepted")

        # >1 MiB payload -> 400
        host, port = srv.address
        big_status = _raw_http_request(
            host,
            port,
            "PATCH",
            "/api/v1/config",
            {
                "Host": f"127.0.0.1:{port}",
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Content-Length": str(1024 * 1024 + 1),
            },
        )
        if big_status != 400:
            raise InvariantFailure(f"Expected 400 for >1MiB Content-Length, got {big_status}")

        # Log lines clamping [1, 500] and _read_tail_lines on empty/multi-line file
        with tempfile.TemporaryDirectory() as tmpdir:
            p = Path(tmpdir) / "sample.txt"
            p.write_text("", encoding="utf-8")
            if _read_tail_lines(p, 10) != []:
                raise InvariantFailure("Empty log file did not return []")
            p.write_text("\n".join(f"line-{i}" for i in range(600)) + "\n", encoding="utf-8")
            if len(_read_tail_lines(p, 1)) != 1 or len(_read_tail_lines(p, 500)) != 500:
                raise InvariantFailure("_read_tail_lines returned wrong line count")
        client.close()
    finally:
        srv.stop()

    return "verified config regex/traversal rejection, non-object/>1MiB body 400, and tail-line clamping"


def verify_i_a6(_rng: random.Random) -> str:
    """I-A6: Fail-closed process lifecycle (conflict without replace_running; stop timeout never starts new task)."""
    from module.local_api.server import run_task_action
    from module.webui.process_manager import ProcessManager

    class _StuckManager(_FakeManager):
        def stop(self) -> None:
            self.stop_calls += 1

    with tempfile.TemporaryDirectory() as tmpdir:
        cfg_path = Path(tmpdir) / "inv_life.json"
        template = json.loads((ROOT_DIR / "config" / "template.json").read_text(encoding="utf-8"))
        cfg_path.write_text(json.dumps(template), encoding="utf-8")

        stuck = _StuckManager("inv_life")
        stuck.start("Episode")
        ticks = iter([0.0, 6.0, 7.0])

        with (
            patch("module.local_api.server._list_instances", return_value=["inv_life"]),
            patch("module.local_api.server.filepath_config", return_value=str(cfg_path)),
            patch.object(ProcessManager, "get_manager", return_value=stuck),
            patch.dict(ProcessManager._processes, {"inv_life": stuck}, clear=True),
            patch("module.local_api.server.time.monotonic", side_effect=lambda: next(ticks, 10.0)),
            patch.object(time, "sleep", return_value=None),
        ):
            # Without replace_running -> RuntimeError (409), config untouched
            before = cfg_path.read_text(encoding="utf-8")
            try:
                run_task_action("inv_life", "Arena", replace_running=False, updates={"Episode.Episode.Mode": "Side"})
            except RuntimeError:
                pass
            else:
                raise InvariantFailure("run_task_action started task while alive without replace_running")
            if cfg_path.read_text(encoding="utf-8") != before or stuck.started_funcs != ["Episode"]:
                raise InvariantFailure("Conflict modified config or started new task")

            # Stop timeout -> RuntimeError (409), config untouched, Arena NEVER started
            try:
                run_task_action("inv_life", "Arena", replace_running=True, updates={"Episode.Episode.Mode": "Side"})
            except RuntimeError:
                pass
            else:
                raise InvariantFailure("Stop timeout returned success instead of RuntimeError")
            if cfg_path.read_text(encoding="utf-8") != before or stuck.started_funcs != ["Episode"]:
                raise InvariantFailure("Stop timeout mutated config or started Arena")

    return "verified fail-closed conflict & stop-timeout guards (zero split-brain start or stray config write)"


# ---------------------------------------------------------------------------
# Domain 4: aes_mcp protocol & stdio hygiene invariants (I-M1 .. I-M2)
# ---------------------------------------------------------------------------


def verify_i_m1(_rng: random.Random) -> str:
    """I-M1: MCP JSON-RPC notification silence, non-dict params -32602, and structured tool isError=True."""
    from module.local_api.client import LocalApiClient
    from module.local_api.mcp_server import TOOLS, StdioMcpServer

    dummy_client = LocalApiClient(base_url="http://127.0.0.1:1", token="dummy")
    srv = StdioMcpServer(client=dummy_client)

    # Notifications (no id or id=None) must NEVER produce a reply
    for notif in (
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "aes_status"}},
        {"jsonrpc": "2.0", "id": None, "method": "ping"},
    ):
        if srv.handle_message(notif) is not None:
            raise InvariantFailure(f"Notification produced a reply: {notif!r}")

    # Falsy non-None id (0, "") MUST produce a reply
    for valid_id in (0, ""):
        rep = srv.handle_message({"jsonrpc": "2.0", "id": valid_id, "method": "ping"})
        if rep is None or rep.get("id") != valid_id or "result" not in rep:
            raise InvariantFailure(f"Falsy non-None id {valid_id!r} was not answered properly: {rep!r}")

    # Non-dict params MUST return -32602
    for bad_params in ([], [1, 2], "str", 123, True):
        rep = srv.handle_message({"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": bad_params})
        if not rep or rep.get("error", {}).get("code") != -32602:
            raise InvariantFailure(f"Non-dict params {bad_params!r} did not return -32602: {rep!r}")

    # Unknown method -> -32601
    rep_unk = srv.handle_message({"jsonrpc": "2.0", "id": 11, "method": "does/not_exist"})
    if not rep_unk or rep_unk.get("error", {}).get("code") != -32601:
        raise InvariantFailure(f"Unknown method did not return -32601: {rep_unk!r}")

    # Tool argument type/value errors MUST return structured isError=True (never -32603)
    bad_tool_calls: list[dict[str, Any]] = [
        {"name": "aes_logs", "arguments": {"lines": None}},
        {"name": "aes_logs", "arguments": {"lines": True}},
        {"name": "aes_logs", "arguments": {"lines": False}},
        {"name": "aes_logs", "arguments": {"lines": "50"}},
        {"name": "aes_logs", "arguments": {"lines": 12.5}},
        {"name": "aes_status", "arguments": []},
        {"name": "aes_status", "arguments": "bad"},
        {"name": "aes_status", "arguments": 42},
        {"name": "aes_run_task", "arguments": {}},  # missing required task -> KeyError -> isError
        {"name": "nonexistent_tool", "arguments": {}},
    ]
    for params in bad_tool_calls:
        rep = srv.handle_message({"jsonrpc": "2.0", "id": 20, "method": "tools/call", "params": params})
        if not rep or "error" in rep or not rep.get("result", {}).get("isError"):
            raise InvariantFailure(
                f"Bad tool call {params!r} crashed or missed isError=True: {rep!r}"
            )

    # Parse error on malformed JSON in serve() -> -32700; non-dict JSON ignored cleanly
    stdin = io.StringIO("{not-json\n[1,2,3]\n{\"jsonrpc\":\"2.0\",\"method\":\"notifications/initialized\"}\n{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"ping\"}\n")
    stdout = io.StringIO()
    srv.serve(stdin=stdin, stdout=stdout)
    lines = [json.loads(ln) for ln in stdout.getvalue().splitlines() if ln.strip()]
    if len(lines) != 2 or lines[0]["error"]["code"] != -32700 or lines[1]["id"] != 1:
        raise InvariantFailure(f"Unexpected serve() stream output: {lines!r}")

    # Schema completeness: all 8 tools have additionalProperties=False
    if len(TOOLS) != 8 or any(t["inputSchema"].get("additionalProperties") is not False for t in TOOLS):
        raise InvariantFailure("TOOLS schema invariant broken")

    return "verified notification silence, -32602/-32700/-32601 codes, structured isError=True on all bad tool inputs"


def verify_i_m2(_rng: random.Random) -> str:
    """I-M2: Static AST & subprocess check that aes_mcp/aesctl/client/cli never import module.logger."""
    stdlib_only_files = (
        ROOT_DIR / "aes_mcp.py",
        ROOT_DIR / "aesctl.py",
        ROOT_DIR / "module" / "local_api" / "__init__.py",
        ROOT_DIR / "module" / "local_api" / "client.py",
        ROOT_DIR / "module" / "local_api" / "cli.py",
        ROOT_DIR / "module" / "local_api" / "mcp_server.py",
    )
    allowed_local_prefixes = ("module.local_api.client", "module.local_api.cli", "module.local_api.mcp_server")
    stdlib_names = getattr(sys, "stdlib_module_names", frozenset())

    for path in stdlib_only_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    if alias.name == "module.logger" or (
                        top not in stdlib_names and not alias.name.startswith(allowed_local_prefixes)
                    ):
                        raise InvariantFailure(f"Disallowed import {alias.name!r} in {path}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                top = mod.split(".", 1)[0]
                if mod.startswith("module.logger") or (
                    top not in stdlib_names and not mod.startswith(allowed_local_prefixes)
                ):
                    raise InvariantFailure(f"Disallowed from-import {mod!r} in {path}")

    # Clean subprocess runtime check: zero stdout/stderr pollution & module.logger absent
    probe = (
        "import sys; "
        "import aes_mcp, aesctl, module.local_api.client, module.local_api.cli, module.local_api.mcp_server; "
        "assert 'module.logger' not in sys.modules, 'module.logger leaked into sys.modules'; "
        "assert 'module.local_api.server' not in sys.modules, 'server leaked into sys.modules'"
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT_DIR)}
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(ROOT_DIR),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0 or proc.stdout != "" or proc.stderr != "":
        raise InvariantFailure(
            f"Subprocess import hygiene failed: rc={proc.returncode} stdout={proc.stdout!r} stderr={proc.stderr!r}"
        )

    return f"verified {len(stdlib_only_files)} stdio/CLI files AST stdlib-only + clean subprocess 0-byte stdout"


# ---------------------------------------------------------------------------
# Optional strict checks for newly discovered open advisories (--strict)
# ---------------------------------------------------------------------------


def verify_open_a1(_rng: random.Random) -> str:
    """A-OPEN-1 (strict): Reject malformed Host suffixes like [::1]evil.com or 127.0.0.1:notaport."""
    from module.local_api.server import _LOOPBACK_HDR_HOSTS, _extract_host

    strict_host_re = re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?$")
    for malformed in ("[::1]evil.com", "[::1]:notaport", "127.0.0.1:evil.com", "localhost:foo:bar"):
        extracted = _extract_host(malformed)
        if extracted in _LOOPBACK_HDR_HOSTS and not strict_host_re.fullmatch(malformed):
            raise InvariantFailure(
                f"A-OPEN-1 counterexample: _extract_host({malformed!r}) -> {extracted!r} passes _LOOPBACK_HDR_HOSTS"
            )
    return "all malformed Host suffixes rejected"


def verify_open_a2(_rng: random.Random) -> str:
    """A-OPEN-2 (strict): Reject string 'false' on boolean flags (replace_running / all) instead of bool('false')==True."""
    from module.local_api.client import LocalApiClient
    from module.local_api.mcp_server import StdioMcpServer
    from module.local_api.server import LocalApiServer
    from module.webui.process_manager import ProcessManager

    token = "inv-open2-token-0123456789abcdef"
    srv = LocalApiServer(host="127.0.0.1", port=0, token=token)
    srv.start()
    mgr_a, mgr_b = _FakeManager("cfg_a"), _FakeManager("cfg_b")
    mgr_a.start("Episode")
    mgr_b.start("Arena")
    try:
        client = LocalApiClient(base_url=srv.url, token=token)
        mcp = StdioMcpServer(client=client)
        with (
            patch("module.local_api.server._list_instances", return_value=["cfg_a", "cfg_b"]),
            patch.dict(ProcessManager._processes, {"cfg_a": mgr_a, "cfg_b": mgr_b}, clear=True),
            patch.object(ProcessManager, "get_manager", side_effect=lambda n: {"cfg_a": mgr_a, "cfg_b": mgr_b}[n]),
        ):
            rep = mcp.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 99,
                    "method": "tools/call",
                    "params": {"name": "aes_stop", "arguments": {"config": "cfg_a", "all": "false"}},
                }
            )
            if not mgr_b.alive:
                raise InvariantFailure(
                    "A-OPEN-2 counterexample: aes_stop(config='cfg_a', all='false') coerced bool('false')=True and stopped cfg_b!"
                )
            if not rep or not rep.get("result", {}).get("isError"):
                raise InvariantFailure(f"A-OPEN-2 counterexample: string 'false' was not rejected: {rep!r}")
        client.close()
    finally:
        srv.stop()
    return "strict boolean flag validation passed"


CHECKS: list[tuple[str, Callable[[random.Random], str]]] = [
    ("I-R1", verify_i_r1),
    ("I-R2", verify_i_r2),
    ("I-R3", verify_i_r3),
    ("I-R4", verify_i_r4),
    ("I-R5", verify_i_r5),
    ("I-C1", verify_i_c1),
    ("I-C2", verify_i_c2),
    ("I-C3", verify_i_c3),
    ("I-A1", verify_i_a1),
    ("I-A2", verify_i_a2),
    ("I-A3", verify_i_a3),
    ("I-A4", verify_i_a4),
    ("I-A5", verify_i_a5),
    ("I-A6", verify_i_a6),
    ("I-M1", verify_i_m1),
    ("I-M2", verify_i_m2),
]

STRICT_ADVISORY_CHECKS: list[tuple[str, Callable[[random.Random], str]]] = [
    ("A-OPEN-1", verify_open_a1),
    ("A-OPEN-2", verify_open_a2),
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run AutoEpicSeven formal invariant checks.")
    parser.add_argument("--seed", type=int, default=20261208, help="Deterministic RNG seed")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Also enforce open advisory checks (A-OPEN-1, A-OPEN-2) expected to fail until fixed.",
    )
    args = parser.parse_args(argv)
    rng = random.Random(args.seed)

    suite = list(CHECKS)
    if args.strict:
        suite.extend(STRICT_ADVISORY_CHECKS)

    # Silence verbose module.logger console banners so output stays crisp
    class _QuietStream(io.StringIO):
        encoding = "utf-8"

        def reconfigure(self, **_kwargs: Any) -> None:
            return None

    with contextlib.redirect_stdout(_QuietStream()):
        import module.logger as _mod_logger

        _mod_logger.logger.setLevel(logging.CRITICAL)
        for _h in list(_mod_logger.logger.handlers):
            _h.setLevel(logging.CRITICAL)

    passed = 0
    failed = 0
    for inv_id, fn in suite:
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                detail = fn(rng)
            print(f"[PASS] {inv_id}: {detail}")
            passed += 1
        except Exception as exc:  # noqa: BLE001
            print(f"[FAIL] {inv_id}: {exc}")
            failed += 1

    total = passed + failed
    print(f"\nSummary: {passed}/{total} invariants passed (failed={failed}, seed={args.seed})")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
