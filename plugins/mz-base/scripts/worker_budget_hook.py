#!/usr/bin/env python3
"""Cross-runtime worker & reviewer budget lifecycle hook (Claude Code, Codex, Antigravity)."""

from __future__ import annotations

import fcntl
import importlib
import json
import math
import os
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

Json = str | int | float | bool | list["Json"] | dict[str, "Json"] | None
Object = dict[str, Json]
MAX_CHARS = 4000

_REVIEW_ROLES = frozenset(
    {"code", "design", "re_review", "size", "dag_review", "final_review", "review"}
)
# Only orchestrator-budgeted review agent types map by role; blind test/generic reviewers
# (pipeline-test-reviewer, pipeline-blind-reviewer) are intentionally excluded so they never
# inherit ambient review budgets unless explicitly bound by budget_id.
_AGENT_TYPE_TO_REVIEW_ROLES: dict[str, tuple[str, ...]] = {
    "pipeline-code-reviewer": ("code", "re_review", "final_review"),
    "code-reviewer": ("code", "re_review", "final_review"),
    "pipeline-design-questioner": ("design",),
    "pipeline-design-answerer": ("design",),
    "code-lens-over-engineering": ("size",),
    "orchestrate-dag-reviewer": ("dag_review",),
}


def _emit_noop(is_antigravity: bool) -> None:
    if is_antigravity:
        sys.stdout.write("{}\n")


