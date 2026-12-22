"""All macro math and day-boundary logic. Pure functions, no I/O.

Foods hold nutrients per 100 g. An entry's snapshot is the food's per-100 g values scaled
to the logged grams at log time, so later edits to the food never rewrite history.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

CORE = ("kcal", "protein_g", "carbs_g", "fat_g")
OPTIONAL = ("fiber_g", "sugar_g", "sodium_mg")
# Label details under fat and carbs (#63): fat subtypes, cholesterol, added sugars and sugar
# alcohols. Optional like fiber, sugar and sodium; the unit is in the name.
DETAILS = (
    "sat_fat_g",
    "trans_fat_g",
    "poly_fat_g",
    "mono_fat_g",
    "cholesterol_mg",
    "added_sugar_g",
    "sugar_alcohol_g",
)
# Vitamins and minerals (#53), in the order US labels list them. The unit is in the name and
# matches the label: mg or mcg (vitamin A as RAE, folate as DFE).
MICROS = (
    "vitamin_d_mcg",
    "calcium_mg",
    "iron_mg",
    "potassium_mg",
    "vitamin_a_mcg",
    "vitamin_c_mg",
    "vitamin_e_mg",
    "vitamin_k_mcg",
    "thiamin_mg",
    "riboflavin_mg",
    "niacin_mg",
    "vitamin_b6_mg",
    "folate_mcg",
    "vitamin_b12_mcg",
    "phosphorus_mg",
    "magnesium_mg",
    "zinc_mg",
)
NUTRIENTS = CORE + OPTIONAL + DETAILS + MICROS

# A food with no serving weight (#141), such as a restaurant dish published per order, has
# this stand-in serving: its per-100 g values are per serving and grams are servings x 100.
SERVING_ONLY_G = 100.0

# FDA Daily Values for adults and children 4 and over (21 CFR 101.9), in each nutrient's
# unit. Used to read '% DV' off a label and to show a day's totals as a share of the DV.
DAILY_VALUES = {
    "vitamin_d_mcg": 20.0,
    "calcium_mg": 1300.0,
    "iron_mg": 18.0,
    "potassium_mg": 4700.0,
    "vitamin_a_mcg": 900.0,
    "vitamin_c_mg": 90.0,
    "vitamin_e_mg": 15.0,
    "vitamin_k_mcg": 120.0,
    "thiamin_mg": 1.2,
    "riboflavin_mg": 1.3,
    "niacin_mg": 16.0,
    "vitamin_b6_mg": 1.7,
    "folate_mcg": 400.0,
    "vitamin_b12_mcg": 2.4,
    "phosphorus_mg": 1250.0,
    "magnesium_mg": 420.0,
    "zinc_mg": 11.0,
}

# Decimal places when showing values to a person (and to Claude).
DISPLAY_PLACES = {
    "kcal": 0,
    "protein_g": 1,
    "carbs_g": 1,
    "fat_g": 1,
    "fiber_g": 1,
    "sugar_g": 1,
    "sodium_mg": 0,
    "sat_fat_g": 1,
    "trans_fat_g": 1,
    "poly_fat_g": 1,
    "mono_fat_g": 1,
    "cholesterol_mg": 0,
    "added_sugar_g": 1,
    "sugar_alcohol_g": 1,
    "vitamin_d_mcg": 1,
    "calcium_mg": 0,
    "iron_mg": 1,
    "potassium_mg": 0,
    "vitamin_a_mcg": 0,
    "vitamin_c_mg": 1,
    "vitamin_e_mg": 1,
    "vitamin_k_mcg": 1,
    "thiamin_mg": 2,
    "riboflavin_mg": 2,
    "niacin_mg": 1,
    "vitamin_b6_mg": 2,
    "folate_mcg": 0,
    "vitamin_b12_mcg": 2,
    "phosphorus_mg": 0,
    "magnesium_mg": 0,
    "zinc_mg": 1,
}
# Stored snapshots keep more precision so summed totals don't drift.
STORE_PLACES = 3

Nutrients = dict[str, float | None]

UTC_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _check_amount(name: str, value: float) -> None:
    if not (math.isfinite(value) and value > 0):
        raise ValueError(f"{name} must be a finite number greater than 0, got {value!r}")


def _clean(values: Mapping[str, float | None]) -> Nutrients:
    """Validate a nutrient mapping: core values required, none negative, unknown keys rejected."""
    unknown = set(values) - set(NUTRIENTS)
    if unknown:
        raise ValueError(f"unknown nutrients: {sorted(unknown)}")
    out: Nutrients = {}
    for k in NUTRIENTS:
        v = values.get(k)
        if v is None:
            if k in CORE:
                raise ValueError(f"{k} is required")
            out[k] = None
            continue
        v = float(v)
        if not math.isfinite(v):
            raise ValueError(f"{k} must be a finite number, got {v}")
        if v < 0:
            raise ValueError(f"{k} cannot be negative, got {v}")
        out[k] = v
    return out


# FDC computes carbohydrate "by difference" (100 g minus water, protein, fat, ash), which
# can land slightly below zero; anything further below zero is bad data.
UPSTREAM_NEGATIVE_FLOOR = -1.0


def tidy_upstream(values: Mapping[str, float | None]) -> Nutrients | None:
    """Upstream per-100 g values with slightly negative carbs set to 0, or None if a value
    is unusable (not finite, or negative anywhere else)."""
    out: Nutrients = {}
    for k in NUTRIENTS:
        v = values.get(k)
        if v is not None:
            floor = UPSTREAM_NEGATIVE_FLOOR if k == "carbs_g" else 0.0
            if not math.isfinite(v) or v < floor:
                return None
            v = max(v, 0.0)
        out[k] = v
    return out


def per_serving_to_per_100g(per_serving: Mapping[str, float | None], serving_g: float) -> Nutrients:
    """Convert label values for one serving of `serving_g` grams to per-100 g values."""
    _check_amount("serving_g", serving_g)
    factor = 100.0 / serving_g
    return {
        k: None if v is None else round(v * factor, STORE_PLACES)
        for k, v in _clean(per_serving).items()
    }


def partial_per_serving_to_per_100g(
    per_serving: Mapping[str, float], serving_g: float
) -> dict[str, float]:
    """Like per_serving_to_per_100g, for a subset of nutrients (e.g. label corrections)."""
    _check_amount("serving_g", serving_g)
    out = {}
    for k, v in per_serving.items():
        if k not in NUTRIENTS:
            raise ValueError(f"unknown nutrient {k}")
        v = float(v)
        if not math.isfinite(v) or v < 0:
            raise ValueError(f"{k} must be a finite number of at least 0, got {v}")
        out[k] = v * 100.0 / serving_g
    return out


def scale(per_100g: Mapping[str, float | None], grams: float) -> Nutrients:
    """Nutrients in `grams` of a food given its per-100 g values (unrounded)."""
    _check_amount("grams", grams)
    factor = grams / 100.0
    return {k: None if v is None else v * factor for k, v in _clean(per_100g).items()}


def snapshot(per_100g: Mapping[str, float | None], grams: float) -> Nutrients:
    """The values stored on an entry at log time."""
    scaled = scale(per_100g, grams)
    return {k: None if v is None else round(v, STORE_PLACES) for k, v in scaled.items()}


def sum_nutrients(rows: Iterable[Mapping[str, float | None]]) -> Nutrients:
    """Sum nutrient rows. An optional nutrient is None only if no row reports it."""
    totals: Nutrients = dict.fromkeys(NUTRIENTS, None)
    for row in rows:
        for k in NUTRIENTS:
            v = row.get(k)
            if v is not None:
                totals[k] = (totals[k] or 0.0) + v
    for k in CORE:
        if totals[k] is None:
            totals[k] = 0.0
    return totals


def recipe_nutrition(
    ingredients: Iterable[tuple[Mapping[str, float | None], float]], servings: float
) -> dict:
    """Nutrition of a recipe (#82) from its ingredients' per-100 g values and grams.

    Returns `total` (whole recipe), `per_serving`, `per_100g` (of the raw ingredient weight,
    for the food row that logs it), `total_g` and `serving_g`. An optional nutrient is kept
    only when every ingredient reports it, so a recipe never claims a partial sum as its
    whole amount.
    """
    _check_amount("servings", servings)
    items = [(_clean(n), g) for n, g in ingredients]
    if not items:
        raise ValueError("a recipe needs at least one ingredient")
    snaps = [scale(n, g) for n, g in items]
    total_g = sum(g for _, g in items)
    total = sum_nutrients(snaps)
    for k in NUTRIENTS:
        if k not in CORE and any(s[k] is None for s in snaps):
            total[k] = None
    per_serving = {k: None if v is None else v / servings for k, v in total.items()}
    per_100g = {
        k: None if v is None else round(v * 100.0 / total_g, STORE_PLACES) for k, v in total.items()
    }
    return {
        "total": total,
        "per_serving": per_serving,
        "per_100g": per_100g,
        "total_g": total_g,
        "serving_g": total_g / servings,
    }


def partial_micros(rows: Iterable[Mapping[str, float | None]]) -> list[str]:
    """Vitamins and minerals that some rows report and others don't, so their sum covers
    only part of what was eaten (a floor, not the whole amount)."""
    rows = list(rows)
    out = []
    for k in MICROS:
        known = sum(1 for r in rows if r.get(k) is not None)
        if 0 < known < len(rows):
            out.append(k)
    return out


def percent_dv(key: str, value: float | None) -> float | None:
    """A vitamin or mineral amount as a whole-number percent of its Daily Value."""
    if value is None or key not in DAILY_VALUES:
        return None
    return round(100.0 * value / DAILY_VALUES[key])


def percent_dv_to_amounts(percents: Mapping[str, float]) -> dict[str, float]:
    """Label '% DV' figures for vitamins and minerals as amounts in each nutrient's unit."""
    out = {}
    for k, pct in percents.items():
        if k not in DAILY_VALUES:
            raise ValueError(f"no Daily Value for {k}; give a vitamin or mineral")
        pct = float(pct)
        if not math.isfinite(pct) or pct < 0:
            raise ValueError(f"{k} percent must be a finite number of at least 0, got {pct}")
        out[k] = pct * DAILY_VALUES[k] / 100.0
    return out


def round_nutrients(values: Mapping[str, float | None]) -> Nutrients:
    """Round to storage precision (used when caching upstream foods)."""
    return {k: None if v is None else round(v, STORE_PLACES) for k, v in _clean(values).items()}


def round_for_display(values: Mapping[str, float | None]) -> Nutrients:
    out: Nutrients = {}
    for k in NUTRIENTS:
        v = values.get(k)
        if v is None:
            out[k] = None
            continue
        out[k] = round(v, DISPLAY_PLACES[k])
    return out


def progress(totals: Mapping[str, float | None], targets: Mapping[str, float | None]) -> dict:
    """Per-nutrient progress against targets; nutrients without a target are left out."""
    out = {}
    for k in CORE:
        target = targets.get(k)
        if target is None:
            continue
        eaten = totals.get(k) or 0.0
        out[k] = {
            "target": target,
            "eaten": eaten,
            "remaining": target - eaten,
            "percent": round(100.0 * eaten / target, 0) if target else None,
        }
    return out


# Atwater factors, kcal per gram. Only used to split calories between protein, carbs and fat
# (targets, and a day's breakdown); logged calories always come from the food data.
KCAL_PER_G = {"protein_g": 4.0, "carbs_g": 4.0, "fat_g": 9.0}


def macro_kcal(targets: Mapping[str, float | None]) -> dict[str, float] | None:
    """Calories implied by protein, carbs and fat targets: each macro's share and the total.

    None unless all three targets are set.
    """
    if any(targets.get(k) is None for k in KCAL_PER_G):
        return None
    parts = {k: float(targets[k]) * f for k, f in KCAL_PER_G.items()}
    return {**parts, "total": sum(parts.values())}


# Daily goals: calories when none is set yet, and the smallest share of them a macro can have
# on the goals page's calorie bar
DEFAULT_KCAL = 2000.0
MIN_SHARE = 0.05


def fit_macros(kcal: float, shares: Mapping[str, float] | None = None) -> dict[str, float]:
    """Whole grams of protein, carbs and fat that split `kcal` by `shares` (each macro's
    fraction of the calories; even thirds when None). Protein and fat round to the gram and
    carbs take what's left, so the three come to `kcal` within a couple of kcal."""
    if shares is None:
        shares = dict.fromkeys(KCAL_PER_G, 1 / 3)
    protein = round(kcal * shares["protein_g"] / KCAL_PER_G["protein_g"])
    fat = round(kcal * shares["fat_g"] / KCAL_PER_G["fat_g"])
    rest = kcal - protein * KCAL_PER_G["protein_g"] - fat * KCAL_PER_G["fat_g"]
    carbs = max(round(rest / KCAL_PER_G["carbs_g"]), 0)
    return {"protein_g": float(protein), "carbs_g": float(carbs), "fat_g": float(fat)}


def with_default_targets(targets: Mapping[str, float | None]) -> dict[str, float]:
    """The daily goals progress is measured against: a goal that isn't set counts as the
    default, 2,000 kcal and a third of the calorie goal for each of protein, carbs and fat."""
    kcal = targets.get("kcal") or DEFAULT_KCAL
    fitted = fit_macros(kcal)
    out = {"kcal": float(kcal)}
    for k in KCAL_PER_G:
        v = targets.get(k)
        out[k] = float(v) if v is not None else fitted[k]
    return out


# Day score (#150): 0-100, calories weighted most, then protein, then carbs and fat. Calories
# fall off on a curve and reach 0 this far over or under the goal.
SCORE_KCAL, SCORE_PROTEIN, SCORE_MACRO = 50, 30, 10  # SCORE_MACRO each for carbs and fat
KCAL_ZERO_AT = 500.0
# Protein in g per lb of body weight: full base points at the floor, the bonus builds up to the
# goal, and nothing below the zero point. With no weigh-in, the protein goal stands in for
# PROTEIN_GOAL_X.
PROTEIN_ZERO_X, PROTEIN_FLOOR_X, PROTEIN_GOAL_X = 0.5, 1.0, 1.2
PROTEIN_BONUS = 5
# Carbs and fat are judged on the average of the logged days among the last MACRO_DAYS, so an
# over day can be made up the next: full points within MACRO_FULL of the goal, 0 at MACRO_ZERO
MACRO_DAYS = 3
MACRO_FULL, MACRO_ZERO = 0.15, 0.50
# Bands for the rings: gold from SCORE_PERFECT, green from SCORE_GOOD, orange from SCORE_OK
SCORE_PERFECT, SCORE_GOOD, SCORE_OK = 95, 85, 70


@dataclass(frozen=True)
class DayScore:
    """A day's score out of 100 and its parts (unrounded points)."""

    kcal: float
    protein: float
    carbs: float
    fat: float

    @property
    def total(self) -> int:
        return round(self.kcal + self.protein + self.carbs + self.fat)

    @property
    def band(self) -> str:
        """perfect (95+), good (85-94), ok (70-84) or low."""
        t = self.total
        if t >= SCORE_PERFECT:
            return "perfect"
        return "good" if t >= SCORE_GOOD else "ok" if t >= SCORE_OK else "low"

    def out(self) -> dict[str, int]:
        return {
            "score": self.total,
            "kcal": round(self.kcal),
            "protein": round(self.protein),
            "carbs": round(self.carbs),
            "fat": round(self.fat),
        }


def _ramp(x: float, zero: float, full: float) -> float:
    """0 at `zero`, 1 at `full`, linear between and flat outside."""
    return min(max((x - zero) / (full - zero), 0.0), 1.0)


def kcal_points(eaten: float, goal: float) -> float:
    """SCORE_KCAL at the goal, falling as the square of the miss to 0 at KCAL_ZERO_AT off."""
    off = min(abs(eaten - goal) / KCAL_ZERO_AT, 1.0)
    return SCORE_KCAL * (1 - off * off)


def protein_marks(body_lb: float | None, protein_goal: float) -> tuple[float, float]:
    """The protein floor and goal in grams: PROTEIN_FLOOR_X and PROTEIN_GOAL_X times body
    weight in lb, or from the protein goal when there's no weigh-in."""
    per_x = body_lb if body_lb else protein_goal / PROTEIN_GOAL_X
    return PROTEIN_FLOOR_X * per_x, PROTEIN_GOAL_X * per_x


def protein_points(eaten: float, body_lb: float | None, protein_goal: float) -> float:
    """Up to SCORE_PROTEIN - PROTEIN_BONUS for reaching the floor (from 0 at PROTEIN_ZERO_X),
    plus up to PROTEIN_BONUS between the floor and the goal. Going past the goal costs
    nothing."""
    floor, goal = protein_marks(body_lb, protein_goal)
    zero = floor * PROTEIN_ZERO_X / PROTEIN_FLOOR_X
    base = (SCORE_PROTEIN - PROTEIN_BONUS) * _ramp(eaten, zero, floor)
    return base + PROTEIN_BONUS * _ramp(eaten, floor, goal)


def macro_points(average: float, goal: float) -> float:
    """SCORE_MACRO within MACRO_FULL of the goal, 0 at MACRO_ZERO off, linear between."""
    if not goal:
        return float(SCORE_MACRO)
    off = abs(average / goal - 1)
    return SCORE_MACRO * _ramp(-off, -MACRO_ZERO, -MACRO_FULL)


def body_weight_on(day: date, weighins: Sequence[tuple[date, float]]) -> float | None:
    """The last weigh-in (any unit) on or before `day` from (date, weight) oldest first."""
    found = None
    for d, w in weighins:
        if d > day:
            break
        found = w
    return found


def weighins_lb(rows: Iterable[Mapping], tz: str) -> list[tuple[date, float]]:
    """(local date, lb) for weigh-in rows (measured_at UTC, kg), in the rows' order."""
    return [(local_date(r["measured_at"], tz), r["kg"] / KG_PER_LB) for r in rows]


def day_score(
    day: date,
    by_day: Mapping[date, Mapping[str, float | None]],
    targets: Mapping[str, float | None],
    body_lb: float | None = None,
) -> DayScore:
    """Score `day` (which must be in by_day). Carbs and fat use the logged days among the
    MACRO_DAYS ending on it, so by_day should reach that far back. Goals not set count as
    the defaults (with_default_targets), as on Today."""
    goals = with_default_targets(targets)
    n = by_day[day]
    window = [
        by_day[d] for d in (day - timedelta(days=i) for i in range(MACRO_DAYS)) if d in by_day
    ]

    def avg(key: str) -> float:
        return sum(w.get(key) or 0.0 for w in window) / len(window)

    return DayScore(
        kcal=kcal_points(n.get("kcal") or 0.0, goals["kcal"]),
        protein=protein_points(n.get("protein_g") or 0.0, body_lb, goals["protein_g"]),
        carbs=macro_points(avg("carbs_g"), goals["carbs_g"]),
        fat=macro_points(avg("fat_g"), goals["fat_g"]),
    )


def day_scores(
    days: Iterable[date],
    by_day: Mapping[date, Mapping[str, float | None]],
    targets: Mapping[str, float | None],
    weighins: Sequence[tuple[date, float]] = (),
) -> dict[date, DayScore]:
    """Scores for each of `days` that has food logged. `weighins` are (local date, lb), oldest
    first; each day uses the last one on or before it."""
    return {
        d: day_score(d, by_day, targets, body_weight_on(d, weighins)) for d in days if d in by_day
    }


def macro_split(totals: Mapping[str, float | None]) -> dict[str, float] | None:
    """Each macro's percent of the calories protein, carbs and fat give together (4/4/9 kcal
    per g). None when there is none of any."""
    parts = {k: (totals.get(k) or 0.0) * f for k, f in KCAL_PER_G.items()}
    total = sum(parts.values())
    if total <= 0:
        return None
    return {k: 100.0 * v / total for k, v in parts.items()}


def net_carbs(totals: Mapping[str, float | None]) -> float | None:
    """Carbs minus fiber and sugar alcohols (never below 0); None unless sugar alcohols are
    known, since then it's just carbs minus fiber."""
    if totals.get("sugar_alcohol_g") is None:
        return None
    rest = (totals.get("carbs_g") or 0.0) - (totals.get("fiber_g") or 0.0)
    return max(rest - totals["sugar_alcohol_g"], 0.0)


def top_foods(
    items: Iterable[tuple[int, Mapping[str, float | None]]], key: str, n: int = 3
) -> list[tuple[int, float]]:
    """The `n` foods that gave the most of `key`, as (food_id, amount), largest first. Entries
    of the same food are added together; foods that gave none are left out."""
    by_food: dict[int, float] = {}
    for food_id, values in items:
        if (v := values.get(key)) is not None:
            by_food[food_id] = by_food.get(food_id, 0.0) + v
    ranked = sorted(by_food.items(), key=lambda kv: (-kv[1], kv[0]))
    return [(f, v) for f, v in ranked if v > 0][:n]


# --- Time -----------------------------------------------------------------------------------


def format_utc(dt: datetime) -> str:
    """Canonical storage format for timestamps: UTC, second precision, trailing Z."""
    if dt.tzinfo is None:
        raise ValueError("naive datetime; attach a timezone first")
    return dt.astimezone(UTC).strftime(UTC_FORMAT)


def parse_utc(s: str) -> datetime:
    return datetime.strptime(s, UTC_FORMAT).replace(tzinfo=UTC)


def local_day_bounds(day: date, tz: str) -> tuple[str, str]:
    """UTC [start, end) for a local calendar day, correct across DST changes.

    Returned as storage-format strings so they compare directly with meals.eaten_at.
    """
    zone = ZoneInfo(tz)
    start = datetime.combine(day, time.min, tzinfo=zone)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone)
    return format_utc(start), format_utc(end)


