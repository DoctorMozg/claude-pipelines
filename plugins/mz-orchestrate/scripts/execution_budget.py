from __future__ import annotations

import fcntl
import json
import math
import os
import shutil
import tempfile
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, cast

from execution_retry import protected_retry
from execution_state import ExecutionError, Json, Object, Store, obj, text

DEFAULT_BUDGET_MINUTES: dict[str, int] = {
    "small": 10,
    "standard": 20,
    "complex": 30,
    "code": 5,
    "design": 5,
    "re_review": 5,
    "size": 3,
    "research": 10,
    "repair": 10,
    "planning": 15,
}

REVIEW_ROLES: frozenset[str] = frozenset(
    {"code", "design", "re_review", "size", "dag_review", "final_review", "review"}
)
SHORT_REVIEW_MAX_MINUTES = 6.0
PREFERRED_MIN_MINUTES = 10.0
PREFERRED_MAX_MINUTES = 25.0
ASSESS_SPLIT_MINUTES = 25.0
REQUIRE_JUSTIFICATION_MINUTES = 40.0
RECOMMEND_SPLIT_MINUTES = 60.0
OVERDUE_STEP_SECONDS = 300.0

EVIDENCED_WAIT_KINDS: frozenset[str] = frozenset(
    {
        "provider_quota",
        "quota_wait",
        "rate_limit",
        "approval_gate",
        "gate_wait",
        "external_dependency",
        "dependency_wait",
        "host_retry_backoff",
        "serialized_lock",
        "shared_lock_wait",
        "outage_wait",
    }
)
OUTAGE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "ECONNRESET",
        "EAI_AGAIN",
        "ETIMEDOUT",
        "ECONNREFUSED",
        "502",
        "503",
        "529",
        "rate_limit",
        "quota_exhausted",
        "host_crash",
    }
)

MAX_SINGLE_AUTO_EXTENSION_MINUTES = 15.0
MAX_TOTAL_AUTO_EXTENSION_MINUTES = 20.0
MAX_AUTO_EXTENSION_COUNT = 2
MAX_SINGLE_OWNER_EXTENSION_MINUTES = 60.0
MIN_CALIBRATION_SAMPLES = 3

_ATOMIC_OR_EXPENSIVE_KEYWORDS = (
    "atomic",
    "expensive",
    "full suite",
    "full-suite",
    "migration",
    "indivisible",
    "end-to-end",
    "benchmark",
    "mandatory verification",
    "verification suite",
)

_PROCESS_TOKEN = f"{os.getpid()}:{uuid.uuid4().hex[:12]}"
# (resolved_state_path, budget_id, process_token) -> (anchor_monotonic, anchor_wall_seconds)
_LIVE_ANCHORS: dict[tuple[str, str, str], tuple[float, float]] = {}
_PHASE_ORDER: dict[str, int] = {
    "setup": 0,
    "research": 1,
    "planning": 2,
    "test_author": 3,
    "test_review": 4,
    "red": 5,
    "implementation": 6,
    "local_verification": 7,
    "verification": 8,
}


class BudgetClock(Protocol):
    def utc_epoch(self) -> float: ...

    def monotonic_seconds(self) -> float: ...

    def process_token(self) -> str: ...


@dataclass
class SystemClock:
    token: str = _PROCESS_TOKEN

    def utc_epoch(self) -> float:
        raw = os.environ.get("MZ_BUDGET_FAKE_NOW_UTC", "").strip()
        if raw:
            return parse_utc_timestamp(raw)
        return time.time()

    def monotonic_seconds(self) -> float:
        raw = os.environ.get("MZ_BUDGET_FAKE_MONOTONIC", "").strip()
        if raw:
            return float(raw)
        raw_utc = os.environ.get("MZ_BUDGET_FAKE_NOW_UTC", "").strip()
        if raw_utc:
            return parse_utc_timestamp(raw_utc)
        return time.monotonic()

    def process_token(self) -> str:
        env_tok = os.environ.get("MZ_BUDGET_PROCESS_TOKEN", "").strip()
        if env_tok:
            return env_tok
        if os.environ.get("MZ_BUDGET_FAKE_NOW_UTC") or os.environ.get("MZ_BUDGET_FAKE_MONOTONIC"):
            return f"fake-env:{os.environ.get('MZ_BUDGET_FAKE_NOW_UTC', '')}"
        return self.token


@dataclass
class FakeClock:
    utc_epoch_value: float
    monotonic_value: float
    token: str = field(default_factory=lambda: f"fake:{uuid.uuid4().hex[:8]}")

    def __init__(
        self,
        *,
        utc_epoch: float | str = 1_800_000_000.0,
        monotonic_seconds: float = 0.0,
        process_token: str | None = None,
    ) -> None:
        self.utc_epoch_value = parse_utc_timestamp(utc_epoch)
        self.monotonic_value = float(monotonic_seconds)
        self.token = process_token or f"fake:{uuid.uuid4().hex[:8]}"

    def utc_epoch(self) -> float:
        return self.utc_epoch_value

    def monotonic_seconds(self) -> float:
        return self.monotonic_value

    def process_token(self) -> str:
        return self.token

    def advance(
        self,
        seconds: float = 0.0,
        *,
        monotonic_delta: float | None = None,
        utc_delta: float | None = None,
    ) -> None:
        m_step = seconds if monotonic_delta is None else monotonic_delta
        u_step = seconds if utc_delta is None else utc_delta
        if m_step < 0:
            raise ExecutionError("monotonic clock cannot advance backward")
        self.monotonic_value += m_step
        self.utc_epoch_value += u_step


def _num(value: object, name: str, *, allow_zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ExecutionError(f"{name} must be a finite number")
    val = float(value)
    if allow_zero:
        if val < 0:
            raise ExecutionError(f"{name} must be non-negative")
    elif val <= 0:
        raise ExecutionError(f"{name} must be a positive number")
    return val


def _as_float(value: object, default: float = 0.0) -> float:
    if isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return default


def _opt_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def parse_utc_timestamp(value: Json) -> float:
    if isinstance(value, int | float) and not isinstance(value, bool):
        if not math.isfinite(value):
            raise ExecutionError("timestamp must be finite")
        return float(value)
    if isinstance(value, str) and value.strip():
        cleaned = value.strip()
        try:
            return float(cleaned)
        except ValueError:
            pass
        iso = cleaned[:-1] + "+00:00" if cleaned.endswith("Z") else cleaned
        try:
            parsed = datetime.fromisoformat(iso)
        except ValueError as err:
            raise ExecutionError(f"invalid UTC timestamp: {value!r}") from err
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC).timestamp()
    raise ExecutionError(f"invalid UTC timestamp: {value!r}")