def _emit_context(is_antigravity: bool, event_name: str, message: str) -> None:
    trimmed = message[:MAX_CHARS] + "\n...[truncated]" if len(message) > MAX_CHARS else message
    if is_antigravity:
        payload: Object = {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": trimmed,
                    }
                }
            ]
        }
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        return
    hook_event = "SessionStart" if event_name == "SessionStart" else "PostToolUse"
    payload = {
        "hookSpecificOutput": {
            "hookEventName": hook_event,
            "additionalContext": trimmed,
        }
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")


def _parse_utc(raw: Json) -> float:
    if isinstance(raw, int | float) and not isinstance(raw, bool):
        return float(raw)
    if isinstance(raw, str) and raw.strip():
        text = raw.strip()
        try:
            return float(text)
        except ValueError:
            iso = text[:-1] + "+00:00" if text.endswith("Z") else text
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.astimezone(UTC).timestamp()
    return time.time()


def _now_epoch() -> float:
    fake = os.environ.get("MZ_BUDGET_FAKE_NOW_UTC", "").strip()
    if fake:
        return _parse_utc(fake)
    return time.time()


def _atomic_write_json(target: Path, data: Object) -> None:
    fd_tmp, tmp_name = tempfile.mkstemp(dir=target.parent)
    try:
        with os.fdopen(fd_tmp, "w", encoding="utf-8") as out_f:
            json.dump(data, out_f, sort_keys=True, indent=2)
            out_f.write("\n")
        os.replace(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _extract_initial_user_prompt(payload: dict[str, object], transcript_path: str) -> str:
    parts: list[str] = []
    for key in ("lastUserInput", "prompt"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val)
    if transcript_path:
        t_path = Path(transcript_path)
        try:
            if t_path.is_file() and not t_path.is_symlink():
                with t_path.open("rb") as f:
                    head_bytes = f.read(32768)
                for raw_line in head_bytes.decode("utf-8", errors="replace").splitlines()[:10]:
                    line = raw_line.strip()
                    if not line:
                        continue
                    rec = json.loads(line)
                    if not isinstance(rec, dict):
                        continue
                    rec_type = str(rec.get("type") or "")
                    msg = rec.get("message")
                    role = (
                        str(msg.get("role") or "")
                        if isinstance(msg, dict)
                        else str(rec.get("role") or "")
                    )
                    if rec_type == "user" or role == "user":
                        content = (
                            msg.get("content") if isinstance(msg, dict) else rec.get("content")
                        )
                        if isinstance(content, str):
                            parts.append(content)
                        elif isinstance(content, list):
                            for blk in content:
                                if isinstance(blk, dict) and blk.get("type") in {
                                    "text",
                                    "input_text",
                                }:
                                    txt = blk.get("text")
                                    if isinstance(txt, str):
                                        parts.append(txt)
                        break
        except (OSError, ValueError):
            pass
    return "\n".join(parts)


def _resolve_review_context(rev_file: Path, payload: dict[str, object]) -> Object | None:
    if not rev_file.is_file():
        return None
    session_id = str(payload.get("session_id") or "").strip()
    conv_id = str(payload.get("conversationId") or "").strip()
    primary_session = f"conv:{conv_id}" if conv_id else (f"sess:{session_id}" if session_id else "")
    agent_id = str(payload.get("agent_id") or payload.get("agentId") or "").strip()
    caller_id = f"agent:{agent_id}" if agent_id else primary_session
    explicit_bid = (
        os.environ.get("MZ_BUDGET_ID", "").strip() or str(payload.get("budget_id") or "").strip()
    )
    if not caller_id and not explicit_bid:
        return None

    agent_type_raw = str(
        payload.get("agent_type")
        or payload.get("agentType")
        or payload.get("subagent_type")
        or payload.get("subagentType")
        or ""
    ).strip()
    agent_type_short = agent_type_raw.rsplit(":", 1)[-1].lower() if agent_type_raw else ""
    transcript_path = str(
        payload.get("transcript_path") or payload.get("transcriptPath") or ""
    ).strip()

    lock_fd = os.open(f"{rev_file}.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock_fd, "a") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            reg_raw = json.loads(rev_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(reg_raw, dict) or not isinstance(reg_raw.get("entries"), dict):
            return None
        entries = cast(dict[str, Json], reg_raw["entries"])
        active_entries: dict[str, Object] = {
            str(k): v
            for k, v in entries.items()
            if isinstance(v, dict) and v.get("status") not in {"completed", "superseded"}
        }
        if not active_entries:
            return None

        selected_bid: str | None = None

        # 1. Already bound to this exact caller identity
        if caller_id:
            for bid, ent in active_entries.items():
                if ent.get("owner_identity") == caller_id:
                    selected_bid = bid
                    break

        # 2. Explicit budget_id via env or payload
        if selected_bid is None and explicit_bid in active_entries:
            cand = active_entries[explicit_bid]
            owner = str(cand.get("owner_identity") or "").strip()
            if not owner or (caller_id and owner == caller_id):
                selected_bid = explicit_bid

        # 3. Initial user prompt / subagent transcript prompt contains unique active budget_id
        if selected_bid is None:
            prompt_text = _extract_initial_user_prompt(payload, transcript_path)
            if prompt_text:
                prompt_matches = [
                    bid
                    for bid, ent in active_entries.items()
                    if bid in prompt_text
                    and (
                        not str(ent.get("owner_identity") or "").strip()
                        or str(ent.get("owner_identity") or "").strip() == caller_id
                    )
                ]
                if len(prompt_matches) == 1:
                    selected_bid = prompt_matches[0]
                elif len(prompt_matches) > 1:
                    return None

        # 4. Unambiguous orchestrator reviewer agent_type -> single unbound active role entry
        if selected_bid is None and agent_type_short in _AGENT_TYPE_TO_REVIEW_ROLES:
            allowed_roles = _AGENT_TYPE_TO_REVIEW_ROLES[agent_type_short]
            role_matches = [
                bid
                for bid, ent in active_entries.items()
                if str(ent.get("role") or "") in allowed_roles
                and not str(ent.get("owner_identity") or "").strip()
            ]
            if len(role_matches) == 1:
                selected_bid = role_matches[0]

        if selected_bid is None:
            return None

        chosen = active_entries[selected_bid]
        if caller_id and not str(chosen.get("owner_identity") or "").strip():
            chosen["owner_identity"] = caller_id
            _atomic_write_json(rev_file, cast(Object, reg_raw))
        return dict(chosen)


def _resolve_unit_worker_context(ctx_file: Path, payload: dict[str, object]) -> Object | None:
    if not ctx_file.is_file():
        return None
    session_id = str(payload.get("session_id") or "").strip()
    conv_id = str(payload.get("conversationId") or "").strip()
    primary_session = f"conv:{conv_id}" if conv_id else (f"sess:{session_id}" if session_id else "")
    agent_id = str(payload.get("agent_id") or payload.get("agentId") or "").strip()
    agent_type_raw = str(
        payload.get("agent_type")
        or payload.get("agentType")
        or payload.get("subagent_type")
        or payload.get("subagentType")
        or ""
    ).strip()
    agent_type_short = agent_type_raw.rsplit(":", 1)[-1].lower() if agent_type_raw else ""
    transcript_path = str(
        payload.get("transcript_path") or payload.get("transcriptPath") or ""
    ).strip()
    is_subagent_transcript = "/subagents/" in transcript_path.replace("\\", "/")
    has_parent_session = bool(
        payload.get("parent_session_id") or payload.get("parentConversationId")
    )
    is_unit_runner = agent_type_short == "orchestrate-unit-runner"

    # Never allow subagents or blind reviewers in unit worktrees to consume worker budgets.
    if (
        (bool(agent_type_short) and not is_unit_runner)
        or (bool(agent_id) and not is_unit_runner)
        or (is_subagent_transcript and not is_unit_runner)
        or has_parent_session
    ):
        return None

    caller_owner = f"agent:{agent_id}" if (is_unit_runner and agent_id) else primary_session

    lock_fd = os.open(f"{ctx_file}.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock_fd, "a") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            ctx_raw = json.loads(ctx_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(ctx_raw, dict):
            return None
        ctx = cast(Object, ctx_raw)
        owner = str(ctx.get("owner_session_id") or "").strip()
        if owner:
            if caller_owner != owner:
                return None
        elif caller_owner:
            ctx["owner_session_id"] = caller_owner
            _atomic_write_json(ctx_file, ctx)
        return ctx


def _try_controller_eval(ctx: Object, *, consume: bool) -> Object | None:
    helper_raw = ctx.get("helper_path")
    dag_raw = ctx.get("dag_path")
    state_raw = ctx.get("state_path")
    bid_raw = ctx.get("budget_id")
    if not (
        isinstance(helper_raw, str)
        and isinstance(dag_raw, str)
        and isinstance(state_raw, str)
        and isinstance(bid_raw, str)
    ):
        return None
    helper_dir = Path(helper_raw).resolve().parent
    budget_mod_path = helper_dir / "execution_budget.py"
    state_mod_path = helper_dir / "execution_state.py"
    if not (budget_mod_path.is_file() and state_mod_path.is_file()):
        return None
    if str(helper_dir) not in sys.path:
        sys.path.insert(0, str(helper_dir))
    state_mod = importlib.import_module("execution_state")
    budget_mod = importlib.import_module("execution_budget")

    store = state_mod.Store(Path(dag_raw), Path(state_raw))
    ctrl_raw = ctx.get("controller_state_path")
    ctrl_path = Path(ctrl_raw) if isinstance(ctrl_raw, str) and ctrl_raw else None
    snap_raw = ctx.get("controller_snapshot_path")
    snap_path = Path(snap_raw) if isinstance(snap_raw, str) and snap_raw else None
    result = budget_mod.budget_status(
        store,
        budget_id=bid_raw,
        transport="worker_hook",
        controller_state_path=ctrl_path,
        controller_snapshot_path=snap_path,
        peek=not consume,
        lazy_resume=False,
    )
    return cast(Object, result)


def _format_utc(epoch: float) -> str:
    ms_total = round(epoch * 1000.0)
    if ms_total % 1000 != 0:
        sec, ms = divmod(ms_total, 1000)
        base = datetime.fromtimestamp(sec, tz=UTC).strftime("%Y-%m-%dT%H:%M:%S")
        return f"{base}.{ms:03d}Z"
    return datetime.fromtimestamp(ms_total // 1000, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _merge_waits(local_raw: Json, ext_raw: Json) -> list[Object]:
    merged: list[Object] = []
    index_by_key: dict[tuple[str, str], int] = {}
    open_by_id: dict[str, int] = {}
    for src in (local_raw, ext_raw):
        if not isinstance(src, list):
            continue
        for item in src:
            if not isinstance(item, dict):
                continue
            w: Object = dict(item)
            wid = str(w.get("wait_id") or "")
            s_utc = str(w.get("started_at_utc") or "")
            e_utc = w.get("ended_at_utc")
            if wid:
                key = (wid, s_utc)
                idx = index_by_key.get(key)
                if idx is None and wid in open_by_id and e_utc is not None:
                    open_idx = open_by_id[wid]
                    if _parse_utc(e_utc) >= _parse_utc(merged[open_idx].get("started_at_utc")):
                        idx = open_idx
                if idx is not None:
                    prev = merged[idx]
                    if prev.get("ended_at_utc") is None and e_utc is not None:
                        prev["ended_at_utc"] = e_utc
                        open_by_id.pop(wid, None)
                    elif (
                        isinstance(prev.get("ended_at_utc"), str)
                        and isinstance(e_utc, str)
                        and _parse_utc(e_utc) > _parse_utc(prev["ended_at_utc"])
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
                merged.append(w)
    return merged


def _merge_spans(
    spans: list[tuple[float, float]], clip_start: float, clip_end: float
) -> list[tuple[float, float]]:
    clipped = [
        (max(s, clip_start), min(e, clip_end))
        for s, e in spans
        if min(e, clip_end) > max(s, clip_start)
    ]
    if not clipped:
        return []
    clipped.sort()
    out = [clipped[0]]
    for s, e in clipped[1:]:
        ps, pe = out[-1]
        if s <= pe:
            out[-1] = (ps, max(pe, e))
        else:
            out.append((s, e))
    return out


def _read_external_entries(ctx: Object, state_path: Path, bid: str) -> list[Object]:
    found: list[Object] = []
    candidates: list[Path] = []
    ctrl_raw = ctx.get("controller_state_path")
    if isinstance(ctrl_raw, str) and ctrl_raw:
        candidates.append(Path(ctrl_raw))
    snap_raw = ctx.get("controller_snapshot_path")
    if isinstance(snap_raw, str) and snap_raw and Path(snap_raw) not in candidates:
        candidates.append(Path(snap_raw))

    resolved_local = str(state_path.resolve())
    for c_path in candidates:
        try:
            if not c_path.is_file():
                continue
            c_data = json.loads(c_path.read_text(encoding="utf-8"))
            if not isinstance(c_data, dict):
                continue
            if c_data.get("controller_state_path") == resolved_local:
                continue
            c_budgets = c_data.get("budgets")
            if isinstance(c_budgets, dict) and isinstance(c_budgets.get("entries"), dict):
                cand = c_budgets["entries"].get(bid)
                if isinstance(cand, dict):
                    found.append(cast(Object, cand))
        except (OSError, ValueError):
            continue
    return found


def _fallback_eval(ctx: Object, *, consume: bool) -> Object | None:
    """Self-contained stdlib evaluator when helper_path is unreachable in a strict sandbox."""
    state_raw = ctx.get("state_path")
    bid = ctx.get("budget_id")
    if not (isinstance(state_raw, str) and isinstance(bid, str)):
        return None
    state_path = Path(state_raw)
    if not state_path.is_file():
        return None

    ext_entries = _read_external_entries(ctx, state_path, bid)

    lock_fd = os.open(f"{state_path}.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock_fd, "a") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        budgets = data.get("budgets")
        if not isinstance(budgets, dict) or not isinstance(budgets.get("entries"), dict):
            return None
        entry = budgets["entries"].get(bid)
        if not isinstance(entry, dict):
            return None

        now_ep = _now_epoch()
        started_ep = _parse_utc(entry.get("started_at_utc"))
        last_wall = float(entry.get("last_observed_wall_seconds") or 0.0)
        status = str(entry.get("status") or "active")
        comp_utc = entry.get("completed_at_utc")
        for ctrl_entry in ext_entries:
            if ctrl_entry.get("status") in {"completed", "superseded"}:
                status = str(ctrl_entry["status"])
                if ctrl_entry.get("completed_at_utc"):
                    comp_utc = ctrl_entry.get("completed_at_utc")

        if isinstance(comp_utc, str) and comp_utc:
            wall = max(last_wall, _parse_utc(comp_utc) - started_ep, 0.0)
        else:
            wall = max(last_wall, now_ep - started_ep, 0.0)
        eff_end_ep = started_ep + wall

        waits = _merge_waits(entry.get("wait_intervals"), None)
        for ctrl_entry in ext_entries:
            waits = _merge_waits(cast(list[Json], waits), ctrl_entry.get("wait_intervals"))

        evidenced_spans: list[tuple[float, float]] = []
        has_open_wait = False
        for w in waits:
            if w.get("evidenced") is not True:
                continue
            ws = _parse_utc(w.get("started_at_utc") or started_ep)
            we_raw = w.get("ended_at_utc")
            if we_raw is None:
                has_open_wait = True
                we = eff_end_ep
            else:
                we = _parse_utc(we_raw)
            evidenced_spans.append((ws, we))

        merged_waits = _merge_spans(evidenced_spans, started_ep, eff_end_ep)
        wait_sec = min(sum(e - s for s, e in merged_waits), wall)
        active_sec = max(0.0, wall - wait_sec)
        eff_status = "paused" if (status == "active" and has_open_wait) else status

        base_sec = float(entry.get("base_target_seconds") or 1200.0)
        local_ext = float(entry.get("extension_seconds") or 0.0)
        ext_sec = local_ext
        for ctrl_entry in ext_entries:
            ctrl_ext_raw = ctrl_entry.get("extension_seconds")
            if isinstance(ctrl_ext_raw, int | float) and not isinstance(ctrl_ext_raw, bool):
                ext_sec = max(ext_sec, float(ctrl_ext_raw))
        eff_sec = round(base_sec + ext_sec, 3)
        ext_lbl = f"{round(eff_sec / 60.0, 2):g}m"
        role = str(entry.get("role") or "worker")
        phase = str(entry.get("phase") or ("review" if role in _REVIEW_ROLES else "implementation"))

        short_rev = role in _REVIEW_ROLES and (base_sec / 60.0) <= 6.0
        sched: list[tuple[str, float]] = []
        if short_rev:
            w_min = math.floor((base_sec / 60.0) * 0.80)
            if w_min >= 1:
                sched.append(("warn_80", w_min * 60.0))
        else:
            sched.append(("warn_80", base_sec * 0.80))
            sched.append(("warn_95", base_sec * 0.95))
        sched.append(("target_100", base_sec))
        if ext_sec > 0:
            sched.append((f"extended_target_{ext_lbl}", eff_sec))
        if active_sec >= eff_sec + 300.0:
            steps = math.floor((active_sec - eff_sec) / 300.0 + 1e-9)
            for k in range(1, steps + 1):
                tid = f"overdue_ext_{ext_lbl}_{k * 5}m" if ext_sec > 0 else f"overdue_{k * 5}m"
                sched.append((tid, eff_sec + k * 300.0))

        emitted_raw = entry.get("emitted_thresholds")
        emitted = (
            [str(x) for x in emitted_raw if isinstance(x, str)]
            if isinstance(emitted_raw, list)
            else []
        )
        for ctrl_entry in ext_entries:
            if isinstance(ctrl_entry.get("emitted_thresholds"), list):
                for x in cast(list[Json], ctrl_entry["emitted_thresholds"]):
                    if isinstance(x, str) and x not in emitted:
                        emitted.append(x)

        crossed = [tid for tid, tsec in sched if active_sec + 1e-6 >= tsec and tid not in emitted]
        reminder_due = eff_status == "active" and len(crossed) > 0
        msg: str | None = None
        state_dirty = False
        if consume:
            if waits != entry.get("wait_intervals"):
                entry["wait_intervals"] = cast(list[Json], waits)
                state_dirty = True
            if ext_sec > local_ext:
                entry["extension_seconds"] = ext_sec
                state_dirty = True
            if status in {"completed", "superseded"} and entry.get("status") != status:
                entry["status"] = status
                entry["completed_at_utc"] = comp_utc
                state_dirty = True

        if reminder_due:
            top = crossed[-1]
            act_m = round(active_sec / 60.0)
            tgt_m = round(eff_sec / 60.0)
            rem_m = max(0, round((eff_sec - active_sec) / 60.0))
            over_m = max(1, round((active_sec - eff_sec) / 60.0))
            eta_requested = (
                "target_100" in crossed
                or any(t.startswith("extended_target_") for t in crossed)
                or top.startswith("overdue_")
            )
            subj = entry.get("unit") or entry.get("review_id") or bid
            coal_note = f" (coalesced {len(crossed)} thresholds)" if len(crossed) > 1 else ""
            if role in _REVIEW_ROLES:
                if top.startswith("warn_"):
                    msg = (
                        f"[Review budget warning {subj}: {act_m}m/{tgt_m}m active, "
                        f"{rem_m}m remaining | role: {role}]{coal_note} "
                        "Prioritize blocking defects on acceptance criteria and changed lines "
                        "(shipment focus); defer minor polish and prepare verdict."
                    )
                elif top == "target_100" or top.startswith("extended_target_"):
                    msg = (
                        f"[Review budget target reached {subj}: {act_m}m/{tgt_m}m active | "
                        f"role: {role}]{coal_note} Report remaining ETA or conclude review once "
                        "mandatory scope coverage is complete."
                    )
                else:
                    msg = (
                        f"[Review budget overdue +{over_m}m {subj}: {act_m}m/{tgt_m}m active | "
                        f"role: {role}]{coal_note} Soft target is advisory—continue mandatory "
                        "scope coverage prioritizing blocking defects and report exact reviewed "
                        "vs unreviewed scope and remaining ETA."
                    )
            else:
                eta_note = " Report remaining ETA and what_remains." if eta_requested else ""
                lbl = f"overdue +{over_m}m" if top.startswith("overdue_") else top
                msg = (
                    f"[Budget {lbl} {subj}: {act_m}m/{tgt_m}m active | phase: {phase}]"
                    f"{coal_note}{eta_note} Soft target is advisory—continue productive mandatory "
                    "work and mandatory checks; redirect optional polish to follow-ups."
                )
            if consume:
                for tid in crossed:
                    if tid not in emitted:
                        emitted.append(tid)
                entry["emitted_thresholds"] = cast(list[Json], emitted)
                entry["last_observed_wall_seconds"] = round(wall, 3)
                dlog_raw = entry.get("delivery_log")
                dlog: list[Json] = list(dlog_raw) if isinstance(dlog_raw, list) else []
                dlog.append(
                    {
                        "at_utc": _format_utc(eff_end_ep),
                        "active_seconds": round(active_sec, 3),
                        "threshold": top,
                        "coalesced": cast(list[Json], list(crossed)),
                        "transport": "worker_hook",
                        "eta_requested": eta_requested,
                        "message": msg,
                    }
                )
                entry["delivery_log"] = dlog
                state_dirty = True

        if consume and state_dirty:
            _atomic_write_json(state_path, cast(Object, data))

        return {
            "status": eff_status,
            "phase": phase,
            "target_minutes": round(eff_sec / 60.0, 2),
            "remaining_seconds": max(0.0, eff_sec - active_sec),
            "reminder_due": reminder_due,
            "reminder_message": msg,
        }


def main() -> int:
    raw_stdin = sys.stdin.read()
    try:
        payload_raw = json.loads(raw_stdin) if raw_stdin.strip() else {}
    except ValueError:
        payload_raw = {}
    payload: dict[str, object] = payload_raw if isinstance(payload_raw, dict) else {}

    event_name = str(
        payload.get("hookEventName") or payload.get("hook_event_name") or "PostToolUse"
    )
    is_antigravity = (
        os.environ.get("MZ_BUDGET_HOOK_FORMAT") == "antigravity"
        or "conversationId" in payload
        or event_name == "PreInvocation"
    )

    orch_dir_str = os.environ.get("MZ_BUDGET_ORCH_DIR", "").strip()
    ctx_path_str = os.environ.get("MZ_BUDGET_CONTEXT_FILE", "").strip()
    orch_dir: Path | None = None
    if orch_dir_str:
        orch_dir = Path(orch_dir_str)
    elif ctx_path_str:
        orch_dir = Path(ctx_path_str).parent

    ctx: Object | None = None
    if orch_dir is not None and (orch_dir / "review-budgets.json").is_file():
        ctx = _resolve_review_context(orch_dir / "review-budgets.json", payload)

    if ctx is None:
        unit_ctx_path = (
            Path(ctx_path_str)
            if ctx_path_str
            else ((orch_dir / "budget-context.json") if orch_dir is not None else None)
        )
        if unit_ctx_path is not None and unit_ctx_path.is_file():
            ctx = _resolve_unit_worker_context(unit_ctx_path, payload)

    if ctx is None:
        _emit_noop(is_antigravity)
        return 0

    is_session_start = event_name == "SessionStart"
    evaluated: Object | None = None
    try:
        evaluated = _try_controller_eval(ctx, consume=not is_session_start)
    except Exception:
        evaluated = None
    if evaluated is None:
        try:
            evaluated = _fallback_eval(ctx, consume=not is_session_start)
        except Exception:
            evaluated = None

    if evaluated is None:
        _emit_noop(is_antigravity)
        return 0

    if is_session_start:
        if evaluated.get("status") in {"completed", "superseded"}:
            _emit_noop(is_antigravity)
            return 0
        rem_min = round(float(cast(float, evaluated.get("remaining_seconds") or 0.0)) / 60.0, 1)
        tgt = evaluated.get("target_minutes")
        role = str(ctx.get("role") or "worker")
        unit_lbl = ctx.get("unit") or ctx.get("review_id") or ctx.get("budget_id")
        if role in _REVIEW_ROLES:
            startup_msg = (
                f"Reviewer time budget active for {unit_lbl} (role: {role}): advisory target "
                f"{tgt}m (~{rem_min:g}m remaining). Prioritize blocking defects on acceptance "
                "criteria and report exact reviewed vs unreviewed coverage."
            )
        else:
            startup_msg = (
                f"Worker time budget active for {unit_lbl}: advisory target {tgt}m "
                f"(~{rem_min:g}m remaining; phase: {evaluated.get('phase') or 'setup'}). "
                "Reminders fire at 80%, 95%, target (ETA request), and every 5 active minutes "
                "overdue; continue productive mandatory work and never waive required checks."
            )
        _emit_context(is_antigravity, "SessionStart", startup_msg)
        return 0

    if evaluated.get("reminder_due") is True and isinstance(evaluated.get("reminder_message"), str):
        _emit_context(is_antigravity, event_name, str(evaluated["reminder_message"]))
        return 0

    _emit_noop(is_antigravity)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