def local_date(utc: str, tz: str) -> date:
    """The local calendar date a stored UTC timestamp falls on."""
    return parse_utc(utc).astimezone(ZoneInfo(tz)).date()


def local_iso(utc: str, tz: str) -> str:
    """A stored UTC timestamp as local ISO 8601 with offset, e.g. 2026-10-05T08:12:00-04:00."""
    return parse_utc(utc).astimezone(ZoneInfo(tz)).isoformat()


def parse_eaten_at(value: str | None, tz: str, now: datetime | None = None) -> str:
    """Normalize a meal time to storage format.

    "now" means now. An ISO 8601 string with an offset (or Z) is taken as is; one without an
    offset is local time in `tz`. A missing time is rejected so a meal is never stamped with
    whenever it happened to be logged, and a bare date so it never lands at midnight.
    """
    if value is None or not value.strip():
        raise ValueError(
            "eaten_at is required: ask the user what time they ate this, or pass 'now' if "
            "they are eating it now"
        )
    return parse_time(value, tz, now, "eaten_at")


def parse_time(value: str, tz: str, now: datetime | None = None, field: str = "time") -> str:
    """A time to storage format: "now", ISO 8601 with an offset (or Z), or local ISO 8601 in
    `tz`. A bare date is rejected so nothing lands at midnight by accident."""
    text = value.strip()
    if text.lower() == "now":
        return format_utc(now or datetime.now(UTC))
    if len(text) <= 10:
        raise ValueError(f"{field} needs a time as well as a date, got {value!r}")
    try:
        dt = datetime.fromisoformat(text.replace("z", "Z"))
    except ValueError as e:
        raise ValueError(f"{field} must be ISO 8601 like 2026-10-05T08:30, got {value!r}") from e
    if dt.tzinfo is None:
        zone = ZoneInfo(tz)
        local = dt.replace(tzinfo=zone)
        # replace() accepts wall times skipped by a spring-forward change and shifts them;
        # a round trip through UTC exposes that.
        if local.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != dt:
            raise ValueError(
                f"{field} {value!r} does not exist in {tz} (clocks skip that hour); "
                "ask the user for the time again"
            )
        dt = local
    return format_utc(dt)