def format_utc_timestamp(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _format_utc_precise(epoch: float) -> str:
    ms_total = round(epoch * 1000.0)
    if ms_total % 1000 != 0:
        sec, ms = divmod(ms_total, 1000)
        base = datetime.fromtimestamp(sec, tz=UTC).strftime("%Y-%m-%dT%H:%M:%S")
        return f"{base}.{ms:03d}Z"
    return datetime.fromtimestamp(ms_total // 1000, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _effective_clock(clock: BudgetClock | None, now_utc: Json = None) -> BudgetClock:
    if now_utc is not None:
        epoch = parse_utc_timestamp(now_utc)
        return FakeClock(
            utc_epoch=epoch,
            monotonic_seconds=epoch,
            process_token=f"explicit:{epoch:.3f}",
        )
    return clock if clock is not None else SystemClock()


def unit_budget_id(unit_id: str, attempt: int = 1) -> str:
    if attempt < 1:
        raise ExecutionError("attempt must be >= 1")
    return f"unit:{unit_id}:attempt:{attempt}"


def review_budget_id(
    review_id: str,
    role: str,
    *,
    vendor: str | None = None,
    unit_id: str | None = None,
    round_num: int = 1,
) -> str:
    if round_num < 1:
        raise ExecutionError("round must be >= 1")
    parts = ["review", review_id, role]
    if vendor:
        parts.append(vendor)
    if unit_id:
        parts.append(unit_id)
    parts.append(f"round:{round_num}")
    return ":".join(parts)


def validate_budget_breakdown(
    label: str,
    estimate_minutes: float,
    raw_breakdown: Json,
) -> Object | None:
    if raw_breakdown is None:
        return None
    if not isinstance(raw_breakdown, dict):
        raise ExecutionError(f"{label}: budget_breakdown must be an object")
    unknown = set(raw_breakdown) - {"implementation_minutes", "verification_minutes"}
    if unknown:
        raise ExecutionError(
            f"{label}: budget_breakdown has unsupported keys: {', '.join(sorted(unknown))}"
        )
    impl = _num(
        raw_breakdown.get("implementation_minutes"),
        f"{label}.budget_breakdown.implementation_minutes",
        allow_zero=False,
    )
    ver = _num(
        raw_breakdown.get("verification_minutes"),
        f"{label}.budget_breakdown.verification_minutes",
        allow_zero=True,
    )
    if abs((impl + ver) - estimate_minutes) > 1e-6:
        raise ExecutionError(
            f"{label}: budget_breakdown ({impl:g} + {ver:g}) must equal "
            f"estimate_minutes ({estimate_minutes:g})"
        )
    return {
        "implementation_minutes": impl,
        "verification_minutes": ver,
    }


def resolve_budget_spec(
    *,
    unit: Mapping[str, Any] | None = None,
    role: str | None = None,
    complexity: str | None = None,
    explicit_minutes: float | int | None = None,
) -> Object:
    effective_role = role or "worker"
    breakdown: Object | None = None
    source = "role_default"
    target_min: float

    if explicit_minutes is not None:
        target_min = _num(explicit_minutes, "target_minutes")
        source = "explicit"
        if (
            unit is not None
            and unit.get("estimate_minutes") is not None
            and unit.get("budget_breakdown") is not None
            and abs(target_min - _as_float(unit.get("estimate_minutes"))) <= 1e-6
        ):
            uid = str(unit.get("id") or "unit")
            breakdown = validate_budget_breakdown(
                uid, target_min, cast(Json, unit.get("budget_breakdown"))
            )
    elif (
        unit is not None
        and unit.get("estimate_minutes") is not None
        and effective_role
        in {
            "worker",
            "change",
            "context",
            "review",
            "final_review",
        }
    ):
        uid = str(unit.get("id") or "unit")
        target_min = _num(unit.get("estimate_minutes"), f"{uid}.estimate_minutes")
        raw_bd = cast(Json, unit.get("budget_breakdown"))
        breakdown = validate_budget_breakdown(uid, target_min, raw_bd)
        source = "estimate_minutes"
        if unit.get("kind") == "review" and role is None:
            effective_role = "final_review"
        elif unit.get("kind") == "context" and role is None:
            effective_role = "research"
    elif effective_role in DEFAULT_BUDGET_MINUTES:
        target_min = float(DEFAULT_BUDGET_MINUTES[effective_role])
        source = "role_default"
    elif complexity and complexity in DEFAULT_BUDGET_MINUTES:
        target_min = float(DEFAULT_BUDGET_MINUTES[complexity])
        source = "complexity_default"
    else:
        target_min = float(DEFAULT_BUDGET_MINUTES["standard"])
        source = "standard_default"

    result: Object = {
        "role": effective_role,
        "target_minutes": round(target_min, 4),
        "target_seconds": round(target_min * 60.0, 3),
        "source": source,
    }
    if breakdown is not None:
        result["budget_breakdown"] = breakdown
        result["implementation_minutes"] = breakdown["implementation_minutes"]
        result["verification_minutes"] = breakdown["verification_minutes"]
    return result


def assess_unit_budget(unit: Mapping[str, Any]) -> Object:
    uid = text(cast(Json, unit.get("id")), "unit.id")
    kind = str(unit.get("kind") or "change")
    est = _num(unit.get("estimate_minutes"), f"{uid}.estimate_minutes")
    breakdown = validate_budget_breakdown(uid, est, cast(Json, unit.get("budget_breakdown")))
    raw_just = unit.get("estimate_justification")
    if raw_just is not None and (not isinstance(raw_just, str) or not raw_just.strip()):
        raise ExecutionError(f"{uid}: estimate_justification must be a non-empty string")
    justification = raw_just.strip() if isinstance(raw_just, str) else ""
    has_protected = unit.get("protected_retry") is not None

    lower_just = justification.lower()
    atomic_or_expensive = bool(
        justification and any(tok in lower_just for tok in _ATOMIC_OR_EXPENSIVE_KEYWORDS)
    ) or bool(unit.get("atomic_or_expensive_verification") is True)

    assess_split = est > ASSESS_SPLIT_MINUTES
    requires_justification = est > REQUIRE_JUSTIFICATION_MINUTES and not has_protected
    missing_justification = requires_justification and not bool(justification)
    recommend_split = est > RECOMMEND_SPLIT_MINUTES and not atomic_or_expensive

    if est < PREFERRED_MIN_MINUTES:
        band = "below_preferred"
    elif est <= PREFERRED_MAX_MINUTES:
        band = "preferred"
    elif est <= REQUIRE_JUSTIFICATION_MINUTES:
        band = "assess_split"
    elif est <= RECOMMEND_SPLIT_MINUTES:
        band = "justification_required"
    elif atomic_or_expensive:
        band = "atomic_or_expensive_verification"
    else:
        band = "recommend_split"

    return {
        "unit": uid,
        "kind": kind,
        "estimate_minutes": est,
        "preferred_range_minutes": [PREFERRED_MIN_MINUTES, PREFERRED_MAX_MINUTES],
        "band": band,
        "in_preferred_band": PREFERRED_MIN_MINUTES <= est <= PREFERRED_MAX_MINUTES,
        "assess_split": assess_split,
        "requires_justification": requires_justification,
        "has_justification": bool(justification),
        "estimate_justification": justification or None,
        "missing_justification": missing_justification,
        "recommend_split": recommend_split,
        "split_exempt_atomic_or_expensive_verify": atomic_or_expensive,
        "budget_breakdown": breakdown,
    }


def assess_dag_budgets(
    dag: Mapping[str, Any],
    *,
    require_justification: bool = False,
) -> tuple[Object, int]:
    raw_units = dag.get("units")
    if not isinstance(raw_units, list):
        raise ExecutionError("DAG must contain a units array")
    per_unit: Object = {}
    missing_just_units: list[Json] = []
    recommend_split_units: list[Json] = []
    assess_split_units: list[Json] = []

    for item in raw_units:
        unit = obj(cast(Json, item), "unit")
        assessed = assess_unit_budget(unit)
        uid = str(assessed["unit"])
        per_unit[uid] = assessed
        status = str(unit.get("status") or "pending")
        if status in {"merged", "skipped"}:
            continue
        if assessed["assess_split"] is True:
            assess_split_units.append(uid)
        if assessed["missing_justification"] is True:
            missing_just_units.append(uid)
        if assessed["recommend_split"] is True:
            recommend_split_units.append(uid)

    ok = not (require_justification and len(missing_just_units) > 0)
    code = 0 if ok else 1
    return (
        {
            "ok": ok,
            "defaults_minutes": cast(Object, dict(DEFAULT_BUDGET_MINUTES)),
            "policy": {
                "preferred_minutes": [PREFERRED_MIN_MINUTES, PREFERRED_MAX_MINUTES],
                "assess_split_above_minutes": ASSESS_SPLIT_MINUTES,
                "require_justification_above_minutes": REQUIRE_JUSTIFICATION_MINUTES,
                "recommend_split_above_minutes": RECOMMEND_SPLIT_MINUTES,
            },
            "units": per_unit,
            "assess_split_units": assess_split_units,
            "missing_justification_units": missing_just_units,
            "recommend_split_units": recommend_split_units,
        },
        code,
    )


def _ensure_budgets_root(state: Object) -> Object:
    raw = state.get("budgets")
    if not isinstance(raw, dict):
        root: Object = {"schema_version": 1, "entries": {}}
        state["budgets"] = root
        return root
    if not isinstance(raw.get("entries"), dict):
        raw["entries"] = {}
    return raw


def _merge_intervals(
    intervals: Sequence[tuple[float, float]],
    *,
    clip_start: float,
    clip_end: float,
) -> list[tuple[float, float]]:
    clipped: list[tuple[float, float]] = []
    for start, end in intervals:
        s = max(start, clip_start)
        e = min(end, clip_end)
        if e > s:
            clipped.append((s, e))
    if not clipped:
        return []
    clipped.sort(key=lambda pair: (pair[0], pair[1]))
    merged: list[tuple[float, float]] = [clipped[0]]
    for s, e in clipped[1:]:
        prev_s, prev_e = merged[-1]
        if s <= prev_e:
            merged[-1] = (prev_s, max(prev_e, e))
        else:
            merged.append((s, e))
    return merged


def _intervals_duration(intervals: Sequence[tuple[float, float]]) -> float:
    return sum(e - s for s, e in intervals)


def _overlap_duration(
    a_intervals: Sequence[tuple[float, float]],
    b_intervals: Sequence[tuple[float, float]],
) -> float:
    total = 0.0
    for a_s, a_e in a_intervals:
        for b_s, b_e in b_intervals:
            s = max(a_s, b_s)
            e = min(a_e, b_e)
            if e > s:
                total += e - s
    return total


def _resolve_wall_seconds(
    state_path: Path,
    budget_id: str,
    entry: Object,
    clock: BudgetClock,
    *,
    mutate_anchor: bool,
) -> tuple[float, float]:
    started_epoch = parse_utc_timestamp(entry.get("started_at_utc"))
    last_wall = _as_float(entry.get("last_observed_wall_seconds"))
    completed_utc = entry.get("completed_at_utc")
    if isinstance(completed_utc, str) and completed_utc:
        comp_epoch = parse_utc_timestamp(completed_utc)
        wall = max(last_wall, comp_epoch - started_epoch, 0.0)
        return round(wall, 3), started_epoch + wall

    key = (str(state_path.resolve()), budget_id, clock.process_token())
    now_mono = clock.monotonic_seconds()
    now_utc = clock.utc_epoch()

    if key in _LIVE_ANCHORS:
        anchor_mono, anchor_wall = _LIVE_ANCHORS[key]
        wall = max(last_wall, anchor_wall + max(0.0, now_mono - anchor_mono))
    else:
        wall = max(last_wall, now_utc - started_epoch, 0.0)
        if mutate_anchor:
            _LIVE_ANCHORS[key] = (now_mono, wall)

    if mutate_anchor:
        entry["last_observed_wall_seconds"] = round(wall, 3)
    return round(wall, 3), started_epoch + wall


def _compute_entry_durations(
    state_path: Path,
    budget_id: str,
    entry: Object,
    clock: BudgetClock,
    *,
    mutate_anchor: bool,
) -> tuple[Object, bool]:
    started_epoch = parse_utc_timestamp(entry.get("started_at_utc"))
    wall_seconds, effective_end_epoch = _resolve_wall_seconds(
        state_path, budget_id, entry, clock, mutate_anchor=mutate_anchor
    )

    raw_waits = entry.get("wait_intervals")
    waits = [w for w in raw_waits if isinstance(w, dict)] if isinstance(raw_waits, list) else []
    evidenced_pairs: list[tuple[float, float]] = []
    unevidenced_pairs: list[tuple[float, float]] = []
    has_open_evidenced_wait = False

    for w in waits:
        w_start = parse_utc_timestamp(w.get("started_at_utc", started_epoch))
        w_end_raw = w.get("ended_at_utc")
        is_open = w_end_raw is None
        w_end = effective_end_epoch if is_open else parse_utc_timestamp(w_end_raw)
        is_evidenced = w.get("evidenced") is True
        if is_evidenced:
            evidenced_pairs.append((w_start, w_end))
            if is_open:
                has_open_evidenced_wait = True
        else:
            unevidenced_pairs.append((w_start, w_end))

    merged_waits = _merge_intervals(
        evidenced_pairs, clip_start=started_epoch, clip_end=effective_end_epoch
    )
    merged_unexcluded = _merge_intervals(
        unevidenced_pairs, clip_start=started_epoch, clip_end=effective_end_epoch
    )
    wait_seconds = min(_intervals_duration(merged_waits), wall_seconds)
    unexcluded_wait_seconds = min(_intervals_duration(merged_unexcluded), wall_seconds)
    active_seconds = max(0.0, wall_seconds - wait_seconds)

    raw_ver = entry.get("verification_intervals")
    vers = [v for v in raw_ver if isinstance(v, dict)] if isinstance(raw_ver, list) else []
    ver_pairs: list[tuple[float, float]] = []
    for v in vers:
        v_start = parse_utc_timestamp(v.get("started_at_utc", started_epoch))
        v_end_raw = v.get("ended_at_utc")
        v_end = effective_end_epoch if v_end_raw is None else parse_utc_timestamp(v_end_raw)
        ver_pairs.append((v_start, v_end))

    merged_ver = _merge_intervals(ver_pairs, clip_start=started_epoch, clip_end=effective_end_epoch)
    ver_wall = _intervals_duration(merged_ver)
    ver_wait_overlap = _overlap_duration(merged_ver, merged_waits)
    active_ver_seconds = min(max(0.0, ver_wall - ver_wait_overlap), active_seconds)
    if vers:
        verification_seconds = active_ver_seconds
    else:
        direct_ver = _as_float(entry.get("recorded_check_seconds"))
        verification_seconds = min(direct_ver, active_seconds)
    implementation_active = max(0.0, active_seconds - verification_seconds)

    role = str(entry.get("role") or "worker")
    is_review = role in REVIEW_ROLES
    durations: Object = {
        "wall_seconds": round(wall_seconds, 3),
        "active_seconds": round(active_seconds, 3),
        "wait_seconds": round(wait_seconds, 3),
        "unexcluded_wait_seconds": round(unexcluded_wait_seconds, 3),
        "verification_seconds": round(verification_seconds, 3),
        "implementation_active_seconds": 0.0 if is_review else round(implementation_active, 3),
        "parallel_review_seconds": round(active_seconds, 3) if is_review else 0.0,
    }
    return durations, has_open_evidenced_wait


def is_short_review_budget(role: str, target_minutes: float) -> bool:
    return role in REVIEW_ROLES and target_minutes <= SHORT_REVIEW_MAX_MINUTES


def compute_threshold_schedule(
    *,
    base_target_seconds: float,
    extension_seconds: float,
    role: str,
    active_seconds: float,
) -> list[tuple[str, float]]:
    base_minutes = base_target_seconds / 60.0
    short_rev = is_short_review_budget(role, base_minutes)
    schedule: list[tuple[str, float]] = []

    if short_rev:
        warn_min = math.floor(base_minutes * 0.80)
        if warn_min >= 1:
            schedule.append(("warn_80", round(warn_min * 60.0, 3)))
    else:
        w80 = round(base_target_seconds * 0.80, 3)
        w95 = round(base_target_seconds * 0.95, 3)
        if 0 < w80 < base_target_seconds:
            schedule.append(("warn_80", w80))
        if w80 < w95 < base_target_seconds:
            schedule.append(("warn_95", w95))

    schedule.append(("target_100", round(base_target_seconds, 3)))

    effective_target = round(base_target_seconds + extension_seconds, 3)
    ext_lbl = f"{round(effective_target / 60.0, 2):g}m"
    if extension_seconds > 0:
        schedule.append((f"extended_target_{ext_lbl}", effective_target))

    if active_seconds >= effective_target + OVERDUE_STEP_SECONDS:
        steps = math.floor((active_seconds - effective_target) / OVERDUE_STEP_SECONDS + 1e-9)
        for k in range(1, steps + 1):
            overdue_min = k * 5
            tid = (
                f"overdue_ext_{ext_lbl}_{overdue_min}m"
                if extension_seconds > 0
                else f"overdue_{overdue_min}m"
            )
            schedule.append((tid, round(effective_target + k * OVERDUE_STEP_SECONDS, 3)))
    return schedule


def _format_minutes_compact(seconds: float) -> str:
    mins = seconds / 60.0
    if abs(mins - round(mins)) < 0.05:
        return f"{round(mins)}m"
    return f"{mins:.1f}m"


def build_reminder_message(
    *,
    entry: Mapping[str, Any],
    highest_threshold_id: str,
    coalesced_ids: Sequence[str],
    active_seconds: float,
    effective_target_seconds: float,
    eta_requested: bool,
) -> str:
    role = str(entry.get("role") or "worker")
    phase = str(entry.get("phase") or ("review" if role in REVIEW_ROLES else "implementation"))
    subject = str(entry.get("unit") or entry.get("review_id") or entry.get("budget_id") or "task")
    active_lbl = _format_minutes_compact(active_seconds)
    target_lbl = _format_minutes_compact(effective_target_seconds)
    rem_sec = max(0.0, effective_target_seconds - active_seconds)
    over_sec = max(0.0, active_seconds - effective_target_seconds)
    coalesced_note = (
        f" (coalesced {len(coalesced_ids)} thresholds)" if len(coalesced_ids) > 1 else ""
    )

    if role in REVIEW_ROLES:
        if highest_threshold_id.startswith("warn_"):
            return (
                f"[Review budget warning {subject}: {active_lbl}/{target_lbl} active, "
                f"{_format_minutes_compact(rem_sec)} remaining | role: {role}]{coalesced_note} "
                "Prioritize blocking defects on acceptance criteria and changed lines "
                "(shipment focus); defer minor/speculative polish and prepare verdict."
            )
        if highest_threshold_id == "target_100" or highest_threshold_id.startswith(
            "extended_target_"
        ):
            return (
                f"[Review budget target reached {subject}: {active_lbl}/{target_lbl} active | "
                f"role: {role}]{coalesced_note} Report remaining ETA or conclude review now. "
                "Preserve shipment focus and report exact reviewed scope and any unreviewed scope."
            )
        return (
            f"[Review budget overdue +{_format_minutes_compact(over_sec)} {subject}: "
            f"{active_lbl}/{target_lbl} active | role: {role}]{coalesced_note} "
            "Soft target is advisory—continue mandatory scope coverage prioritizing blocking "
            "defects (shipment focus), defer minor polish, and explicitly report reviewed "
            "files/criteria, remaining unreviewed coverage, and remaining ETA."
        )

    eta_clause = (
        " Report remaining ETA and what_remains via EXEC budget-report (or state.md)."
        if eta_requested
        else ""
    )
    if highest_threshold_id == "warn_80":
        if phase in {"local_verification", "verification"}:
            guidance = "Complete mandatory verification checks; make no optional scope additions."
        elif phase in {"test_author", "test_review", "red", "research", "planning"}:
            guidance = (
                "Focus on core acceptance tests and move cleanly toward RED/implementation "
                "without skipping required test reviews."
            )
        else:
            guidance = (
                "Focus on core acceptance criteria, redirect optional refactors to follow-ups, "
                "and reserve headroom for mandatory verification."
            )
        return (
            f"[Budget 80% {subject}: {active_lbl}/{target_lbl} active, "
            f"{_format_minutes_compact(rem_sec)} remaining | phase: {phase}]{coalesced_note} "
            f"{guidance}"
        )

    if highest_threshold_id == "warn_95":
        return (
            f"[Budget 95% {subject}: {active_lbl}/{target_lbl} active, "
            f"{_format_minutes_compact(rem_sec)} remaining | phase: {phase}]{coalesced_note} "
            "Wrap up current edits, redirect optional cleanup to follow-ups, and run mandatory "
            "verification—never skip required checks or quality gates."
        )

    if highest_threshold_id == "target_100" or highest_threshold_id.startswith("extended_target_"):
        return (
            f"[Budget target reached {subject}: {active_lbl}/{target_lbl} active | "
            f"phase: {phase}]{coalesced_note}{eta_clause} Redirect optional work to follow-ups "
            "and finish mandatory implementation and verification without waiving quality checks."
        )

    if phase in {"local_verification", "verification"}:
        over_guidance = (
            "Mandatory verification in progress—let required checks complete (request a bounded "
            "extension if suite runtime requires it) and make no optional edits."
        )
    else:
        over_guidance = (
            "Soft target is advisory—continue productive mandatory work, cut all non-mandatory "
            "work to follow-ups, refresh remaining ETA, never expand scope or waive required "
            "checks, and return STATUS: BLOCKED only if stalled without progress."
        )
    return (
        f"[Budget overdue +{_format_minutes_compact(over_sec)} {subject}: "
        f"{active_lbl}/{target_lbl} active | phase: {phase}]{coalesced_note}{eta_clause} "
        f"{over_guidance}"
    )


def build_prompt_budget_block(entry: Mapping[str, Any]) -> str:
    role = str(entry.get("role") or "worker")
    bid = str(entry.get("budget_id") or "")
    target_min = float(entry.get("target_minutes") or 20.0)
    bd = entry.get("budget_breakdown")
    bd_str = ""
    if isinstance(bd, Mapping):
        impl_m = bd.get("implementation_minutes")
        ver_m = bd.get("verification_minutes")
        bd_str = f" (implementation: {impl_m}m, verification: {ver_m}m)"
    if role in REVIEW_ROLES:
        short = is_short_review_budget(role, target_min)
        warn_desc = (
            f"single warning at {math.floor(target_min * 0.80)}m, target {target_min:g}m, "
            "then every 5 active minutes overdue"
            if short
            else f"80%/95%/target ({target_min:g}m), then every 5 active minutes overdue"
        )
        return (
            f"Time budget: {target_min:g}m active ({bid}; {warn_desc}). "
            "Prioritize blocking acceptance/invariant defects (shipment focus), defer minor "
            "follow-ups, and report exact reviewed vs unreviewed coverage."
        )
    return (
        f"Time budget: {target_min:g}m active{bd_str} ({bid}; separate from the 45m liveness "
        "watchdog; reminders at 80%, 95%, target with ETA request, and every 5 active minutes "
        "overdue). Never waive required tests/checks or expand owns scope; redirect optional "
        "polish to follow-ups."
    )


def _merge_wait_intervals_by_id(
    primary_raw: Json,
    incoming_raw: Json,
) -> list[Json]:
    merged: list[Object] = []
    index_by_key: dict[tuple[str, str], int] = {}
    open_by_id: dict[str, int] = {}
    seen_blobs: set[str] = set()

    for src in (primary_raw, incoming_raw):
        if not isinstance(src, list):
            continue
        for item in src:
            if not isinstance(item, dict):
                continue
            w: Object = dict(item)
            wid = str(w.get("wait_id") or "").strip()
            s_utc = str(w.get("started_at_utc") or "")
            e_utc = w.get("ended_at_utc")
            if wid:
                key = (wid, s_utc)
                idx = index_by_key.get(key)
                if idx is None and wid in open_by_id and e_utc is not None:
                    open_idx = open_by_id[wid]
                    prev_s = merged[open_idx].get("started_at_utc")
                    if prev_s is None or parse_utc_timestamp(e_utc) >= parse_utc_timestamp(prev_s):
                        idx = open_idx
                if idx is not None:
                    prev = merged[idx]
                    if prev.get("ended_at_utc") is None and e_utc is not None:
                        prev["ended_at_utc"] = e_utc
                        open_by_id.pop(wid, None)
                    elif (
                        isinstance(prev.get("ended_at_utc"), str)
                        and isinstance(e_utc, str)
                        and parse_utc_timestamp(e_utc) > parse_utc_timestamp(prev["ended_at_utc"])
                    ):
                        prev["ended_at_utc"] = e_utc
                    if w.get("evidenced") is True:
                        prev["evidenced"] = True
                    if not prev.get("evidence") and w.get("evidence"):
                        prev["evidence"] = w.get("evidence")
                    continue
                new_idx = len(merged)
                merged.append(w)
                index_by_key[key] = new_idx
                if e_utc is None:
                    open_by_id[wid] = new_idx
            else:
                blob = json.dumps(w, sort_keys=True)
                if blob not in seen_blobs:
                    merged.append(w)
                    seen_blobs.add(blob)
    return cast(list[Json], merged)


def _entry_round(bid: str, entry: Mapping[str, Any]) -> int:
    raw_r = entry.get("round")
    if isinstance(raw_r, int) and not isinstance(raw_r, bool) and raw_r >= 1:
        return raw_r
    marker = ":round:"
    if marker in bid:
        tail = bid.rsplit(marker, 1)[-1]
        try:
            parsed = int(tail)
            if parsed >= 1:
                return parsed
        except ValueError:
            pass
    return 1


def _reviewer_identity(
    bid: str, entry: Mapping[str, Any]
) -> tuple[str, str, str | None, str | None]:
    rev_id = str(entry.get("review_id") or "")
    if not rev_id and bid.startswith("review:"):
        parts = bid.split(":")
        if len(parts) >= 3:
            rev_id = parts[1]
    role = str(entry.get("role") or "")
    vendor_raw = entry.get("vendor")
    vendor = str(vendor_raw).strip() if isinstance(vendor_raw, str) and vendor_raw.strip() else None
    unit_raw = entry.get("unit")
    unit = str(unit_raw).strip() if isinstance(unit_raw, str) and unit_raw.strip() else None
    return (rev_id, role, vendor, unit)


def _atomic_write_json_file(target: Path, payload: Object) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd_tmp, tmp_name = tempfile.mkstemp(dir=target.parent)
    try:
        with os.fdopen(fd_tmp, "w", encoding="utf-8") as out_f:
            json.dump(payload, out_f, sort_keys=True, indent=2)
            out_f.write("\n")
        os.replace(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _sanitized_budget_sync_entry(bid: str, entry: Mapping[str, Any]) -> Object:
    return {
        "budget_id": bid,
        "status": str(entry.get("status") or "active"),
        "completed_at_utc": cast(Json, entry.get("completed_at_utc")),
        "extension_seconds": _as_float(entry.get("extension_seconds")),
        "extensions": cast(
            Json,
            json.loads(json.dumps(list(entry.get("extensions") or [])))
            if isinstance(entry.get("extensions"), list)
            else [],
        ),
        "wait_intervals": cast(
            Json,
            json.loads(json.dumps(list(entry.get("wait_intervals") or [])))
            if isinstance(entry.get("wait_intervals"), list)
            else [],
        ),
        "emitted_thresholds": cast(
            Json,
            [str(x) for x in entry.get("emitted_thresholds", []) if isinstance(x, str)]
            if isinstance(entry.get("emitted_thresholds"), list)
            else [],
        ),
    }


def _sync_worktree_controller_snapshot(
    store_state_path: Path,
    entry: Mapping[str, Any],
    *,
    explicit_worktree: Path | None = None,
    explicit_ctrl_state_path: Path | None = None,
) -> Path | None:
    wt_raw = str(explicit_worktree) if explicit_worktree is not None else entry.get("worktree")
    bid_raw = entry.get("budget_id")
    if not (
        isinstance(wt_raw, str) and wt_raw.strip() and isinstance(bid_raw, str) and bid_raw.strip()
    ):
        return None
    wt = Path(wt_raw.strip()).resolve()
    if not wt.is_dir():
        return None
    orch_dir = wt / ".mz" / "orchestrate"
    local_exec = (orch_dir / "execution.json").resolve()
    ctrl_origin = (
        explicit_ctrl_state_path.resolve()
        if explicit_ctrl_state_path is not None
        else store_state_path.resolve()
    )
    if ctrl_origin == local_exec:
        return None

    orch_dir.mkdir(parents=True, exist_ok=True)
    snap_path = orch_dir / "controller-budget.snapshot.json"
    bid = bid_raw.strip()
    lock_fd = os.open(f"{snap_path}.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock_fd, "a") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        snap_data: Object = {
            "schema_version": 1,
            "controller_state_path": str(ctrl_origin),
            "budgets": {"entries": {}},
        }
        if snap_path.is_file():
            try:
                loaded = json.loads(snap_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    snap_data = cast(Object, loaded)
            except (OSError, ValueError):
                pass
        snap_data["schema_version"] = 1
        snap_data["controller_state_path"] = str(ctrl_origin)
        b_root = snap_data.get("budgets")
        if not isinstance(b_root, dict):
            b_root = {"entries": {}}
            snap_data["budgets"] = b_root
        b_entries = b_root.get("entries")
        if not isinstance(b_entries, dict):
            b_entries = {}
            b_root["entries"] = b_entries
        b_entries[bid] = _sanitized_budget_sync_entry(bid, entry)
        _atomic_write_json_file(snap_path, snap_data)

    # Keep review-budgets.json status current when a controller marks a review completed/superseded.
    rev_reg_path = orch_dir / "review-budgets.json"
    if (entry.get("review_id") or bid.startswith("review:")) and rev_reg_path.is_file():
        r_fd = os.open(f"{rev_reg_path}.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(r_fd, "a") as r_lock:
            fcntl.flock(r_lock, fcntl.LOCK_EX)
            try:
                r_data = json.loads(rev_reg_path.read_text(encoding="utf-8"))
                if isinstance(r_data, dict) and isinstance(r_data.get("entries"), dict):
                    r_ent = r_data["entries"].get(bid)
                    if isinstance(r_ent, dict) and entry.get("status") in {
                        "completed",
                        "superseded",
                    }:
                        r_ent["status"] = entry.get("status")
                        _atomic_write_json_file(rev_reg_path, cast(Object, r_data))
            except (OSError, ValueError):
                pass

    return snap_path


def _write_worker_budget_context(
    store: Store,
    worktree: Path,
    entry: Mapping[str, Any],
    *,
    worker_state_path: Path | None = None,
    controller_state_path: Path | None = None,
    owner_session_id: str | None = None,
) -> Path:
    wt = worktree.resolve()
    orch_dir = wt / ".mz" / "orchestrate"
    orch_dir.mkdir(parents=True, exist_ok=True)
    local_state = (
        worker_state_path.resolve() if worker_state_path else (orch_dir / "execution.json")
    )

    # Copy a worker-readable DAG snapshot inside worktree so bwrap-masked or sandboxed workers
    # always have a readable --dag path alongside their writable local execution.json.
    dag_snapshot = orch_dir / "dag.snapshot.json"
    dag_data = store.dag()
    dag_snapshot.write_text(json.dumps(dag_data, sort_keys=True, indent=2) + "\n", encoding="utf-8")

    same_state = store.state_path.resolve() == local_state
    sidecar_dag = store.dag_path.resolve()
    if not same_state and local_state.is_file():
        try:
            existing_sidecar = json.loads(local_state.read_text(encoding="utf-8"))
            if isinstance(existing_sidecar, dict) and isinstance(
                existing_sidecar.get("dag_path"), str
            ):
                rec_dag = Path(existing_sidecar["dag_path"])
                if rec_dag.is_file():
                    sidecar_dag = rec_dag.resolve()
        except (OSError, ValueError):
            pass

    bid = str(entry["budget_id"])
    if not same_state:
        local_store = Store(sidecar_dag, local_state)
        with local_store.locked():
            l_state = local_store.read(dag_data)
            l_budgets = _ensure_budgets_root(l_state)
            l_entries = obj(l_budgets["entries"], "entries")
            if bid not in l_entries or not isinstance(l_entries[bid], dict):
                l_entries[bid] = json.loads(json.dumps(dict(entry)))
            else:
                l_existing = obj(l_entries[bid], bid)
                l_existing["wait_intervals"] = _merge_wait_intervals_by_id(
                    l_existing.get("wait_intervals"), cast(Json, entry.get("wait_intervals"))
                )
                l_existing["extension_seconds"] = max(
                    _as_float(l_existing.get("extension_seconds")),
                    _as_float(entry.get("extension_seconds")),
                )
            local_store.save_locked(l_state)

    helper_path = Path(__file__).with_name("execution.py").resolve()
    resolved_ctrl: str | None
    ctrl_path_obj: Path | None = None
    if controller_state_path is not None and controller_state_path.resolve() != local_state:
        ctrl_path_obj = controller_state_path.resolve()
        resolved_ctrl = str(ctrl_path_obj)
    elif not same_state:
        ctrl_path_obj = store.state_path.resolve()
        resolved_ctrl = str(ctrl_path_obj)
    else:
        resolved_ctrl = None

    snap_path: Path | None = None
    if ctrl_path_obj is not None:
        snap_source_entry: Mapping[str, Any] = entry
        if same_state and ctrl_path_obj.is_file():
            try:
                c_raw = json.loads(ctrl_path_obj.read_text(encoding="utf-8"))
                if isinstance(c_raw, dict):
                    cb = c_raw.get("budgets")
                    if isinstance(cb, dict) and isinstance(cb.get("entries"), dict):
                        c_cand = cb["entries"].get(bid)
                        if isinstance(c_cand, dict):
                            snap_source_entry = c_cand
            except (OSError, ValueError):
                pass
        snap_path = _sync_worktree_controller_snapshot(
            store.state_path,
            snap_source_entry,
            explicit_worktree=wt,
            explicit_ctrl_state_path=ctrl_path_obj,
        )

    context_payload: Object = {
        "schema_version": 1,
        "task": dag_data.get("task"),
        "budget_id": bid,
        "unit": cast(Json, entry.get("unit")),
        "attempt": cast(Json, entry.get("attempt")),
        "review_id": cast(Json, entry.get("review_id")),
        "vendor": cast(Json, entry.get("vendor")),
        "round": cast(Json, entry.get("round")),
        "role": str(entry.get("role") or "worker"),
        "status": str(entry.get("status") or "active"),
        "target_minutes": cast(Json, entry.get("target_minutes")),
        "budget_breakdown": cast(Json, entry.get("budget_breakdown")),
        "helper_path": str(helper_path),
        "dag_path": str(dag_snapshot),
        "state_path": str(local_state),
        "controller_state_path": resolved_ctrl,
        "controller_snapshot_path": (
            str(snap_path)
            if snap_path is not None
            else str(orch_dir / "controller-budget.snapshot.json")
        ),
    }
    if owner_session_id:
        context_payload["owner_session_id"] = owner_session_id

    is_review = bool(entry.get("review_id")) or bid.startswith("review:")
    if is_review:
        rev_reg_path = orch_dir / "review-budgets.json"
        lock_fd = os.open(f"{rev_reg_path}.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(lock_fd, "a") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            reg_obj: Object = {"schema_version": 1, "task": dag_data.get("task"), "entries": {}}
            if rev_reg_path.is_file():
                try:
                    loaded_reg = json.loads(rev_reg_path.read_text(encoding="utf-8"))
                    if isinstance(loaded_reg, dict) and isinstance(loaded_reg.get("entries"), dict):
                        reg_obj = cast(Object, loaded_reg)
                except (OSError, ValueError):
                    pass
            reg_entries = obj(reg_obj["entries"], "review_budgets.entries")
            target_ident = _reviewer_identity(bid, entry)
            cur_round = _entry_round(bid, entry)
            for ex_bid, ex_val in list(reg_entries.items()):
                if (
                    ex_bid != bid
                    and isinstance(ex_val, dict)
                    and _reviewer_identity(ex_bid, ex_val) == target_ident
                    and _entry_round(ex_bid, ex_val) < cur_round
                ):
                    ex_val["status"] = "superseded"
            prev_ent = reg_entries.get(bid)
            if (
                isinstance(prev_ent, dict)
                and prev_ent.get("owner_identity")
                and not owner_session_id
            ):
                context_payload["owner_identity"] = prev_ent["owner_identity"]
            elif owner_session_id:
                context_payload["owner_identity"] = owner_session_id
            reg_entries[bid] = context_payload
            _atomic_write_json_file(rev_reg_path, reg_obj)
        return rev_reg_path

    context_path = orch_dir / "budget-context.json"
    lock_fd = os.open(f"{context_path}.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock_fd, "a") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        if context_path.is_file() and not owner_session_id:
            try:
                old_ctx = json.loads(context_path.read_text(encoding="utf-8"))
                if (
                    isinstance(old_ctx, dict)
                    and old_ctx.get("budget_id") == bid
                    and old_ctx.get("owner_session_id")
                ):
                    context_payload["owner_session_id"] = old_ctx["owner_session_id"]
            except (OSError, ValueError):
                pass
        _atomic_write_json_file(context_path, context_payload)
    return context_path


def budget_start(
    store: Store,
    request: Object,
    *,
    clock: BudgetClock | None = None,
) -> Object:
    clk = _effective_clock(clock, request.get("now_utc"))
    now_epoch = clk.utc_epoch()
    now_iso = format_utc_timestamp(now_epoch)

    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        units_map = store.units(dag)

        raw_unit = request.get("unit")
        raw_review = request.get("review_id")
        role_arg = str(request["role"]).strip() if isinstance(request.get("role"), str) else None
        explicit_min = (
            _num(request["target_minutes"], "target_minutes")
            if request.get("target_minutes") is not None
            else None
        )

        unit_obj: Object | None = None
        bid: str
        attempt_num = 1
        round_num_val = 1
        if isinstance(raw_review, str) and raw_review.strip():
            rev_id = raw_review.strip()
            rev_role = role_arg or "code"
            vendor = (
                str(request["vendor"]).strip()
                if isinstance(request.get("vendor"), str) and str(request["vendor"]).strip()
                else None
            )
            scoped_uid = (
                str(raw_unit).strip() if isinstance(raw_unit, str) and raw_unit.strip() else None
            )
            if scoped_uid and scoped_uid in units_map:
                unit_obj = units_map[scoped_uid]
            round_raw = request.get("round", 1)
            if isinstance(round_raw, bool) or not isinstance(round_raw, int) or round_raw < 1:
                raise ExecutionError("round must be a positive integer")
            round_num_val = round_raw
            bid = (
                str(request["budget_id"])
                if isinstance(request.get("budget_id"), str) and str(request["budget_id"]).strip()
                else review_budget_id(
                    rev_id, rev_role, vendor=vendor, unit_id=scoped_uid, round_num=round_num_val
                )
            )
            spec = resolve_budget_spec(
                unit=unit_obj if rev_role == "final_review" else None,
                role=rev_role,
                explicit_minutes=explicit_min,
            )
        elif isinstance(raw_unit, str) and raw_unit.strip():
            uid = raw_unit.strip()
            if uid not in units_map:
                raise ExecutionError(f"unknown unit: {uid}")
            unit_obj = units_map[uid]
            raw_att = request.get("attempt", unit_obj.get("attempts") or 1)
            if isinstance(raw_att, bool) or not isinstance(raw_att, int) or raw_att < 1:
                raise ExecutionError("attempt must be a positive integer")
            attempt_num = raw_att
            bid = (
                str(request["budget_id"])
                if isinstance(request.get("budget_id"), str) and str(request["budget_id"]).strip()
                else unit_budget_id(uid, attempt_num)
            )
            spec = resolve_budget_spec(
                unit=unit_obj,
                role=role_arg,
                complexity=(
                    str(request["complexity"])
                    if isinstance(request.get("complexity"), str)
                    else None
                ),
                explicit_minutes=explicit_min,
            )
        else:
            raise ExecutionError("budget-start requires 'unit' or 'review_id'")

        budgets_root = _ensure_budgets_root(state)
        entries = obj(budgets_root["entries"], "budgets.entries")

        # Supersede earlier rounds for the same reviewer identity or earlier active unit attempts.
        if isinstance(raw_review, str) and raw_review.strip():
            target_ident = (rev_id, rev_role, vendor, scoped_uid)
            for existing_id, existing_val in entries.items():
                if (
                    existing_id != bid
                    and isinstance(existing_val, dict)
                    and _reviewer_identity(existing_id, existing_val) == target_ident
                    and _entry_round(existing_id, existing_val) < round_num_val
                ):
                    if existing_val.get("status") in {"active", "paused"}:
                        _w, eff_ep = _resolve_wall_seconds(
                            store.state_path, existing_id, existing_val, clk, mutate_anchor=True
                        )
                        existing_val["completed_at_utc"] = format_utc_timestamp(eff_ep)
                    existing_val["status"] = "superseded"
        elif unit_obj is not None and raw_review is None:
            uid_str = str(unit_obj["id"])
            prefix = f"unit:{uid_str}:attempt:"
            for existing_id, existing_val in entries.items():
                if (
                    existing_id.startswith(prefix)
                    and existing_id != bid
                    and isinstance(existing_val, dict)
                    and existing_val.get("status") in {"active", "paused"}
                ):
                    _w, eff_ep = _resolve_wall_seconds(
                        store.state_path, existing_id, existing_val, clk, mutate_anchor=True
                    )
                    existing_val["status"] = "superseded"
                    existing_val["completed_at_utc"] = format_utc_timestamp(eff_ep)

        ctrl_state_arg = (
            Path(str(request["controller_state"]))
            if isinstance(request.get("controller_state"), str)
            and str(request["controller_state"]).strip()
            else None
        )

        existing = entries.get(bid)
        if isinstance(existing, dict):
            entry = existing
            _resolve_wall_seconds(store.state_path, bid, entry, clk, mutate_anchor=True)
            if isinstance(request.get("phase"), str) and str(request["phase"]).strip():
                entry["phase"] = str(request["phase"]).strip()
            if explicit_min is not None:
                entry["target_minutes"] = spec["target_minutes"]
                entry["base_target_seconds"] = spec["target_seconds"]
                entry["budget_breakdown"] = spec.get("budget_breakdown")
        else:
            seeded_from_ctrl: Object | None = None
            if (
                ctrl_state_arg is not None
                and ctrl_state_arg.is_file()
                and ctrl_state_arg.resolve() != store.state_path.resolve()
            ):
                try:
                    c_raw = json.loads(ctrl_state_arg.read_text(encoding="utf-8"))
                    if isinstance(c_raw, dict):
                        cb = c_raw.get("budgets")
                        if isinstance(cb, dict) and isinstance(cb.get("entries"), dict):
                            cand = cb["entries"].get(bid)
                            if isinstance(cand, dict):
                                seeded_from_ctrl = cast(Object, json.loads(json.dumps(cand)))
                except (OSError, ValueError):
                    seeded_from_ctrl = None

            if seeded_from_ctrl is not None:
                entry = seeded_from_ctrl
                if isinstance(request.get("phase"), str) and str(request["phase"]).strip():
                    entry["phase"] = str(request["phase"]).strip()
                if explicit_min is not None:
                    entry["target_minutes"] = spec["target_minutes"]
                    entry["base_target_seconds"] = spec["target_seconds"]
                    entry["budget_breakdown"] = spec.get("budget_breakdown")
            else:
                phase_default = "review" if str(spec["role"]) in REVIEW_ROLES else "setup"
                phase_val = (
                    str(request["phase"]).strip()
                    if isinstance(request.get("phase"), str) and str(request["phase"]).strip()
                    else phase_default
                )
                entry = {
                    "budget_id": bid,
                    "unit": str(unit_obj["id"]) if unit_obj is not None else raw_unit,
                    "attempt": attempt_num if raw_review is None else None,
                    "round": round_num_val
                    if isinstance(raw_review, str) and raw_review.strip()
                    else None,
                    "review_id": raw_review.strip()
                    if isinstance(raw_review, str) and raw_review.strip()
                    else None,
                    "vendor": (
                        str(request["vendor"]).strip()
                        if isinstance(request.get("vendor"), str) and str(request["vendor"]).strip()
                        else None
                    ),
                    "units": request.get(
                        "units",
                        [str(unit_obj["id"])] if unit_obj is not None else [],
                    ),
                    "kind": str(unit_obj.get("kind") or "change") if unit_obj is not None else None,
                    "skill": str(unit_obj.get("skill") or "") if unit_obj is not None else None,
                    "complexity": _complexity_bucket(unit_obj) if unit_obj is not None else None,
                    "role": spec["role"],
                    "source": spec["source"],
                    "phase": phase_val,
                    "status": "active",
                    "started_at_utc": now_iso,
                    "completed_at_utc": None,
                    "target_minutes": spec["target_minutes"],
                    "base_target_seconds": spec["target_seconds"],
                    "extension_seconds": 0.0,
                    "budget_breakdown": spec.get("budget_breakdown"),
                    "last_observed_wall_seconds": 0.0,
                    "recorded_check_seconds": 0.0,
                    "wait_intervals": [],
                    "verification_intervals": [],
                    "extensions": [],
                    "emitted_thresholds": [],
                    "delivery_log": [],
                    "eta_reports": [],
                    "redirected_optional": [],
                    "coverage_report": None,
                }
            entries[bid] = entry

        raw_wt = request.get("worktree")
        if isinstance(raw_wt, str) and raw_wt.strip():
            entry["worktree"] = str(Path(raw_wt.strip()).resolve())

        if entry.get("completed_at_utc") is None:
            _LIVE_ANCHORS[(str(store.state_path.resolve()), bid, clk.process_token())] = (
                clk.monotonic_seconds(),
                _as_float(entry.get("last_observed_wall_seconds")),
            )
        store.save_locked(state)

    context_file: str | None = None
    if isinstance(raw_wt, str) and raw_wt.strip():
        wt_path = Path(raw_wt.strip())
        worker_state_arg = (
            Path(str(request["worker_state"]))
            if isinstance(request.get("worker_state"), str)
            else None
        )
        owner_sid_arg = (
            str(request["owner_session_id"]).strip()
            if isinstance(request.get("owner_session_id"), str)
            and str(request["owner_session_id"]).strip()
            else None
        )
        ctx_path = _write_worker_budget_context(
            store,
            wt_path,
            entry,
            worker_state_path=worker_state_arg,
            controller_state_path=ctrl_state_arg,
            owner_session_id=owner_sid_arg,
        )
        context_file = str(ctx_path)
    elif entry.get("worktree"):
        _sync_worktree_controller_snapshot(store.state_path, entry)

    base_sec = float(cast(float, entry["base_target_seconds"]))
    ext_sec = float(cast(float, entry.get("extension_seconds") or 0.0))
    eff_sec = round(base_sec + ext_sec, 3)
    return {
        "budget_id": bid,
        "status": entry["status"],
        "role": entry["role"],
        "phase": entry["phase"],
        "started_at_utc": entry["started_at_utc"],
        "target_minutes": entry["target_minutes"],
        "target_seconds": base_sec,
        "effective_target_seconds": eff_sec,
        "budget_breakdown": entry.get("budget_breakdown"),
        "prompt_block": build_prompt_budget_block(entry),
        "worker_context_path": context_file,
    }


def _find_entry_id(
    entries: Mapping[str, Any],
    dag_units: Mapping[str, Object],
    *,
    budget_id: str | None = None,
    unit_id: str | None = None,
    attempt: int | None = None,
    review_id: str | None = None,
    role: str | None = None,
    vendor: str | None = None,
    round_num: int | None = None,
) -> str | None:
    if budget_id:
        return budget_id if budget_id in entries else None
    if review_id:
        rev_clean = review_id.strip()
        role_clean = role.strip() if isinstance(role, str) and role.strip() else None
        vendor_clean = vendor.strip() if isinstance(vendor, str) and vendor.strip() else None
        unit_clean = unit_id.strip() if isinstance(unit_id, str) and unit_id.strip() else None
        grouped: dict[tuple[str, str, str | None, str | None], list[tuple[int, str]]] = {}
        for k, val in entries.items():
            if not isinstance(val, Mapping):
                continue
            ident = _reviewer_identity(str(k), val)
            if ident[0] != rev_clean:
                continue
            if role_clean is not None and ident[1] != role_clean:
                continue
            if vendor_clean is not None and ident[2] != vendor_clean:
                continue
            if unit_clean is not None and ident[3] != unit_clean:
                continue
            r_num = _entry_round(str(k), val)
            if round_num is not None and r_num != round_num:
                continue
            grouped.setdefault(ident, []).append((r_num, str(k)))
        if not grouped:
            return None
        if len(grouped) > 1:
            raise ExecutionError(
                f"ambiguous review budget lookup for review_id={rev_clean!r}; "
                "specify budget_id, role, vendor, or unit"
            )
        only_list = next(iter(grouped.values()))
        only_list.sort(key=lambda pair: (pair[0], pair[1]))
        return only_list[-1][1]
    if unit_id:
        if attempt is not None:
            candidate = unit_budget_id(unit_id, attempt)
            return candidate if candidate in entries else None
        dag_u = dag_units.get(unit_id, {})
        dag_att = dag_u.get("attempts")
        prefix = f"unit:{unit_id}:attempt:"
        matching = [k for k in entries if k.startswith(prefix)]
        if isinstance(dag_att, int) and not isinstance(dag_att, bool) and dag_att >= 1:
            candidate = unit_budget_id(unit_id, dag_att)
            if candidate in entries:
                return candidate
            if matching:
                max_existing = max(int(k.rsplit(":", 1)[-1]) for k in matching)
                if dag_att > max_existing and str(dag_u.get("status") or "") == "running":
                    return None
        if matching:
            return max(matching, key=lambda item: int(item.rsplit(":", 1)[-1]))
    return None


def _lazy_init_legacy_unit_entry(
    dag_unit: Mapping[str, Any],
    *,
    now_epoch: float,
    suppress_historical_burst: bool = True,
) -> tuple[str, Object]:
    uid = text(cast(Json, dag_unit.get("id")), "unit.id")
    raw_att = dag_unit.get("attempts")
    att = (
        raw_att
        if isinstance(raw_att, int) and not isinstance(raw_att, bool) and raw_att >= 1
        else 1
    )
    bid = unit_budget_id(uid, att)
    spec = resolve_budget_spec(unit=dag_unit)
    raw_started = dag_unit.get("started_at")
    started_epoch = (
        float(raw_started)
        if isinstance(raw_started, int | float) and not isinstance(raw_started, bool)
        else now_epoch
    )
    raw_ended = dag_unit.get("ended_at")
    u_status = str(dag_unit.get("status") or "pending")
    completed_iso: str | None = None
    entry_status = "active" if u_status == "running" else "completed"
    if u_status in {"done", "merged", "failed", "blocked", "skipped"}:
        end_ep = (
            float(raw_ended)
            if isinstance(raw_ended, int | float) and not isinstance(raw_ended, bool)
            else now_epoch
        )
        completed_iso = format_utc_timestamp(max(end_ep, started_epoch))

    base_sec = float(cast(float, spec["target_seconds"]))
    elapsed_so_far = max(0.0, now_epoch - started_epoch)
    pre_emitted: list[Json] = []
    if suppress_historical_burst and elapsed_so_far > 0:
        sched = compute_threshold_schedule(
            base_target_seconds=base_sec,
            extension_seconds=0.0,
            role=str(spec["role"]),
            active_seconds=elapsed_so_far,
        )
        pre_emitted = [tid for tid, tsec in sched if elapsed_so_far >= tsec]

    entry: Object = {
        "budget_id": bid,
        "unit": uid,
        "attempt": att,
        "review_id": None,
        "vendor": None,
        "units": [uid],
        "role": spec["role"],
        "source": "lazy_legacy_resume",
        "phase": "implementation",
        "status": entry_status,
        "started_at_utc": format_utc_timestamp(started_epoch),
        "completed_at_utc": completed_iso,
        "target_minutes": spec["target_minutes"],
        "base_target_seconds": base_sec,
        "extension_seconds": 0.0,
        "budget_breakdown": spec.get("budget_breakdown"),
        "last_observed_wall_seconds": round(elapsed_so_far, 3),
        "recorded_check_seconds": 0.0,
        "wait_intervals": [],
        "verification_intervals": [],
        "extensions": [],
        "emitted_thresholds": pre_emitted,
        "suppressed_on_lazy_resume": list(pre_emitted),
        "delivery_log": [],
        "eta_reports": [],
        "redirected_optional": [],
        "coverage_report": None,
    }
    return bid, entry


@dataclass
class _ExternalControllerState:
    emitted: set[str] = field(default_factory=set)
    extension_seconds: float = 0.0
    extensions: list[Json] = field(default_factory=list)
    wait_intervals: list[Json] = field(default_factory=list)
    status: str | None = None
    completed_at_utc: str | None = None


def _read_external_controller_state(
    controller_state_path: Path | None,
    budget_id: str,
    *,
    controller_snapshot_path: Path | None = None,
    local_state_path: Path | None = None,
) -> _ExternalControllerState:
    candidates: list[Path] = []
    if controller_state_path is not None:
        candidates.append(controller_state_path)
    if controller_snapshot_path is not None and controller_snapshot_path not in candidates:
        candidates.append(controller_snapshot_path)
    if local_state_path is not None:
        default_snap = local_state_path.resolve().parent / "controller-budget.snapshot.json"
        if default_snap not in candidates:
            candidates.append(default_snap)

    resolved_local = str(local_state_path.resolve()) if local_state_path is not None else None
    emitted: set[str] = set()
    ext_sec = 0.0
    exts: list[Json] = []
    seen_ext_blobs: set[str] = set()
    waits: list[Json] = []
    st_val: str | None = None
    comp_val: str | None = None

    for cand_path in candidates:
        if not cand_path.is_file():
            continue
        if resolved_local is not None and str(cand_path.resolve()) == resolved_local:
            continue
        try:
            raw = json.loads(cand_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(raw, dict):
            continue
        if resolved_local is not None and raw.get("controller_state_path") == resolved_local:
            continue
        budgets = raw.get("budgets")
        if not isinstance(budgets, dict) or not isinstance(budgets.get("entries"), dict):
            continue
        entry = budgets["entries"].get(budget_id)
        if not isinstance(entry, dict):
            continue
        emitted_raw = entry.get("emitted_thresholds")
        if isinstance(emitted_raw, list):
            emitted.update(str(x) for x in emitted_raw if isinstance(x, str))
        ext_sec = max(ext_sec, float(entry.get("extension_seconds") or 0.0))
        raw_exts = entry.get("extensions")
        if isinstance(raw_exts, list):
            for ext_item in raw_exts:
                blob = json.dumps(ext_item, sort_keys=True)
                if blob not in seen_ext_blobs:
                    exts.append(ext_item)
                    seen_ext_blobs.add(blob)
        raw_waits = entry.get("wait_intervals")
        if isinstance(raw_waits, list):
            waits = _merge_wait_intervals_by_id(waits, raw_waits)
        raw_st = entry.get("status")
        if (
            isinstance(raw_st, str)
            and raw_st
            and (st_val not in {"completed", "superseded"} or raw_st in {"completed", "superseded"})
        ):
            st_val = raw_st
        raw_comp = entry.get("completed_at_utc")
        if isinstance(raw_comp, str) and raw_comp:
            comp_val = raw_comp

    return _ExternalControllerState(
        emitted=emitted,
        extension_seconds=ext_sec,
        extensions=exts,
        wait_intervals=waits,
        status=st_val,
        completed_at_utc=comp_val,
    )


def budget_status(
    store: Store,
    *,
    budget_id: str | None = None,
    unit_id: str | None = None,
    attempt: int | None = None,
    review_id: str | None = None,
    role: str | None = None,
    vendor: str | None = None,
    phase: str | None = None,
    transport: str = "worker_cli",
    controller_state_path: Path | None = None,
    controller_snapshot_path: Path | None = None,
    peek: bool = False,
    lazy_resume: bool = True,
    now_utc: Json = None,
    clock: BudgetClock | None = None,
) -> Object:
    clk = _effective_clock(clock, now_utc)
    now_epoch = clk.utc_epoch()
    now_iso = format_utc_timestamp(now_epoch)

    ext_state = (
        _read_external_controller_state(
            controller_state_path,
            budget_id,
            controller_snapshot_path=controller_snapshot_path,
            local_state_path=store.state_path,
        )
        if budget_id
        else _ExternalControllerState()
    )

    if peek:
        dag = store.dag()
        state = store.read(dag)
        units_map = store.units(dag)
        raw_budgets = state.get("budgets")
        entries = (
            obj(raw_budgets.get("entries"), "entries")
            if isinstance(raw_budgets, dict) and isinstance(raw_budgets.get("entries"), dict)
            else {}
        )
        found_id = _find_entry_id(
            entries,
            units_map,
            budget_id=budget_id,
            unit_id=unit_id,
            attempt=attempt,
            review_id=review_id,
            role=role,
            vendor=vendor,
        )
        if found_id is None:
            if lazy_resume and unit_id and unit_id in units_map:
                found_id, entry = _lazy_init_legacy_unit_entry(
                    units_map[unit_id], now_epoch=now_epoch, suppress_historical_burst=True
                )
            else:
                raise ExecutionError(
                    f"unknown budget entry for {budget_id or unit_id or review_id}"
                )
        else:
            entry = obj(entries[found_id], found_id)
        if not budget_id:
            ext_state = _read_external_controller_state(
                controller_state_path,
                found_id,
                controller_snapshot_path=controller_snapshot_path,
                local_state_path=store.state_path,
            )
        return _evaluate_entry_status(
            store.state_path,
            found_id,
            entry,
            clk,
            now_iso=now_iso,
            phase=phase,
            transport=transport,
            external_state=ext_state,
            consume=False,
        )

    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        units_map = store.units(dag)
        budgets_root = _ensure_budgets_root(state)
        entries = obj(budgets_root["entries"], "entries")
        found_id = _find_entry_id(
            entries,
            units_map,
            budget_id=budget_id,
            unit_id=unit_id,
            attempt=attempt,
            review_id=review_id,
            role=role,
            vendor=vendor,
        )
        if found_id is None:
            if lazy_resume and unit_id and unit_id in units_map:
                found_id, entry = _lazy_init_legacy_unit_entry(
                    units_map[unit_id], now_epoch=now_epoch, suppress_historical_burst=True
                )
                u_prefix = f"unit:{unit_id}:attempt:"
                for prev_k, prev_v in entries.items():
                    if (
                        prev_k.startswith(u_prefix)
                        and prev_k != found_id
                        and isinstance(prev_v, dict)
                        and prev_v.get("status") in {"active", "paused"}
                    ):
                        prev_v["status"] = "superseded"
                        prev_v["completed_at_utc"] = now_iso
                entries[found_id] = entry
            else:
                raise ExecutionError(
                    f"unknown budget entry for {budget_id or unit_id or review_id}"
                )
        else:
            entry = obj(entries[found_id], found_id)

        if not budget_id:
            ext_state = _read_external_controller_state(
                controller_state_path,
                found_id,
                controller_snapshot_path=controller_snapshot_path,
                local_state_path=store.state_path,
            )
        result = _evaluate_entry_status(
            store.state_path,
            found_id,
            entry,
            clk,
            now_iso=now_iso,
            phase=phase,
            transport=transport,
            external_state=ext_state,
            consume=True,
        )
        store.save_locked(state)
    _sync_worktree_controller_snapshot(store.state_path, entry)
    return result


def budget_overdue(
    store: Store,
    *,
    now_utc: Json = None,
    clock: BudgetClock | None = None,
) -> Object:
    """List running budgets past target from controller timestamps alone (read-only)."""
    clk = _effective_clock(clock, now_utc)
    dag = store.dag()
    state = store.read(dag)
    units_map = store.units(dag)
    raw_budgets = state.get("budgets")
    entries = (
        obj(raw_budgets.get("entries"), "entries")
        if isinstance(raw_budgets, dict) and isinstance(raw_budgets.get("entries"), dict)
        else {}
    )
    overdue: list[Json] = []
    for bid, raw in sorted(entries.items()):
        entry = obj(raw, bid)
        if entry.get("status") not in {"active", "paused"} or entry.get("completed_at_utc"):
            continue
        unit_id = entry.get("unit")
        # A unit the controller already closed is not running, whatever the child reported.
        if (
            isinstance(unit_id, str)
            and str(units_map.get(unit_id, {}).get("status") or "pending") != "running"
        ):
            continue
        durations, _ = _compute_entry_durations(
            store.state_path, bid, entry, clk, mutate_anchor=False
        )
        target = float(cast(float, entry["base_target_seconds"])) + _as_float(
            entry.get("extension_seconds")
        )
        active = float(cast(float, durations["active_seconds"]))
        if active > target:
            overdue.append(
                {
                    "budget_id": bid,
                    "unit": unit_id,
                    "review_id": entry.get("review_id"),
                    "role": entry.get("role"),
                    "active_seconds": active,
                    "effective_target_seconds": round(target, 3),
                    "overrun_seconds": round(active - target, 3),
                }
            )
    return {"overdue": overdue, "count": len(overdue)}


def _evaluate_entry_status(
    state_path: Path,
    budget_id: str,
    entry: Object,
    clock: BudgetClock,
    *,
    now_iso: str,
    phase: str | None,
    transport: str,
    external_state: _ExternalControllerState,
    consume: bool,
) -> Object:
    target_entry: Object = entry if consume else dict(entry)
    if consume and phase and phase.strip():
        target_entry["phase"] = phase.strip()

    if external_state.wait_intervals:
        target_entry["wait_intervals"] = _merge_wait_intervals_by_id(
            target_entry.get("wait_intervals"), external_state.wait_intervals
        )
    if external_state.status in {"completed", "superseded"}:
        target_entry["status"] = external_state.status
        if external_state.completed_at_utc and not target_entry.get("completed_at_utc"):
            target_entry["completed_at_utc"] = external_state.completed_at_utc

    durations, has_open_wait = _compute_entry_durations(
        state_path, budget_id, target_entry, clock, mutate_anchor=consume
    )
    active_seconds = float(cast(float, durations["active_seconds"]))
    base_target = float(cast(float, target_entry["base_target_seconds"]))
    ext_seconds = max(
        float(cast(float, target_entry.get("extension_seconds") or 0.0)),
        external_state.extension_seconds,
    )
    if ext_seconds > float(cast(float, target_entry.get("extension_seconds") or 0.0)):
        target_entry["extension_seconds"] = ext_seconds
    if external_state.extensions:
        local_exts = list(cast(list[Json], target_entry.get("extensions") or []))
        seen_ext_blobs = {json.dumps(x, sort_keys=True) for x in local_exts}
        for ext_item in external_state.extensions:
            blob = json.dumps(ext_item, sort_keys=True)
            if blob not in seen_ext_blobs:
                local_exts.append(ext_item)
                seen_ext_blobs.add(blob)
        target_entry["extensions"] = local_exts

    effective_target = round(base_target + ext_seconds, 3)
    remaining_seconds = round(max(0.0, effective_target - active_seconds), 3)
    overrun_seconds = round(max(0.0, active_seconds - effective_target), 3)

    stored_status = str(target_entry.get("status") or "active")
    effective_status = "paused" if (stored_status == "active" and has_open_wait) else stored_status

    role = str(target_entry.get("role") or "worker")
    schedule = compute_threshold_schedule(
        base_target_seconds=base_target,
        extension_seconds=ext_seconds,
        role=role,
        active_seconds=active_seconds,
    )
    raw_emitted = target_entry.get("emitted_thresholds")
    emitted_list: list[str] = (
        [str(x) for x in raw_emitted if isinstance(x, str)] if isinstance(raw_emitted, list) else []
    )
    known_emitted = set(emitted_list) | external_state.emitted
    if consume and external_state.emitted - set(emitted_list):
        for ext_tid in sorted(external_state.emitted - set(emitted_list)):
            emitted_list.append(ext_tid)
        target_entry["emitted_thresholds"] = cast(list[Json], emitted_list)

    crossed_all = [tid for tid, tsec in schedule if active_seconds + 1e-6 >= tsec]
    newly_crossed = [tid for tid in crossed_all if tid not in known_emitted]

    can_emit = effective_status == "active" and len(newly_crossed) > 0
    reminder_due = False
    reminder_message: str | None = None
    eta_requested = False
    coalesced_thresholds: list[Json] = []

    if can_emit:
        highest_tid = newly_crossed[-1]
        has_eta_report = bool(
            isinstance(target_entry.get("eta_reports"), list)
            and len(cast(list[Json], target_entry["eta_reports"])) > 0
        )
        eta_requested = (
            "target_100" in newly_crossed
            or any(t.startswith("extended_target_") for t in newly_crossed)
            or (highest_tid.startswith("overdue_") and not has_eta_report)
        )
        reminder_due = True
        coalesced_thresholds = cast(list[Json], list(newly_crossed))
        reminder_message = build_reminder_message(
            entry=target_entry,
            highest_threshold_id=highest_tid,
            coalesced_ids=newly_crossed,
            active_seconds=active_seconds,
            effective_target_seconds=effective_target,
            eta_requested=eta_requested,
        )
        if consume:
            for tid in newly_crossed:
                if tid not in emitted_list:
                    emitted_list.append(tid)
            target_entry["emitted_thresholds"] = cast(list[Json], emitted_list)
            raw_log = target_entry.get("delivery_log")
            d_log: list[Json] = list(raw_log) if isinstance(raw_log, list) else []
            d_log.append(
                {
                    "at_utc": now_iso,
                    "active_seconds": active_seconds,
                    "threshold": highest_tid,
                    "coalesced": coalesced_thresholds,
                    "transport": transport,
                    "eta_requested": eta_requested,
                    "message": reminder_message,
                }
            )
            target_entry["delivery_log"] = d_log

    latest_eta: Json = None
    if isinstance(target_entry.get("eta_reports"), list) and target_entry["eta_reports"]:
        latest_eta = cast(list[Json], target_entry["eta_reports"])[-1]

    return {
        "budget_id": budget_id,
        "unit": target_entry.get("unit"),
        "attempt": target_entry.get("attempt"),
        "review_id": target_entry.get("review_id"),
        "role": role,
        "phase": phase.strip() if (phase and phase.strip()) else target_entry.get("phase"),
        "status": effective_status,
        "target_minutes": target_entry.get("target_minutes"),
        "base_target_seconds": base_target,
        "extension_seconds": ext_seconds,
        "effective_target_seconds": effective_target,
        "remaining_seconds": remaining_seconds,
        "overrun_seconds": overrun_seconds,
        "is_overdue": overrun_seconds > 0,
        "durations": durations,
        "budget_breakdown": target_entry.get("budget_breakdown"),
        "thresholds_crossed": cast(list[Json], crossed_all),
        "emitted_thresholds": cast(list[Json], list(emitted_list)),
        "coalesced_thresholds": coalesced_thresholds,
        "reminder_due": reminder_due,
        "reminder_message": reminder_message,
        "eta_requested": eta_requested,
        "latest_eta_report": latest_eta,
        "extensions": target_entry.get("extensions", []),
        "coverage_report": target_entry.get("coverage_report"),
    }


def budget_wait(
    store: Store,
    request: Object,
    *,
    clock: BudgetClock | None = None,
) -> Object:
    clk = _effective_clock(clock, request.get("now_utc"))
    action = text(request.get("action"), "action")
    if action not in {"start", "end"}:
        raise ExecutionError("budget-wait action must be 'start' or 'end'")
    wait_id = text(request.get("wait_id"), "wait_id").strip()

    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        units_map = store.units(dag)
        budgets_root = _ensure_budgets_root(state)
        entries = obj(budgets_root["entries"], "entries")
        found_id = _find_entry_id(
            entries,
            units_map,
            budget_id=(
                str(request["budget_id"]) if isinstance(request.get("budget_id"), str) else None
            ),
            unit_id=str(request["unit"]) if isinstance(request.get("unit"), str) else None,
            attempt=_opt_int(request.get("attempt")),
            review_id=(
                str(request["review_id"]) if isinstance(request.get("review_id"), str) else None
            ),
            role=str(request["role"]) if isinstance(request.get("role"), str) else None,
            vendor=str(request["vendor"]) if isinstance(request.get("vendor"), str) else None,
            round_num=_opt_int(request.get("round")),
        )
        if found_id is None:
            raise ExecutionError("unknown budget entry for budget-wait")
        entry = obj(entries[found_id], found_id)
        _wall_sec, effective_now_epoch = _resolve_wall_seconds(
            store.state_path, found_id, entry, clk, mutate_anchor=True
        )
        effective_now_iso = format_utc_timestamp(effective_now_epoch)

        raw_waits = entry.get("wait_intervals")
        waits: list[Json] = list(raw_waits) if isinstance(raw_waits, list) else []

        if action == "start":
            kind = str(request.get("kind") or "unspecified").strip()
            raw_ev = request.get("evidence")
            ev_str = ""
            if isinstance(raw_ev, str):
                ev_str = raw_ev.strip()
            elif isinstance(raw_ev, dict) and raw_ev:
                ev_str = json.dumps(raw_ev, sort_keys=True)
            evidenced = bool(ev_str) and kind in EVIDENCED_WAIT_KINDS
            for existing_w in waits:
                if (
                    isinstance(existing_w, dict)
                    and existing_w.get("wait_id") == wait_id
                    and existing_w.get("ended_at_utc") is None
                ):
                    store.save_locked(state)
                    return {
                        "budget_id": found_id,
                        "wait_id": wait_id,
                        "evidenced": existing_w.get("evidenced"),
                        "excluded_from_active": existing_w.get("evidenced"),
                        "status": "paused" if existing_w.get("evidenced") else entry["status"],
                    }
            waits.append(
                {
                    "wait_id": wait_id,
                    "kind": kind,
                    "evidence": ev_str or None,
                    "evidenced": evidenced,
                    "started_at_utc": effective_now_iso,
                    "ended_at_utc": None,
                }
            )
            entry["wait_intervals"] = waits
        else:
            matched = False
            for existing_w in reversed(waits):
                if (
                    isinstance(existing_w, dict)
                    and existing_w.get("wait_id") == wait_id
                    and existing_w.get("ended_at_utc") is None
                ):
                    end_epoch = max(
                        effective_now_epoch,
                        parse_utc_timestamp(existing_w.get("started_at_utc", effective_now_iso)),
                    )
                    existing_w["ended_at_utc"] = format_utc_timestamp(end_epoch)
                    matched = True
                    break
            if not matched:
                raise ExecutionError(f"no open wait interval with wait_id={wait_id!r}")
            entry["wait_intervals"] = waits

        durations, has_open_wait = _compute_entry_durations(
            store.state_path, found_id, entry, clk, mutate_anchor=True
        )
        if action == "end" and entry.get("status") == "paused" and not has_open_wait:
            entry["status"] = "active"
        if isinstance(request.get("worktree"), str) and str(request["worktree"]).strip():
            entry["worktree"] = str(Path(str(request["worktree"]).strip()).resolve())
        store.save_locked(state)
    _sync_worktree_controller_snapshot(store.state_path, entry)
    return {
        "budget_id": found_id,
        "wait_id": wait_id,
        "action": action,
        "status": "paused"
        if (entry.get("status") == "active" and has_open_wait)
        else entry.get("status"),
        "durations": durations,
    }


def record_verification_span(
    store: Store,
    *,
    budget_id: str | None = None,
    unit_id: str | None = None,
    attempt: int | None = None,
    started_epoch: float,
    ended_epoch: float,
    check_id: str | None = None,
) -> None:
    if not unit_id and not budget_id:
        return
    dur = max(0.0, ended_epoch - started_epoch)
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        raw_budgets = state.get("budgets")
        if not isinstance(raw_budgets, dict) or not isinstance(raw_budgets.get("entries"), dict):
            return
        entries = obj(raw_budgets["entries"], "entries")
        units_map = store.units(dag)
        found_id = _find_entry_id(
            entries, units_map, budget_id=budget_id, unit_id=unit_id, attempt=attempt
        )
        if found_id is None:
            return
        entry = obj(entries[found_id], found_id)
        entry_started = parse_utc_timestamp(entry.get("started_at_utc"))
        if ended_epoch < entry_started:
            last_wall = _as_float(entry.get("last_observed_wall_seconds"))
            eff_start = entry_started + last_wall
            eff_end = eff_start + dur
            entry["last_observed_wall_seconds"] = round(last_wall + dur, 3)
        else:
            eff_start = max(started_epoch, entry_started)
            eff_end = max(ended_epoch, eff_start)

        start_iso = _format_utc_precise(eff_start)
        end_iso = _format_utc_precise(eff_end)
        raw_ver = entry.get("verification_intervals")
        vers: list[Json] = list(raw_ver) if isinstance(raw_ver, list) else []
        if check_id:
            for prev_v in vers:
                if (
                    isinstance(prev_v, dict)
                    and prev_v.get("check_id") == check_id
                    and prev_v.get("ended_at_utc") == end_iso
                ):
                    return
        vers.append(
            {
                "check_id": check_id,
                "started_at_utc": start_iso,
                "ended_at_utc": end_iso,
                "duration_seconds": round(dur, 3),
            }
        )
        entry["verification_intervals"] = vers
        entry["recorded_check_seconds"] = round(
            _as_float(entry.get("recorded_check_seconds")) + dur, 3
        )
        store.save_locked(state)


def evaluate_overrun_policy(
    entry: Mapping[str, Any],
    *,
    durations: Mapping[str, Any],
    active_check_running: bool = False,
    files_or_phase_advanced: bool = False,
    stalled_checkins: int = 0,
) -> Object:
    phase = str(entry.get("phase") or "")
    base_sec = float(entry.get("base_target_seconds") or 1200.0)
    ext_sec = float(entry.get("extension_seconds") or 0.0)
    active_sec = float(durations.get("active_seconds") or 0.0)
    overdue = active_sec > (base_sec + ext_sec)

    mandatory_ver = active_check_running or (
        phase in {"local_verification", "verification"} and stalled_checkins == 0
    )
    if mandatory_ver:
        classification = "mandatory_verification_in_progress"
        action = "allow_bounded_extension" if overdue else "continue_verification"
        terminate_allowed = False
    elif files_or_phase_advanced or stalled_checkins == 0:
        classification = "productive_progress"
        action = "redirect_optional_and_request_eta" if overdue else "continue_focused"
        terminate_allowed = False
    else:
        classification = "stalled_progress"
        action = "escalate_stalled"
        terminate_allowed = overdue and not active_check_running

    return {
        "classification": classification,
        "recommended_action": action,
        "overdue": overdue,
        "extension_eligible": classification
        in {
            "mandatory_verification_in_progress",
            "productive_progress",
        },
        "redirect_optional_work": overdue,
        "waive_quality_checks": False,
        "expand_scope": False,
        "terminate_productive_work": False,
        "terminate_allowed": terminate_allowed and classification == "stalled_progress",
    }


def budget_policy_command(
    store: Store,
    request: Object,
    *,
    clock: BudgetClock | None = None,
) -> Object:
    clk = _effective_clock(clock, request.get("now_utc"))
    dag = store.dag()
    state = store.read(dag)
    units_map = store.units(dag)
    raw_budgets = state.get("budgets")
    entries = (
        obj(raw_budgets.get("entries"), "entries")
        if isinstance(raw_budgets, dict) and isinstance(raw_budgets.get("entries"), dict)
        else {}
    )
    found_id = _find_entry_id(
        entries,
        units_map,
        budget_id=str(request["budget_id"]) if isinstance(request.get("budget_id"), str) else None,
        unit_id=str(request["unit"]) if isinstance(request.get("unit"), str) else None,
        attempt=_opt_int(request.get("attempt")),
        review_id=str(request["review_id"]) if isinstance(request.get("review_id"), str) else None,
        role=str(request["role"]) if isinstance(request.get("role"), str) else None,
        vendor=str(request["vendor"]) if isinstance(request.get("vendor"), str) else None,
        round_num=_opt_int(request.get("round")),
    )
    if found_id is None:
        raise ExecutionError("unknown budget entry for budget-policy")
    entry = dict(obj(entries[found_id], found_id))
    if isinstance(request.get("phase"), str) and str(request["phase"]).strip():
        entry["phase"] = str(request["phase"]).strip()
    durations, _ = _compute_entry_durations(
        store.state_path, found_id, entry, clk, mutate_anchor=False
    )
    stalled_raw = request.get("stalled_checkins", 0)
    stalled_cnt = (
        int(stalled_raw)
        if isinstance(stalled_raw, int) and not isinstance(stalled_raw, bool)
        else 0
    )
    policy = evaluate_overrun_policy(
        entry,
        durations=durations,
        active_check_running=bool(request.get("active_check_running") is True),
        files_or_phase_advanced=bool(request.get("files_or_phase_advanced") is True),
        stalled_checkins=stalled_cnt,
    )
    return {
        "budget_id": found_id,
        "durations": durations,
        **policy,
    }


def summarize_review_group_budgets_from_state(
    state: Mapping[str, Any],
    group_id: str,
    *,
    state_path: Path | None = None,
    now_utc: Json = None,
    clock: BudgetClock | None = None,
) -> Object:
    clk = _effective_clock(clock, now_utc)
    s_path = state_path or Path("/dev/null")
    raw_budgets = state.get("budgets")
    entries: Mapping[str, Any] = (
        raw_budgets["entries"]
        if isinstance(raw_budgets, Mapping) and isinstance(raw_budgets.get("entries"), Mapping)
        else {}
    )
    latest_by_ident: dict[tuple[str, str, str | None, str | None], tuple[int, str, Object]] = {}
    prefix = f"review:{group_id}:"
    for bid, val in sorted(entries.items()):
        if not isinstance(val, dict):
            continue
        bid_str = str(bid)
        if val.get("review_id") == group_id or bid_str.startswith(prefix):
            entry_obj = cast(Object, val)
            ident = _reviewer_identity(bid_str, entry_obj)
            r_num = _entry_round(bid_str, entry_obj)
            prev = latest_by_ident.get(ident)
            if prev is None or (r_num, bid_str) >= (prev[0], prev[1]):
                latest_by_ident[ident] = (r_num, bid_str, entry_obj)

    matched: list[tuple[str, Object]] = [
        (bid_str, entry_obj)
        for _r, bid_str, entry_obj in sorted(latest_by_ident.values(), key=lambda item: item[1])
    ]

    wall_spans: list[tuple[float, float]] = []
    min_start: float | None = None
    max_end: float | None = None
    cum_active = 0.0
    cum_wait = 0.0
    per_reviewer: Object = {}
    over_budget: list[Json] = []
    incomplete_reviewers: list[str] = []
    unreviewed_by_rev: Object = {}
    shipment_focus_all = True

    for bid, entry in matched:
        durs, _ = _compute_entry_durations(s_path, bid, entry, clk, mutate_anchor=False)
        started_ep = parse_utc_timestamp(entry.get("started_at_utc"))
        wall_sec = float(cast(float, durs["wall_seconds"]))
        act_sec = float(cast(float, durs["active_seconds"]))
        wait_sec = float(cast(float, durs["wait_seconds"]))
        end_ep = started_ep + wall_sec
        if wall_sec > 0:
            wall_spans.append((started_ep, end_ep))
            min_start = started_ep if min_start is None else min(min_start, started_ep)
            max_end = end_ep if max_end is None else max(max_end, end_ep)
        cum_active += act_sec
        cum_wait += wait_sec

        eff_tgt = float(cast(float, entry.get("base_target_seconds") or 300.0)) + float(
            cast(float, entry.get("extension_seconds") or 0.0)
        )
        is_over = act_sec > eff_tgt
        if is_over:
            over_budget.append(bid)

        cov = entry.get("coverage_report")
        cov_complete = True
        if isinstance(cov, dict):
            unrev_raw = cov.get("unreviewed_scope")
            unrev = (
                [str(x) for x in unrev_raw if str(x).strip()] if isinstance(unrev_raw, list) else []
            )
            if cov.get("coverage_complete") is False or len(unrev) > 0:
                cov_complete = False
                incomplete_reviewers.append(bid)
                unreviewed_by_rev[bid] = cast(list[Json], unrev)
            if cov.get("shipment_focus_preserved") is False:
                shipment_focus_all = False
        else:
            cov_complete = False
            incomplete_reviewers.append(bid)
            unreviewed_by_rev[bid] = []

        per_reviewer[bid] = {
            "role": entry.get("role"),
            "vendor": entry.get("vendor"),
            "status": entry.get("status"),
            "target_seconds": round(eff_tgt, 3),
            "over_budget": is_over,
            "durations": durs,
            "coverage_complete": cov_complete,
            "coverage_report": cov,
        }

    parallel_wall = 0.0
    if wall_spans and min_start is not None and max_end is not None:
        merged_spans = _merge_intervals(wall_spans, clip_start=min_start, clip_end=max_end)
        parallel_wall = round(_intervals_duration(merged_spans), 3)

    return {
        "group": group_id,
        "reviewer_count": len(matched),
        "parallel_wall_seconds": parallel_wall,
        "cumulative_active_seconds": round(cum_active, 3),
        "cumulative_wait_seconds": round(cum_wait, 3),
        "over_budget_reviewers": over_budget,
        "all_coverage_complete": len(incomplete_reviewers) == 0,
        "incomplete_coverage_reviewers": cast(list[Json], incomplete_reviewers),
        "unreviewed_scope_by_reviewer": unreviewed_by_rev,
        "shipment_focus_preserved": shipment_focus_all,
        "reviewers": per_reviewer,
    }


def summarize_review_group_budgets(
    store: Store,
    group_id: str,
    *,
    now_utc: Json = None,
    clock: BudgetClock | None = None,
) -> Object:
    dag = store.dag()
    state = store.read(dag)
    return summarize_review_group_budgets_from_state(
        state,
        group_id,
        state_path=store.state_path,
        now_utc=now_utc,
        clock=clock,
    )


def budget_extend(
    store: Store,
    request: Object,
    *,
    clock: BudgetClock | None = None,
) -> Object:
    # M9 hard safety invariants: never waive quality checks, never expand scope,
    # never terminate productive work, and never mutate protected grants.
    for forbidden_flag, msg in (
        ("waive_checks", "budget extension cannot waive required quality checks"),
        ("waive_quality_checks", "budget extension cannot waive required quality checks"),
        ("skip_verify", "budget extension cannot skip required verification"),
        ("skip_review", "budget extension cannot skip required reviews"),
        ("expand_scope", "budget extension cannot expand unit scope or owns"),
        ("terminate_productive", "budget controller never terminates productive work"),
        ("mutate_protected_grant", "budget extension cannot mutate protected retry grants"),
    ):
        if request.get(forbidden_flag):
            raise ExecutionError(msg)
    if request.get("extra_owns") or request.get("new_owns") or request.get("override_verify"):
        raise ExecutionError("budget extension cannot expand owns scope or alter verify command")

    clk = _effective_clock(clock, request.get("now_utc"))
    now_iso = format_utc_timestamp(clk.utc_epoch())
    add_minutes = _num(request.get("add_minutes"), "add_minutes")
    reason = text(request.get("reason"), "reason").strip()
    evidence = text(request.get("evidence"), "evidence").strip()
    authorized_by = str(request.get("authorized_by") or "controller").strip()
    if authorized_by not in {"controller", "owner"}:
        raise ExecutionError("authorized_by must be 'controller' or 'owner'")

    if request.get("stalled") is True and authorized_by != "owner":
        raise ExecutionError(
            "stalled worker without progress evidence cannot receive automatic "
            "extension; escalate instead",
            1,
        )

    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        units_map = store.units(dag)
        budgets_root = _ensure_budgets_root(state)
        entries = obj(budgets_root["entries"], "entries")

        found_id = _find_entry_id(
            entries,
            units_map,
            budget_id=(
                str(request["budget_id"]) if isinstance(request.get("budget_id"), str) else None
            ),
            unit_id=str(request["unit"]) if isinstance(request.get("unit"), str) else None,
            attempt=_opt_int(request.get("attempt")),
            review_id=(
                str(request["review_id"]) if isinstance(request.get("review_id"), str) else None
            ),
            role=str(request["role"]) if isinstance(request.get("role"), str) else None,
            vendor=str(request["vendor"]) if isinstance(request.get("vendor"), str) else None,
            round_num=_opt_int(request.get("round")),
        )
        if found_id is None:
            raise ExecutionError("unknown budget entry for budget-extend")
        entry = obj(entries[found_id], found_id)

        uid = entry.get("unit")
        if isinstance(uid, str) and uid in units_map:
            u_obj = units_map[uid]
            if protected_retry(state, u_obj) and request.get("touch_retry_grant"):
                raise ExecutionError("cannot mutate protected_retry grants")

        raw_exts = entry.get("extensions")
        exts: list[Json] = list(raw_exts) if isinstance(raw_exts, list) else []

        if authorized_by == "controller":
            if add_minutes > MAX_SINGLE_AUTO_EXTENSION_MINUTES:
                raise ExecutionError(
                    f"controller extension ({add_minutes:g}m) exceeds single extension "
                    f"cap ({MAX_SINGLE_AUTO_EXTENSION_MINUTES:g}m)"
                )
            auto_exts = [
                e for e in exts if isinstance(e, dict) and e.get("authorized_by") == "controller"
            ]
            if len(auto_exts) >= MAX_AUTO_EXTENSION_COUNT:
                raise ExecutionError(
                    f"controller extension count reached cap ({MAX_AUTO_EXTENSION_COUNT}); "
                    "owner authorization required",
                    1,
                )
            auto_total_min = sum(
                float(cast(dict[str, Any], e).get("add_minutes") or 0.0) for e in auto_exts
            )
            if auto_total_min + add_minutes > MAX_TOTAL_AUTO_EXTENSION_MINUTES:
                raise ExecutionError(
                    f"cumulative controller extensions ({auto_total_min + add_minutes:g}m) "
                    f"exceed cap ({MAX_TOTAL_AUTO_EXTENSION_MINUTES:g}m)",
                    1,
                )
        else:
            decision_ref = request.get("decision_ref")
            if not isinstance(decision_ref, str) or not decision_ref.strip():
                raise ExecutionError("owner extension requires a non-empty decision_ref")
            if add_minutes > MAX_SINGLE_OWNER_EXTENSION_MINUTES:
                raise ExecutionError(
                    f"owner extension ({add_minutes:g}m) exceeds single grant bound "
                    f"({MAX_SINGLE_OWNER_EXTENSION_MINUTES:g}m)"
                )

        add_sec = round(add_minutes * 60.0, 3)
        entry["extension_seconds"] = round(_as_float(entry.get("extension_seconds")) + add_sec, 3)
        ext_record: Object = {
            "at_utc": now_iso,
            "add_minutes": add_minutes,
            "add_seconds": add_sec,
            "reason": reason,
            "evidence": evidence,
            "authorized_by": authorized_by,
            "classification": str(request.get("classification") or "mandatory_verification"),
            "decision_ref": request.get("decision_ref"),
        }
        exts.append(ext_record)
        entry["extensions"] = exts
        durations, _ = _compute_entry_durations(
            store.state_path, found_id, entry, clk, mutate_anchor=True
        )
        if isinstance(request.get("worktree"), str) and str(request["worktree"]).strip():
            entry["worktree"] = str(Path(str(request["worktree"]).strip()).resolve())
        store.save_locked(state)

    _sync_worktree_controller_snapshot(store.state_path, entry)
    eff_sec = round(
        float(cast(float, entry["base_target_seconds"]))
        + float(cast(float, entry["extension_seconds"])),
        3,
    )
    return {
        "budget_id": found_id,
        "extension_seconds": entry["extension_seconds"],
        "effective_target_seconds": eff_sec,
        "extensions_count": len(exts),
        "latest_extension": ext_record,
        "durations": durations,
    }


def budget_report(
    store: Store,
    request: Object,
    *,
    clock: BudgetClock | None = None,
) -> Object:
    clk = _effective_clock(clock, request.get("now_utc"))
    now_iso = format_utc_timestamp(clk.utc_epoch())

    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        units_map = store.units(dag)
        budgets_root = _ensure_budgets_root(state)
        entries = obj(budgets_root["entries"], "entries")
        found_id = _find_entry_id(
            entries,
            units_map,
            budget_id=(
                str(request["budget_id"]) if isinstance(request.get("budget_id"), str) else None
            ),
            unit_id=str(request["unit"]) if isinstance(request.get("unit"), str) else None,
            attempt=_opt_int(request.get("attempt")),
            review_id=(
                str(request["review_id"]) if isinstance(request.get("review_id"), str) else None
            ),
            role=str(request["role"]) if isinstance(request.get("role"), str) else None,
            vendor=str(request["vendor"]) if isinstance(request.get("vendor"), str) else None,
            round_num=_opt_int(request.get("round")),
        )
        if found_id is None:
            raise ExecutionError("unknown budget entry for budget-report")
        entry = obj(entries[found_id], found_id)

        if isinstance(request.get("phase"), str) and str(request["phase"]).strip():
            entry["phase"] = str(request["phase"]).strip()

        _wall_s, effective_now_ep = _resolve_wall_seconds(
            store.state_path, found_id, entry, clk, mutate_anchor=True
        )
        now_iso = format_utc_timestamp(effective_now_ep)
        durations, has_open_wait = _compute_entry_durations(
            store.state_path, found_id, entry, clk, mutate_anchor=True
        )

        if request.get("eta_minutes") is not None:
            eta_min = _num(request.get("eta_minutes"), "eta_minutes", allow_zero=True)
            raw_etas = entry.get("eta_reports")
            etas: list[Json] = list(raw_etas) if isinstance(raw_etas, list) else []
            etas.append(
                {
                    "at_utc": now_iso,
                    "eta_minutes": eta_min,
                    "eta_seconds": round(eta_min * 60.0, 3),
                    "phase": entry.get("phase"),
                    "what_remains": request.get("what_remains"),
                    "active_seconds": durations["active_seconds"],
                }
            )
            entry["eta_reports"] = etas

        raw_redir = request.get("redirected_optional")
        if isinstance(raw_redir, list):
            existing_r = entry.get("redirected_optional")
            r_list: list[Json] = list(existing_r) if isinstance(existing_r, list) else []
            for item in raw_redir:
                if isinstance(item, str) and item.strip() and item.strip() not in r_list:
                    r_list.append(item.strip())
            entry["redirected_optional"] = r_list

        # M10: Reviewer-specific coverage & shipment-focus report
        if (
            "reviewed_scope" in request
            or "unreviewed_scope" in request
            or "coverage_complete" in request
        ):
            rev_scope_raw = request.get("reviewed_scope", [])
            unrev_scope_raw = request.get("unreviewed_scope", [])
            if not isinstance(rev_scope_raw, list) or not isinstance(unrev_scope_raw, list):
                raise ExecutionError("reviewed_scope and unreviewed_scope must be arrays")
            rev_scope = [str(x) for x in rev_scope_raw if str(x).strip()]
            unrev_scope = [str(x) for x in unrev_scope_raw if str(x).strip()]
            explicit_complete = request.get("coverage_complete")
            cov_complete = (
                bool(explicit_complete) and len(unrev_scope) == 0
                if isinstance(explicit_complete, bool)
                else (len(rev_scope) > 0 and len(unrev_scope) == 0)
            )
            shipment_focus = request.get("shipment_focus_preserved", True) is not False
            entry["coverage_report"] = {
                "at_utc": now_iso,
                "reviewed_scope": cast(list[Json], rev_scope),
                "unreviewed_scope": cast(list[Json], unrev_scope),
                "coverage_complete": cov_complete,
                "shipment_focus_preserved": shipment_focus,
                "blocking_findings_count": request.get("blocking_findings_count", 0),
                "deferred_minor_count": request.get("deferred_minor_count", 0),
                "active_seconds": durations["active_seconds"],
                "target_seconds": round(
                    float(cast(float, entry["base_target_seconds"]))
                    + float(cast(float, entry.get("extension_seconds") or 0.0)),
                    3,
                ),
            }

        new_status = request.get("status")
        if new_status is not None:
            if new_status not in {"active", "paused", "completed"}:
                raise ExecutionError("budget-report status must be active, paused, or completed")
            if new_status == "paused":
                if not has_open_wait:
                    raise ExecutionError(
                        "budget-report status='paused' requires an open evidenced wait interval "
                        "(use budget-wait)"
                    )
                entry["status"] = "active"
            elif new_status == "completed":
                entry["status"] = "completed"
                entry["completed_at_utc"] = now_iso
            else:
                if entry.get("status") == "superseded":
                    raise ExecutionError("cannot reactivate a superseded budget entry")
                entry["status"] = "active"
                if entry.get("completed_at_utc") is not None:
                    entry["completed_at_utc"] = None
                    _LIVE_ANCHORS[
                        (str(store.state_path.resolve()), found_id, clk.process_token())
                    ] = (
                        clk.monotonic_seconds(),
                        _as_float(entry.get("last_observed_wall_seconds")),
                    )

        durations, has_open_wait = _compute_entry_durations(
            store.state_path, found_id, entry, clk, mutate_anchor=True
        )
        if isinstance(request.get("worktree"), str) and str(request["worktree"]).strip():
            entry["worktree"] = str(Path(str(request["worktree"]).strip()).resolve())
        store.save_locked(state)
    _sync_worktree_controller_snapshot(store.state_path, entry)
    eff_report_status = (
        "paused" if (entry.get("status") == "active" and has_open_wait) else entry["status"]
    )
    return {
        "budget_id": found_id,
        "status": eff_report_status,
        "phase": entry["phase"],
        "durations": durations,
        "eta_reports": entry.get("eta_reports", []),
        "redirected_optional": entry.get("redirected_optional", []),
        "coverage_report": entry.get("coverage_report"),
    }


def budget_sync(
    store: Store,
    worker_state_path: Path,
) -> Object:
    if not worker_state_path.is_file():
        raise ExecutionError(f"worker state file does not exist: {worker_state_path}")
    worker_raw = obj(
        cast(Json, json.loads(worker_state_path.read_text(encoding="utf-8"))), "worker_state"
    )
    w_budgets = worker_raw.get("budgets")
    if not isinstance(w_budgets, dict) or not isinstance(w_budgets.get("entries"), dict):
        return {"synced_entries": []}
    w_entries = obj(w_budgets["entries"], "worker_entries")

    synced: list[Json] = []
    with store.locked():
        dag = store.dag()
        state = store.read(dag)
        c_budgets = _ensure_budgets_root(state)
        c_entries = obj(c_budgets["entries"], "entries")

        for bid, w_val in w_entries.items():
            if not isinstance(w_val, dict):
                continue
            synced.append(bid)
            if bid not in c_entries or not isinstance(c_entries[bid], dict):
                c_entries[bid] = json.loads(json.dumps(w_val))
                continue
            c_entry = obj(c_entries[bid], bid)
            c_entry["last_observed_wall_seconds"] = max(
                _as_float(c_entry.get("last_observed_wall_seconds")),
                _as_float(w_val.get("last_observed_wall_seconds")),
            )
            c_entry["recorded_check_seconds"] = max(
                _as_float(c_entry.get("recorded_check_seconds")),
                _as_float(w_val.get("recorded_check_seconds")),
            )
            if isinstance(w_val.get("phase"), str) and w_val["phase"]:
                c_entry["phase"] = w_val["phase"]

            # Union emitted thresholds without duplicates across worker and controller.
            c_em = [str(x) for x in cast(list[Json], c_entry.get("emitted_thresholds") or [])]
            for tid in cast(list[Json], w_val.get("emitted_thresholds") or []):
                if isinstance(tid, str) and tid not in c_em:
                    c_em.append(tid)
            c_entry["emitted_thresholds"] = cast(list[Json], c_em)

            c_entry["wait_intervals"] = _merge_wait_intervals_by_id(
                c_entry.get("wait_intervals"), w_val.get("wait_intervals")
            )
            for list_key in (
                "delivery_log",
                "eta_reports",
                "redirected_optional",
                "verification_intervals",
            ):
                existing_items = cast(list[Json], c_entry.get(list_key) or [])
                seen_blobs = {json.dumps(x, sort_keys=True) for x in existing_items}
                for item in cast(list[Json], w_val.get(list_key) or []):
                    blob = json.dumps(item, sort_keys=True)
                    if blob not in seen_blobs:
                        existing_items.append(item)
                        seen_blobs.add(blob)
                c_entry[list_key] = existing_items

            if w_val.get("coverage_report") is not None:
                c_entry["coverage_report"] = w_val["coverage_report"]
            if w_val.get("status") == "completed" and c_entry.get("status") != "superseded":
                c_entry["status"] = "completed"
                c_entry["completed_at_utc"] = w_val.get("completed_at_utc")

        store.save_locked(state)
    return {"synced_entries": synced}


def detect_transport_capabilities(
    *,
    backend: str = "auto",
    driver_kind: str | None = None,
    env: Mapping[str, str] | None = None,
    worktree: Path | None = None,
    t3_steer_confirmed: bool = False,
    t3_wakes_completed_on_steer: bool = True,
) -> Object:
    environ = env if env is not None else os.environ
    is_t3 = bool(environ.get("T3CODE_THREAD_ID")) or backend == "t3" or backend.startswith("t3:")
    if driver_kind:
        runtime = driver_kind
    elif environ.get("CONVERSATION_ID") or environ.get("ANTIGRAVITY_CONVERSATION_ID"):
        runtime = "antigravity"
    elif environ.get("CODEX_THREAD_ID") or environ.get("CODEX_SESSION_ID") or backend == "codex":
        runtime = "codex"
    else:
        runtime = "claudeAgent"

    wt_writable = True
    if worktree is not None:
        wt_writable = worktree.is_dir() and os.access(worktree, os.W_OK)

    has_claude = shutil.which("claude", path=environ.get("PATH")) is not None
    has_codex = shutil.which("codex", path=environ.get("PATH")) is not None
    has_agy = shutil.which("agy", path=environ.get("PATH")) is not None

    if runtime == "antigravity":
        hook_events: list[Json] = ["SessionStart", "PreInvocation"]
    else:
        hook_events = ["SessionStart", "PostToolUse"]

    supports_live_steer = False
    if is_t3 and (backend in {"auto", "t3"} or backend.startswith("t3:")):
        supports_live_steer = bool(t3_steer_confirmed and not t3_wakes_completed_on_steer)
    elif backend == "session:bg":
        supports_live_steer = True

    return {
        "host": "t3" if is_t3 else "plain",
        "backend": backend,
        "runtime": runtime,
        "binaries": {
            "claude": has_claude,
            "codex": has_codex,
            "agy": has_agy,
        },
        "supports_worker_cli": True,
        "supports_lifecycle_hooks": True,
        "lifecycle_hook_events": hook_events,
        "supports_live_steer": supports_live_steer,
        "worktree_writable": wt_writable,
        "extra_model_calls": 0,
    }


def evaluate_live_steer(request: Object) -> Object:
    backend = str(request.get("backend") or "auto")
    mode = str(request.get("mode") or "steer")
    launch_status = str(request.get("launch_status") or "unknown")
    poll_running_t3 = bool(request.get("poll_running_t3") is True)
    fresh_context = bool(request.get("fresh_context") is True)
    has_output_schema = request.get("output_schema") is not None
    steer_supported = bool(request.get("steer_supported") is True)
    is_t3_backend = (
        backend == "t3" or backend.startswith("t3:") or str(request.get("host") or "") == "t3"
    )
    raw_wakes = request.get("wakes_completed_on_steer")
    wakes_completed = raw_wakes if isinstance(raw_wakes, bool) else bool(is_t3_backend)
    live_messages_disabled = bool(request.get("live_messages_disabled") is True)
    already_delivered = bool(request.get("already_delivered") is True)

    reasons: list[str] = []
    if live_messages_disabled:
        reasons.append("live message delivery is disabled; using non-waking worker-side fallback")
    if mode != "steer":
        reasons.append(f"forbidden delivery mode {mode!r}; only mid-turn 'steer' is permitted")
    if fresh_context or has_output_schema:
        reasons.append("freshContext and outputSchema never steer mid-turn and are forbidden")
    if poll_running_t3:
        reasons.append("polling task_status on a running T3 task is forbidden")
    if launch_status != "active":
        reasons.append(
            f"launch_status is {launch_status!r}; live steer requires confirmed 'active' launch"
        )
    if not steer_supported:
        reasons.append(f"transport {backend!r} does not have confirmed mid-turn steer support")
    if wakes_completed:
        reasons.append("transport steer could wake a completed worker or spawn a new turn")
    if already_delivered:
        reasons.append("threshold reminder already delivered for this attempt/review")

    allowed = len(reasons) == 0
    return {
        "allowed": allowed,
        "backend": backend,
        "delivery_channel": "live_steer" if allowed else "worker_side_only",
        "mode": "steer" if allowed else None,
        "reasons": cast(list[Json], reasons),
    }


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = q * (len(sorted_vals) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_vals[lo]
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _complexity_bucket(unit: Mapping[str, Any]) -> str:
    owns = unit.get("owns")
    owns_len = len(owns) if isinstance(owns, list) else 0
    risk = unit.get("risk")
    invs = unit.get("invariants")
    has_inv = isinstance(invs, list) and len(invs) > 0
    est = unit.get("estimate_minutes")
    est_val = float(est) if isinstance(est, int | float) and not isinstance(est, bool) else 20.0
    if risk in {"high", True} or has_inv or owns_len >= 6 or est_val > 25:
        return "complex"
    if owns_len <= 2 and risk in {None, "low", False} and est_val <= 12:
        return "small"
    return "standard"


def _is_outage_sample(sample: Mapping[str, Any]) -> bool:
    if sample.get("outage") is True or sample.get("exclude_from_calibration") is True:
        return True
    err = str(sample.get("error_code") or sample.get("failure_reason") or "").strip()
    if err and any(code.lower() in err.lower() for code in OUTAGE_ERROR_CODES):
        return True
    status = str(sample.get("status") or "completed")
    if status in {"failed", "blocked"} and sample.get("completed_normally") is not True:
        note = str(sample.get("note") or "").lower()
        if any(
            tok in note
            for tok in ("quota", "rate limit", "econnreset", "eai_again", "outage", "api error")
        ):
            return True
    return False


def calibrate_budgets(
    dag: Mapping[str, Any],
    *,
    historical_records: Sequence[Mapping[str, Any]],
) -> Object:
    clean_samples: list[dict[str, Any]] = []
    excluded_outages = 0

    for rec in historical_records:
        if _is_outage_sample(rec):
            excluded_outages += 1
            continue
        rec_status = str(rec.get("status") or "completed")
        if rec_status != "completed":
            continue
        obs_sec_raw = rec.get("observed_active_seconds")
        if obs_sec_raw is None and isinstance(rec.get("durations"), Mapping):
            obs_sec_raw = cast(Mapping[str, Any], rec["durations"]).get("active_seconds")
        if (
            not isinstance(obs_sec_raw, int | float)
            or isinstance(obs_sec_raw, bool)
            or obs_sec_raw <= 0
        ):
            continue
        clean_samples.append(
            {
                "kind": str(rec.get("kind") or "change"),
                "skill": str(rec.get("skill") or ""),
                "role": str(rec.get("role") or "worker"),
                "complexity": str(rec.get("complexity") or _complexity_bucket(rec)),
                "observed_active_seconds": float(obs_sec_raw),
                "planned_target_seconds": (
                    float(rec["target_seconds"])
                    if isinstance(rec.get("target_seconds"), int | float)
                    and not isinstance(rec.get("target_seconds"), bool)
                    else None
                ),
            }
        )

    raw_units = dag.get("units")
    units = [u for u in raw_units if isinstance(u, dict)] if isinstance(raw_units, list) else []
    calibrated_units: Object = {}

    for u in units:
        uid = text(cast(Json, u.get("id")), "unit.id")
        u_kind = str(u.get("kind") or "change")
        u_skill = str(u.get("skill") or "")
        u_comp = _complexity_bucket(u)
        planned_min: float | None = (
            _num(u.get("estimate_minutes"), f"{uid}.estimate_minutes")
            if u.get("estimate_minutes") is not None
            else None
        )

        eligible = [
            s
            for s in clean_samples
            if (u_kind == "review" or s["role"] not in REVIEW_ROLES) and s["kind"] == u_kind
        ]
        exact = [
            s["observed_active_seconds"]
            for s in eligible
            if s["skill"] == u_skill and s["complexity"] == u_comp
        ]
        by_skill = [s["observed_active_seconds"] for s in eligible if s["skill"] == u_skill]
        by_kind = [s["observed_active_seconds"] for s in eligible]

        matched: list[float]
        match_tier: str
        if len(exact) >= MIN_CALIBRATION_SAMPLES:
            matched, match_tier = sorted(exact), f"{u_kind}:{u_skill}:{u_comp}"
        elif u_skill and len(by_skill) >= MIN_CALIBRATION_SAMPLES:
            matched, match_tier = sorted(by_skill), f"{u_kind}:{u_skill}"
        elif not u_skill and len(by_kind) >= MIN_CALIBRATION_SAMPLES:
            matched, match_tier = sorted(by_kind), u_kind
        else:
            fallback_pool = exact or (by_skill if u_skill else by_kind)
            matched, match_tier = sorted(fallback_pool), "sparse_default"

        default_min = float(
            DEFAULT_BUDGET_MINUTES["research"]
            if u_kind == "context"
            else (
                DEFAULT_BUDGET_MINUTES["code"]
                if u_kind == "review"
                else DEFAULT_BUDGET_MINUTES[u_comp]
            )
        )
        p50_min: float | None
        p80_min: float | None
        if match_tier != "sparse_default":
            p50_min = round(_percentile(matched, 0.50) / 60.0, 2)
            p80_min = round(_percentile(matched, 0.80) / 60.0, 2)
            recommended_min = max(1, round(p80_min))
            source = "historical"
        else:
            p50_min = round(_percentile(matched, 0.50) / 60.0, 2) if matched else None
            p80_min = round(_percentile(matched, 0.80) / 60.0, 2) if matched else None
            base_plan = planned_min if planned_min is not None else default_min
            recommended_min = max(1, round(base_plan))
            source = "sparse_default"

        eff_planned = planned_min if planned_min is not None else default_min
        calibrated_units[uid] = {
            "unit": uid,
            "complexity": u_comp,
            "source": source,
            "match_tier": match_tier,
            "sample_count": len(matched),
            "planned_target_minutes": eff_planned,
            "observed_median_active_minutes": p50_min,
            "observed_upper_p80_active_minutes": p80_min,
            "recommended_target_minutes": recommended_min,
            "delta_vs_planned_minutes": round(recommended_min - eff_planned, 2),
        }

    return {
        "min_samples_required": MIN_CALIBRATION_SAMPLES,
        "clean_sample_count": len(clean_samples),
        "excluded_outage_count": excluded_outages,
        "units": calibrated_units,
    }


def load_historical_budget_samples(paths: Sequence[Path]) -> list[Object]:
    samples: list[Object] = []
    for path in paths:
        if not path.is_file():
            raise ExecutionError(f"historical calibration file not found: {path}")
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict):
                    samples.append(cast(Object, item))
        elif isinstance(raw, dict):
            if isinstance(raw.get("samples"), list):
                for item in raw["samples"]:
                    if isinstance(item, dict):
                        samples.append(cast(Object, item))
            elif isinstance(raw.get("budgets"), dict) and isinstance(
                raw["budgets"].get("entries"), dict
            ):
                dag_units: dict[str, dict[str, Any]] = {}
                if isinstance(raw.get("units"), list):
                    dag_units = {
                        str(u["id"]): u for u in raw["units"] if isinstance(u, dict) and "id" in u
                    }
                if not dag_units:
                    cand_dags: list[Path] = []
                    if isinstance(raw.get("dag_path"), str) and raw["dag_path"]:
                        cand_dags.append(Path(raw["dag_path"]))
                    cand_dags.append(path.parent / "dag.json")
                    cand_dags.append(path.parent / "dag.snapshot.json")
                    for cand_dag in cand_dags:
                        if not cand_dag.is_file():
                            continue
                        try:
                            d_raw = json.loads(cand_dag.read_text(encoding="utf-8"))
                        except (OSError, ValueError):
                            continue
                        if isinstance(d_raw, dict) and isinstance(d_raw.get("units"), list):
                            if raw.get("task") and d_raw.get("task") != raw.get("task"):
                                continue
                            dag_units = {
                                str(u["id"]): u
                                for u in d_raw["units"]
                                if isinstance(u, dict) and "id" in u
                            }
                            if dag_units:
                                break

                for bid_key, entry in raw["budgets"]["entries"].items():
                    if not isinstance(entry, dict):
                        continue
                    bid_str = str(bid_key)
                    if entry.get("review_id") or bid_str.startswith("review:"):
                        continue
                    entry_status = str(entry.get("status") or "completed")
                    is_outage = _is_outage_sample(entry)
                    if entry_status != "completed" and not is_outage:
                        continue
                    eval_entry = dict(cast(Object, entry))
                    if not eval_entry.get("completed_at_utc"):
                        s_ep = parse_utc_timestamp(eval_entry.get("started_at_utc"))
                        lw = _as_float(eval_entry.get("last_observed_wall_seconds"))
                        eval_entry["completed_at_utc"] = format_utc_timestamp(s_ep + lw)
                    durs, _ = _compute_entry_durations(
                        path, bid_str, eval_entry, SystemClock(), mutate_anchor=False
                    )
                    uid = str(entry.get("unit") or "")
                    u_meta = dag_units.get(uid, {})
                    raw_role = str(entry.get("role") or "worker")
                    u_kind = str(entry.get("kind") or u_meta.get("kind") or "change")
                    if raw_role in REVIEW_ROLES and u_kind != "review":
                        continue
                    u_skill = (
                        str(entry["skill"])
                        if isinstance(entry.get("skill"), str) and entry["skill"]
                        else str(u_meta.get("skill") or "")
                    )
                    comp_val = (
                        str(entry["complexity"])
                        if isinstance(entry.get("complexity"), str) and entry["complexity"]
                        else (
                            str(u_meta["complexity"])
                            if isinstance(u_meta.get("complexity"), str)
                            else (_complexity_bucket(u_meta) if u_meta else None)
                        )
                    )
                    sample_rec: Object = {
                        "unit": uid,
                        "kind": u_kind,
                        "skill": u_skill,
                        "role": raw_role,
                        "owns": u_meta.get("owns"),
                        "risk": u_meta.get("risk"),
                        "invariants": u_meta.get("invariants"),
                        "estimate_minutes": u_meta.get(
                            "estimate_minutes", entry.get("target_minutes")
                        ),
                        "status": entry_status,
                        "outage": entry.get("outage", False),
                        "error_code": entry.get("error_code"),
                        "observed_active_seconds": durs["active_seconds"],
                        "target_seconds": entry.get("base_target_seconds"),
                    }
                    if comp_val is not None:
                        sample_rec["complexity"] = comp_val
                    samples.append(sample_rec)
    return samples


def attach_worker_budget_snapshot(
    store: Store,
    *,
    unit_id: str | None = None,
    phase: str | None = None,
    peek: bool = False,
    advance_phase_only: bool = False,
) -> Object | None:
    """Attach budget status/reminder to worker-local receipts with zero extra calls."""
    worktree_orch = store.state_path.resolve().parent
    ctx_file = worktree_orch / "budget-context.json"
    if not ctx_file.is_file():
        return None
    resolved_uid = unit_id
    controller_state: Path | None = None
    controller_snapshot: Path | None = None
    bid: str | None = None
    try:
        ctx = json.loads(ctx_file.read_text(encoding="utf-8"))
        if isinstance(ctx, dict):
            if isinstance(ctx.get("budget_id"), str):
                bid = ctx["budget_id"]
            if not resolved_uid and isinstance(ctx.get("unit"), str):
                resolved_uid = ctx["unit"]
            if isinstance(ctx.get("controller_state_path"), str) and ctx["controller_state_path"]:
                controller_state = Path(ctx["controller_state_path"])
            if (
                isinstance(ctx.get("controller_snapshot_path"), str)
                and ctx["controller_snapshot_path"]
            ):
                controller_snapshot = Path(ctx["controller_snapshot_path"])
    except (OSError, ValueError):
        return None

    state = store.read()
    has_entries = (
        isinstance(state.get("budgets"), dict)
        and isinstance(cast(Object, state["budgets"]).get("entries"), dict)
        and len(cast(Object, cast(Object, state["budgets"])["entries"])) > 0
    )
    if not has_entries and bid is None:
        return None

    eff_phase = phase.strip() if (phase and phase.strip()) else None
    if eff_phase is not None and has_entries:
        entries_map = cast(Object, cast(Object, state["budgets"])["entries"])
        cur_entry = entries_map.get(bid) if bid else None
        if isinstance(cur_entry, dict) and advance_phase_only:
            cur_phase = str(cur_entry.get("phase") or "")
            if _PHASE_ORDER.get(cur_phase, -1) > _PHASE_ORDER.get(eff_phase, -1):
                eff_phase = None

    if peek and eff_phase is not None and not advance_phase_only and bid is not None:
        with store.locked():
            st_mut = store.read()
            b_mut = st_mut.get("budgets")
            if isinstance(b_mut, dict) and isinstance(b_mut.get("entries"), dict):
                b_mut_entries = cast(Object, b_mut["entries"])
                e_mut = b_mut_entries.get(bid)
                if isinstance(e_mut, dict) and e_mut.get("phase") != eff_phase:
                    e_mut["phase"] = eff_phase
                    store.save_locked(st_mut)

    try:
        return budget_status(
            store,
            budget_id=bid,
            unit_id=resolved_uid,
            phase=eff_phase,
            transport="worker_cli",
            controller_state_path=controller_state,
            controller_snapshot_path=controller_snapshot,
            peek=peek,
            lazy_resume=False,
        )
    except ExecutionError:
        return None


def compute_budget_rollup_and_critical_path(
    dag: Mapping[str, Any],
    execution: Mapping[str, Any] | None,
    *,
    workers: int = 5,
    now_epoch: float | None = None,
) -> tuple[Object, str]:
    """Read-only M11 rollup for CLI metrics, dag.sh summary, and dag_view.py (zero mutations)."""
    clk: BudgetClock
    if now_epoch is not None and not os.environ.get("MZ_BUDGET_FAKE_NOW_UTC"):
        clk = FakeClock(utc_epoch=float(now_epoch), monotonic_seconds=0.0, process_token="rollup")
    else:
        clk = SystemClock()

    exec_map: Mapping[str, Any] = execution if isinstance(execution, Mapping) else {}
    raw_budgets = exec_map.get("budgets")
    entries: Mapping[str, Any] = (
        raw_budgets["entries"]
        if isinstance(raw_budgets, Mapping) and isinstance(raw_budgets.get("entries"), Mapping)
        else {}
    )
    instrumented = len(entries) > 0
    raw_units = dag.get("units")
    units: list[Mapping[str, Any]] = (
        [u for u in raw_units if isinstance(u, Mapping)] if isinstance(raw_units, list) else []
    )

    if not instrumented:
        empty_rollup: Object = {
            "instrumented": False,
            "units": {},
            "reviews": {},
            "totals": {
                "active_count": 0,
                "paused_count": 0,
                "completed_count": 0,
                "overdue_count": 0,
                "completed_overrun_count": 0,
                "review_active_count": 0,
                "review_paused_count": 0,
                "review_completed_count": 0,
                "review_overdue_count": 0,
                "total_active_seconds": 0.0,
                "total_wait_seconds": 0.0,
                "total_verification_seconds": 0.0,
                "active_overrun_seconds": 0.0,
                "completed_overrun_seconds": 0.0,
                "total_overrun_seconds": 0.0,
                "total_extension_seconds": 0.0,
                "extensions_granted_count": 0,
                "deliveries_total": 0,
                "deliveries_by_channel": {},
                "user_reminder_spam_count": 0,
            },
            "critical_path": {
                "path_units": [],
                "dependency_chain_seconds": 0.0,
                "eta_seconds": 0.0,
                "eta_label": "0m",
            },
            "text_summary": "",
        }
        return empty_rollup, ""

    s_path = Path("/dev/null")
    # Pick latest attempt entry per unit and latest round entry per reviewer identity
    latest_unit_entry: dict[str, tuple[int, str, Object]] = {}
    latest_rev_entry: dict[tuple[str, str, str | None, str | None], tuple[int, str, Object]] = {}
    for bid_raw, val in sorted(entries.items()):
        if not isinstance(val, dict):
            continue
        bid = str(bid_raw)
        entry_obj = cast(Object, val)
        uid_val = entry_obj.get("unit")
        rev_val = entry_obj.get("review_id")
        if (isinstance(rev_val, str) and rev_val) or bid.startswith("review:"):
            ident = _reviewer_identity(bid, entry_obj)
            r_num = _entry_round(bid, entry_obj)
            prev_r = latest_rev_entry.get(ident)
            if prev_r is None or (r_num, bid) >= (prev_r[0], prev_r[1]):
                latest_rev_entry[ident] = (r_num, bid, entry_obj)
        elif isinstance(uid_val, str) and uid_val:
            att = _opt_int(entry_obj.get("attempt")) or 1
            prev = latest_unit_entry.get(uid_val)
            if prev is None or att >= prev[0]:
                latest_unit_entry[uid_val] = (att, bid, entry_obj)

    review_entries: list[tuple[str, Object]] = [
        (bid, entry_obj)
        for _r, bid, entry_obj in sorted(latest_rev_entry.values(), key=lambda item: item[1])
    ]

    unit_summaries: Object = {}
    review_summaries: Object = {}
    active_cnt = 0
    paused_cnt = 0
    completed_cnt = 0
    overdue_cnt = 0
    completed_overrun_cnt = 0
    rev_active_cnt = 0
    rev_paused_cnt = 0
    rev_completed_cnt = 0
    rev_overdue_cnt = 0
    tot_active = 0.0
    tot_wait = 0.0
    tot_ver = 0.0
    active_overrun = 0.0
    completed_overrun = 0.0
    tot_overrun = 0.0
    tot_ext_sec = 0.0
    tot_ext_cnt = 0
    deliveries_by_ch: dict[str, int] = {}

    def _summarize_one(
        bid: str,
        entry: Object,
        *,
        dag_unit: Mapping[str, Any] | None = None,
        is_review_entry: bool = False,
    ) -> tuple[Object, float | None]:
        nonlocal active_cnt, paused_cnt, completed_cnt, overdue_cnt, completed_overrun_cnt
        nonlocal rev_active_cnt, rev_paused_cnt, rev_completed_cnt, rev_overdue_cnt
        nonlocal tot_active, tot_wait, tot_ver, active_overrun, completed_overrun
        nonlocal tot_overrun, tot_ext_sec, tot_ext_cnt

        dag_unit_status = str(dag_unit.get("status") or "pending") if dag_unit is not None else None
        eval_entry = dict(entry)
        if dag_unit_status in {"done", "merged", "skipped"} and not eval_entry.get(
            "completed_at_utc"
        ):
            s_ep = parse_utc_timestamp(eval_entry.get("started_at_utc"))
            raw_ended = dag_unit.get("ended_at") if dag_unit is not None else None
            if raw_ended is not None:
                try:
                    end_ep = max(s_ep, parse_utc_timestamp(cast(Json, raw_ended)))
                except ExecutionError:
                    end_ep = s_ep + _as_float(eval_entry.get("last_observed_wall_seconds"))
            else:
                end_ep = s_ep + _as_float(eval_entry.get("last_observed_wall_seconds"))
            eval_entry["completed_at_utc"] = format_utc_timestamp(end_ep)

        durs, has_open_wait = _compute_entry_durations(
            s_path, bid, eval_entry, clk, mutate_anchor=False
        )
        act_s = float(cast(float, durs["active_seconds"]))
        wall_s = float(cast(float, durs["wall_seconds"]))
        wait_s = float(cast(float, durs["wait_seconds"]))
        ver_s = float(cast(float, durs["verification_seconds"]))
        base_t = float(cast(float, entry.get("base_target_seconds") or 1200.0))
        ext_s = float(cast(float, entry.get("extension_seconds") or 0.0))
        eff_t = round(base_t + ext_s, 3)
        rem_s = round(max(0.0, eff_t - act_s), 3)
        over_s = round(max(0.0, act_s - eff_t), 3)
        raw_st = str(entry.get("status") or "active")
        if dag_unit_status in {"done", "merged", "skipped"} and raw_st in {"active", "paused"}:
            eff_st = "completed"
        elif raw_st == "active" and has_open_wait:
            eff_st = "paused"
        else:
            eff_st = raw_st

        if is_review_entry:
            if eff_st == "active":
                rev_active_cnt += 1
            elif eff_st == "paused":
                rev_paused_cnt += 1
            elif eff_st == "completed":
                rev_completed_cnt += 1
            if over_s > 0 and eff_st in {"active", "paused"}:
                rev_overdue_cnt += 1
        else:
            if eff_st == "active":
                active_cnt += 1
            elif eff_st == "paused":
                paused_cnt += 1
            elif eff_st == "completed":
                completed_cnt += 1
            if over_s > 0 and eff_st in {"active", "paused"}:
                overdue_cnt += 1

        if over_s > 0:
            if eff_st in {"active", "paused"}:
                active_overrun += over_s
            else:
                completed_overrun_cnt += 1
                completed_overrun += over_s

        tot_active += act_s
        tot_wait += wait_s
        tot_ver += ver_s
        tot_overrun += over_s
        tot_ext_sec += ext_s
        raw_exts = entry.get("extensions")
        ext_cnt = len(raw_exts) if isinstance(raw_exts, list) else 0
        tot_ext_cnt += ext_cnt

        raw_dlog = entry.get("delivery_log")
        dlog = [d for d in raw_dlog if isinstance(d, dict)] if isinstance(raw_dlog, list) else []
        entry_channels: dict[str, int] = {}
        for d_item in dlog:
            ch = str(d_item.get("transport") or "worker_cli")
            deliveries_by_ch[ch] = deliveries_by_ch.get(ch, 0) + 1
            entry_channels[ch] = entry_channels.get(ch, 0) + 1

        adj_worker_eta: float | None = None
        raw_etas = entry.get("eta_reports")
        if isinstance(raw_etas, list) and raw_etas:
            last_rep = raw_etas[-1]
            if isinstance(last_rep, dict) and isinstance(last_rep.get("eta_seconds"), int | float):
                rep_eta = _as_float(last_rep.get("eta_seconds"))
                rep_act = _as_float(last_rep.get("active_seconds"))
                elapsed_since = max(0.0, act_s - rep_act)
                adj_worker_eta = round(max(0.0, rep_eta - elapsed_since), 3)

        rec: Object = {
            "budget_id": bid,
            "status": eff_st,
            "phase": entry.get("phase"),
            "role": entry.get("role"),
            "attempt": entry.get("attempt"),
            "base_target_seconds": base_t,
            "extension_seconds": ext_s,
            "effective_target_seconds": eff_t,
            "remaining_seconds": rem_s,
            "overrun_seconds": over_s,
            "is_overdue": over_s > 0,
            "active_seconds": act_s,
            "wall_seconds": wall_s,
            "wait_seconds": wait_s,
            "verification_seconds": ver_s,
            "extensions_count": ext_cnt,
            "reminders_delivered": len(dlog),
            "deliveries_by_channel": cast(Object, entry_channels),
            "worker_eta_seconds": adj_worker_eta,
        }
        return rec, adj_worker_eta

    unit_by_id: dict[str, Mapping[str, Any]] = {}
    for u in units:
        uid = str(u.get("id") or "")
        if uid:
            unit_by_id[uid] = u

    worker_eta_by_unit: dict[str, float] = {}
    for uid, (_att, bid, entry_obj) in sorted(latest_unit_entry.items()):
        rec, adj_eta = _summarize_one(
            bid, entry_obj, dag_unit=unit_by_id.get(uid), is_review_entry=False
        )
        unit_summaries[uid] = rec
        if adj_eta is not None:
            worker_eta_by_unit[uid] = adj_eta

    for bid, entry_obj in review_entries:
        rec, _ = _summarize_one(bid, entry_obj, is_review_entry=True)
        cov = entry_obj.get("coverage_report")
        rec["coverage_complete"] = cov.get("coverage_complete") if isinstance(cov, dict) else None
        review_summaries[bid] = rec

    # Dependency critical-path ETA over unfinished units
    settled = {"done", "merged", "skipped"}
    open_units = {
        str(u.get("id")): u
        for u in units
        if isinstance(u.get("id"), str) and str(u.get("status") or "pending") not in settled
    }
    rem_by_unit: dict[str, float] = {}
    for uid, u in open_units.items():
        if uid in worker_eta_by_unit:
            w_eta = worker_eta_by_unit[uid]
            u_rec = cast(dict[str, Any], unit_summaries.get(uid, {}))
            if w_eta <= 0.0 and u_rec.get("status") in {"active", "paused"}:
                rem_by_unit[uid] = OVERDUE_STEP_SECONDS
            else:
                rem_by_unit[uid] = w_eta
        elif uid in unit_summaries:
            u_rec = cast(dict[str, Any], unit_summaries[uid])
            r_sec = float(u_rec.get("remaining_seconds") or 0.0)
            rem_by_unit[uid] = r_sec if r_sec > 0.0 else OVERDUE_STEP_SECONDS
        else:
            est_m = u.get("estimate_minutes")
            if isinstance(est_m, int | float) and not isinstance(est_m, bool) and est_m > 0:
                rem_by_unit[uid] = float(est_m) * 60.0
            else:
                rem_by_unit[uid] = float(DEFAULT_BUDGET_MINUTES["standard"]) * 60.0

    memo_finish: dict[str, tuple[float, list[str]]] = {}
    visiting: set[str] = set()

    def _longest_to(uid: str) -> tuple[float, list[str]]:
        if uid in memo_finish:
            return memo_finish[uid]
        if uid in visiting or uid not in open_units:
            return 0.0, []
        visiting.add(uid)
        u = open_units[uid]
        raw_deps = u.get("depends_on")
        deps = [str(d) for d in raw_deps] if isinstance(raw_deps, list) else []
        best_dep_sec = 0.0
        best_dep_path: list[str] = []
        for dep in deps:
            if dep in open_units:
                d_sec, d_path = _longest_to(dep)
                if d_sec > best_dep_sec:
                    best_dep_sec = d_sec
                    best_dep_path = d_path
        visiting.remove(uid)
        res = (round(best_dep_sec + rem_by_unit[uid], 3), [*best_dep_path, uid])
        memo_finish[uid] = res
        return res

    crit_sec = 0.0
    crit_path: list[str] = []
    for uid in open_units:
        f_sec, f_path = _longest_to(uid)
        if f_sec > crit_sec:
            crit_sec = f_sec
            crit_path = f_path

    slot_bound = round(sum(rem_by_unit.values()) / max(1, workers), 3) if open_units else 0.0
    eta_sec = max(crit_sec, slot_bound)
    eta_lbl = _format_minutes_compact(eta_sec) if eta_sec > 0 else "0m"

    deliveries_total = sum(deliveries_by_ch.values())
    ch_parts = ",".join(f"{k}:{v}" for k, v in sorted(deliveries_by_ch.items()))
    deliv_str = f"{deliveries_total} ({ch_parts})" if ch_parts else "0"
    path_str = f" ({' -> '.join(crit_path)})" if crit_path else ""
    if overdue_cnt > 0:
        over_str = f"{overdue_cnt} overdue (+{_format_minutes_compact(active_overrun)})"
        if completed_overrun_cnt > 0:
            over_str += (
                f", {completed_overrun_cnt} done overrun "
                f"(+{_format_minutes_compact(completed_overrun)})"
            )
    elif completed_overrun_cnt > 0:
        over_str = (
            f"0 overdue ({completed_overrun_cnt} done overrun "
            f"+{_format_minutes_compact(completed_overrun)})"
        )
    else:
        over_str = "0 overdue"
    text_line = (
        f"Budgets: {active_cnt} active/{paused_cnt} paused/{over_str}, "
        f"wait {_format_minutes_compact(tot_wait)}, "
        f"ext +{_format_minutes_compact(tot_ext_sec)} ({tot_ext_cnt}), "
        f"deliveries {deliv_str}, crit-ETA {eta_lbl}{path_str}"
    )

    rollup: Object = {
        "instrumented": True,
        "units": unit_summaries,
        "reviews": review_summaries,
        "totals": {
            "active_count": active_cnt,
            "paused_count": paused_cnt,
            "completed_count": completed_cnt,
            "overdue_count": overdue_cnt,
            "completed_overrun_count": completed_overrun_cnt,
            "review_active_count": rev_active_cnt,
            "review_paused_count": rev_paused_cnt,
            "review_completed_count": rev_completed_cnt,
            "review_overdue_count": rev_overdue_cnt,
            "total_active_seconds": round(tot_active, 3),
            "total_wait_seconds": round(tot_wait, 3),
            "total_verification_seconds": round(tot_ver, 3),
            "active_overrun_seconds": round(active_overrun, 3),
            "completed_overrun_seconds": round(completed_overrun, 3),
            "total_overrun_seconds": round(tot_overrun, 3),
            "total_extension_seconds": round(tot_ext_sec, 3),
            "extensions_granted_count": tot_ext_cnt,
            "deliveries_total": deliveries_total,
            "deliveries_by_channel": cast(Object, deliveries_by_ch),
            "user_reminder_spam_count": 0,
        },
        "critical_path": {
            "path_units": cast(list[Json], crit_path),
            "dependency_chain_seconds": crit_sec,
            "slot_bound_seconds": slot_bound,
            "eta_seconds": eta_sec,
            "eta_label": eta_lbl,
        },
        "text_summary": text_line,
    }
    return rollup, text_line