def parse_local_date(value: str | None, tz: str, now: datetime | None = None) -> date:
    """A local calendar date from YYYY-MM-DD, 'today', 'yesterday', or None (today)."""
    today = (now or datetime.now(UTC)).astimezone(ZoneInfo(tz)).date()
    text = (value or "today").strip().lower()
    if text == "today":
        return today
    if text == "yesterday":
        return today - timedelta(days=1)
    try:
        return date.fromisoformat(text)
    except ValueError as e:
        raise ValueError(f"date must be YYYY-MM-DD, 'today' or 'yesterday', got {value!r}") from e


def date_range(start: date, end: date) -> list[date]:
    """Every local date from start to end, inclusive."""
    if end < start:
        raise ValueError(f"end {end} is before start {start}")
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def chart_unit(days: int) -> str:
    """How a bar chart over `days` days groups them (#105): a bar per day up to 60 days, per
    week up to a year and a bit, per month beyond, so a bar never gets thinner than a hair."""
    if days <= 60:
        return "day"
    return "week" if days <= 400 else "month"


def bucket_days(
    points: Iterable[tuple[date, float | None]], unit: str, how: str = "mean"
) -> list[tuple[date, float | None]]:
    """Daily values grouped by `unit` ("day", "week" from Monday, or "month"): each group's
    first day and the average over its days that have a value (None when none do). A day
    with nothing logged is left out of the average, not counted as zero. With how="sum" a
    group is its days' total instead (a week's training volume)."""
    if unit not in ("day", "week", "month"):
        raise ValueError(f"unknown unit {unit!r}")
    if how not in ("mean", "sum"):
        raise ValueError(f"unknown how {how!r}")
    groups: dict[date, list[float]] = {}
    for d, v in points:
        if unit == "week":
            key = d - timedelta(days=d.weekday())
        elif unit == "month":
            key = d.replace(day=1)
        else:
            key = d
        values = groups.setdefault(key, [])
        if v is not None:
            values.append(v)
    if how == "sum":
        return [(k, sum(vs) if vs else None) for k, vs in groups.items()]
    return [(k, sum(vs) / len(vs) if vs else None) for k, vs in groups.items()]


def totals_by_day(rows: Iterable[tuple[str, Mapping[str, float | None]]], tz: str) -> dict:
    """Sum (UTC eaten_at, nutrients) rows per local date. Days with no rows are absent."""
    by_day: dict[date, list] = {}
    for eaten_at, n in rows:
        by_day.setdefault(local_date(eaten_at, tz), []).append(n)
    return {d: sum_nutrients(ns) for d, ns in by_day.items()}


def average(totals: Mapping[str, float | None], days: int) -> Nutrients:
    """Per-day average of summed nutrients over `days` days."""
    if days <= 0:
        raise ValueError("days must be positive")
    return {k: None if (v := totals.get(k)) is None else v / days for k in NUTRIENTS}


# --- Upstream data --------------------------------------------------------------------------

KJ_PER_KCAL = 4.184
# Label rounding makes small values disagree a lot in relative terms, so differences below
# these absolute amounts never count as a mismatch.
MISMATCH_FLOOR = {"kcal": 10.0, "protein_g": 1.0, "carbs_g": 1.0, "fat_g": 1.0}


def kj_to_kcal(kj: float) -> float:
    return kj / KJ_PER_KCAL


def g_to_mg(grams: float) -> float:
    return grams * 1000.0


# Mass units as upstream sources spell them, in grams
_MASS_G = {"g": 1.0, "mg": 1e-3, "ug": 1e-6, "µg": 1e-6, "μg": 1e-6, "mcg": 1e-6}
_UNIT_OF = {"_mg": "mg", "_mcg": "mcg", "_g": "g"}
IU_PER_MCG_VITAMIN_D = 40.0


def unit_of(key: str) -> str:
    """The unit a nutrient is stored in, from its name ('iron_mg' -> 'mg')."""
    for suffix, unit in _UNIT_OF.items():
        if key.endswith(suffix):
            return unit
    return key  # kcal


def convert_amount(key: str, value: float, unit: str) -> float | None:
    """An upstream amount in `unit` converted to the unit `key` is stored in, or None when
    the unit can't be converted (e.g. vitamin A in IU, which depends on the food)."""
    unit = unit.strip().lower()
    if unit == "iu":
        return value / IU_PER_MCG_VITAMIN_D if key == "vitamin_d_mcg" else None
    if unit not in _MASS_G or key == "kcal":
        return None
    return value * _MASS_G[unit] / _MASS_G[unit_of(key)]


def label_mismatch(
    per_100g: Mapping[str, float | None],
    label_per_100g: Mapping[str, float | None],
    tolerance: float = 0.10,
) -> list[str]:
    """Core nutrients where database per-100 g values and label-derived per-100 g values
    differ by more than `tolerance` (relative to the larger value) and by more than the
    absolute floor. Nutrients missing from either side are skipped."""
    out = []
    for k in CORE:
        a, b = per_100g.get(k), label_per_100g.get(k)
        if a is None or b is None:
            continue
        diff = abs(a - b)
        if diff > MISMATCH_FLOOR[k] and diff > tolerance * max(abs(a), abs(b)):
            out.append(k)
    return out


# --- Body weight (#94) ----------------------------------------------------------------------

KG_PER_LB = 0.45359237
WEIGHT_UNITS = {
    "kg": 1.0,
    "kgs": 1.0,
    "lb": KG_PER_LB,
    "lbs": KG_PER_LB,
    "pound": KG_PER_LB,
    "pounds": KG_PER_LB,
}
WEIGHT_MAX_KG = 700


def to_kg(value: float, unit: str) -> float:
    """A body weight in kg from kg or lb. Raises ValueError for other units or odd values."""
    factor = WEIGHT_UNITS.get(unit.strip().lower())
    if factor is None:
        raise ValueError(f"weight unit must be lb or kg, got {unit!r}")
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"weight must be a positive number, got {value!r}")
    kg = value * factor
    if kg >= WEIGHT_MAX_KG:
        raise ValueError(f"{value} {unit} is not a body weight")
    return kg


def weight_out(kg: float) -> dict[str, float]:
    """A weight in both units, rounded for display: kg to 0.01, lb to 0.1."""
    return {"kg": round(kg, 2), "lb": round(kg / KG_PER_LB, 1)}


# --- Workouts (#94) -------------------------------------------------------------------------


def workout_volume_kg(sets: Iterable[Mapping]) -> float:
    """Total weight lifted: weight x reps over the working sets (warm-ups left out)."""
    return sum((s["weight_kg"] or 0) * (s["reps"] or 0) for s in sets if s["set_type"] != "warmup")


def best_set(sets: Iterable[Mapping]) -> Mapping | None:
    """The heaviest working set (most reps breaking a tie), or None without weighted sets."""
    weighted = [s for s in sets if s["set_type"] != "warmup" and s["weight_kg"] and s["reps"]]
    return max(weighted, key=lambda s: (s["weight_kg"], s["reps"]), default=None)


# --- Activity (#94) -------------------------------------------------------------------------

M_PER_MILE = 1609.344
_KCAL = {"kcal": 1.0, "cal": 1.0, "kj": 1 / KJ_PER_KCAL}
_COUNT = {"": 1.0, "count": 1.0}
# Stored unit per metric, and the units a phone may send it in
ACTIVITY_UNITS: dict[str, dict[str, float]] = {
    "steps": {**_COUNT, "steps": 1.0},
    "active_kcal": _KCAL,
    "resting_kcal": _KCAL,
    "distance_m": {"m": 1.0, "km": 1000.0, "mi": M_PER_MILE, "ft": 0.3048, "yd": 0.9144},
    "exercise_min": {"min": 1.0, "s": 1 / 60, "sec": 1 / 60, "h": 60.0, "hr": 60.0},
    "flights": {**_COUNT, "flights": 1.0},
}
ACTIVITY_METRICS = tuple(ACTIVITY_UNITS)
# Most one reading (a day at most) can hold; more is a misread or the wrong metric
ACTIVITY_MAX = {
    "steps": 200_000,
    "active_kcal": 20_000,
    "resting_kcal": 20_000,
    "distance_m": 500_000,
    "exercise_min": 1440,
    "flights": 5_000,
}


def to_activity(metric: str, value: float, unit: str | None) -> float:
    """An activity reading in the metric's stored unit (steps, kcal, metres, minutes,
    flights). Raises ValueError for unknown units or impossible values."""
    factor = ACTIVITY_UNITS[metric].get((unit or "").strip().lower())
    if factor is None:
        raise ValueError(f"unknown unit {unit!r}")
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"not a usable amount: {value!r}")
    qty = value * factor
    if qty > ACTIVITY_MAX[metric]:
        raise ValueError(f"{value:g}{' ' + unit if unit else ''} is too much for one reading")
    return qty


def is_local_midnight(utc: str, tz: str) -> bool:
    return datetime.fromisoformat(local_iso(utc, tz)).time() == time()


def activity_by_day(rows: Iterable[Mapping], tz: str) -> dict[date, dict[str, float]]:
    """Each local day's total per metric from (metric, period, start_at, qty, updated_at)
    rows, in day order. A day's "part" buckets (hours) add up; a "day" reading is the whole
    day. When a day has both for a metric (the phone switched from one to the other), the
    kind sent most recently counts, a whole day winning a tie."""
    sums: dict[tuple[date, str, str], list] = {}  # (day, metric, period) -> [total, newest]
    for r in rows:
        key = (local_date(r["start_at"], tz), r["metric"], r["period"])
        total = sums.setdefault(key, [0.0, ""])
        total[0] += r["qty"]
        total[1] = max(total[1], r["updated_at"])
    out: dict[date, dict[str, float]] = {}
    for (day, metric, period), (qty, newest) in sorted(sums.items()):
        other = sums.get((day, metric, "part" if period == "day" else "day"))
        if other is not None and (other[1] > newest or (other[1] == newest and period == "part")):
            continue
        out.setdefault(day, {})[metric] = qty
    return out


def activity_average(days: Mapping[date, Mapping[str, float]]) -> dict[str, float]:
    """Each metric's average over the days that have it."""
    out = {}
    for metric in ACTIVITY_METRICS:
        values = [d[metric] for d in days.values() if metric in d]
        if values:
            out[metric] = sum(values) / len(values)
    return out


def burned_kcal(day: Mapping[str, float]) -> float | None:
    """Active plus resting energy, when the phone sent both."""
    if "active_kcal" in day and "resting_kcal" in day:
        return day["active_kcal"] + day["resting_kcal"]
    return None


def miles(metres: float) -> float:
    return metres / M_PER_MILE


# --- Trends (#105) --------------------------------------------------------------------------

TREND_DAYS = 10  # the weight trend's window: an exponential average over about 10 days
ROLLING_DAYS = 7


def previous_period(first: date, last: date) -> tuple[date, date]:
    """The same number of days just before first..last, for "vs previous 30D"."""
    days = (last - first).days + 1
    return first - timedelta(days=days), first - timedelta(days=1)


def change_percent(current: float | None, previous: float | None) -> float | None:
    """How much current moved from previous, in percent; None when either is missing or
    previous is 0 (there's nothing to compare against)."""
    if current is None or not previous:
        return None
    return (current - previous) / previous * 100


def rolling_average(
    points: Iterable[tuple[date, float | None]], days: int = ROLLING_DAYS
) -> list[tuple[date, float | None]]:
    """Each day's average over the `days` days ending on it, counting only days that have a
    value; None until a day in the window has one. Points must be consecutive days."""
    window: list[float | None] = []
    out = []
    for d, v in points:
        window = [*window, v][-days:]
        values = [x for x in window if x is not None]
        out.append((d, sum(values) / len(values) if values else None))
    return out


def weight_trend(
    points: Iterable[tuple[date, float]], days: int = TREND_DAYS
) -> list[tuple[date, float]]:
    """A smoothed weight for each weighed day: an exponentially weighted average (about a
    `days`-day window) that steps further toward a reading the longer it has been since the
    last one, so a week without weighing doesn't drag. Several readings on one day count as
    their average. Water swings fade; the direction stays."""
    by_day: dict[date, list[float]] = {}
    for d, v in points:
        by_day.setdefault(d, []).append(v)
    alpha = 2 / (days + 1)
    out: list[tuple[date, float]] = []
    for d in sorted(by_day):
        value = sum(by_day[d]) / len(by_day[d])
        if not out:
            out.append((d, value))
            continue
        before, trend = out[-1]
        weight = 1 - (1 - alpha) ** (d - before).days
        out.append((d, trend + weight * (value - trend)))
    return out


def weekly_rate(trend: list[tuple[date, float]]) -> float | None:
    """The trend's change per week from its first to its last day, or None when they're
    less than a week apart (too short to call a rate)."""
    if len(trend) < 2:
        return None
    (first, start), (last, end) = trend[0], trend[-1]
    span = (last - first).days
    return None if span < 7 else (end - start) / span * 7


def trend_on(trend: list[tuple[date, float]], day: date) -> float | None:
    """The trend weight as of a day: its value on the last weighed day up to it, or None
    before the first."""
    found = None
    for d, v in trend:
        if d > day:
            break
        found = v
    return found


def week_change(trend: list[tuple[date, float]], day: date) -> float | None:
    """How the trend moved in the week up to a day (#105), for Today's weight tile: the
    trend on that day minus the trend a week before. None without a reading in that week or
    without one before it to compare with."""
    start = day - timedelta(days=7)
    if not any(start < d <= day for d, _ in trend):
        return None
    then, now = trend_on(trend, start), trend_on(trend, day)
    return None if then is None or now is None else now - then


E1RM_MAX_REPS = 12  # past a dozen reps the estimate says more about endurance than strength


def estimated_1rm(weight_kg: float | None, reps: int | None) -> float | None:
    """The most you could lift once, estimated from a set (Epley: weight x (1 + reps/30)).
    A single is itself; None without weight, without reps, or past E1RM_MAX_REPS."""
    if not weight_kg or not reps or reps < 1 or reps > E1RM_MAX_REPS:
        return None
    return weight_kg if reps == 1 else weight_kg * (1 + reps / 30)


@dataclass(frozen=True)
class Best:
    """An exercise's best set by estimated one-rep max: when and in which workout, and the
    best it beat (None when it was the first time)."""

    exercise: str
    weight_kg: float
    reps: int
    e1rm_kg: float
    day: date
    workout_id: int
    beat_kg: float | None


def exercise_bests(workouts: Iterable[tuple[date, int, Iterable[Mapping]]]) -> list[Best]:
    """Each exercise's best working set from (day, workout id, sets), oldest workout first.
    Newest record first, so recent PRs lead. A later set has to beat the record, not tie it."""
    bests: dict[str, Best] = {}
    for day, workout_id, sets in workouts:
        for s in sets:
            if s["set_type"] == "warmup":
                continue
            e1rm = estimated_1rm(s["weight_kg"], s["reps"])
            if e1rm is None:
                continue
            held = bests.get(s["exercise"])
            if held is not None and e1rm <= held.e1rm_kg + 1e-9:
                continue
            bests[s["exercise"]] = Best(
                s["exercise"],
                s["weight_kg"],
                s["reps"],
                e1rm,
                day,
                workout_id,
                None if held is None else held.e1rm_kg,
            )
    return sorted(bests.values(), key=lambda b: (b.day, b.e1rm_kg), reverse=True)


def set_records(earlier: Iterable[Mapping], sets: Sequence[Mapping]) -> set[int]:
    """The sets of one workout (by index in `sets`) that beat their exercise's best estimated
    one-rep max from `earlier` workouts' sets (#105): one per exercise, its best. An exercise
    done for the first time sets no record, since there's nothing to beat."""
    held: dict[str, float] = {}
    for s in earlier:
        e1rm = None if s["set_type"] == "warmup" else estimated_1rm(s["weight_kg"], s["reps"])
        if e1rm is not None and e1rm > held.get(s["exercise"], 0.0):
            held[s["exercise"]] = e1rm
    top: dict[str, tuple[float, int]] = {}
    for i, s in enumerate(sets):
        if s["set_type"] == "warmup":
            continue
        e1rm = estimated_1rm(s["weight_kg"], s["reps"])
        if e1rm is None or s["exercise"] not in held or e1rm <= held[s["exercise"]] + 1e-9:
            continue
        if s["exercise"] not in top or e1rm > top[s["exercise"]][0] + 1e-9:
            top[s["exercise"]] = (e1rm, i)
    return {i for _, i in top.values()}


@dataclass(frozen=True)
class LastTime:
    """An exercise the last time it was done before a workout (#105): when, its working
    sets, its best set and its volume."""

    day: date
    sets: int
    best: Mapping | None
    volume_kg: float


def last_time(earlier: Iterable[tuple[date, Iterable[Mapping]]], exercise: str) -> LastTime | None:
    """`exercise` in the newest of `earlier` (day, sets) workouts, newest first, that has
    it; None when it was never done before."""
    for day, sets in earlier:
        mine = [s for s in sets if s["exercise"] == exercise]
        if mine:
            working = [s for s in mine if s["set_type"] != "warmup"]
            return LastTime(day, len(working), best_set(mine), workout_volume_kg(mine))
    return None


@dataclass(frozen=True)
class GymWeek:
    """One Monday-to-Sunday week against the gym-day goal."""

    monday: date
    days: int
    met: bool


@dataclass(frozen=True)
class GymGoal:
    """Progress on the weekly gym-day goal on a day: this week's gym days and how many more
    it needs, whether the days left in the week can still get there, the streak of weeks in
    a row that met it, and the weeks since the first workout (newest first, this week first)."""

    goal: int
    this_week: int
    left: int
    days_left: int
    reachable: bool
    streak: int
    weeks: list[GymWeek]

    @property
    def met_weeks(self) -> int:
        """Finished weeks (this one left out until it's met) that met the goal."""
        return sum(w.met for w in self.weeks)

    @property
    def counted_weeks(self) -> int:
        """Finished weeks, plus this one once it's met."""
        return len(self.weeks) - (0 if self.weeks and self.weeks[0].met else 1)


def gym_goal(trained: Iterable[date], goal: int, day: date, weeks: int = 12) -> GymGoal:
    """The gym-day goal on `day` from the days with a workout: a day counts once however
    many workouts it has, and days after `day` don't count. `weeks` caps the history; the
    streak looks back as far as it goes. A week still under way breaks no streak: it adds
    to it once met."""
    if not 1 <= goal <= 7:
        raise ValueError(f"goal {goal} isn't 1 to 7 days a week")
    days = {d for d in trained if d <= day}
    per_week: dict[date, int] = {}
    for d in days:
        monday = d - timedelta(days=d.weekday())
        per_week[monday] = per_week.get(monday, 0) + 1
    this_monday = day - timedelta(days=day.weekday())
    this_week = per_week.get(this_monday, 0)
    left = max(goal - this_week, 0)
    # Days still open in the week: the rest of it, and today too unless it's already counted
    days_left = 6 - day.weekday() + (0 if day in days else 1)
    streak = 1 if this_week >= goal else 0
    monday = this_monday - timedelta(days=7)
    while per_week.get(monday, 0) >= goal:
        streak += 1
        monday -= timedelta(days=7)
    first = min(per_week, default=this_monday)
    history = []
    monday = this_monday
    while monday >= first and len(history) < weeks:
        count = per_week.get(monday, 0)
        history.append(GymWeek(monday, count, count >= goal))
        monday -= timedelta(days=7)
    return GymGoal(goal, this_week, left, days_left, left <= days_left, streak, history)
