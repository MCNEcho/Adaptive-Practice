#!/usr/bin/env python3
"""
Adaptive Practice - a desktop practice-test app.

Import question files (JSON) into profiles. Each profile keeps its own progress:
questions retire after 3 correct answers in a row, a miss resets the streak, and
each round serves the lowest-streak questions first. Retired questions come back
for spaced review, timed practice exams are scored by competency, and questions
can be answered as multiple choice, think-first, or self-graded recall.

Runs on Windows, macOS, and Linux with Python 3.7+ (standard library only).
Progress is saved automatically after every answer.
"""

import datetime
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

try:
    import tkinter as tk
    import tkinter.font as tkfont
    from tkinter import filedialog, messagebox, simpledialog, ttk
except ImportError:  # pragma: no cover - depends on how Python was installed
    sys.stderr.write(
        "This app needs Tkinter, which this Python installation doesn't include.\n"
        "Windows/Mac: install Python from https://www.python.org/downloads/ (Tkinter is included).\n"
        "Ubuntu/Debian Linux: sudo apt install python3-tk\n")
    sys.exit(1)

APP_NAME = "Adaptive Practice"
APP_VERSION = "1.2"
RETIRE_AT = 3                      # correct answers in a row to retire a question
ROUND_SIZE = 10                    # default questions per round (changeable in Settings)
ROUND_SIZES = (5, 10, 15, 20, 25)
STATE_VERSION = 1
DATA_VERSION = 1
MAX_OPTIONS = 6
LETTERS = "ABCDEF"
ZOOM_LEVELS = (0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0)
HISTORY_LIMIT = 1000               # rounds of history kept per profile
MAX_QUESTION_SECONDS = 300         # a long pause on one question counts as at most 5 minutes
AUTO_ADVANCE_MS = 1400
STATUS_NEW, STATUS_MISSED, STATUS_RETIRED = "New", "Missed last time", "Retired"
ALL_TOPICS, ALL_STATUSES = "All topics", "All statuses"
STATUS_REVIEW_DUE = "Review due"
STATUS_FILTERS = (ALL_STATUSES, STATUS_NEW, STATUS_MISSED, "Streak 1", "Streak 2", STATUS_RETIRED, STATUS_REVIEW_DUE)

# Answer styles for practice and review rounds. Practice exams are always multiple choice.
ANSWER_STYLES = ("mc", "think", "recall", "mixed")
STYLE_LABELS = {"mc": "Multiple choice", "think": "Think first, then choose", "recall": "Self-graded recall",
                "mixed": "Mixed"}
STYLE_NOTES = {
    "mc": "Pick from the answer choices.",
    "think": "The choices stay hidden until you've thought of an answer. Then pick one; it's graded automatically.",
    "recall": "Answer in your head, reveal the answer, and mark whether you got it.",
    "mixed": "Each question is randomly multiple choice or self-graded recall.",
}

# Spaced review: days between checks of a retired question (1st check, 2nd check, ...).
REVIEW_SCHEDULES = {"Off": (), "Intensive": (1, 3, 7), "Standard": (3, 7, 14, 30), "Relaxed": (7, 14, 30, 60)}
REVIEW_MISS_OPTIONS = (("back", "Send it back into practice", "Its streak resets to 0, so you retire it again."),
                       ("restart", "Keep it retired", "Its review schedule starts over from the first check."))
REVIEW_AFTER_OPTIONS = (("repeat", "Keep checking it at the longest gap", ""),
                        ("stop", "Stop reviewing it", "It counts as mastered and won't come up for review again."))
REVIEW_SIZES = (5, 10, 15, 20, 25, 0)  # 0 = every question that's due

# Practice exams
EXAM_SCREENS = ("exam", "exam_review", "exam_paused")
EXAM_COUNTS = (10, 25, 50, 75, 100)
EXAM_MINUTES = (0, 15, 30, 45, 60, 90, 120, 180)  # 0 = no time limit
EXAM_TIMER_OPTIONS = (("countdown", "Show time remaining", ""), ("elapsed", "Show time used", ""),
                      ("hidden", "Hide the clock", "You still get the time warnings."))
EXAM_TIMEOUT_OPTIONS = (("submit", "Submit my exam automatically", ""),
                        ("continue", "Let me finish", "The overtime is noted on your results."))
EXAM_PAUSE_OPTIONS = (("allow", "Allow pausing", "The clock stops while the exam is paused or when you exit."),
                      ("strict", "Strict", "No pausing, and the clock keeps running if you exit or close the app."))
EXAM_MIX_OPTIONS = (("weighted", "Match the competency weights",
                     "Each competency gets its share of the questions, as set in the question file."),
                    ("random", "Random mix", "Questions come from every topic in proportion to its size."))
EXAM_WARNINGS = (600, 300, 60)     # seconds left when a warning appears
EXAM_HISTORY_LIMIT = 50
DEFAULT_EXAM = {"count": 50, "minutes": 60, "timer": "countdown", "timeout": "submit", "pause": "allow",
                "mix": "weighted", "include_retired": True, "target": 80, "send_back": False}


# =============================================================================
# Adaptive engine (same rules as the browser version)
# =============================================================================

def fresh_state(ids):
    return {
        "v": STATE_VERSION,
        "q": {i: {"s": 0, "r": False, "a": 0, "c": 0} for i in ids},  # streak, retired, attempts, correct
        "totals": {"a": 0, "c": 0},
        "rounds": 0,
        "round": None,
        "history": [],
        "review": {},   # retired id -> {"last": date retired or last passed check, "step": checks passed}
        "exam": None,   # practice exam in progress
        "exams": [],    # finished practice exams
    }

def _count(n):
    if isinstance(n, bool) or not isinstance(n, (int, float)):
        return 0
    if n != n or n in (float("inf"), float("-inf")) or n <= 0:
        return 0
    return int(n)


def _seconds(n):
    if isinstance(n, bool) or not isinstance(n, (int, float)) or n != n or n in (float("inf"), float("-inf")) or n <= 0:
        return 0.0
    return round(float(n), 1)


def normalize(raw, ids, today=None):
    """Rebuild a clean progress state from saved data, matched to the current question ids."""
    st = fresh_state(ids)
    if not isinstance(raw, dict) or raw.get("v") != STATE_VERSION:
        return st
    known = set(ids)
    saved_q = raw.get("q")
    if isinstance(saved_q, dict):
        for i in ids:
            e = saved_q.get(i)
            if not isinstance(e, dict):
                continue
            s = min(_count(e.get("s")), RETIRE_AT)
            retired = e.get("r") is True or s >= RETIRE_AT
            a = _count(e.get("a"))
            st["q"][i] = {"s": RETIRE_AT if retired else s, "r": retired, "a": a, "c": min(_count(e.get("c")), a)}
    t = raw.get("totals")
    if isinstance(t, dict):
        st["totals"]["a"] = _count(t.get("a"))
        st["totals"]["c"] = min(_count(t.get("c")), st["totals"]["a"])
    st["rounds"] = _count(raw.get("rounds"))
    # Review schedule for retired questions. Ones retired before spaced review existed start from today.
    saved_rv = raw.get("review") if isinstance(raw.get("review"), dict) else {}
    for i in ids:
        if st["q"][i]["r"]:
            rv = saved_rv.get(i)
            last = _iso_date(rv.get("last")) if isinstance(rv, dict) else None
            st["review"][i] = ({"last": last.isoformat(), "step": min(_count(rv.get("step")), 99)} if last
                               else {"last": today_str(today), "step": 0})
    rd = raw.get("round")
    if isinstance(rd, dict) and isinstance(rd.get("ids"), list):
        kind = "review" if rd.get("kind") == "review" else "practice"
        seen, rids = set(), []
        for i in rd["ids"]:
            if isinstance(i, str) and i in known and i not in seen:
                seen.add(i)
                rids.append(i)
        results = []
        saved = rd.get("results") if isinstance(rd.get("results"), list) else []
        for k, x in enumerate(saved):
            if k >= len(rids) or not isinstance(x, dict) or x.get("id") != rids[k]:
                break
            r = {"id": x["id"], "ok": x.get("ok") is True,
                 "picked": None if x.get("picked") is None else _count(x.get("picked")),
                 "retired": x.get("retired") is True, "prev": _count(x.get("prev"))}
            for flag in ("self", "unretired"):
                if x.get(flag) is True:
                    r[flag] = True
            results.append(r)
        # Unanswered questions that no longer belong in the round (or no longer exist) are dropped.
        rest = [i for i in rids[len(results):] if st["q"][i]["r"] == (kind == "review")]
        rids = rids[:len(results)] + rest
        if rest or results:
            focus = rd.get("focus") if isinstance(rd.get("focus"), str) else ""
            st["round"] = {"ids": rids, "results": results, "focus": focus, "secs": _seconds(rd.get("secs")),
                           "kind": kind}
    hist = raw.get("history")
    if isinstance(hist, list):
        for h in hist[-HISTORY_LIMIT:]:
            if not isinstance(h, dict):
                continue
            n = _count(h.get("n"))
            if not n:
                continue
            entry = {
                "t": h.get("t") if isinstance(h.get("t"), str) else "",
                "n": n, "ok": min(_count(h.get("ok")), n), "secs": _seconds(h.get("secs")),
                "focus": h.get("focus") if isinstance(h.get("focus"), str) else "",
            }
            if h.get("kind") == "review":
                entry["kind"] = "review"
            st["history"].append(entry)
    st["exam"] = _clean_exam(raw.get("exam"), known)
    st["exams"] = _clean_exam_history(raw.get("exams"))
    return st

def active_ids(state, ids):
    return [i for i in ids if not state["q"][i]["r"]]


def shuffled(seq, rng=None):
    rng = rng or random
    a = list(seq)
    for k in range(len(a) - 1, 0, -1):
        j = int(rng.random() * (k + 1))
        a[k], a[j] = a[j], a[k]
    return a


def pick_round(state, ids, rng=None, size=ROUND_SIZE):
    """Lowest streak first (random within a streak level), then shuffle the round's order."""
    rng = rng or random
    pool = shuffled(active_ids(state, ids), rng)
    buckets = [[] for _ in range(RETIRE_AT)]
    for i in pool:
        buckets[min(state["q"][i]["s"], RETIRE_AT - 1)].append(i)
    ordered = [i for b in buckets for i in b]
    return shuffled(ordered[:size], rng)


def record_answer(state, qid, correct, today=None):
    e = state["q"].get(qid)
    if e is None or e["r"]:
        s = e["s"] if e else 0
        return {"prev": s, "streak": s, "retired": False, "ignored": True}
    prev = e["s"]
    e["a"] += 1
    state["totals"]["a"] += 1
    if correct:
        e["c"] += 1
        state["totals"]["c"] += 1
        e["s"] = prev + 1
        if e["s"] >= RETIRE_AT:
            e["s"] = RETIRE_AT
            e["r"] = True
            state.setdefault("review", {})[qid] = {"last": today_str(today), "step": 0}
    else:
        e["s"] = 0  # a miss wipes the streak, however long it was
    return {"prev": prev, "streak": e["s"], "retired": bool(correct and e["r"]), "ignored": False}

def snapshot(state, qid):
    """What undo needs to put one question (and the totals) back exactly as they were."""
    rv = state.get("review", {}).get(qid)
    return {"entry": dict(state["q"][qid]), "totals": dict(state["totals"]), "review": dict(rv) if rv else None}

def restore_snapshot(state, qid, snap):
    state["q"][qid] = dict(snap["entry"])
    state["totals"] = dict(snap["totals"])
    reviews = state.setdefault("review", {})
    if snap.get("review"):
        reviews[qid] = dict(snap["review"])
    else:
        reviews.pop(qid, None)


def today_str(today=None):
    return (today or datetime.date.today()).isoformat()


def _iso_date(value):
    if isinstance(value, str) and len(value) >= 10:
        try:
            return datetime.date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _int(v, lo, hi):
    """v if it's a whole number from lo to hi, otherwise None."""
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else None


def _str_ids(v):
    return [i for i in v if isinstance(i, str)] if isinstance(v, list) else []


# ---------- spaced review ----------

def unretire(state, qid):
    e = state["q"][qid]
    e["s"], e["r"] = 0, False
    state.setdefault("review", {}).pop(qid, None)


def review_due_date(rv, schedule, after_last):
    """Date a retired question is next due for a check, or None (schedule off, or mastered)."""
    gaps = REVIEW_SCHEDULES.get(schedule) or ()
    last = _iso_date((rv or {}).get("last"))
    if not gaps or last is None:
        return None
    step = rv.get("step", 0)
    if step >= len(gaps):
        if after_last == "stop":
            return None
        step = len(gaps) - 1
    return last + datetime.timedelta(days=gaps[step])


def is_mastered(rv, schedule, after_last):
    gaps = REVIEW_SCHEDULES.get(schedule) or ()
    return bool(gaps) and after_last == "stop" and rv is not None and rv.get("step", 0) >= len(gaps)


def due_reviews(state, ids, schedule, after_last, today=None):
    """Retired questions due for a check, the longest-overdue first."""
    day = today or datetime.date.today()
    reviews = state.get("review", {})
    due = []
    for k, i in enumerate(ids):
        if state["q"][i]["r"]:
            d = review_due_date(reviews.get(i), schedule, after_last)
            if d is not None and d <= day:
                due.append((d, k, i))
    due.sort()
    return [i for _, _, i in due]


def next_review_date(state, ids, schedule, after_last, today=None):
    day = today or datetime.date.today()
    reviews = state.get("review", {})
    dates = [review_due_date(reviews.get(i), schedule, after_last) for i in ids if state["q"][i]["r"]]
    later = [d for d in dates if d is not None and d > day]
    return min(later) if later else None


def pick_review_round(state, ids, schedule, after_last, size, rng=None, today=None, everything=False):
    """Due questions (or, with everything=True, any retired question, least recently checked first)."""
    if everything:
        reviews = state.get("review", {})
        retired = sorted(((reviews.get(i) or {}).get("last") or "", k, i) for k, i in enumerate(ids) if state["q"][i]["r"])
        pool = [i for _, _, i in retired]
    else:
        pool = due_reviews(state, ids, schedule, after_last, today)
    return shuffled(pool if not size else pool[:size], rng)


def record_review(state, qid, correct, on_miss="back", today=None):
    """Score a check of a retired question."""
    e = state["q"].get(qid)
    if e is None or not e["r"]:
        s = e["s"] if e else 0
        return {"prev": s, "streak": s, "retired": False, "unretired": False, "step": 0, "ignored": True}
    reviews = state.setdefault("review", {})
    step = (reviews.get(qid) or {}).get("step", 0)
    e["a"] += 1
    state["totals"]["a"] += 1
    out = {"prev": e["s"], "retired": False, "unretired": False, "ignored": False}
    if correct:
        e["c"] += 1
        state["totals"]["c"] += 1
        reviews[qid] = {"last": today_str(today), "step": step + 1}
        out.update(streak=e["s"], step=step + 1)
    elif on_miss == "back":
        unretire(state, qid)
        out.update(streak=0, step=0, unretired=True)
    else:
        reviews[qid] = {"last": today_str(today), "step": 0}
        out.update(streak=e["s"], step=0)
    return out


# ---------- practice exams ----------

def clean_exam_opts(raw):
    o = dict(DEFAULT_EXAM)
    if not isinstance(raw, dict):
        return o
    for key, lo, hi in (("count", 0, 5000), ("minutes", 0, 600), ("target", 0, 100)):
        if _int(raw.get(key), lo, hi) is not None:
            o[key] = raw[key]
    for key, options in (("timer", EXAM_TIMER_OPTIONS), ("timeout", EXAM_TIMEOUT_OPTIONS),
                         ("pause", EXAM_PAUSE_OPTIONS), ("mix", EXAM_MIX_OPTIONS)):
        if raw.get(key) in [k for k, _, _ in options]:
            o[key] = raw[key]
    for key in ("include_retired", "send_back"):
        if isinstance(raw.get(key), bool):
            o[key] = raw[key]
    return o


def allocate(total, weights, caps):
    """Split total across keys in proportion to weights (largest remainder), never exceeding caps.
    Whatever a cap cuts off goes to the other keys."""
    keys = list(weights)
    alloc = {k: 0 for k in keys}
    left = total
    while left > 0:
        open_keys = [k for k in keys if weights[k] > 0 and alloc[k] < caps.get(k, 0)]
        if not open_keys:
            break
        wsum = float(sum(weights[k] for k in open_keys))
        shares = {k: left * weights[k] / wsum for k in open_keys}
        given = 0
        for k in open_keys:
            add = min(int(shares[k]), caps[k] - alloc[k])
            alloc[k] += add
            given += add
        left -= given
        order = sorted(open_keys, key=lambda k: (-(shares[k] - int(shares[k])), -weights[k], keys.index(k)))
        for k in order:
            if left <= 0:
                break
            if alloc[k] < caps[k]:
                alloc[k] += 1
                left -= 1
    return alloc


def exam_weights(bank):
    """Competency weights from the question file, if every competency used has one."""
    listed = {c["name"]: c.get("weight") for c in bank["meta"].get("competencies", [])}
    used = []
    for q in bank["questions"]:
        if q.get("competency", "") not in used:
            used.append(q.get("competency", ""))
    if not used or not all(isinstance(listed.get(c), (int, float)) and listed[c] > 0 for c in used):
        return None
    return {c: listed[c] for c in used}


def pick_exam(bank, state, count, mix="weighted", include_retired=True, rng=None):
    """Questions for a practice exam: weighted by competency when the file gives weights, spread across topics."""
    rng = rng or random
    pool = [q for q in bank["questions"] if include_retired or not state["q"][q["id"]]["r"]]
    n = len(pool) if not count else min(count, len(pool))
    topics, comps = {}, []
    for q in pool:
        c = q.get("competency", "")
        if c not in comps:
            comps.append(c)
        topics.setdefault((c, q["topic"]), []).append(q["id"])
    size = {k: len(v) for k, v in topics.items()}
    weights = exam_weights(bank) if mix == "weighted" else None
    if weights:
        comp_caps = {c: sum(v for k, v in size.items() if k[0] == c) for c in comps}
        comp_n = allocate(n, {c: weights.get(c, 0) for c in comps}, comp_caps)
        take = {}
        for c in comps:
            mine = {k: v for k, v in size.items() if k[0] == c}
            take.update(allocate(comp_n[c], mine, mine))
    else:
        take = allocate(n, size, size)
    chosen = []
    for k, ids in topics.items():
        chosen.extend(rng.sample(ids, take.get(k, 0)))
    return shuffled(chosen, rng)


def exam_elapsed(exam, now=None):
    e = exam.get("elapsed", 0.0)
    if exam.get("run_start") is not None:
        e += max(0.0, (time.time() if now is None else now) - exam["run_start"])
    return e


def exam_remaining(exam, now=None):
    return exam["limit"] - exam_elapsed(exam, now) if exam.get("limit") else None


def score_exam(exam, by_id):
    """Ids of the exam questions answered correctly."""
    return [i for i in exam["ids"] if i in by_id and exam["ans"].get(i) == by_id[i]["answer"]]


def _clean_exam(ex, known):
    if not isinstance(ex, dict):
        return None
    ids, seen = [], set()
    for i in _str_ids(ex.get("ids")):
        if i in known and i not in seen:
            seen.add(i)
            ids.append(i)
    if not ids:
        return None
    order = ex.get("order") if isinstance(ex.get("order"), dict) else {}
    ans = ex.get("ans") if isinstance(ex.get("ans"), dict) else {}
    flags = set(_str_ids(ex.get("flags")))
    warned = ex.get("warned") if isinstance(ex.get("warned"), list) else []
    opts = clean_exam_opts(ex.get("opts"))
    run = ex.get("run_start")
    run_ok = isinstance(run, (int, float)) and not isinstance(run, bool) and run == run and 0 < run < 1e11
    return {
        "ids": ids,
        "order": {i: list(order[i]) for i in ids if isinstance(order.get(i), list)
                  and all(_int(k, 0, MAX_OPTIONS - 1) is not None for k in order[i])},
        "ans": {i: ans[i] for i in ids if _int(ans.get(i), 0, MAX_OPTIONS - 1) is not None},
        "flags": [i for i in ids if i in flags],
        "pos": min(_count(ex.get("pos")), len(ids) - 1),
        "elapsed": _seconds(ex.get("elapsed")),
        # Only a strict exam's clock keeps running while you're away.
        "run_start": float(run) if run_ok and opts["pause"] == "strict" else None,
        "limit": _count(ex.get("limit")),
        "opts": opts,
        "warned": [w for w in EXAM_WARNINGS if w in warned],
        "overtime": ex.get("overtime") is True,
        "started": ex.get("started") if isinstance(ex.get("started"), str) else "",
    }


def _clean_exam_history(raw):
    out = []
    if not isinstance(raw, list):
        return out
    for x in raw[-EXAM_HISTORY_LIMIT:]:
        if not isinstance(x, dict):
            continue
        ids = _str_ids(x.get("ids"))
        if not ids:
            continue
        right = set(_str_ids(x.get("right")))
        flags = set(_str_ids(x.get("flags")))
        ans = x.get("ans") if isinstance(x.get("ans"), dict) else {}
        out.append({
            "t": x.get("t") if isinstance(x.get("t"), str) else "",
            "n": len(ids), "ok": sum(1 for i in ids if i in right),
            "secs": _seconds(x.get("secs")), "limit": _count(x.get("limit")),
            "target": min(_count(x.get("target")), 100),
            "ids": ids, "ans": {i: ans[i] for i in ids if _int(ans.get(i), 0, MAX_OPTIONS - 1) is not None},
            "right": [i for i in ids if i in right], "flags": [i for i in ids if i in flags],
            "timed_out": x.get("timed_out") is True, "overtime": x.get("overtime") is True,
            "sent_back": _count(x.get("sent_back")),
            "mix": x.get("mix") if x.get("mix") in ("weighted", "random") else "random",
        })
    return out


def fmt_day(d):
    return "{} {}".format(d.strftime("%b"), d.day)


def join_words(items):
    items = [str(x) for x in items]
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + ", and " + items[-1]


def format_minutes(minutes):
    if not minutes:
        return "No time limit"
    h, m = divmod(int(minutes), 60)
    parts = []
    if h:
        parts.append("{} hour{}".format(h, "" if h == 1 else "s"))
    if m:
        parts.append("{} minute{}".format(m, "" if m == 1 else "s"))
    return " ".join(parts)


def format_clock(secs):
    secs = int(max(secs, 0))
    h, rest = divmod(secs, 3600)
    m, s = divmod(rest, 60)
    return "{}:{:02d}:{:02d}".format(h, m, s) if h else "{}:{:02d}".format(m, s)

def level_counts(state, ids):
    c = {0: 0, 1: 0, 2: 0, "retired": 0}
    for i in ids:
        e = state["q"][i]
        if e["r"]:
            c["retired"] += 1
        else:
            c[min(e["s"], RETIRE_AT - 1)] += 1
    return c


def answer_totals(state, ids):
    a = sum(state["q"][i]["a"] for i in ids)
    c = sum(state["q"][i]["c"] for i in ids)
    return a, c


def question_status(entry):
    if entry["r"]:
        return STATUS_RETIRED
    if entry["s"] > 0:
        return "Streak {}".format(entry["s"])
    return STATUS_MISSED if entry["a"] else STATUS_NEW


def weakest_topics(bank, state, limit=3, min_attempts=3):
    """Topics with the lowest accuracy that still have questions in rotation."""
    stats, order = {}, []
    for q in bank["questions"]:
        t = q["topic"]
        if t not in stats:
            stats[t] = {"a": 0, "c": 0, "ids": [], "active": 0}
            order.append(t)
        e = state["q"][q["id"]]
        s = stats[t]
        s["a"] += e["a"]
        s["c"] += e["c"]
        s["ids"].append(q["id"])
        s["active"] += 0 if e["r"] else 1
    cands = [t for t in order if stats[t]["a"] >= min_attempts and stats[t]["active"] and stats[t]["c"] < stats[t]["a"]]
    cands.sort(key=lambda t: (stats[t]["c"] / stats[t]["a"], -stats[t]["a"]))
    return [{"topic": t, "accuracy": stats[t]["c"] / stats[t]["a"], "attempts": stats[t]["a"],
             "ids": stats[t]["ids"], "active": stats[t]["active"]} for t in cands[:limit]]


def study_streak(history, today=None):
    """Consecutive days (ending today or yesterday) with at least one finished round."""
    days = {h["t"][:10] for h in history if len(h.get("t", "")) >= 10}
    d = today or datetime.date.today()
    if d.isoformat() not in days:
        d -= datetime.timedelta(days=1)
    n = 0
    while d.isoformat() in days:
        n += 1
        d -= datetime.timedelta(days=1)
    return n


def format_duration(secs):
    secs = int(round(secs))
    if secs < 60:
        return "{}s".format(secs)
    if secs < 3600:
        return "{}m {:02d}s".format(secs // 60, secs % 60)
    return "{}h {:02d}m".format(secs // 3600, (secs % 3600) // 60)


def pct(c, a):
    return "{}%".format(round(100 * c / a)) if a else "–"


# =============================================================================
# Question files
# =============================================================================

class BankError(Exception):
    def __init__(self, problems):
        super().__init__("; ".join(problems))
        self.problems = problems


def _text(v):
    return v.strip() if isinstance(v, str) else None


def parse_bank(data, fallback_name="Practice questions"):
    """Validate a question set. Returns (bank, suggested_name, warnings) or raises BankError."""
    if isinstance(data, list):
        meta, raw_qs, top = {}, data, {}
    elif isinstance(data, dict):
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        raw_qs, top = data.get("questions"), data
    else:
        raise BankError(['The file must contain a JSON object with a "questions" list, or a list of questions.'])
    if not isinstance(raw_qs, list) or not raw_qs:
        raise BankError(['No questions found. The file needs a non-empty "questions" list.'])

    problems, warnings, questions = [], [], []
    seen_ids, seen_stems = {}, {}
    for n, q in enumerate(raw_qs, start=1):
        where = "Question {}".format(n)
        if not isinstance(q, dict):
            problems.append(where + ": must be an object with stem, options, and answer.")
            continue
        raw_id = q.get("id")
        if raw_id is None or (isinstance(raw_id, str) and not raw_id.strip()):
            qid = "Q{:03d}".format(n)
        elif isinstance(raw_id, bool) or not isinstance(raw_id, (str, int)):
            problems.append(where + ': "id" must be text or a whole number.')
            continue
        else:
            qid = str(raw_id).strip()
        where = "Question {} ({})".format(n, qid)
        if qid in seen_ids:
            problems.append("{}: id is also used by question {}; ids must be unique.".format(where, seen_ids[qid]))
        seen_ids[qid] = n

        stem = _text(q.get("stem", q.get("question")))
        if not stem:
            problems.append(where + ': missing the question text ("stem").')

        options = q.get("options", q.get("choices"))
        if not isinstance(options, list) or not (2 <= len(options) <= MAX_OPTIONS):
            problems.append(where + ': "options" must be a list of 2 to {} answer choices.'.format(MAX_OPTIONS))
            continue
        clean = [_text(o) for o in options]
        if any(not o for o in clean):
            problems.append(where + ": every option must be non-empty text.")
            continue
        lowered = [" ".join(o.lower().split()) for o in clean]
        if len(set(lowered)) != len(lowered):
            problems.append(where + ": two options are identical.")
            continue

        ans = q.get("answer", q.get("correct"))
        idx = None
        if isinstance(ans, bool) or ans is None:
            problems.append(where + ': missing "answer" (the 0-based index of the correct option, or its exact text).')
        elif isinstance(ans, int):
            if 0 <= ans < len(clean):
                idx = ans
            else:
                problems.append('{}: "answer" is {}, but valid indexes are 0-{} (0 = first option).'.format(where, ans, len(clean) - 1))
        elif isinstance(ans, str):
            matches = [k for k, o in enumerate(clean) if o == ans.strip()]
            if len(matches) == 1:
                idx = matches[0]
            else:
                problems.append(where + ': "answer" text doesn\'t exactly match one of the options.')
        else:
            problems.append(where + ': "answer" must be a number (0-based index) or the text of the correct option.')

        expl = q.get("explanation", "")
        if expl is None:
            expl = ""
        if not isinstance(expl, str):
            problems.append(where + ': "explanation" must be text.')
            expl = ""
        topic = _text(q.get("topic")) or "General"
        comp = _text(q.get("competency")) or ""

        if stem:
            key = " ".join(stem.lower().split())
            if key in seen_stems:
                warnings.append("{} has the same question text as question {}.".format(where, seen_stems[key]))
            seen_stems[key] = n
        if not expl.strip():
            warnings.append(where + " has no explanation.")
        if stem and idx is not None:
            questions.append({"id": qid, "competency": comp, "topic": topic, "stem": stem,
                              "options": clean, "answer": idx, "explanation": expl.strip()})

    if problems:
        raise BankError(problems)

    name = (_text(meta.get("name")) or _text(meta.get("title")) or _text(meta.get("course"))
            or _text(top.get("name")) or _text(top.get("title")) or fallback_name)
    clean_meta = {"name": name}
    comps = meta.get("competencies")
    if isinstance(comps, list):
        good = []
        for c in comps:
            if isinstance(c, dict) and _text(c.get("name")):
                w = c.get("weight")
                good.append({"name": _text(c["name"]),
                             "weight": w if isinstance(w, (int, float)) and not isinstance(w, bool) else None,
                             "topics": [t.strip() for t in c.get("topics", []) if isinstance(t, str) and t.strip()]
                             if isinstance(c.get("topics"), list) else []})
        if good:
            clean_meta["competencies"] = good
    return {"meta": clean_meta, "questions": questions}, name, warnings


def load_bank_file(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except UnicodeDecodeError:
        raise BankError(["The file isn't UTF-8 text. Save it as UTF-8 JSON and try again."])
    except json.JSONDecodeError as e:
        raise BankError(["The file isn't valid JSON (line {}, column {}: {}).".format(e.lineno, e.colno, e.msg)])
    except OSError as e:
        raise BankError(["Couldn't read the file: {}".format(e.strerror or e)])
    stem = os.path.splitext(os.path.basename(path))[0]
    fallback = " ".join(stem.replace("_", " ").replace("-", " ").split()) or "Practice questions"
    return parse_bank(data, fallback)


def topic_groups(bank):
    """[(competency or '', weight or None, [(topic, [ids])])] in a stable, sensible order."""
    order = []
    meta_comps = {c["name"]: c for c in bank["meta"].get("competencies", [])}
    for c in bank["meta"].get("competencies", []):
        order.append(c["name"])
    groups = {}
    for q in bank["questions"]:
        comp = q.get("competency", "")
        if comp not in groups:
            groups[comp] = {}
            if comp not in order:
                order.append(comp)
        groups[comp].setdefault(q["topic"], []).append(q["id"])
    out = []
    for comp in order:
        if comp not in groups:
            continue
        topics = groups[comp]
        listed = meta_comps.get(comp, {}).get("topics", [])
        names = [t for t in listed if t in topics] + [t for t in topics if t not in listed]
        out.append((comp, meta_comps.get(comp, {}).get("weight"), [(t, topics[t]) for t in names]))
    return out


# =============================================================================
# Themes and settings
# =============================================================================

# Every text/background pair in each theme meets WCAG AA contrast (4.5:1); focus rings and fills meet 3:1.
THEMES = {
    "Light": {
        "bg": "#f5f4ef", "surface": "#ffffff", "surface2": "#eeece4", "text": "#1c1e22", "muted": "#565b64",
        "border": "#d6d2c6", "accent": "#2b5a87", "accent_hover": "#234b71", "accent_ink": "#ffffff",
        "accent_soft": "#e2ebf4", "ok": "#1d6f46", "ok_soft": "#e1f2e8", "ok_ink": "#ffffff",
        "bad": "#a8261e", "bad_soft": "#fae5e2", "bad_ink": "#ffffff", "bad_hover": "#8c1f18", "focus": "#c26a00",
        "lv0": "#ffffff", "lv0_line": "#b3ad9f", "lv1": "#f3d77c", "lv1_ink": "#3f2f00", "lv2": "#86b3de",
        "lv2_ink": "#0c2a47", "lv3": "#2a7f50", "lv3_ink": "#ffffff", "disabled": "#c9d0d7", "disabled_ink": "#3f464e",
    },
    "Dark": {
        "bg": "#16181b", "surface": "#202327", "surface2": "#2b2f34", "text": "#ecebe6", "muted": "#a9aeb5",
        "border": "#40464d", "accent": "#8ab8e6", "accent_hover": "#a6cbf0", "accent_ink": "#0b1826",
        "accent_soft": "#23374d", "ok": "#6fd39c", "ok_soft": "#183527", "ok_ink": "#06170d",
        "bad": "#f39087", "bad_soft": "#3d201c", "bad_ink": "#210806", "bad_hover": "#f6aaa2", "focus": "#ffb347",
        "lv0": "#202327", "lv0_line": "#5f666e", "lv1": "#d4ae45", "lv1_ink": "#1a1400", "lv2": "#6b9bcb",
        "lv2_ink": "#06121f", "lv3": "#46ad73", "lv3_ink": "#06170d", "disabled": "#3a4148", "disabled_ink": "#c3c9cf",
    },
    "Sepia": {
        "bg": "#f2e8d5", "surface": "#fbf5e8", "surface2": "#eadcc0", "text": "#3a2e21", "muted": "#64533f",
        "border": "#d5c3a0", "accent": "#8a4f1d", "accent_hover": "#713f15", "accent_ink": "#ffffff",
        "accent_soft": "#f1e0c4", "ok": "#3a6629", "ok_soft": "#e2ead0", "ok_ink": "#ffffff",
        "bad": "#9c2c1f", "bad_soft": "#f3dbd0", "bad_ink": "#ffffff", "bad_hover": "#82241a", "focus": "#1f6f8b",
        "lv0": "#fbf5e8", "lv0_line": "#bca77e", "lv1": "#ecc96a", "lv1_ink": "#3a2a00", "lv2": "#a9c1cf",
        "lv2_ink": "#13293a", "lv3": "#4a7636", "lv3_ink": "#ffffff", "disabled": "#d8ccb4", "disabled_ink": "#4a3e31",
    },
    "Ocean": {
        "bg": "#edf3f6", "surface": "#ffffff", "surface2": "#dfeaf0", "text": "#10212b", "muted": "#475c69",
        "border": "#c2d4dd", "accent": "#0e6a88", "accent_hover": "#0a5570", "accent_ink": "#ffffff",
        "accent_soft": "#d8ecf3", "ok": "#13704d", "ok_soft": "#ddf1e8", "ok_ink": "#ffffff",
        "bad": "#b0283a", "bad_soft": "#f8e1e4", "bad_ink": "#ffffff", "bad_hover": "#921f30", "focus": "#c25e00",
        "lv0": "#ffffff", "lv0_line": "#a9bfca", "lv1": "#f6d66b", "lv1_ink": "#3b2d00", "lv2": "#7fc4dd",
        "lv2_ink": "#06283a", "lv3": "#16805a", "lv3_ink": "#ffffff", "disabled": "#c3d0d7", "disabled_ink": "#33434c",
    },
    "High contrast": {
        "bg": "#000000", "surface": "#000000", "surface2": "#1c1c1c", "text": "#ffffff", "muted": "#e6e6e6",
        "border": "#ffffff", "accent": "#ffd60a", "accent_hover": "#ffe45c", "accent_ink": "#000000",
        "accent_soft": "#2e2a00", "ok": "#3cf08a", "ok_soft": "#002a14", "ok_ink": "#000000",
        "bad": "#ff6b6b", "bad_soft": "#3a0000", "bad_ink": "#000000", "bad_hover": "#ff9090", "focus": "#00e5ff",
        "lv0": "#000000", "lv0_line": "#ffffff", "lv1": "#ffd60a", "lv1_ink": "#000000", "lv2": "#4fc3ff",
        "lv2_ink": "#000000", "lv3": "#3cf08a", "lv3_ink": "#000000", "disabled": "#4d4d4d", "disabled_ink": "#ffffff",
    },
    "Colorblind-friendly": {
        "bg": "#f6f6f4", "surface": "#ffffff", "surface2": "#ececea", "text": "#1b1d21", "muted": "#545a63",
        "border": "#d2d3d0", "accent": "#3d4f63", "accent_hover": "#2f3e4f", "accent_ink": "#ffffff",
        "accent_soft": "#e4e9ef", "ok": "#0067b0", "ok_soft": "#e0eef8", "ok_ink": "#ffffff",
        "bad": "#a94a00", "bad_soft": "#fbe8da", "bad_ink": "#ffffff", "bad_hover": "#8a3c00", "focus": "#a2457e",
        "lv0": "#ffffff", "lv0_line": "#b2b3ae", "lv1": "#f0e442", "lv1_ink": "#333000", "lv2": "#56b4e9",
        "lv2_ink": "#07263b", "lv3": "#0072b2", "lv3_ink": "#ffffff", "disabled": "#c8ced4", "disabled_ink": "#3d434a",
    },
}
THEME_NOTES = {
    "Colorblind-friendly": "Blue for correct, orange for wrong",
    "High contrast": "Maximum contrast, black background",
}
C = dict(THEMES["Light"])  # the active palette; updated in place when the theme changes

DEFAULT_SETTINGS = {"theme": "Light", "zoom": 1.0, "round_size": ROUND_SIZE, "auto_advance": False,
                    "geometry": "", "zoomed": False, "answer_style": "mc", "review_schedule": "Standard",
                    "review_miss": "back", "review_after": "repeat", "review_size": 10, "exam": dict(DEFAULT_EXAM)}
_GEOMETRY = re.compile(r"^(\d{2,5})x(\d{2,5})(?:([+-]-?\d{1,5})([+-]-?\d{1,5}))?$")


def clean_settings(raw):
    s = dict(DEFAULT_SETTINGS)
    s["exam"] = dict(DEFAULT_EXAM)
    if not isinstance(raw, dict):
        return s
    if raw.get("theme") in list(THEMES):
        s["theme"] = raw["theme"]
    z = raw.get("zoom")
    if isinstance(z, (int, float)) and not isinstance(z, bool) and z == z:
        s["zoom"] = min(ZOOM_LEVELS, key=lambda lv: abs(lv - z))
    rs = raw.get("round_size")
    if isinstance(rs, int) and not isinstance(rs, bool) and rs in ROUND_SIZES:
        s["round_size"] = rs
    for key in ("auto_advance", "zoomed"):
        if isinstance(raw.get(key), bool):
            s[key] = raw[key]
    g = raw.get("geometry")
    if isinstance(g, str) and _GEOMETRY.match(g):
        s["geometry"] = g
    if raw.get("answer_style") in ANSWER_STYLES:
        s["answer_style"] = raw["answer_style"]
    if raw.get("review_schedule") in list(REVIEW_SCHEDULES):
        s["review_schedule"] = raw["review_schedule"]
    if raw.get("review_miss") in [k for k, _, _ in REVIEW_MISS_OPTIONS]:
        s["review_miss"] = raw["review_miss"]
    if raw.get("review_after") in [k for k, _, _ in REVIEW_AFTER_OPTIONS]:
        s["review_after"] = raw["review_after"]
    if _int(raw.get("review_size"), 0, 25) in REVIEW_SIZES:
        s["review_size"] = raw["review_size"]
    s["exam"] = clean_exam_opts(raw.get("exam"))
    return s

# =============================================================================
# Storage
# =============================================================================

def default_data_dir():
    override = os.environ.get("ADAPTIVE_PRACTICE_DATA")
    if override:
        return override
    home = os.path.expanduser("~")
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
    elif sys.platform == "darwin":
        base = os.path.join(home, "Library", "Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    return os.path.join(base, "AdaptivePractice")


def now_iso():
    return datetime.datetime.now().replace(microsecond=0).isoformat()


class Store:
    """Profiles live in one JSON file, written atomically with a backup copy. Settings are separate."""

    def __init__(self, folder):
        self.folder = folder
        self.path = os.path.join(folder, "profiles.json")
        self.backup = self.path + ".bak"
        self.settings_path = os.path.join(folder, "settings.json")
        self.persistent = True
        self.notice = None

    @staticmethod
    def serialize(profiles):
        return json.dumps({"version": DATA_VERSION, "app": APP_NAME, "profiles": profiles}, ensure_ascii=False, indent=1)

    def read_file(self, path):
        """Read a profiles file (the live one or a backup). Raises OSError/ValueError if it isn't one."""
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("profiles"), list):
            raise ValueError("unexpected format")
        profiles = []
        for p in data["profiles"]:
            try:
                bank, _, _ = parse_bank(p["bank"], p.get("name") or "Practice questions")
            except (BankError, KeyError, TypeError, AttributeError):
                continue
            ids = [q["id"] for q in bank["questions"]]
            profiles.append({
                "id": str(p.get("id") or uuid.uuid4().hex[:12]),
                "name": _text(p.get("name")) or bank["meta"]["name"],
                "source": _text(p.get("source")) or "",
                "imported": _text(p.get("imported")) or now_iso(),
                "last_opened": _text(p.get("last_opened")) or "",
                "bank": bank,
                "progress": normalize(p.get("progress"), ids),
            })
        return profiles

    def load(self):
        if not os.path.exists(self.path) and not os.path.exists(self.backup):
            return []
        try:
            return self.read_file(self.path)
        except (OSError, ValueError):
            pass
        # Main file missing or damaged: keep it for inspection, fall back to the backup.
        kept = None
        if os.path.exists(self.path):
            stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            kept = os.path.join(self.folder, "profiles.damaged-{}.json".format(stamp))
            try:
                os.replace(self.path, kept)
            except OSError:
                kept = self.path
        try:
            profiles = self.read_file(self.backup)
            self.notice = "Your saved data was damaged, so the most recent backup was restored."
            return profiles
        except (OSError, ValueError):
            self.notice = "Your saved data couldn't be read, so you're starting fresh."
            if kept:
                self.notice += " The old file was kept as {} in {}.".format(os.path.basename(kept), self.folder)
            return []

    def _atomic_write(self, path, text, keep_backup=False):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".write-", suffix=".tmp", dir=os.path.dirname(path) or ".")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            if keep_backup and os.path.exists(path):
                shutil.copy2(path, path + ".bak")
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def save(self, profiles):
        try:
            self._atomic_write(self.path, self.serialize(profiles), keep_backup=True)
            if not self.persistent:
                self.persistent = True
                self.notice = None
            return True
        except OSError as e:
            self.persistent = False
            self.notice = "Progress can't be saved to {} ({}). It will last until you close the app.".format(
                self.folder, e.strerror or e)
            return False

    def export(self, profiles, path):
        self._atomic_write(path, self.serialize(profiles))

    def keep_copy(self, label):
        """Copy the live profiles file aside (used before a restore). Returns the copy's path or None."""
        if not os.path.exists(self.path):
            return None
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = os.path.join(self.folder, "profiles.{}-{}.json".format(label, stamp))
        shutil.copy2(self.path, dest)
        return dest

    def load_settings(self):
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                return clean_settings(json.load(f))
        except (OSError, ValueError):
            return clean_settings(None)

    def save_settings(self, settings):
        try:
            self._atomic_write(self.settings_path, json.dumps(clean_settings(settings), indent=1))
            return True
        except OSError:
            return False


# =============================================================================
# UI building blocks
# =============================================================================

class ScrollFrame(tk.Frame):
    """Vertically scrolling area whose content is centered with a maximum width."""

    def __init__(self, master, max_width=880, pad=(24, 20)):
        super().__init__(master, bg=C["bg"])
        self.max_width = max_width
        self.canvas = tk.Canvas(self, bg=C["bg"], highlightthickness=0, bd=0, yscrollincrement=24)
        self.vsb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.vsb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=C["bg"], padx=pad[0], pady=pad[1])
        self.win = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", self._sync)
        self.canvas.bind("<Configure>", self._resize)

    def _resize(self, event):
        w = min(event.width, self.max_width)
        self.canvas.coords(self.win, max((event.width - w) // 2, 0), 0)
        self.canvas.itemconfigure(self.win, width=w)
        self._sync()

    def _sync(self, _event=None):
        h = max(self.inner.winfo_reqheight(), self.canvas.winfo_height())
        self.canvas.configure(scrollregion=(0, 0, self.canvas.winfo_width(), h))

    def scroll(self, units):
        if self.inner.winfo_reqheight() > self.canvas.winfo_height():
            self.canvas.yview_scroll(units, "units")

    def top(self):
        self.canvas.yview_moveto(0)

    def contains(self, widget):
        w = widget
        while w is not None:
            if w is self.inner:
                return True
            w = getattr(w, "master", None)
        return False

    def ensure_visible(self, widget):
        try:
            if not widget.winfo_exists() or not widget.winfo_ismapped() or self.canvas.winfo_height() <= 1:
                return
            total = max(self.inner.winfo_reqheight(), 1)
            y = widget.winfo_rooty() - self.inner.winfo_rooty()
            h = widget.winfo_height()
            top = self.canvas.canvasy(0)
            ch = self.canvas.winfo_height()
            if y < top:
                self.canvas.yview_moveto(max(y - 12, 0) / total)
            elif y + h > top + ch:
                self.canvas.yview_moveto(min(y + h + 12 - ch, total) / total)
        except tk.TclError:
            pass


class OptionCard(tk.Frame):
    """A clickable, keyboard-focusable answer choice that wraps long text."""

    def __init__(self, master, app, letter, text, on_pick):
        px = app.px
        super().__init__(master, bg=C["surface"], highlightthickness=2, highlightbackground=C["border"],
                         highlightcolor=C["focus"], takefocus=1, cursor="hand2")
        self.app, self.on_pick, self.enabled = app, on_pick, True
        self.selected = False
        self.badge = tk.Label(self, text=letter, width=2, bg=C["surface2"], fg=C["text"], font=app.f_bold, pady=px(3))
        self.badge.grid(row=0, column=0, rowspan=2, sticky="nw", padx=(px(12), px(12)), pady=px(12))
        self.label = tk.Label(self, text=text, bg=C["surface"], fg=C["text"], font=app.f_body,
                              justify="left", anchor="w", wraplength=px(520))
        self.label.grid(row=0, column=1, sticky="ew", padx=(0, px(14)), pady=(px(14), px(12)))
        self.tag = tk.Label(self, text="", bg=C["surface"], font=app.f_small_bold, anchor="w")
        self.columnconfigure(1, weight=1)
        for w in (self, self.badge, self.label, self.tag):
            w.bind("<Button-1>", self._click)
            w.bind("<Enter>", self._hover_on)
            w.bind("<Leave>", self._hover_off)
        for key in ("<Return>", "<KP_Enter>", "<space>"):
            self.bind(key, self._click)
        gutter = px(96)
        self.bind("<Configure>", lambda e: self.label.configure(wraplength=max(e.width - gutter, 140)))

    def _paint(self, bg):
        for w in (self, self.label, self.tag):
            w.configure(bg=bg)

    def _rest_paint(self):
        if self.selected:
            self._paint(C["accent_soft"])
            self.configure(highlightbackground=C["accent"])
            self.badge.configure(bg=C["accent"], fg=C["accent_ink"])
        else:
            self._paint(C["surface"])
            self.configure(highlightbackground=C["border"])
            self.badge.configure(bg=C["surface2"], fg=C["text"])

    def set_selected(self, on):
        """Exam mode: show this choice as the current answer (it stays clickable)."""
        px = self.app.px
        self.selected = bool(on)
        self._rest_paint()
        if self.selected:
            self.tag.configure(text="✓ Your answer", fg=C["text"])
            self.tag.grid(row=1, column=1, sticky="w", padx=(0, px(14)), pady=(0, px(12)))
            self.label.grid_configure(pady=(px(14), px(2)))
        else:
            self.tag.grid_remove()
            self.label.grid_configure(pady=(px(14), px(12)))
    def _hover_on(self, _e=None):
        if self.enabled:
            self._paint(C["accent_soft"])
            self.configure(highlightbackground=C["accent"])

    def _hover_off(self, _e=None):
        if not self.enabled:
            return
        x, y = self.winfo_pointerxy()
        w = self.winfo_containing(x, y)
        if w in (self, self.badge, self.label, self.tag):
            return
        self._rest_paint()
    def _click(self, _e=None):
        if self.enabled:
            self.on_pick()
        return "break"

    def mark(self, kind, tag_text=""):
        px = self.app.px
        self.enabled = False
        self.configure(cursor="", takefocus=0)
        if kind == "correct":
            self._paint(C["ok_soft"])
            self.configure(highlightbackground=C["ok"])
            self.badge.configure(bg=C["ok"], fg=C["ok_ink"])
            self.tag.configure(text=tag_text, fg=C["ok"])
        elif kind == "wrong":
            self._paint(C["bad_soft"])
            self.configure(highlightbackground=C["bad"])
            self.badge.configure(bg=C["bad"], fg=C["bad_ink"])
            self.tag.configure(text=tag_text, fg=C["bad"])
        else:
            self._paint(C["surface"])
            self.configure(highlightbackground=C["border"])
            self.label.configure(fg=C["muted"])
            self.badge.configure(fg=C["muted"])
        if tag_text:
            self.tag.grid(row=1, column=1, sticky="w", padx=(0, px(14)), pady=(0, px(12)))
            self.label.grid_configure(pady=(px(14), px(2)))


class WrapLabel(tk.Label):
    """Label that re-wraps its text to the width it's given."""

    def __init__(self, master, **kw):
        kw.setdefault("justify", "left")
        kw.setdefault("anchor", "w")
        super().__init__(master, **kw)
        self.bind("<Configure>", lambda e: self.configure(wraplength=max(e.width - 4, 30)))


# =============================================================================
# App
# =============================================================================

class App:
    BASE_FONT_SIZES = {"body": 11, "bold": 11, "small": 9, "small_bold": 9, "h1": 19, "h2": 13,
                       "stem": 14, "stat": 20, "big": 32}

    def __init__(self, root, data_dir=None):
        self.root = root
        self.store = Store(data_dir or default_data_dir())
        self.settings = self.store.load_settings()
        self.profiles = self.store.load()
        self.profile = None
        self.state = None
        self.current = None
        self.screen = None
        self.scroll = None
        self.last_round = None
        self.browser = None
        self.settings_win = None
        self._toast = None
        self._toast_job = None
        self._auto_job = None
        self._exam_job = None
        self._exam_saved_at = 0.0
        self.exam_record = None
        self.exam_setup_state = None
        self.exam_vars = {}
        self.exam_filter = "missed"
        self.rng = random.Random()
        self.zoom = self.settings["zoom"]
        C.clear()
        C.update(THEMES[self.settings["theme"]])

        root.title(APP_NAME)
        root.configure(bg=C["bg"])
        root.minsize(560, 520)
        self._restore_geometry()
        self.theme_var = tk.StringVar(root, value=self.settings["theme"])
        self.style_var = tk.StringVar(root, value=self.settings["answer_style"])
        self._fonts()
        self._styles()
        self._menu()

        self.body = tk.Frame(root, bg=C["bg"])
        self.body.pack(fill="both", expand=True)

        root.bind_all("<MouseWheel>", self._wheel)
        root.bind_all("<Button-4>", self._wheel)
        root.bind_all("<Button-5>", self._wheel)
        root.bind_all("<FocusIn>", self._focus_in)
        self._tab_nav = False
        # Hook Tk's own Tab traversal (a virtual event in newer Tk, the physical key in older Tk),
        # appending to the existing binding so traversal itself is never replaced.
        for seq in ("<<NextWindow>>", "<<PrevWindow>>", "<Tab>", "<ISO_Left_Tab>", "<Shift-Tab>"):
            if root.bind_class("all", seq):
                root.bind_all(seq, self._mark_tab, add="+")
        root.bind("<Key>", self._key)
        root.bind("<Return>", self._enter)
        root.bind("<KP_Enter>", self._enter)
        root.bind("<Escape>", self._escape)
        root.protocol("WM_DELETE_WINDOW", self.quit)
        self.show_profiles()
        if self.store.notice:
            root.after(200, lambda: messagebox.showwarning(APP_NAME, self.store.notice, parent=root))

    # ---------- setup ----------
    def px(self, n):
        return int(round(n * self.zoom))

    def _restore_geometry(self):
        g = self.settings.get("geometry") or ""
        m = _GEOMETRY.match(g)
        if not m:
            self.root.geometry("920x780")
            return
        w, h = int(m.group(1)), int(m.group(2))
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        w, h = max(560, min(w, sw)), max(520, min(h, sh))
        geo = "{}x{}".format(w, h)
        if m.group(3) is not None:
            x, y = int(m.group(3).replace("+-", "-").lstrip("+")), int(m.group(4).replace("+-", "-").lstrip("+"))
            if -w // 2 < x < sw - 80 and 0 <= y < sh - 80:  # don't reopen off-screen (e.g. an unplugged monitor)
                geo += "+{}+{}".format(x, y)
        self.root.geometry(geo)
        if self.settings.get("zoomed") and sys.platform.startswith("win"):
            try:
                self.root.state("zoomed")
            except tk.TclError:
                pass

    def _fonts(self):
        family = tkfont.nametofont("TkDefaultFont").actual("family")
        self.fonts = {k: tkfont.Font(self.root, family=family, size=v, weight="bold" if k in
                                     ("bold", "small_bold", "h1", "h2", "stem", "stat", "big") else "normal")
                      for k, v in self.BASE_FONT_SIZES.items()}
        for k, f in self.fonts.items():
            setattr(self, "f_" + k, f)
        self._apply_font_sizes()

    def _apply_font_sizes(self):
        platform_scale = 1.25 if sys.platform == "darwin" else 1.0
        for k, f in self.fonts.items():
            f.configure(size=max(7, int(round(self.BASE_FONT_SIZES[k] * platform_scale * self.zoom))))

    def _styles(self):
        px = self.px
        s = ttk.Style(self.root)
        try:
            s.theme_use("clam")
        except tk.TclError:
            pass
        s.configure(".", font=self.f_body, background=C["bg"], foreground=C["text"], troughcolor=C["surface2"],
                    selectbackground=C["accent_soft"], selectforeground=C["text"], insertcolor=C["text"])
        s.configure("TButton", padding=(px(14), px(8)), background=C["surface"], foreground=C["text"],
                    bordercolor=C["border"], lightcolor=C["surface"], darkcolor=C["surface"], focuscolor=C["focus"])
        s.map("TButton", background=[("disabled", C["disabled"]), ("active", C["surface2"])],
              foreground=[("disabled", C["disabled_ink"])])
        s.configure("Accent.TButton", font=self.f_bold, padding=(px(18), px(10)), background=C["accent"],
                    foreground=C["accent_ink"], bordercolor=C["accent"], lightcolor=C["accent"], darkcolor=C["accent"],
                    focuscolor=C["accent_ink"])
        s.map("Accent.TButton", background=[("disabled", C["disabled"]), ("active", C["accent_hover"])],
              foreground=[("disabled", C["disabled_ink"])], bordercolor=[("disabled", C["disabled"])])
        s.configure("Danger.TButton", foreground=C["bad"], bordercolor=C["bad"], background=C["bg"],
                    lightcolor=C["bg"], darkcolor=C["bg"])
        s.map("Danger.TButton", background=[("active", C["bad_soft"])])
        s.configure("Link.TButton", foreground=C["accent"], background=C["bg"], bordercolor=C["bg"],
                    lightcolor=C["bg"], darkcolor=C["bg"], padding=(px(4), px(4)))
        s.map("Link.TButton", background=[("active", C["surface2"])])
        s.configure("CardLink.TButton", foreground=C["accent"], background=C["surface"], bordercolor=C["surface"],
                    lightcolor=C["surface"], darkcolor=C["surface"], padding=(px(4), px(4)))
        s.map("CardLink.TButton", background=[("active", C["surface2"])], foreground=[("disabled", C["muted"])])
        s.configure("TMenubutton", padding=(px(12), px(8)), background=C["surface"], foreground=C["text"],
                    bordercolor=C["border"], lightcolor=C["surface"], darkcolor=C["surface"], arrowcolor=C["text"])
        s.map("TMenubutton", background=[("active", C["surface2"])])
        for name, color in (("Retired", C["lv3"]), ("Round", C["accent"])):
            s.configure(name + ".Horizontal.TProgressbar", troughcolor=C["surface2"], background=color,
                        bordercolor=C["border"], lightcolor=color, darkcolor=color, thickness=px(14))
        s.configure("Treeview", background=C["surface"], fieldbackground=C["surface"], foreground=C["text"],
                    rowheight=int(self.f_body.metrics("linespace") * 1.9), bordercolor=C["border"],
                    lightcolor=C["surface"], darkcolor=C["surface"])
        s.configure("Treeview.Heading", font=self.f_small_bold, background=C["surface2"], foreground=C["muted"],
                    bordercolor=C["border"], lightcolor=C["surface2"], darkcolor=C["surface2"])
        s.map("Treeview.Heading", background=[("active", C["accent_soft"])])
        s.map("Treeview", background=[("selected", C["accent_soft"])], foreground=[("selected", C["text"])])
        s.configure("TScrollbar", background=C["surface2"], troughcolor=C["bg"], bordercolor=C["border"],
                    arrowcolor=C["muted"], lightcolor=C["surface2"], darkcolor=C["surface2"])
        s.map("TScrollbar", background=[("active", C["border"])])
        for w in ("TCheckbutton", "TRadiobutton"):
            s.configure(w, background=C["bg"], foreground=C["text"], indicatorbackground=C["surface"],
                        indicatorforeground=C["text"], upperbordercolor=C["muted"], lowerbordercolor=C["muted"],
                        focuscolor=C["focus"])
            s.map(w, background=[("active", C["surface2"])], indicatorbackground=[("selected", C["surface"])],
                  foreground=[("disabled", C["muted"])])
        s.configure("TEntry", fieldbackground=C["surface"], foreground=C["text"], bordercolor=C["border"],
                    lightcolor=C["surface"], darkcolor=C["surface"], insertcolor=C["text"], padding=px(4))
        s.map("TEntry", bordercolor=[("focus", C["focus"])])
        s.configure("TCombobox", fieldbackground=C["surface"], background=C["surface2"], foreground=C["text"],
                    arrowcolor=C["text"], bordercolor=C["border"], lightcolor=C["surface"], darkcolor=C["surface"],
                    padding=px(4))
        s.map("TCombobox", fieldbackground=[("readonly", C["surface"])], foreground=[("readonly", C["text"])],
              selectbackground=[("readonly", C["surface"])], selectforeground=[("readonly", C["text"])],
              bordercolor=[("focus", C["focus"])])
        for opt, val in (("background", C["surface"]), ("foreground", C["text"]),
                         ("selectBackground", C["accent_soft"]), ("selectForeground", C["text"])):
            self.root.option_add("*TCombobox*Listbox." + opt, val)
        for w in ("TRadiobutton", "TCheckbutton"):
            s.configure("Card." + w, background=C["surface"], foreground=C["text"], indicatorbackground=C["surface"],
                        indicatorforeground=C["text"], upperbordercolor=C["muted"], lowerbordercolor=C["muted"],
                        focuscolor=C["focus"])
            s.map("Card." + w, background=[("active", C["surface2"])], indicatorbackground=[("selected", C["surface"])],
                  foreground=[("disabled", C["muted"])])
        s.configure("TSpinbox", fieldbackground=C["surface"], background=C["surface2"], foreground=C["text"],
                    arrowcolor=C["text"], bordercolor=C["border"], lightcolor=C["surface"], darkcolor=C["surface"],
                    insertcolor=C["text"], padding=px(4))
        s.map("TSpinbox", bordercolor=[("focus", C["focus"])])
        s.configure("TNotebook", background=C["bg"], bordercolor=C["border"], lightcolor=C["bg"], darkcolor=C["bg"])
        s.configure("TNotebook.Tab", background=C["surface2"], foreground=C["text"], bordercolor=C["border"],
                    lightcolor=C["surface2"], darkcolor=C["surface2"], padding=(px(14), px(6)), focuscolor=C["focus"])
        s.map("TNotebook.Tab", background=[("selected", C["bg"]), ("active", C["accent_soft"])],
              lightcolor=[("selected", C["bg"])])
        for name, color, ink, hover in (("Good", C["ok"], C["ok_ink"], C["ok"]),
                                        ("Bad", C["bad"], C["bad_ink"], C["bad_hover"])):
            s.configure(name + ".TButton", font=self.f_bold, padding=(px(18), px(10)), background=color,
                        foreground=ink, bordercolor=color, lightcolor=color, darkcolor=color, focuscolor=ink)
            s.map(name + ".TButton", background=[("active", hover)], foreground=[("active", ink)])
        s.configure("Small.TMenubutton", font=self.f_small, padding=(px(8), px(3)))
        self.root.configure(bg=C["bg"])

    def _menu(self):
        mac = sys.platform == "darwin"
        mod = "Command" if mac else "Control"
        accel = "Cmd" if mac else "Ctrl"
        self.accel = accel
        bar = tk.Menu(self.root)
        filem = tk.Menu(bar, tearoff=0)
        filem.add_command(label="Import Question File…", accelerator=accel + "+O", command=self.import_dialog)
        filem.add_command(label="All Profiles", command=self.show_profiles)
        filem.add_separator()
        filem.add_command(label="Back Up All Data…", command=self.backup_data)
        filem.add_command(label="Restore From Backup…", command=self.restore_data)
        filem.add_command(label="Open Data Folder", command=self.open_data_folder)
        filem.add_separator()
        filem.add_command(label="Settings…", accelerator=accel + "+,", command=self.open_settings)
        filem.add_separator()
        filem.add_command(label="Quit", accelerator=accel + "+Q", command=self.quit)
        bar.add_cascade(label="File", menu=filem)

        viewm = tk.Menu(bar, tearoff=0)
        viewm.add_command(label="Zoom In", accelerator=accel + "++", command=lambda: self.zoom_step(1))
        viewm.add_command(label="Zoom Out", accelerator=accel + "+−", command=lambda: self.zoom_step(-1))
        viewm.add_command(label="Actual Size", accelerator=accel + "+0", command=lambda: self.set_zoom(1.0))
        viewm.add_separator()
        themem = tk.Menu(viewm, tearoff=0)
        for name in THEMES:
            themem.add_radiobutton(label=name, value=name, variable=self.theme_var,
                                   command=lambda n=name: self.set_theme(n))
        viewm.add_cascade(label="Color Theme", menu=themem)
        stylem = tk.Menu(viewm, tearoff=0)
        for key in ANSWER_STYLES:
            stylem.add_radiobutton(label=STYLE_LABELS[key], value=key, variable=self.style_var,
                                   command=lambda k=key: self.set_answer_style(k))
        viewm.add_cascade(label="Answer Style", menu=stylem)
        viewm.add_separator()
        viewm.add_command(label="Browse Questions", accelerator=accel + "+F", command=self.browse_shortcut)
        viewm.add_command(label="Undo Last Answer", accelerator=accel + "+Z", command=self.undo_answer)
        viewm.add_separator()
        viewm.add_command(label="Practice Exam…", command=self.exam_shortcut)
        viewm.add_command(label="Start Spaced Review", command=self.review_shortcut)
        bar.add_cascade(label="View", menu=viewm)

        helpm = tk.Menu(bar, tearoff=0)
        helpm.add_command(label="Keyboard Shortcuts", accelerator="F1", command=self.show_shortcuts)
        helpm.add_command(label="How Rounds Work", command=self.show_rules_help)
        helpm.add_command(label="Question File Format", command=self.show_format_help)
        helpm.add_separator()
        helpm.add_command(label="About", command=lambda: messagebox.showinfo(
            APP_NAME, "{} {}\nPractice tests that adapt to what you still need to learn.".format(APP_NAME, APP_VERSION),
            parent=self.root))
        bar.add_cascade(label="Help", menu=helpm)
        self.root.configure(menu=bar)

        def key(seq, fn):
            self.root.bind_all("<{}-{}>".format(mod, seq), lambda e: (fn(), "break")[1])
        key("o", self.import_dialog)
        key("q", self.quit)
        key("comma", self.open_settings)
        for seq in ("equal", "plus", "KP_Add"):
            key(seq, lambda: self.zoom_step(1))
        for seq in ("minus", "KP_Subtract"):
            key(seq, lambda: self.zoom_step(-1))
        key("0", lambda: self.set_zoom(1.0))
        key("KP_0", lambda: self.set_zoom(1.0))
        key("f", self.browse_shortcut)
        key("z", self.undo_answer)
        self.root.bind_all("<F1>", lambda e: self.show_shortcuts())

    # ---------- zoom, theme, settings ----------
    def set_zoom(self, level):
        level = min(ZOOM_LEVELS, key=lambda lv: abs(lv - level))
        if level == self.zoom:
            self.toast("Zoom {}%".format(round(level * 100)))
            return
        self.zoom = level
        self.settings["zoom"] = level
        self.store.save_settings(self.settings)
        self._apply_font_sizes()
        self._styles()
        self.refresh()
        self._rebuild_settings()
        self.toast("Zoom {}%".format(round(level * 100)))

    def zoom_step(self, direction):
        k = ZOOM_LEVELS.index(self.zoom) + direction
        self.set_zoom(ZOOM_LEVELS[max(0, min(len(ZOOM_LEVELS) - 1, k))])

    def set_theme(self, name):
        if name not in THEMES:
            return
        self.settings["theme"] = name
        self.theme_var.set(name)
        self.store.save_settings(self.settings)
        C.clear()
        C.update(THEMES[name])
        self._styles()
        self.body.configure(bg=C["bg"])
        self.refresh()
        self._rebuild_settings()

    def set_round_size(self, n):
        if n in ROUND_SIZES:
            self.settings["round_size"] = n
            self.store.save_settings(self.settings)
            if self.screen in ("dashboard", "summary"):
                self.refresh()

    def set_auto_advance(self, on):
        self.settings["auto_advance"] = bool(on)
        self.store.save_settings(self.settings)

    def refresh(self):
        """Rebuild the current screen in place (after a zoom or theme change), keeping your spot."""
        y = self.scroll.canvas.yview()[0] if self.scroll else 0.0
        scr = self.screen
        if scr == "profiles":
            self.show_profiles()
        elif scr == "dashboard":
            self.show_dashboard()
        elif scr == "quiz" and self.state and self.state.get("round"):
            self.render_question(reuse=True)
        elif scr == "summary" and self.last_round:
            self.show_summary(self.last_round)
        elif scr == "browser":
            self.show_browser(keep=True)
        elif scr == "exam":
            self.render_exam()
        elif scr == "exam_review":
            self.render_exam_review()
        elif scr == "exam_paused":
            self.render_exam_paused()
        elif scr == "exam_setup":
            if self.exam_vars:
                self.exam_setup_state = self._exam_opts_from_vars()
            self.show_exam_setup(keep=True)
        elif scr == "exam_results" and self.exam_record:
            self.show_exam_results(self.exam_record)
        if self.scroll and y:
            sf = self.scroll
            self.root.after(60, lambda: sf.winfo_exists() and sf.canvas.yview_moveto(y))
    def open_settings(self):
        if self.settings_win is not None and self.settings_win.winfo_exists():
            self.settings_win.lift()
            self.settings_win.focus_set()
            return
        win = tk.Toplevel(self.root)
        win.title("Settings")
        win.transient(self.root)
        win.resizable(False, False)
        self.settings_win = win
        win.protocol("WM_DELETE_WINDOW", self._close_settings)
        win.bind("<Escape>", lambda e: self._close_settings())
        self._build_settings()

    def _close_settings(self):
        if self.settings_win is not None and self.settings_win.winfo_exists():
            self.settings_win.destroy()
        self.settings_win = None

    def _rebuild_settings(self):
        if self.settings_win is not None and self.settings_win.winfo_exists():
            self._build_settings()

    def _build_settings(self):
        win, px = self.settings_win, self.px
        tab = 0
        old = getattr(self, "settings_nb", None)
        try:
            if old is not None and old.winfo_exists():
                tab = old.index("current")
        except tk.TclError:
            pass
        for w in win.winfo_children():
            w.destroy()
        win.configure(bg=C["bg"])
        outer = tk.Frame(win, bg=C["bg"], padx=px(16), pady=px(14))
        outer.pack(fill="both", expand=True)
        nb = ttk.Notebook(outer)
        nb.pack(fill="both", expand=True)
        self.settings_nb = nb
        pages = []
        for title in ("Appearance", "Practice", "Review"):
            f = tk.Frame(nb, bg=C["bg"], padx=px(20), pady=px(16))
            nb.add(f, text=title)
            pages.append(f)
        look, prac, rev = pages
        width = px(480)

        def section(page, title, first=False):
            self.label(page, title, font=self.f_h2).pack(anchor="w", pady=(0 if first else px(16), px(6)))

        def note(page, text, indent=0):
            self.label(page, text, font=self.f_small, fg=C["muted"], wraplength=width - indent, justify="left"
                       ).pack(anchor="w", padx=(indent, 0), pady=(px(1), 0))

        def radios(page, var, options, setter):
            for key, text, detail in options:
                ttk.Radiobutton(page, text=text, value=key, variable=var, command=lambda k=key: setter(k)
                                ).pack(anchor="w", pady=(px(4), 0))
                if detail:
                    note(page, detail, indent=px(26))

        # Appearance
        section(look, "Color theme", first=True)
        for name, pal in THEMES.items():
            row = tk.Frame(look, bg=C["bg"])
            row.pack(anchor="w", fill="x", pady=px(2))
            sw = tk.Canvas(row, width=px(92), height=px(20), bg=C["bg"], highlightthickness=0)
            for k, key in enumerate(("bg", "surface", "accent", "ok", "bad")):
                x = k * px(18)
                sw.create_rectangle(x + 1, 1, x + px(16), px(19), fill=pal[key], outline=C["border"])
            sw.pack(side="left", padx=(0, px(10)))
            ttk.Radiobutton(row, text=name, value=name, variable=self.theme_var,
                            command=lambda n=name: self.set_theme(n)).pack(side="left")
            if name in THEME_NOTES:
                self.label(row, " · " + THEME_NOTES[name], font=self.f_small, fg=C["muted"]).pack(side="left")
        section(look, "Text size")
        zr = tk.Frame(look, bg=C["bg"])
        zr.pack(anchor="w")
        ttk.Button(zr, text="−", width=3, command=lambda: self.zoom_step(-1)).pack(side="left")
        self.label(zr, "{}%".format(round(self.zoom * 100)), font=self.f_bold, width=6, anchor="center").pack(side="left")
        ttk.Button(zr, text="+", width=3, command=lambda: self.zoom_step(1)).pack(side="left")
        ttk.Button(zr, text="Reset", command=lambda: self.set_zoom(1.0)).pack(side="left", padx=(px(10), 0))
        note(look, "Shortcut: {0}++ / {0}+− / {0}+0, or Ctrl + mouse wheel.".format(self.accel))

        # Practice
        section(prac, "Rounds", first=True)
        rr = tk.Frame(prac, bg=C["bg"])
        rr.pack(anchor="w")
        self.label(rr, "Questions per round").pack(side="left", padx=(0, px(10)))
        size_var = tk.StringVar(win, value=str(self.settings["round_size"]))
        box = ttk.Combobox(rr, textvariable=size_var, values=[str(n) for n in ROUND_SIZES], state="readonly",
                           width=4, font=self.f_body)
        box.pack(side="left")
        box.bind("<<ComboboxSelected>>", lambda e: self.set_round_size(int(size_var.get())))
        auto_var = tk.BooleanVar(win, value=self.settings["auto_advance"])
        ttk.Checkbutton(prac, text="After a correct answer, go to the next question automatically",
                        variable=auto_var, command=lambda: self.set_auto_advance(auto_var.get())
                        ).pack(anchor="w", pady=(px(10), 0))
        note(prac, "Wrong answers always wait for you, so you can read the explanation.")
        section(prac, "Answer style")
        radios(prac, self.style_var, [(k, STYLE_LABELS[k], STYLE_NOTES[k]) for k in ANSWER_STYLES], self.set_answer_style)
        self.label(prac, "Applies to practice and review rounds. Practice exams always use multiple choice.",
                   font=self.f_small, fg=C["muted"], wraplength=width, justify="left").pack(anchor="w", pady=(px(10), 0))

        # Review
        section(rev, "Spaced review", first=True)
        note(rev, "Retired questions come back for quick checks so you don't forget them before exam day. "
                  "Regular rounds never include retired questions.")
        self.label(rev, "Schedule", font=self.f_bold).pack(anchor="w", pady=(px(12), 0))
        sched_var = tk.StringVar(win, value=self.settings["review_schedule"])
        radios(rev, sched_var, [(name, name if gaps else "Off", "Checks after {} days".format(join_words(gaps)) if gaps
                                 else "Retired questions don't come back on their own")
                                for name, gaps in REVIEW_SCHEDULES.items()],
               lambda k: self.set_review_option("review_schedule", k))
        self.label(rev, "When I miss a check", font=self.f_bold).pack(anchor="w", pady=(px(12), 0))
        miss_var = tk.StringVar(win, value=self.settings["review_miss"])
        radios(rev, miss_var, REVIEW_MISS_OPTIONS, lambda k: self.set_review_option("review_miss", k))
        self.label(rev, "After the last check", font=self.f_bold).pack(anchor="w", pady=(px(12), 0))
        after_var = tk.StringVar(win, value=self.settings["review_after"])
        radios(rev, after_var, REVIEW_AFTER_OPTIONS, lambda k: self.set_review_option("review_after", k))
        sr = tk.Frame(rev, bg=C["bg"])
        sr.pack(anchor="w", pady=(px(14), 0))
        self.label(sr, "Questions per review round").pack(side="left", padx=(0, px(10)))
        rs_var = tk.StringVar(win, value=str(self.settings["review_size"]) if self.settings["review_size"] else "All due")
        rbox = ttk.Combobox(sr, textvariable=rs_var, values=[str(n) if n else "All due" for n in REVIEW_SIZES],
                            state="readonly", width=8, font=self.f_body)
        rbox.pack(side="left")
        rbox.bind("<<ComboboxSelected>>", lambda e: self.set_review_option(
            "review_size", 0 if rs_var.get() == "All due" else int(rs_var.get())))
        self._settings_vars = (size_var, auto_var, sched_var, miss_var, after_var, rs_var)  # keep references alive

        ttk.Button(outer, text="Close", command=self._close_settings).pack(anchor="e", pady=(px(12), 0))
        nb.select(min(tab, 2))
    def toast(self, message, ms=1600):
        if self._toast is not None:
            try:
                self._toast.destroy()
            except tk.TclError:
                pass
        if self._toast_job:
            self.root.after_cancel(self._toast_job)
        lab = tk.Label(self.root, text=message, bg=C["text"], fg=C["bg"], font=self.f_bold,
                       padx=self.px(16), pady=self.px(8))
        lab.place(relx=0.5, rely=0.0, y=self.px(14), anchor="n")
        lab.lift()
        self._toast = lab

        def hide():
            self._toast_job = None
            if lab.winfo_exists():
                lab.destroy()
        self._toast_job = self.root.after(ms, hide)

    # ---------- generic helpers ----------
    def _new_screen(self, name, scroll=True):
        self._cancel_auto()
        if self.screen in EXAM_SCREENS and name not in EXAM_SCREENS:
            self._exam_leave()
        if name != "exam_setup":
            self.exam_vars = {}
        for w in self.body.winfo_children():
            w.destroy()
        self.screen = name
        self.current = None if name != "quiz" else self.current
        if scroll:
            self.scroll = ScrollFrame(self.body, max_width=self.px(880), pad=(self.px(24), self.px(20)))
            self.scroll.pack(fill="both", expand=True)
            return self.scroll.inner
        self.scroll = None
        frame = tk.Frame(self.body, bg=C["bg"], padx=self.px(24), pady=self.px(16))
        frame.pack(fill="both", expand=True)
        return frame
    def _focus_later(self, widget):
        def go():
            try:
                if widget.winfo_exists():
                    widget.focus_set()
            except tk.TclError:
                pass
        self.root.after_idle(go)

    def _wheel(self, event):
        ctrl = bool(event.state & 0x0004)
        if getattr(event, "num", None) == 4:
            units = -3
        elif getattr(event, "num", None) == 5:
            units = 3
        elif sys.platform == "darwin":
            units = -int(event.delta) or 0
        else:
            units = -3 * int(event.delta / 120) if abs(event.delta) >= 120 else (-1 if event.delta > 0 else 1)
        if ctrl:  # Ctrl + wheel zooms
            if units:
                self.zoom_step(1 if units < 0 else -1)
            return "break"
        # Lists and text boxes scroll themselves.
        if isinstance(event.widget, (ttk.Treeview, tk.Text, tk.Listbox)):
            return
        if self.scroll and units:
            self.scroll.scroll(units)

    def _mark_tab(self, _event=None):
        self._tab_nav = True

    def _focus_in(self, event):
        # Follow keyboard focus only when the user is tabbing, so screens open at the top.
        if not self._tab_nav:
            return
        self._tab_nav = False
        w = event.widget
        if self.scroll and isinstance(w, tk.Misc) and self.scroll.contains(w):
            sf = self.scroll
            self.root.after_idle(lambda: sf.ensure_visible(w))

    def card(self, parent, **pack):
        f = tk.Frame(parent, bg=C["surface"], highlightthickness=1, highlightbackground=C["border"],
                     highlightcolor=C["border"], padx=self.px(18), pady=self.px(16))
        pack.setdefault("fill", "x")
        pack.setdefault("pady", (self.px(14), 0))
        f.pack(**pack)
        return f

    def label(self, parent, text, font=None, fg=None, bg=None, wrap=False, **kw):
        cls = WrapLabel if wrap else tk.Label
        bg = bg or parent.cget("bg")
        lab = cls(parent, text=text, font=font or self.f_body, fg=fg or C["text"], bg=bg, **kw)
        if not wrap and "anchor" not in kw:
            lab.configure(anchor="w", justify="left")
        return lab

    def stat_tile(self, parent, value, caption, sub=None):
        t = tk.Frame(parent, bg=C["surface"], highlightthickness=1, highlightbackground=C["border"],
                     highlightcolor=C["border"], padx=self.px(14), pady=self.px(10))
        self.label(t, str(value), font=self.f_stat).pack(anchor="w")
        self.label(t, caption, font=self.f_small, fg=C["muted"], wrap=True).pack(fill="x")
        if sub:
            self.label(t, sub, font=self.f_small, fg=C["muted"], wrap=True).pack(fill="x")
        return t

    def notice(self, parent, text, kind="ok"):
        color, soft = (C["ok"], C["ok_soft"]) if kind == "ok" else (C["bad"], C["bad_soft"])
        n = tk.Frame(parent, bg=soft, highlightthickness=1, highlightbackground=color, highlightcolor=color,
                     padx=self.px(12), pady=self.px(10))
        n.pack(fill="x", pady=(self.px(12), 0))
        self.label(n, text, bg=soft, wrap=True).pack(fill="x")
        return n

    def progress_block(self, parent, retired, total):
        bar = ttk.Progressbar(parent, style="Retired.Horizontal.TProgressbar", maximum=max(total, 1), value=retired)
        bar.pack(fill="x", pady=(self.px(10), self.px(4)))
        p = round(100 * retired / total) if total else 0
        self.label(parent, "{} of {} questions retired ({}%)".format(retired, total, p),
                   font=self.f_small, fg=C["muted"]).pack(anchor="w")
        return bar

    def save(self):
        if self.profile is not None and self.state is not None:
            self.profile["progress"] = self.state
        self.store.save(self.profiles)

    def _profile_stats(self, p):
        ids = [q["id"] for q in p["bank"]["questions"]]
        st = p["progress"]
        counts = level_counts(st, ids)
        a, c = answer_totals(st, ids)
        sched, after = self.settings["review_schedule"], self.settings["review_after"]
        reviews = st.get("review", {})
        return {"total": len(ids), "retired": counts["retired"], "active": len(ids) - counts["retired"],
                "rounds": st["rounds"], "attempts": a, "correct": c, "round": st.get("round"), "counts": counts,
                "history": st.get("history", []), "due": due_reviews(st, ids, sched, after),
                "mastered": sum(1 for i in ids if st["q"][i]["r"] and is_mastered(reviews.get(i), sched, after)),
                "exam": st.get("exam"), "exams": st.get("exams", [])}
    def _round_label(self, n):
        return "{} question{}".format(n, "" if n == 1 else "s")

    # ---------- profiles screen ----------
    def show_profiles(self):
        if self.screen in EXAM_SCREENS:
            self._exam_leave()
        if self.screen == "quiz":
            self.save()
        self.profile, self.state, self.current = None, None, None
        self.root.title(APP_NAME)
        page = self._new_screen("profiles")
        px = self.px

        head = tk.Frame(page, bg=C["bg"])
        head.pack(fill="x")
        self.label(head, "Practice profiles", font=self.f_h1).pack(side="left")
        ttk.Button(head, text="Import question file…", style="Accent.TButton",
                   command=self.import_dialog).pack(side="right")
        self.label(page, "Each profile holds one imported question set and its own progress. "
                         "Progress saves automatically after every answer.", fg=C["muted"], wrap=True
                   ).pack(fill="x", pady=(px(8), 0))
        if not self.store.persistent and self.store.notice:
            self.notice(page, self.store.notice, kind="bad")

        if not self.profiles:
            box = self.card(page, pady=(px(20), 0))
            self.label(box, "No profiles yet", font=self.f_h2, bg=C["surface"]).pack(anchor="w")
            self.label(box, "Import a question file (.json) to create your first profile. "
                            "Each file becomes its own profile with a progress bar, questions in rotation, "
                            "and rounds played.", fg=C["muted"], bg=C["surface"], wrap=True).pack(fill="x", pady=(px(6), px(12)))
            b = tk.Frame(box, bg=C["surface"])
            b.pack(anchor="w")
            ttk.Button(b, text="Import question file…", style="Accent.TButton", command=self.import_dialog).pack(side="left")
            ttk.Button(b, text="File format help", command=self.show_format_help).pack(side="left", padx=(px(10), 0))
        else:
            ordered = sorted(self.profiles, key=lambda p: (p.get("last_opened") or "", p["imported"]), reverse=True)
            for p in ordered:
                self._profile_card(page, p)

        self.label(page, "Saved in: " + self.store.folder, font=self.f_small, fg=C["muted"], wrap=True
                   ).pack(fill="x", pady=(px(22), 0))
        self.scroll.top()

    def _profile_card(self, parent, p):
        px = self.px
        s = self._profile_stats(p)
        box = self.card(parent)
        top = tk.Frame(box, bg=C["surface"])
        top.pack(fill="x")
        top.columnconfigure(0, weight=1)
        name = self.label(top, p["name"], font=self.f_h2, bg=C["surface"], wrap=True)
        name.grid(row=0, column=0, sticky="ew", padx=(0, px(10)))
        more = ttk.Menubutton(top, text="More", width=6)
        menu = tk.Menu(more, tearoff=0)
        menu.add_command(label="Rename…", command=lambda: self.rename_profile(p))
        menu.add_command(label="Update questions from file…", command=lambda: self.update_profile_questions(p))
        menu.add_command(label="Reset progress…", command=lambda: self.reset_profile(p))
        menu.add_separator()
        menu.add_command(label="Delete profile…", command=lambda: self.delete_profile(p))
        more["menu"] = menu
        ttk.Button(top, text="Open", style="Accent.TButton", command=lambda: self.open_profile(p)).grid(row=0, column=1, sticky="n")
        more.grid(row=0, column=2, sticky="n", padx=(px(8), 0))

        bits = ["{} questions".format(s["total"])]
        if p.get("source"):
            bits.append("from " + p["source"])
        if s["history"]:
            try:
                bits.append("last studied " + datetime.datetime.fromisoformat(s["history"][-1]["t"]).strftime("%b %d"))
            except ValueError:
                pass
        self.label(box, " · ".join(bits), font=self.f_small, fg=C["muted"], bg=C["surface"], wrap=True
                   ).pack(fill="x", pady=(px(2), 0))
        self.progress_block(box, s["retired"], s["total"])

        row = tk.Frame(box, bg=C["surface"])
        row.pack(fill="x", pady=(px(10), 0))
        for k, (val, cap) in enumerate(((s["retired"], "Retired"), (s["active"], "In rotation"),
                                        (s["rounds"], "Rounds played"), (pct(s["correct"], s["attempts"]), "Accuracy"))):
            cell = tk.Frame(row, bg=C["surface2"], padx=px(12), pady=px(8))
            cell.grid(row=0, column=k, sticky="nsew", padx=(0 if k == 0 else px(8), 0))
            row.columnconfigure(k, weight=1, uniform="stat")
            self.label(cell, str(val), font=self.f_h2, bg=C["surface2"]).pack(anchor="w")
            self.label(cell, cap, font=self.f_small, fg=C["muted"], bg=C["surface2"], wrap=True).pack(fill="x")
        if s["round"]:
            self.label(box, "Round in progress: {} of {} answered".format(len(s["round"]["results"]), len(s["round"]["ids"])),
                       font=self.f_small_bold, fg=C["accent"], bg=C["surface"]).pack(anchor="w", pady=(px(10), 0))
        extra = []
        if s["due"]:
            extra.append("{} review{} due".format(len(s["due"]), "" if len(s["due"]) == 1 else "s"))
        if s["exam"]:
            extra.append("Practice exam in progress")
        if extra:
            self.label(box, " · ".join(extra), font=self.f_small_bold, fg=C["accent"], bg=C["surface"]
                       ).pack(anchor="w", pady=(px(6) if s["round"] else px(10), 0))
        for w in (box, name):
            w.bind("<Double-Button-1>", lambda e, prof=p: self.open_profile(prof))

    # ---------- profile actions ----------
    def import_dialog(self):
        if self.screen == "quiz" or self.screen in EXAM_SCREENS:
            if not messagebox.askyesno(APP_NAME, "Leave to import a file? Your progress so far is saved.",
                                       parent=self.root):
                return
        paths = filedialog.askopenfilenames(parent=self.root, title="Import question file",
                                            filetypes=[("Question files", "*.json"), ("All files", "*.*")])
        if paths:
            self.import_paths(list(paths))

    def import_paths(self, paths):
        imported = []
        for path in paths:
            fname = os.path.basename(path)
            try:
                bank, suggested, warnings = load_bank_file(path)
            except BankError as e:
                shown = e.problems[:12]
                more = len(e.problems) - len(shown)
                messagebox.showerror(APP_NAME, "Couldn't import {}:\n\n• {}{}".format(
                    fname, "\n• ".join(shown), "\n…and {} more.".format(more) if more > 0 else ""), parent=self.root)
                continue
            name = simpledialog.askstring(APP_NAME, "Profile name for {} ({} questions):".format(fname, len(bank["questions"])),
                                          initialvalue=suggested, parent=self.root)
            if name is None:
                continue
            name = name.strip() or suggested
            existing = next((p for p in self.profiles if p["name"].lower() == name.lower()), None)
            if existing:
                choice = messagebox.askyesnocancel(
                    APP_NAME,
                    'A profile named "{}" already exists.\n\nYes: update its questions and keep progress for matching questions.\n'
                    'No: create a separate profile.\nCancel: skip this file.'.format(existing["name"]),
                    parent=self.root)
                if choice is None:
                    continue
                if choice:
                    self._apply_bank(existing, bank, fname)
                    imported.append(existing["name"])
                    continue
                name = self._unique_name(name)
            ids = [q["id"] for q in bank["questions"]]
            self.profiles.append({"id": uuid.uuid4().hex[:12], "name": name, "source": fname, "imported": now_iso(),
                                  "last_opened": "", "bank": bank, "progress": fresh_state(ids)})
            imported.append(name)
            if warnings:
                shown = warnings[:6]
                messagebox.showinfo(APP_NAME, 'Imported "{}" with {} note(s):\n\n• {}{}'.format(
                    name, len(warnings), "\n• ".join(shown),
                    "\n…and {} more.".format(len(warnings) - len(shown)) if len(warnings) > len(shown) else ""),
                    parent=self.root)
        if imported:
            self.store.save(self.profiles)
            self.show_profiles()
            self.toast("Imported " + (imported[0] if len(imported) == 1 else "{} profiles".format(len(imported))))
        return imported

    def _unique_name(self, name):
        names = {p["name"].lower() for p in self.profiles}
        k, candidate = 2, name
        while candidate.lower() in names:
            candidate = "{} ({})".format(name, k)
            k += 1
        return candidate

    def _apply_bank(self, profile, bank, fname):
        old_ids = {q["id"] for q in profile["bank"]["questions"]}
        ids = [q["id"] for q in bank["questions"]]
        kept = len(old_ids & set(ids))
        profile["bank"] = bank
        profile["source"] = fname
        profile["progress"] = normalize(profile["progress"], ids)
        self.store.save(self.profiles)
        messagebox.showinfo(APP_NAME, 'Updated "{}": {} questions ({} new, {} removed). Progress kept for {} matching questions.'.format(
            profile["name"], len(ids), len(set(ids) - old_ids), len(old_ids - set(ids)), kept), parent=self.root)

    def update_profile_questions(self, p):
        path = filedialog.askopenfilename(parent=self.root, title='Update questions for "{}"'.format(p["name"]),
                                          filetypes=[("Question files", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            bank, _, _ = load_bank_file(path)
        except BankError as e:
            messagebox.showerror(APP_NAME, "Couldn't use {}:\n\n• {}".format(os.path.basename(path), "\n• ".join(e.problems[:12])),
                                 parent=self.root)
            return
        self._apply_bank(p, bank, os.path.basename(path))
        self.show_profiles()

    def rename_profile(self, p):
        name = simpledialog.askstring(APP_NAME, "New name for this profile:", initialvalue=p["name"], parent=self.root)
        if name and name.strip() and name.strip() != p["name"]:
            others = {x["name"].lower() for x in self.profiles if x is not p}
            new = name.strip()
            if new.lower() in others:
                messagebox.showerror(APP_NAME, 'Another profile is already named "{}".'.format(new), parent=self.root)
                return
            p["name"] = new
            self.store.save(self.profiles)
            self.show_profiles()

    def reset_profile(self, p, back_to=None):
        if not messagebox.askyesno(APP_NAME, 'Reset all progress for "{}"?\n\nThis clears every streak, your accuracy '
                                             'history, round and practice exam history, review schedule, and the rounds count. '
                                             'The questions stay.'.format(p["name"]),
                                   icon="warning", parent=self.root):
            return
        p["progress"] = fresh_state([q["id"] for q in p["bank"]["questions"]])
        if self.profile is p:
            self.state = p["progress"]
        self.store.save(self.profiles)
        (back_to or self.show_profiles)()

    def delete_profile(self, p):
        if not messagebox.askyesno(APP_NAME, 'Delete the profile "{}" and all of its progress?\n\n'
                                             'This can\'t be undone. Your original question file isn\'t affected.'.format(p["name"]),
                                   icon="warning", parent=self.root):
            return
        self.profiles = [x for x in self.profiles if x is not p]
        self.store.save(self.profiles)
        self.show_profiles()

    def open_profile(self, p):
        self.profile = p
        self.ids = [q["id"] for q in p["bank"]["questions"]]
        self.by_id = {q["id"]: q for q in p["bank"]["questions"]}
        self.state = normalize(p["progress"], self.ids)
        self.browser = None
        self.exam_record = None
        self.exam_setup_state = None
        p["last_opened"] = now_iso()
        self.save()
        self.show_dashboard()

    # ---------- backup and restore ----------
    def backup_data(self):
        if self.screen in EXAM_SCREENS:
            self._exam_checkpoint()
        if self.screen == "quiz" or self.screen in EXAM_SCREENS:
            self.save()
        default = "AdaptivePractice-backup-{}.json".format(datetime.date.today().isoformat())
        path = filedialog.asksaveasfilename(parent=self.root, title="Back up all profiles and progress",
                                            initialfile=default, defaultextension=".json",
                                            filetypes=[("Backup files", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            self.store.export(self.profiles, path)
        except OSError as e:
            messagebox.showerror(APP_NAME, "Couldn't save the backup: {}".format(e.strerror or e), parent=self.root)
            return
        self.toast("Backup saved: {} profile{}".format(len(self.profiles), "" if len(self.profiles) == 1 else "s"))

    def restore_data(self):
        path = filedialog.askopenfilename(parent=self.root, title="Restore from a backup",
                                          filetypes=[("Backup files", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            profiles = self.store.read_file(path)
        except (OSError, ValueError):
            messagebox.showerror(APP_NAME, "That file isn't an {} backup. (To add a question set, use Import "
                                           "Question File instead.)".format(APP_NAME), parent=self.root)
            return
        if not profiles:
            messagebox.showerror(APP_NAME, "That backup doesn't contain any profiles.", parent=self.root)
            return
        if not messagebox.askyesno(APP_NAME, "Replace your {} current profile(s) with the {} in this backup?\n\n"
                                             "A copy of your current data is saved in the data folder first."
                                   .format(len(self.profiles), len(profiles)), icon="warning", parent=self.root):
            return
        try:
            self.store.keep_copy("before-restore")
        except OSError:
            pass
        self.profiles = profiles
        self.store.save(self.profiles)
        self.show_profiles()
        self.toast("Restored {} profile{}".format(len(profiles), "" if len(profiles) == 1 else "s"))

    # ---------- dashboard ----------
    def show_dashboard(self):
        p, px = self.profile, self.px
        self.root.title("{} — {}".format(p["name"], APP_NAME))
        page = self._new_screen("dashboard")
        s = self._profile_stats(p)

        ttk.Button(page, text="← All profiles", style="Link.TButton", command=self.show_profiles).pack(anchor="w")
        self.label(page, p["name"], font=self.f_h1, wrap=True).pack(fill="x", pady=(px(6), 0))
        imported = ""
        try:
            imported = " · imported " + datetime.datetime.fromisoformat(p["imported"]).strftime("%b %d, %Y")
        except ValueError:
            pass
        self.label(page, "{} questions{}{}".format(s["total"], " · from " + p["source"] if p["source"] else "", imported),
                   fg=C["muted"], font=self.f_small, wrap=True).pack(fill="x", pady=(px(2), 0))

        tiles = tk.Frame(page, bg=C["bg"])
        tiles.pack(fill="x", pady=(px(16), 0))
        sub = "{} of {} correct".format(s["correct"], s["attempts"]) if s["attempts"] else "No answers yet"
        for k, t in enumerate((self.stat_tile(tiles, s["retired"], "Retired"),
                               self.stat_tile(tiles, s["active"], "In rotation"),
                               self.stat_tile(tiles, s["rounds"], "Rounds played"),
                               self.stat_tile(tiles, pct(s["correct"], s["attempts"]), "Lifetime accuracy", sub))):
            t.grid(row=0, column=k, sticky="nsew", padx=(0 if k == 0 else px(10), 0))
            tiles.columnconfigure(k, weight=1, uniform="tile")
        self.progress_block(page, s["retired"], s["total"])

        actions = tk.Frame(page, bg=C["bg"])
        actions.pack(fill="x", pady=(px(14), 0))
        rd = s["round"]
        if rd and rd.get("kind") == "review":
            label = "Resume review ({} of {} answered)".format(len(rd["results"]), len(rd["ids"]))
        elif rd:
            label = "Resume {}round ({} of {} answered)".format("focused " if rd.get("focus") else "",
                                                                len(rd["results"]), len(rd["ids"]))
        elif s["active"] == 0:
            label = "All questions retired"
        else:
            label = "Start round ({})".format(self._round_label(min(self.settings["round_size"], s["active"])))
        self.start_btn = ttk.Button(actions, text=label, style="Accent.TButton", command=self.start_round)
        self.start_btn.pack(side="left")
        ttk.Button(actions, text="Browse questions", command=self.show_browser).pack(side="left", padx=(px(10), 0))
        style_row = tk.Frame(page, bg=C["bg"])
        style_row.pack(fill="x", pady=(px(8), 0))
        self.label(style_row, "Answer style:", font=self.f_small, fg=C["muted"]).pack(side="left")
        mb = ttk.Menubutton(style_row, text=STYLE_LABELS[self.settings["answer_style"]], style="Small.TMenubutton")
        menu = tk.Menu(mb, tearoff=0)
        for key in ANSWER_STYLES:
            menu.add_radiobutton(label=STYLE_LABELS[key], value=key, variable=self.style_var,
                                 command=lambda k=key: self.set_answer_style(k))
        mb["menu"] = menu
        mb.pack(side="left", padx=(px(6), 0))
        self.style_button = mb
        if rd and rd.get("focus"):
            self.label(page, "Focused on: " + rd["focus"], font=self.f_small, fg=C["muted"]).pack(anchor="w", pady=(px(6), 0))
        if s["active"] == 0 and not rd:
            self.start_btn.state(["disabled"])
            self.notice(page, "Every question is retired. Keep them fresh with spaced review or a practice exam, "
                              "or use Reset progress below to start over.")

        self._review_card(page, s)
        self._exam_card(page, s)
        self._focus_areas(page)
        self._history_card(page, s["history"])

        g = self.card(page)
        self.label(g, "Question grid", font=self.f_h2, bg=C["surface"]).pack(anchor="w")
        legend = tk.Frame(g, bg=C["surface"])
        legend.pack(anchor="w", pady=(px(6), px(8)))
        for lv, text, mark in ((0, "No streak", ""), (1, "Streak 1", "1"), (2, "Streak 2", "2"), (3, "Retired", "✓")):
            size = px(16)
            sw = tk.Canvas(legend, width=size + 2, height=size + 2, bg=C["surface"], highlightthickness=0)
            self._cell(sw, 1, 1, size, lv, mark)
            sw.pack(side="left")
            self.label(legend, text, font=self.f_small, fg=C["muted"], bg=C["surface"]).pack(side="left", padx=(px(5), px(14)))
        self._grid_canvas(g)

        t = self.card(page)
        self.label(t, "Performance by topic", font=self.f_h2, bg=C["surface"]).pack(anchor="w")
        self.label(t, "Select a topic and choose Practice to run a round on just that topic. Double-click works too.",
                   font=self.f_small, fg=C["muted"], bg=C["surface"], wrap=True).pack(fill="x", pady=(px(2), px(8)))
        self._topic_table(t)

        r = self.card(page)
        self.label(r, "Start over", font=self.f_h2, bg=C["surface"]).pack(anchor="w")
        self.label(r, "Clears every streak, your accuracy, your round and practice exam history, and the review "
                      "schedule for this profile.", fg=C["muted"], bg=C["surface"], wrap=True).pack(fill="x", pady=(px(4), px(10)))
        ttk.Button(r, text="Reset progress…", style="Danger.TButton",
                   command=lambda: self.reset_profile(p, back_to=self.show_dashboard)).pack(anchor="w")
        self.scroll.top()
        self.start_btn.focus_set()

    def _review_card(self, page, s):
        px = self.px
        box = self.card(page)
        self.label(box, "Spaced review", font=self.f_h2, bg=C["surface"]).pack(anchor="w")
        sched, after, size = self.settings["review_schedule"], self.settings["review_after"], self.settings["review_size"]
        gaps = REVIEW_SCHEDULES[sched]
        if not s["retired"]:
            text = ("Questions you retire come back here for quick checks after {} days, so they stay fresh "
                    "for exam day.".format(join_words(gaps)) if gaps else
                    "Spaced review is off. Turn it on in Settings > Review to keep retired questions fresh.")
            self.label(box, text, fg=C["muted"], bg=C["surface"], wrap=True).pack(fill="x", pady=(px(4), 0))
            return
        due = s["due"]
        bits = ["{} retired".format(s["retired"])]
        if gaps:
            bits.append("{} due now".format(len(due)))
            nxt = next_review_date(self.state, self.ids, sched, after)
            if not due and nxt:
                bits.append("next check {}".format(fmt_day(nxt)))
            if s["mastered"]:
                bits.append("{} mastered".format(s["mastered"]))
        else:
            bits.append("spaced review is off")
        self.label(box, " · ".join(bits), font=self.f_bold, bg=C["surface"], wrap=True).pack(fill="x", pady=(px(4), px(8)))
        row = tk.Frame(box, bg=C["surface"])
        row.pack(anchor="w")
        if gaps:
            n = len(due) if not size else min(size, len(due))
            self.review_btn = ttk.Button(row, text="Start review ({})".format(n) if due else "Nothing due today",
                                         command=self.start_review)
            if not due:
                self.review_btn.state(["disabled"])
            self.review_btn.pack(side="left", padx=(0, px(10)))
        n_all = s["retired"] if not size else min(size, s["retired"])
        ttk.Button(row, text="Review retired now ({})".format(n_all),
                   command=lambda: self.start_review(everything=True)).pack(side="left")
        when = ("{} schedule: checks after {} days.".format(sched, join_words(gaps)) if gaps
                else "Turn on a schedule in Settings > Review.")
        self.label(box, when + " \"Review retired now\" checks any retired question, least recently checked first.",
                   font=self.f_small, fg=C["muted"], bg=C["surface"], wrap=True).pack(fill="x", pady=(px(8), 0))

    def _exam_progress_text(self, ex):
        answered = sum(1 for i in ex["ids"] if i in ex["ans"])
        el = exam_elapsed(ex)
        if ex["limit"]:
            rem = ex["limit"] - el
            clock = "{} left".format(format_clock(math.ceil(rem))) if rem > 0 else "time's up"
        else:
            clock = "{} used".format(format_clock(el))
        running = " · the clock is still running" if ex.get("run_start") is not None else ""
        return "{} of {} answered · {}{}".format(answered, len(ex["ids"]), clock, running)

    def _exam_card(self, page, s):
        px = self.px
        box = self.card(page)
        self.label(box, "Practice exam", font=self.f_h2, bg=C["surface"]).pack(anchor="w")
        row = tk.Frame(box, bg=C["surface"])
        ex = s["exam"]
        if ex:
            self.label(box, "In progress: " + self._exam_progress_text(ex), font=self.f_bold, bg=C["surface"],
                       wrap=True).pack(fill="x", pady=(px(4), px(8)))
            row.pack(anchor="w")
            self.exam_resume_btn = ttk.Button(row, text="Resume exam", command=self.resume_exam)
            self.exam_resume_btn.pack(side="left")
            ttk.Button(row, text="Discard exam…", style="Danger.TButton", command=self.discard_exam
                       ).pack(side="left", padx=(px(10), 0))
        else:
            self.label(box, "A timed test with no feedback until you submit, scored by competency. You choose the "
                            "length, time limit, and other options.", fg=C["muted"], bg=C["surface"], wrap=True
                       ).pack(fill="x", pady=(px(4), px(8)))
            row.pack(anchor="w")
            ttk.Button(row, text="Set up practice exam…", command=self.show_exam_setup).pack(side="left")
        exams = s["exams"]
        if not exams:
            return
        pcts = [100 * e["ok"] / e["n"] for e in exams]
        self.label(box, "{} taken · best {}% · most recent {}%".format(len(exams), round(max(pcts)), round(pcts[-1])),
                   font=self.f_small, fg=C["muted"], bg=C["surface"]).pack(anchor="w", pady=(px(12), px(4)))
        tbl = tk.Frame(box, bg=C["surface"])
        tbl.pack(fill="x")
        tbl.columnconfigure(1, weight=1)
        for r, e in enumerate(reversed(exams[-5:])):
            day = _iso_date(e["t"])
            self.label(tbl, fmt_day(day) if day else "–", bg=C["surface"]).grid(row=r, column=0, sticky="w", padx=(0, px(14)), pady=px(2))
            self.label(tbl, "{}/{} · {}%".format(e["ok"], e["n"], round(100 * e["ok"] / e["n"])), font=self.f_bold,
                       bg=C["surface"]).grid(row=r, column=1, sticky="w")
            if e["target"]:
                met = e["ok"] >= math.ceil(e["target"] * e["n"] / 100)
                self.label(tbl, ("✓ met " if met else "✗ under ") + "{}% target".format(e["target"]), font=self.f_small,
                           fg=C["ok"] if met else C["bad"], bg=C["surface"]).grid(row=r, column=2, sticky="w", padx=(px(12), 0))
            self.label(tbl, format_duration(e["secs"]) if e["secs"] else "", font=self.f_small, fg=C["muted"],
                       bg=C["surface"]).grid(row=r, column=3, sticky="e", padx=(px(12), 0))
            ttk.Button(tbl, text="View", style="CardLink.TButton", command=lambda e=e: self.show_exam_results(e)
                       ).grid(row=r, column=4, padx=(px(8), 0))
    def _focus_areas(self, page):
        px = self.px
        box = self.card(page)
        self.label(box, "Focus areas", font=self.f_h2, bg=C["surface"]).pack(anchor="w")
        weak = weakest_topics(self.profile["bank"], self.state)
        if not weak:
            self.label(box, "Your weakest topics will show up here once you've answered a few questions in each. "
                            "No weak spots yet.", fg=C["muted"], bg=C["surface"], wrap=True).pack(fill="x", pady=(px(4), 0))
            return
        self.label(box, "Your lowest-accuracy topics that still have questions in rotation.",
                   font=self.f_small, fg=C["muted"], bg=C["surface"], wrap=True).pack(fill="x", pady=(px(2), px(6)))
        for w in weak:
            row = tk.Frame(box, bg=C["surface"])
            row.pack(fill="x", pady=px(3))
            row.columnconfigure(0, weight=1)
            self.label(row, w["topic"], bg=C["surface"], wrap=True).grid(row=0, column=0, sticky="ew")
            self.label(row, "{}% · {} in rotation".format(round(100 * w["accuracy"]), w["active"]),
                       font=self.f_small, fg=C["muted"], bg=C["surface"]).grid(row=0, column=1, padx=(px(10), px(10)))
            ttk.Button(row, text="Practice", command=lambda w=w: self.start_focused(w["topic"], w["ids"])
                       ).grid(row=0, column=2)

    def _history_card(self, page, history):
        px = self.px
        box = self.card(page)
        self.label(box, "Round history", font=self.f_h2, bg=C["surface"]).pack(anchor="w")
        if not history:
            self.label(box, "Your score for each round will be charted here.", fg=C["muted"], bg=C["surface"]
                       ).pack(anchor="w", pady=(px(4), 0))
            return
        recent = history[-30:]
        scores = [h["ok"] / h["n"] for h in recent]
        kinds = [h.get("kind", "practice") for h in recent]
        total_secs = sum(h["secs"] for h in history)
        streak = study_streak(history)
        bits = ["Last {}: average {}%".format(len(recent), round(100 * sum(scores) / len(scores))),
                "best {}%".format(round(100 * max(scores)))]
        if total_secs:
            bits.append("total study time {}".format(format_duration(total_secs)))
        if streak > 1:
            bits.append("{} days in a row".format(streak))
        self.label(box, " · ".join(bits), font=self.f_small, fg=C["muted"], bg=C["surface"], wrap=True
                   ).pack(fill="x", pady=(px(2), px(8)))
        cv = tk.Canvas(box, height=px(130), bg=C["surface"], highlightthickness=0)
        cv.pack(fill="x")
        cv.bind("<Configure>", lambda e: self._draw_history(cv, scores, e.width, kinds))
        if "review" in kinds:
            leg = tk.Frame(box, bg=C["surface"])
            leg.pack(anchor="w", pady=(px(6), 0))
            for text, color in (("Practice rounds", C["accent"]), ("Reviews", C["muted"])):
                tk.Label(leg, text="■", fg=color, bg=C["surface"], font=self.f_small).pack(side="left")
                self.label(leg, text, font=self.f_small, fg=C["muted"], bg=C["surface"]).pack(side="left", padx=(px(3), px(12)))
    def _draw_history(self, cv, scores, width, kinds=None):
        px = self.px
        cv.delete("all")
        h = int(cv.cget("height"))
        left, top, bottom = self.f_small.measure("100%") + px(12), px(8), h - px(8)
        plot_w = max(width - left - px(4), 10)
        for frac in (0, 0.5, 1.0):
            y = bottom - frac * (bottom - top)
            cv.create_line(left, y, left + plot_w, y, fill=C["border"])
            cv.create_text(left - px(6), y, text="{}%".format(int(frac * 100)), anchor="e", fill=C["muted"], font=self.f_small)
        n = len(scores)
        slot = plot_w / max(n, 1)
        bar_w = max(min(slot * 0.7, px(28)), 2)
        for k, sc in enumerate(scores):
            x0 = left + k * slot + (slot - bar_w) / 2
            y0 = bottom - max(sc, 0.02) * (bottom - top)
            fill = C["muted"] if kinds and kinds[k] == "review" else C["accent"]
            cv.create_rectangle(x0, y0, x0 + bar_w, bottom, fill=fill, outline="")
    def _cell(self, canvas, x, y, size, lv, mark):
        fill = (C["lv0"], C["lv1"], C["lv2"], C["lv3"])[lv]
        ink = (C["lv0"], C["lv1_ink"], C["lv2_ink"], C["lv3_ink"])[lv]
        outline = C["lv0_line"] if lv == 0 else fill
        canvas.create_rectangle(x, y, x + size, y + size, fill=fill, outline=outline)
        if mark:
            canvas.create_text(x + size / 2, y + size / 2, text=mark, fill=ink, font=self.f_small_bold)

    def _grid_canvas(self, parent):
        qs = self.profile["bank"]["questions"]
        n = len(qs)
        cols = 10 if n <= 100 else 20 if n <= 400 else 25
        size, gap = (self.px(26), self.px(5)) if cols == 10 else (self.px(18), self.px(4))
        rows = (n + cols - 1) // cols
        cv = tk.Canvas(parent, width=cols * (size + gap), height=rows * (size + gap), bg=C["surface"], highlightthickness=0)
        cv.pack(anchor="w")
        for k, q in enumerate(qs):
            e = self.state["q"][q["id"]]
            lv = 3 if e["r"] else min(e["s"], RETIRE_AT - 1)
            self._cell(cv, (k % cols) * (size + gap) + 1, (k // cols) * (size + gap) + 1, size, lv,
                       {0: "", 1: "1", 2: "2", 3: "✓"}[lv])
        hover = self.label(parent, "Point at a square to see its question number and topic. Click it to open it in the browser.",
                           font=self.f_small, fg=C["muted"], bg=C["surface"], wrap=True)
        hover.pack(fill="x", pady=(self.px(8), 0))

        def index_at(event):
            col, row = event.x // (size + gap), event.y // (size + gap)
            k = row * cols + col
            return k if 0 <= col < cols and 0 <= k < n else None

        def on_move(event):
            k = index_at(event)
            if k is not None:
                hover.configure(text="Question {} · {} · {}".format(k + 1, qs[k]["topic"], question_status(self.state["q"][qs[k]["id"]])))

        def on_click(event):
            k = index_at(event)
            if k is not None:
                self.browser = {"query": "", "topic": ALL_TOPICS, "status": ALL_STATUSES, "answers": True, "sel": qs[k]["id"]}
                self.show_browser(keep=True)
        cv.bind("<Motion>", on_move)
        cv.bind("<Button-1>", on_click)
        cv.configure(cursor="hand2")

    def _topic_table(self, parent):
        px = self.px
        groups = topic_groups(self.profile["bank"])
        flat = len(groups) == 1 and not groups[0][0]
        rows = sum(len(g[2]) for g in groups) + (0 if flat else len(groups))
        tree = ttk.Treeview(parent, columns=("retired", "accuracy"), show="tree headings", height=max(rows, 1),
                            selectmode="browse")
        tree.heading("#0", text="Topic", anchor="w")
        tree.heading("retired", text="Retired", anchor="e")
        tree.heading("accuracy", text="Accuracy", anchor="e")
        tree.column("#0", stretch=True, minwidth=px(200), width=px(460))
        tree.column("retired", width=px(90), minwidth=px(70), anchor="e", stretch=False)
        tree.column("accuracy", width=px(100), minwidth=px(80), anchor="e", stretch=False)
        tree.tag_configure("comp", font=self.f_bold, background=C["surface2"], foreground=C["text"])
        self._topic_rows = {}

        def figures(ids):
            r = sum(1 for i in ids if self.state["q"][i]["r"])
            a = sum(self.state["q"][i]["a"] for i in ids)
            c = sum(self.state["q"][i]["c"] for i in ids)
            return "{}/{}".format(r, len(ids)), pct(c, a)

        for comp, weight, topics in groups:
            parent_id = ""
            if not flat:
                all_ids = [i for _, ids in topics for i in ids]
                label = (comp or "Other") + (" · {}%".format(weight) if weight is not None else "")
                parent_id = tree.insert("", "end", text=label, values=figures(all_ids), open=True, tags=("comp",))
                self._topic_rows[parent_id] = (comp or "Other", all_ids)
            for topic, ids in topics:
                iid = tree.insert(parent_id, "end", text=topic, values=figures(ids))
                self._topic_rows[iid] = (topic, ids)
        tree.pack(fill="x")
        row = tk.Frame(parent, bg=C["surface"])
        row.pack(fill="x", pady=(px(10), 0))
        btn = ttk.Button(row, text="Practice selected topic", state="disabled")
        btn.pack(side="left")
        note = self.label(row, "", font=self.f_small, fg=C["muted"], bg=C["surface"])
        note.pack(side="left", padx=(px(10), 0))

        def selected():
            sel = tree.selection()
            return self._topic_rows.get(sel[0]) if sel else None

        def on_select(_e=None):
            pick = selected()
            if not pick:
                return
            active = len(active_ids(self.state, pick[1]))
            btn.state(["!disabled"] if active else ["disabled"])
            note.configure(text="{} in rotation".format(active) if active else "Everything in this topic is retired")

        def practice(_e=None):
            pick = selected()
            if pick and active_ids(self.state, pick[1]):
                self.start_focused(pick[0], pick[1])
        btn.configure(command=practice)
        tree.bind("<<TreeviewSelect>>", on_select)
        tree.bind("<Double-Button-1>", practice)
        tree.bind("<Return>", lambda e: (practice(), "break")[1])
        self.topic_tree, self.topic_practice_btn = tree, btn

    # ---------- round flow ----------
    def start_focused(self, label, ids):
        if self.state.get("round"):
            messagebox.showinfo(APP_NAME, "You have a round in progress. Resume and finish it first, then start a "
                                          "focused round.", parent=self.root)
            return
        self.start_round(subset=ids, focus=label)

    def _ids_for_focus(self, label):
        out = []
        for comp, _w, topics in topic_groups(self.profile["bank"]):
            if label in (comp, comp or "Other") and comp:
                return [i for _, ids in topics for i in ids]
            for topic, ids in topics:
                if topic == label:
                    out.extend(ids)
        return out

    def start_round(self, subset=None, focus=""):
        had = self.state.get("round")
        self._prune_round()
        if had and had.get("kind") == "review" and not self.state.get("round"):
            self.save()
            self.toast("That review has nothing left to check.")
            if self.screen == "dashboard":
                self.show_dashboard()
            return
        if not self.state.get("round"):
            ids = pick_round(self.state, subset if subset is not None else self.ids, self.rng,
                             size=self.settings["round_size"])
            if not ids:
                self.toast("Nothing left to practice there. Every question is retired.")
                return
            self.state["round"] = {"ids": ids, "results": [], "focus": focus or "", "secs": 0.0, "kind": "practice"}
            self.save()
        rd = self.state["round"]
        if len(rd["results"]) >= len(rd["ids"]):
            self.finish_round()
            return
        self.current = None
        self.render_question()

    def _prune_round(self):
        """Drop unanswered questions that no longer belong in the round in progress."""
        rd = self.state.get("round")
        if not rd:
            return
        done = len(rd["results"])
        review = rd.get("kind") == "review"
        rest = [i for i in rd["ids"][done:] if self.state["q"][i]["r"] == review]
        rd["ids"] = rd["ids"][:done] + rest
        if not rd["ids"]:
            self.state["round"] = None

    def start_review(self, everything=False):
        if self.profile is None:
            return
        if self.state.get("round"):
            messagebox.showinfo(APP_NAME, "You have a round in progress. Resume and finish it first, then start a "
                                          "review.", parent=self.root)
            return
        ids = pick_review_round(self.state, self.ids, self.settings["review_schedule"], self.settings["review_after"],
                                self.settings["review_size"], self.rng, everything=everything)
        if not ids:
            self.toast("Nothing to review right now.")
            return
        self.state["round"] = {"ids": ids, "results": [], "focus": "", "secs": 0.0, "kind": "review"}
        self.save()
        self.current = None
        self.render_question()

    def review_shortcut(self):
        if self.profile is None:
            self.toast("Open a profile first.")
        elif self.screen == "quiz" or self.screen in EXAM_SCREENS:
            self.toast("Finish what you're working on first.")
        else:
            self.start_review()

    def set_answer_style(self, name):
        if name not in ANSWER_STYLES:
            return
        self.settings["answer_style"] = name
        self.style_var.set(name)
        self.store.save_settings(self.settings)
        if self.screen == "dashboard":
            self.refresh()
        self.toast("Answer style: " + STYLE_LABELS[name])

    def set_review_option(self, key, value):
        self.settings[key] = value
        self.store.save_settings(self.settings)
        if self.screen in ("dashboard", "profiles", "browser"):
            self.refresh()
    def render_question(self, reuse=False):
        rd = self.state["round"]
        cur = self.current if reuse else None
        if cur is None:
            qid = rd["ids"][len(rd["results"])]
            q = self.by_id[qid]
            style = self.settings["answer_style"]
            if style == "mixed":
                style = "recall" if self.rng.random() < 0.5 else "mc"
            cur = {"id": qid, "order": shuffled(range(len(q["options"])), self.rng),  # fresh shuffle every time it's shown
                   "answered": False, "picked": None, "res": None, "snap": None, "t0": time.time(),
                   "style": style, "revealed": style == "mc", "self_graded": False}
            self.current = cur
        qid = cur["id"]
        q = self.by_id[qid]
        i = rd["ids"].index(qid)
        page = self._new_screen("quiz")
        px = self.px

        top = tk.Frame(page, bg=C["bg"])
        top.pack(fill="x")
        self.label(top, "Question {} of {}".format(i + 1, len(rd["ids"])), font=self.f_bold, fg=C["muted"]).pack(side="left")
        ttk.Button(top, text="Save and exit", style="Link.TButton", command=self.exit_round).pack(side="right")
        ttk.Progressbar(page, style="Round.Horizontal.TProgressbar", maximum=len(rd["ids"]),
                        value=len(rd["results"]) - (1 if cur["answered"] else 0)).pack(fill="x", pady=(px(8), 0))

        meta = tk.Frame(page, bg=C["bg"])
        meta.pack(fill="x", pady=(px(14), 0))
        badge = "Spaced review" if rd.get("kind") == "review" else "Focused round" if rd.get("focus") else ""
        if badge:
            tk.Label(meta, text=badge, font=self.f_small_bold, bg=C["surface2"], fg=C["text"],
                     padx=px(10), pady=px(3)).pack(side="left", padx=(0, px(6)))
        tk.Label(meta, text=q["topic"], font=self.f_small, bg=C["accent_soft"], fg=C["text"],
                 padx=px(10), pady=px(3)).pack(side="left")
        self.streak_canvas = tk.Canvas(meta, width=px(130), height=px(18), bg=C["bg"], highlightthickness=0)
        self.streak_canvas.pack(side="left", padx=(px(12), 0))
        self._draw_streak(self.state["q"][qid]["s"] if not cur["answered"] else cur["res"]["streak"])

        self.label(page, q["stem"], font=self.f_stem, wrap=True, takefocus=0).pack(fill="x", pady=(px(12), px(4)))

        self.cards, self.grade_buttons, self.reveal_btn = [], [], None
        box = tk.Frame(page, bg=C["bg"])
        box.pack(fill="x", pady=(px(8), 0))
        style = cur["style"]
        if cur["revealed"] and style != "recall":
            for pos, orig in enumerate(cur["order"]):
                c = OptionCard(box, self, LETTERS[pos], q["options"][orig], lambda o=orig: self.answer(o))
                c.orig = orig
                c.pack(fill="x", pady=(0, px(10)))
                self.cards.append(c)
            hint = "Tip: press 1–{} or A–{} to answer. Esc saves and exits.".format(
                len(cur["order"]), LETTERS[len(cur["order"]) - 1])
        elif not cur["revealed"]:
            self._reveal_prompt(box, style)
            hint = "Press Space or Enter to reveal. Esc saves and exits."
        else:
            self._recall_panel(box, q, cur)
            hint = "Press Y if you got it or N if you missed it. Esc saves and exits."
        self.hint = self.label(page, hint, font=self.f_small, fg=C["muted"])
        self.hint.pack(anchor="w", pady=(px(2), 0))
        self.feedback_host = tk.Frame(page, bg=C["bg"])
        self.feedback_host.pack(fill="x")
        self.scroll.top()
        if cur["answered"]:
            self._show_answered(q, cur)
        elif self.cards:
            self._focus_later(self.cards[0])
        elif self.grade_buttons:
            # Not on "I got it": pressing Enter twice must not grade the question by accident.
            self._focus_later(self.root)
            sf, row = self.scroll, self.grade_buttons[0]
            self.root.after(80, lambda: sf.ensure_visible(row) if row.winfo_exists() else None)
        elif self.reveal_btn is not None:
            self._focus_later(self.reveal_btn)

    def _reveal_prompt(self, box, style):
        px = self.px
        panel = tk.Frame(box, bg=C["surface"], highlightthickness=1, highlightbackground=C["border"],
                         highlightcolor=C["border"], padx=px(18), pady=px(16))
        panel.pack(fill="x")
        if style == "think":
            text, btn = "Think of the answer before you look at the choices.", "Show choices"
        else:
            text, btn = "Answer it in your head first, then reveal the answer.", "Show answer"
        self.label(panel, text, bg=C["surface"], wrap=True).pack(fill="x")
        self.reveal_btn = ttk.Button(panel, text=btn, style="Accent.TButton", command=self.reveal)
        self.reveal_btn.pack(anchor="w", pady=(px(12), 0))

    def _recall_panel(self, box, q, cur):
        px = self.px
        border = tk.Frame(box, bg=C["ok"], padx=2, pady=2)
        border.pack(fill="x")
        panel = tk.Frame(border, bg=C["surface"], padx=px(18), pady=px(14))
        panel.pack(fill="x")
        self.label(panel, "Answer", font=self.f_small_bold, fg=C["muted"], bg=C["surface"]).pack(anchor="w")
        self.label(panel, q["options"][q["answer"]], font=self.f_h2, fg=C["ok"], bg=C["surface"], wrap=True
                   ).pack(fill="x", pady=(px(2), 0))
        if q.get("explanation"):
            self.label(panel, q["explanation"], bg=C["surface"], wrap=True).pack(fill="x", pady=(px(8), 0))
        tk.Frame(panel, bg=C["border"], height=1).pack(fill="x", pady=px(10))
        self.label(panel, "All the choices", font=self.f_small_bold, fg=C["muted"], bg=C["surface"]).pack(anchor="w")
        for pos, orig in enumerate(cur["order"]):
            right = orig == q["answer"]
            self.label(panel, "{} {}. {}".format("✓" if right else "   ", LETTERS[pos], q["options"][orig]),
                       font=self.f_bold if right else self.f_body, fg=C["ok"] if right else C["muted"],
                       bg=C["surface"], wrap=True).pack(fill="x", pady=(px(2), 0))
        if not cur["answered"]:
            self.label(panel, "Did you get it right?", font=self.f_bold, bg=C["surface"]).pack(anchor="w", pady=(px(14), 0))
            row = tk.Frame(panel, bg=C["surface"])
            row.pack(anchor="w", pady=(px(8), 0))
            got = ttk.Button(row, text="I got it (Y)", style="Good.TButton", command=lambda: self.self_grade(True))
            got.pack(side="left")
            miss = ttk.Button(row, text="I missed it (N)", style="Bad.TButton", command=lambda: self.self_grade(False))
            miss.pack(side="left", padx=(px(10), 0))
            self.grade_buttons = [got, miss]

    def reveal(self):
        cur = self.current
        if self.screen != "quiz" or not cur or cur["revealed"] or cur["answered"]:
            return
        cur["revealed"] = True
        self.render_question(reuse=True)

    def self_grade(self, ok):
        cur = self.current
        if self.screen != "quiz" or not cur or cur["answered"] or cur["style"] != "recall" or not cur["revealed"]:
            return
        self._commit(cur, bool(ok), None, self_graded=True)
    def _draw_streak(self, s):
        px = self.px
        cv = self.streak_canvas
        cv.delete("all")
        cv.create_text(0, px(9), text="Streak", anchor="w", fill=C["muted"], font=self.f_small)
        x0 = px(54)
        for k in range(RETIRE_AT):
            on = k < s
            cv.create_oval(x0 + k * px(18), px(3), x0 + k * px(18) + px(12), px(15),
                           outline=C["lv3"] if on else C["lv0_line"], fill=C["lv3"] if on else C["bg"], width=1.5)

    def answer(self, orig):
        cur = self.current
        if not cur or cur["answered"] or self.screen != "quiz" or cur.get("style") == "recall" or not cur.get("revealed", True):
            return
        q = self.by_id[cur["id"]]
        self._commit(cur, orig == q["answer"], orig, self_graded=False)

    def _commit(self, cur, ok, picked, self_graded):
        q = self.by_id[cur["id"]]
        rd = self.state["round"]
        cur["snap"] = snapshot(self.state, cur["id"])
        cur["prev_secs"] = rd.get("secs", 0.0)
        if rd.get("kind") == "review":
            res = record_review(self.state, cur["id"], ok, self.settings["review_miss"])
        else:
            res = record_answer(self.state, cur["id"], ok)
        rd["secs"] = round(rd.get("secs", 0.0) + min(max(time.time() - cur["t0"], 0.0), MAX_QUESTION_SECONDS), 1)
        result = {"id": cur["id"], "ok": ok, "picked": picked, "retired": res["retired"], "prev": res["prev"]}
        if self_graded:
            result["self"] = True
        if res.get("unretired"):
            result["unretired"] = True
        rd["results"].append(result)
        cur.update(answered=True, picked=picked, res=res, ok=ok, self_graded=self_graded)
        self.save()
        if self_graded:
            self.render_question(reuse=True)
        else:
            self._show_answered(q, cur)
        if ok and self.settings["auto_advance"]:
            self._auto_job = self.root.after(AUTO_ADVANCE_MS, lambda: self._auto_next(cur))
    def _show_answered(self, q, cur):
        px = self.px
        ok, res, orig = cur["ok"], cur["res"], cur["picked"]
        for c in self.cards:
            if c.orig == q["answer"]:
                c.mark("correct", "✓ Your answer · correct" if ok else "✓ Correct answer")
            elif c.orig == orig:
                c.mark("wrong", "✗ Your answer")
            else:
                c.mark("dim")
        self._draw_streak(res["streak"])
        self.hint.pack_forget()
        msg = self._feedback_message(cur, res, ok)
        color = C["ok"] if ok else C["bad"]
        for w in self.feedback_host.winfo_children():
            w.destroy()
        border = tk.Frame(self.feedback_host, bg=color, padx=2, pady=2)
        border.pack(fill="x", pady=(px(10), 0))
        fb = tk.Frame(border, bg=C["surface"], padx=px(18), pady=px(14))
        fb.pack(fill="x")
        if cur.get("self_graded"):
            title = "You got it" if ok else "You missed it"
        else:
            title = "Correct" if ok else "Not quite"
        self.label(fb, title, font=self.f_h2, fg=color, bg=C["surface"]).pack(anchor="w")
        self.label(fb, msg, font=self.f_bold, bg=C["surface"], wrap=True).pack(fill="x", pady=(px(4), 0))
        if not cur.get("self_graded"):
            if not ok:
                self.label(fb, "Correct answer: " + q["options"][q["answer"]], bg=C["surface"], wrap=True).pack(fill="x", pady=(px(8), 0))
            if q.get("explanation"):
                self.label(fb, q["explanation"], bg=C["surface"], wrap=True).pack(fill="x", pady=(px(8), 0))
        rd = self.state["round"]
        last = len(rd["results"]) >= len(rd["ids"])
        row = tk.Frame(fb, bg=C["surface"])
        row.pack(fill="x", pady=(px(12), 0))
        self.next_btn = ttk.Button(row, text="See round results" if last else "Next question",
                                   style="Accent.TButton", command=self.next_question)
        self.next_btn.pack(side="left")
        ttk.Button(row, text="Undo answer ({}+Z)".format(self.accel), style="CardLink.TButton",
                   command=self.undo_answer).pack(side="left", padx=(px(12), 0))
        if ok and self.settings["auto_advance"]:
            self.label(row, "Moving on…", font=self.f_small, fg=C["muted"], bg=C["surface"]).pack(side="left", padx=(px(12), 0))
        self._focus_later(self.next_btn)
        sf = self.scroll
        self.root.after(80, lambda: sf.ensure_visible(border) if border.winfo_exists() else None)

    def _feedback_message(self, cur, res, ok):
        if self.state["round"].get("kind") != "review":
            if ok and res["retired"]:
                return "{} in a row. This question is retired and won't come back in regular rounds.".format(RETIRE_AT)
            if ok:
                return "Streak {} of {}.".format(res["streak"], RETIRE_AT)
            if res["prev"] > 0:
                return "Streak reset from {} to 0.".format(res["prev"])
            return "Streak stays at 0."
        if res.get("unretired"):
            return "It goes back into practice with its streak reset to 0."
        sched, after = self.settings["review_schedule"], self.settings["review_after"]
        rv = self.state.get("review", {}).get(cur["id"])
        if ok and is_mastered(rv, sched, after):
            return "Check passed. It's mastered, so it won't come up for review again."
        lead = "Check passed." if ok else "It stays retired, and its review schedule starts over."
        nxt = review_due_date(rv, sched, after)
        if nxt is None:
            return lead
        days = (nxt - datetime.date.today()).days
        return "{} Next check in {} day{} ({}).".format(lead, days, "" if days == 1 else "s", fmt_day(nxt))
    def _cancel_auto(self):
        if self._auto_job:
            try:
                self.root.after_cancel(self._auto_job)
            except tk.TclError:
                pass
            self._auto_job = None

    def _auto_next(self, cur):
        self._auto_job = None
        if self.screen == "quiz" and self.current is cur and cur["answered"]:
            self.next_question()

    def undo_answer(self):
        cur = self.current
        if self.screen != "quiz" or not cur or not cur["answered"]:
            return
        rd = self.state["round"]
        if not rd["results"] or rd["results"][-1]["id"] != cur["id"]:
            return
        self._cancel_auto()
        restore_snapshot(self.state, cur["id"], cur["snap"])
        rd["results"].pop()
        rd["secs"] = cur.get("prev_secs", rd.get("secs", 0.0))
        cur.update(answered=False, picked=None, res=None, snap=None, ok=None, t0=time.time(), self_graded=False)
        self.save()
        self.render_question(reuse=True)
        self.toast("Answer undone")

    def next_question(self):
        self._cancel_auto()
        if not self.profile or not self.state.get("round"):
            return
        rd = self.state["round"]
        if len(rd["results"]) >= len(rd["ids"]):
            self.finish_round()
        else:
            self.current = None
            self.render_question()

    def exit_round(self):
        self._cancel_auto()
        self.current = None
        self.save()
        self.show_dashboard()

    def finish_round(self):
        rd = self.state["round"]
        if not rd:
            self.show_dashboard()
            return
        self.state["rounds"] += 1
        right = sum(1 for r in rd["results"] if r["ok"])
        entry = {"t": now_iso(), "n": len(rd["results"]), "ok": right, "secs": rd.get("secs", 0.0),
                 "focus": rd.get("focus", "")}
        if rd.get("kind") == "review":
            entry["kind"] = "review"
        self.state.setdefault("history", []).append(entry)
        del self.state["history"][:-HISTORY_LIMIT]
        self.state["round"] = None
        self.current = None
        self.last_round = rd
        self.save()
        self.show_summary(rd)
    # ---------- summary ----------
    def show_summary(self, rd):
        page = self._new_screen("summary")
        px = self.px
        review = rd.get("kind") == "review"
        total = len(rd["results"])
        right = sum(1 for r in rd["results"] if r["ok"])
        title = "Review complete" if review else "Focused round complete" if rd.get("focus") else "Round complete"
        self.label(page, title, font=self.f_h1).pack(anchor="w")
        if rd.get("focus"):
            self.label(page, "Topic: " + rd["focus"], fg=C["muted"], wrap=True).pack(fill="x", pady=(px(2), 0))
        row = tk.Frame(page, bg=C["bg"])
        row.pack(anchor="w", pady=(px(8), 0))
        self.label(row, "{}/{}".format(right, total), font=self.f_big).pack(side="left")
        if total:
            self.label(row, "{}%".format(round(100 * right / total)), font=self.f_h2, fg=C["muted"]).pack(side="left", padx=(px(14), 0), pady=(px(14), 0))
        secs = rd.get("secs", 0.0)
        if secs and total:
            self.label(page, "Time: {} · about {} per question".format(format_duration(secs), format_duration(secs / total)),
                       fg=C["muted"]).pack(anchor="w", pady=(px(4), 0))

        s = self._profile_stats(self.profile)
        self.label(page, "{} retired · {} in rotation · {} rounds played".format(s["retired"], s["active"], s["rounds"]),
                   fg=C["muted"]).pack(anchor="w", pady=(px(6), 0))
        self.progress_block(page, s["retired"], s["total"])

        ret = self.card(page)
        if review:
            back = [r for r in rd["results"] if r.get("unretired")]
            self.label(ret, "Sent back into practice", font=self.f_h2, bg=C["surface"]).pack(anchor="w", pady=(0, px(6)))
            if not back:
                self.label(ret, "None this round. {} of {} passed their check.".format(right, total),
                           fg=C["muted"], bg=C["surface"], wrap=True).pack(fill="x")
            for r in back:
                self.label(ret, "• " + self.by_id[r["id"]]["stem"], bg=C["surface"], wrap=True).pack(fill="x", pady=2)
        else:
            self.label(ret, "Retired this round", font=self.f_h2, bg=C["surface"]).pack(anchor="w", pady=(0, px(6)))
            retired = [r for r in rd["results"] if r["retired"]]
            if not retired:
                self.label(ret, "None this round. A question retires on its third correct answer in a row.",
                           fg=C["muted"], bg=C["surface"], wrap=True).pack(fill="x")
            for r in retired:
                self.label(ret, "• " + self.by_id[r["id"]]["stem"], bg=C["surface"], wrap=True).pack(fill="x", pady=2)

        miss = self.card(page)
        self.label(miss, "Review what you missed", font=self.f_h2, bg=C["surface"]).pack(anchor="w", pady=(0, px(6)))
        missed = [r for r in rd["results"] if not r["ok"]]
        if not missed:
            self.label(miss, "Nothing missed this round.", fg=C["muted"], bg=C["surface"]).pack(anchor="w")
        for k, r in enumerate(missed):
            q = self.by_id[r["id"]]
            if k:
                tk.Frame(miss, bg=C["border"], height=1).pack(fill="x", pady=px(12))
            self.label(miss, q["stem"], font=self.f_bold, bg=C["surface"], wrap=True).pack(fill="x")
            if r.get("self"):
                yours = "You marked this one as missed."
            else:
                picked = r.get("picked")
                yours = "Your answer: " + (q["options"][picked] if isinstance(picked, int) and picked < len(q["options"]) else "–")
            self.label(miss, yours, fg=C["bad"], bg=C["surface"], wrap=True).pack(fill="x", pady=(px(6), 0))
            self.label(miss, "Correct answer: " + q["options"][q["answer"]], fg=C["ok"], bg=C["surface"], wrap=True).pack(fill="x", pady=(px(2), 0))
            if q.get("explanation"):
                self.label(miss, q["explanation"], fg=C["muted"], bg=C["surface"], wrap=True).pack(fill="x", pady=(px(6), 0))

        actions = tk.Frame(page, bg=C["bg"])
        actions.pack(fill="x", pady=(px(18), 0))
        first = None
        if review:
            due = s["due"]
            if due:
                size = self.settings["review_size"]
                n = len(due) if not size else min(size, len(due))
                first = ttk.Button(actions, text="Next review ({})".format(n), style="Accent.TButton",
                                   command=self.start_review)
                first.pack(side="left", padx=(0, px(10)))
        else:
            focus_ids = self._ids_for_focus(rd["focus"]) if rd.get("focus") else []
            if focus_ids and active_ids(self.state, focus_ids):
                n = min(self.settings["round_size"], len(active_ids(self.state, focus_ids)))
                first = ttk.Button(actions, text="Same topic again ({})".format(self._round_label(n)), style="Accent.TButton",
                                   command=lambda: self.start_round(subset=focus_ids, focus=rd["focus"]))
                first.pack(side="left", padx=(0, px(10)))
            if s["active"]:
                n = min(self.settings["round_size"], s["active"])
                b = ttk.Button(actions, text="Next round ({})".format(self._round_label(n)),
                               style="Accent.TButton" if first is None else "TButton", command=self.start_round)
                b.pack(side="left", padx=(0, px(10)))
                first = first or b
        back = ttk.Button(actions, text="Back to profile", command=self.show_dashboard)
        back.pack(side="left")
        self.scroll.top()
        self._focus_later(first or back)
    # ---------- practice exam ----------
    def _exam(self):
        return self.state.get("exam") if self.state else None

    def exam_shortcut(self):
        if self.profile is None:
            self.toast("Open a profile first.")
        elif self.screen == "quiz":
            self.toast("Finish the question or Save and exit first.")
        elif self.screen not in EXAM_SCREENS:
            self.show_exam_setup()

    def show_exam_setup(self, keep=False):
        if self.profile is None:
            return
        if self._exam():
            self.resume_exam()
            return
        px = self.px
        total = len(self.ids)
        opts = dict(self.exam_setup_state) if keep and self.exam_setup_state else dict(self.settings["exam"])
        page = self._new_screen("exam_setup")
        self.root.title("Practice exam — {} — {}".format(self.profile["name"], APP_NAME))
        ttk.Button(page, text="← Back to profile", style="Link.TButton", command=self.show_dashboard).pack(anchor="w")
        self.label(page, "Set up a practice exam", font=self.f_h1, wrap=True).pack(fill="x", pady=(px(6), 0))
        self.label(page, "You won't see whether you're right until you submit. During the exam you can move between "
                         "questions, change answers, and flag questions to come back to.", fg=C["muted"], wrap=True
                   ).pack(fill="x", pady=(px(6), 0))
        V = self.exam_vars = {}
        weights = exam_weights(self.profile["bank"])
        retired = sum(1 for i in self.ids if self.state["q"][i]["r"])
        changed = self._exam_setup_update

        def group(title, note=None):
            box = self.card(page)
            self.label(box, title, font=self.f_h2, bg=C["surface"]).pack(anchor="w")
            if note:
                self.label(box, note, font=self.f_small, fg=C["muted"], bg=C["surface"], wrap=True).pack(fill="x", pady=(px(2), 0))
            return box

        def radio(box, var, value, text, detail=""):
            b = ttk.Radiobutton(box, text=text, value=value, variable=var, style="Card.TRadiobutton", command=changed)
            b.pack(anchor="w", pady=(px(6), 0))
            if detail:
                self.label(box, detail, font=self.f_small, fg=C["muted"], bg=C["surface"], wrap=True
                           ).pack(fill="x", padx=(px(26), 0))
            return b

        def custom_row(box, var, spin_var, lo, hi, unit):
            row = tk.Frame(box, bg=C["surface"])
            row.pack(anchor="w", pady=(px(6), 0))
            ttk.Radiobutton(row, text="Custom:", value="custom", variable=var, style="Card.TRadiobutton",
                            command=changed).pack(side="left")
            sp = ttk.Spinbox(row, from_=lo, to=hi, textvariable=spin_var, width=5, font=self.f_body,
                             command=lambda: (var.set("custom"), changed()))
            sp.pack(side="left", padx=(px(6), px(6)))
            # Clicking or typing in the box picks Custom; just tabbing through it doesn't.
            sp.bind("<Button-1>", lambda e: (var.set("custom"), changed()))
            sp.bind("<KeyRelease>", lambda e: (var.set("custom") if (e.char and e.char.isdigit())
                                               or e.keysym.replace("KP_", "").isdigit()
                                               or e.keysym in ("BackSpace", "Delete") else None, changed()))
            self.label(row, unit, bg=C["surface"]).pack(side="left")
            return sp

        presets = [c for c in EXAM_COUNTS if c < total]
        count = opts["count"]
        cval = "all" if not count or count >= total else str(count) if count in presets else "custom"
        V["count"] = tk.StringVar(page, value=cval)
        V["custom_count"] = tk.StringVar(page, value=str(count if cval == "custom" else min(30, total)))
        box = group("Length")
        for c in presets:
            radio(box, V["count"], str(c), "{} questions".format(c))
        radio(box, V["count"], "all", "All {} questions".format(total))
        self.exam_count_spin = custom_row(box, V["count"], V["custom_count"], 1, total, "questions")

        minutes = opts["minutes"]
        mval = str(minutes) if minutes in EXAM_MINUTES else "custom"
        V["minutes"] = tk.StringVar(page, value=mval)
        V["custom_minutes"] = tk.StringVar(page, value=str(minutes if mval == "custom" else 75))
        box = group("Time limit")
        for m in EXAM_MINUTES:
            radio(box, V["minutes"], str(m), format_minutes(m))
        self.exam_minutes_spin = custom_row(box, V["minutes"], V["custom_minutes"], 1, 600, "minutes")
        self.exam_pace = self.label(box, "", font=self.f_small, fg=C["muted"], bg=C["surface"])
        self.exam_pace.pack(anchor="w", pady=(px(8), 0))

        V["timer"] = tk.StringVar(page, value=opts["timer"])
        box = group("Clock", "With a time limit, you get a warning when 10, 5, and 1 minute are left.")
        for key, text, detail in EXAM_TIMER_OPTIONS:
            radio(box, V["timer"], key, text, detail)

        V["timeout"] = tk.StringVar(page, value=opts["timeout"])
        box = group("When time runs out")
        for key, text, detail in EXAM_TIMEOUT_OPTIONS:
            radio(box, V["timeout"], key, text, detail)

        V["pause"] = tk.StringVar(page, value=opts["pause"])
        box = group("Pausing")
        for key, text, detail in EXAM_PAUSE_OPTIONS:
            radio(box, V["pause"], key, text, detail)

        V["mix"] = tk.StringVar(page, value=opts["mix"] if weights else "random")
        box = group("Which questions")
        for key, text, detail in EXAM_MIX_OPTIONS:
            b = radio(box, V["mix"], key, text, detail if (weights or key != "weighted")
                      else "This question file doesn't list competency weights.")
            if key == "weighted" and not weights:
                b.state(["disabled"])
        V["include_retired"] = tk.BooleanVar(page, value=opts["include_retired"])
        ttk.Checkbutton(box, text="Include retired questions ({} retired)".format(retired), variable=V["include_retired"],
                        style="Card.TCheckbutton", command=changed).pack(anchor="w", pady=(px(12), 0))

        V["target"] = tk.StringVar(page, value="{}%".format(opts["target"]) if opts["target"] else "No target")
        box = group("Target score", "Your own goal, shown on your results. It isn't the official passing standard.")
        cb = ttk.Combobox(box, textvariable=V["target"], values=["No target"] + ["{}%".format(t) for t in range(50, 101, 5)],
                          state="readonly", width=10, font=self.f_body)
        cb.pack(anchor="w", pady=(px(8), 0))
        cb.bind("<<ComboboxSelected>>", changed)

        V["send_back"] = tk.BooleanVar(page, value=opts["send_back"])
        box = group("After the exam", "Practice exam answers don't change your streaks or accuracy unless you turn this on.")
        ttk.Checkbutton(box, text="Send the questions I miss back into practice", variable=V["send_back"],
                        style="Card.TCheckbutton", command=changed).pack(anchor="w", pady=(px(8), 0))
        self.label(box, "Missed questions that were retired come out of retirement, and any streak resets to 0. "
                        "Unanswered questions count as missed.", font=self.f_small, fg=C["muted"], bg=C["surface"],
                   wrap=True).pack(fill="x", padx=(px(26), 0))

        self.exam_summary = self.label(page, "", font=self.f_bold, wrap=True)
        self.exam_summary.pack(fill="x", pady=(px(18), 0))
        row = tk.Frame(page, bg=C["bg"])
        row.pack(fill="x", pady=(px(10), 0))
        self.exam_start_btn = ttk.Button(row, text="Start exam", style="Accent.TButton", command=self.start_exam)
        self.exam_start_btn.pack(side="left")
        ttk.Button(row, text="Cancel", command=self.show_dashboard).pack(side="left", padx=(px(10), 0))
        changed()
        self.scroll.top()
        self._focus_later(self.exam_start_btn)

    def _exam_opts_from_vars(self):
        V, total = self.exam_vars, len(self.ids)

        def num(var, lo, hi, default):
            try:
                return max(lo, min(hi, int(str(var.get()).strip())))
            except (ValueError, tk.TclError):
                return default
        c = V["count"].get()
        count = 0 if c == "all" else num(V["custom_count"], 1, total, min(30, total)) if c == "custom" else int(c)
        m = V["minutes"].get()
        minutes = num(V["custom_minutes"], 1, 600, 60) if m == "custom" else int(m)
        t = V["target"].get().rstrip("%")
        return clean_exam_opts({"count": count, "minutes": minutes, "timer": V["timer"].get(),
                                "timeout": V["timeout"].get(), "pause": V["pause"].get(), "mix": V["mix"].get(),
                                "include_retired": bool(V["include_retired"].get()),
                                "target": int(t) if t.isdigit() else 0, "send_back": bool(V["send_back"].get())})

    def _exam_setup_update(self, *_):
        if self.screen != "exam_setup" or not self.exam_vars:
            return
        o = self._exam_opts_from_vars()
        self.exam_setup_state = o
        pool = len(self.ids) if o["include_retired"] else sum(1 for i in self.ids if not self.state["q"][i]["r"])
        n = pool if not o["count"] else min(o["count"], pool)
        if o["minutes"] and n:
            self.exam_pace.configure(text="That's about {:.1f} minutes per question.".format(o["minutes"] / n))
            self.exam_pace.pack(anchor="w", pady=(self.px(8), 0))
        else:
            self.exam_pace.configure(text="")
            self.exam_pace.pack_forget()
        if not n:
            self.exam_summary.configure(text="No questions available: every question is retired. Include retired "
                                             "questions to take an exam.", fg=C["bad"])
            self.exam_start_btn.state(["disabled"])
            return
        bits = ["{} question{}".format(n, "" if n == 1 else "s"),
                format_minutes(o["minutes"]).lower() if o["minutes"] else "no time limit",
                "weighted by competency" if o["mix"] == "weighted" else "random mix"]
        if o["target"]:
            bits.append("target {}%".format(o["target"]))
        if o["pause"] == "strict":
            bits.append("strict")
        self.exam_summary.configure(text=" · ".join(bits), fg=C["text"])
        self.exam_start_btn.state(["!disabled"])

    def start_exam(self):
        opts = self._exam_opts_from_vars()
        self.settings["exam"] = dict(opts)
        self.store.save_settings(self.settings)
        bank = self.profile["bank"]
        if opts["mix"] == "weighted" and not exam_weights(bank):
            opts["mix"] = "random"
        ids = pick_exam(bank, self.state, opts["count"], opts["mix"], opts["include_retired"], self.rng)
        if not ids:
            messagebox.showinfo(APP_NAME, "There are no questions to put on this exam. Every question is retired, "
                                          "so turn on \"Include retired questions\".", parent=self.root)
            return
        self.state["exam"] = {
            "ids": ids, "order": {i: shuffled(range(len(self.by_id[i]["options"])), self.rng) for i in ids},
            "ans": {}, "flags": [], "pos": 0, "elapsed": 0.0, "run_start": None, "limit": opts["minutes"] * 60,
            "opts": opts, "warned": [], "overtime": False, "started": now_iso()}
        self.exam_setup_state = None
        self.save()
        self.render_exam()

    def resume_exam(self):
        if self._exam():
            self.render_exam()

    def discard_exam(self):
        if not self._exam():
            return
        if not messagebox.askyesno(APP_NAME, "Discard the practice exam in progress? Your answers so far won't be "
                                             "scored or saved.", icon="warning", parent=self.root):
            return
        self.state["exam"] = None
        self.save()
        self.show_dashboard()

    # clock
    def _exam_clock_start(self):
        ex = self._exam()
        if ex is not None and ex.get("run_start") is None:
            ex["run_start"] = time.time()
        if self._exam_job is None:
            self._exam_job = self.root.after(250, self._exam_tick)

    def _exam_clock_stop(self):
        ex = self._exam()
        if ex is not None and ex.get("run_start") is not None:
            ex["elapsed"] = exam_elapsed(ex)
            ex["run_start"] = None

    def _exam_checkpoint(self):
        """Fold the running time into the saved total without stopping the clock."""
        ex = self._exam()
        if ex is not None and ex.get("run_start") is not None:
            now = time.time()
            ex["elapsed"] = exam_elapsed(ex, now)
            ex["run_start"] = now

    def _exam_leave(self):
        if self._exam_job:
            try:
                self.root.after_cancel(self._exam_job)
            except tk.TclError:
                pass
            self._exam_job = None
        ex = self._exam()
        if ex is None:
            return
        if ex["opts"]["pause"] == "strict":
            self._exam_checkpoint()
        else:
            self._exam_clock_stop()
        self.save()

    def _exam_clock_text(self, ex, now=None):
        el = exam_elapsed(ex, now)
        limit, mode = ex["limit"], ex["opts"]["timer"]
        if limit and el >= limit:
            return ("Time's up" if mode == "hidden" else "Over time by {}".format(format_clock(el - limit))), True
        if mode == "hidden":
            return "Clock hidden", False
        if mode == "countdown" and limit:
            rem = limit - el
            return "Time left {}".format(format_clock(math.ceil(rem))), rem <= 60
        return "Time used {}".format(format_clock(el)) + (" of {}".format(format_clock(limit)) if limit else ""), False

    def _update_exam_clock(self, now=None):
        lab, ex = getattr(self, "exam_clock_label", None), self._exam()
        try:
            if ex is None or lab is None or not lab.winfo_exists():
                return
        except tk.TclError:
            return
        text, alert = self._exam_clock_text(ex, now)
        lab.configure(text=text, fg=C["bad"] if alert else C["muted"] if ex["opts"]["timer"] == "hidden" else C["text"])

    def _exam_tick(self):
        self._exam_job = None
        ex = self._exam()
        if ex is None or self.screen not in ("exam", "exam_review") or ex.get("run_start") is None:
            return
        now = time.time()
        rem = exam_remaining(ex, now)
        if rem is not None:
            if rem <= 0 and not ex["overtime"]:
                if ex["opts"]["timeout"] == "submit":
                    self.submit_exam(timed_out=True)
                    return
                ex["overtime"] = True
                self.save()
                self.toast("Time's up. You can keep going; the overtime will be noted.", ms=4000)
            for w in sorted(EXAM_WARNINGS):
                if ex["limit"] > w and 0 < rem <= w and w not in ex["warned"]:
                    ex["warned"] = [x for x in EXAM_WARNINGS if x >= w]
                    mins = w // 60
                    self.toast("{} minute{} left".format(mins, "" if mins == 1 else "s"), ms=3500)
                    break
        self._update_exam_clock(now)
        if now - self._exam_saved_at >= 15:
            self._exam_saved_at = now
            self._exam_checkpoint()
            self.save()
        self._exam_job = self.root.after(500, self._exam_tick)

    # screens
    def _exam_header(self, page, left):
        top = tk.Frame(page, bg=C["bg"])
        top.pack(fill="x")
        self.label(top, "Practice exam · " + left, font=self.f_bold, fg=C["muted"]).pack(side="left")
        self.exam_clock_label = self.label(top, "", font=self.f_bold)
        self.exam_clock_label.pack(side="right")

    def render_exam(self):
        ex = self._exam()
        if not ex:
            self.show_dashboard()
            return
        px = self.px
        n = len(ex["ids"])
        ex["pos"] = max(0, min(ex["pos"], n - 1))
        qid = ex["ids"][ex["pos"]]
        q = self.by_id[qid]
        order = ex["order"].get(qid)
        if not isinstance(order, list) or sorted(order) != list(range(len(q["options"]))):
            order = shuffled(range(len(q["options"])), self.rng)
            ex["order"][qid] = order
        page = self._new_screen("exam")
        self.root.title("Practice exam — {} — {}".format(self.profile["name"], APP_NAME))
        self._exam_header(page, "Question {} of {}".format(ex["pos"] + 1, n))
        answered = sum(1 for i in ex["ids"] if i in ex["ans"])
        self.exam_bar = ttk.Progressbar(page, style="Round.Horizontal.TProgressbar", maximum=n, value=answered)
        self.exam_bar.pack(fill="x", pady=(px(8), 0))
        self.exam_count_label = self.label(page, "{} of {} answered".format(answered, n), font=self.f_small, fg=C["muted"])
        self.exam_count_label.pack(anchor="w", pady=(px(4), 0))
        flagged = qid in ex["flags"]
        if flagged:
            meta = tk.Frame(page, bg=C["bg"])
            meta.pack(fill="x", pady=(px(10), 0))
            tk.Label(meta, text="Flagged for review", font=self.f_small_bold, bg=C["lv1"], fg=C["lv1_ink"],
                     padx=px(10), pady=px(3)).pack(side="left")
        self.label(page, q["stem"], font=self.f_stem, wrap=True).pack(fill="x", pady=(px(12), px(4)))
        self.cards = []
        box = tk.Frame(page, bg=C["bg"])
        box.pack(fill="x", pady=(px(8), 0))
        chosen = ex["ans"].get(qid)
        for pos, orig in enumerate(order):
            c = OptionCard(box, self, LETTERS[pos], q["options"][orig], lambda o=orig: self.exam_pick(o))
            c.orig = orig
            c.pack(fill="x", pady=(0, px(10)))
            if orig == chosen:
                c.set_selected(True)
            self.cards.append(c)
        nav = tk.Frame(page, bg=C["bg"])
        nav.pack(fill="x", pady=(px(4), 0))
        self.exam_prev_btn = ttk.Button(nav, text="← Previous", command=lambda: self.exam_go(-1))
        self.exam_prev_btn.pack(side="left")
        if ex["pos"] == 0:
            self.exam_prev_btn.state(["disabled"])
        self.exam_flag_btn = ttk.Button(nav, text="Remove flag" if flagged else "Flag for review",
                                        command=self.exam_toggle_flag)
        self.exam_flag_btn.pack(side="left", padx=(px(8), 0))
        last = ex["pos"] == n - 1
        self.exam_next_btn = ttk.Button(nav, text="Review and submit" if last else "Next →", style="Accent.TButton",
                                        command=self.render_exam_review if last else lambda: self.exam_go(1))
        self.exam_next_btn.pack(side="right")
        self.label(page, "1–{0} or A–{1} to choose · ← and → to move · F to flag".format(len(order), LETTERS[len(order) - 1]),
                   font=self.f_small, fg=C["muted"]).pack(anchor="w", pady=(px(8), 0))
        navc = self.card(page)
        self.label(navc, "Questions", font=self.f_h2, bg=C["surface"]).pack(anchor="w")
        self._exam_navigator(navc, self.exam_jump)
        bottom = tk.Frame(page, bg=C["bg"])
        bottom.pack(fill="x", pady=(px(14), 0))
        ttk.Button(bottom, text="Review and submit", command=self.render_exam_review).pack(side="left")
        if ex["opts"]["pause"] == "allow":
            ttk.Button(bottom, text="Pause", command=self.pause_exam).pack(side="left", padx=(px(8), 0))
            exit_text = "Save and exit"
        else:
            exit_text = "Exit (the clock keeps running)"
        ttk.Button(bottom, text=exit_text, style="Link.TButton", command=self.exit_exam).pack(side="left", padx=(px(8), 0))
        self.scroll.top()
        self._exam_clock_start()
        self._update_exam_clock()
        target = next((c for c in self.cards if c.selected), self.cards[0] if self.cards else None)
        if target is not None:
            self._focus_later(target)

    def _exam_navigator(self, parent, on_click):
        ex, px = self._exam(), self.px
        size, gap = px(30), px(5)
        legend = tk.Frame(parent, bg=C["surface"])
        legend.pack(anchor="w", pady=(px(6), px(8)))
        for fill, line, text in ((C["lv0"], C["lv0_line"], "Unanswered"), (C["lv2"], C["lv2"], "Answered"),
                                 (C["lv1"], C["lv1"], "Flagged"), (C["surface"], C["focus"], "Current")):
            sw = tk.Canvas(legend, width=px(16) + 4, height=px(16) + 4, bg=C["surface"], highlightthickness=0)
            sw.create_rectangle(2, 2, px(16) + 2, px(16) + 2, fill=fill, outline=line, width=2 if text == "Current" else 1)
            sw.pack(side="left")
            self.label(legend, text, font=self.f_small, fg=C["muted"], bg=C["surface"]).pack(side="left", padx=(px(5), px(14)))
        cv = tk.Canvas(parent, height=size + gap, bg=C["surface"], highlightthickness=0, cursor="hand2")
        cv.pack(fill="x")
        cv.cols = 10

        def draw(width=None):
            w = width or cv.winfo_width()
            if w <= 1:
                w = px(600)
            cols = max(5, (w + gap) // (size + gap))
            n = len(ex["ids"])
            h = ((n + cols - 1) // cols) * (size + gap) + 2
            if int(cv.cget("height")) != h:
                cv.configure(height=h)
            cv.cols = cols
            cv.delete("all")
            flags = set(ex["flags"])
            for k, qid in enumerate(ex["ids"]):
                x, y = (k % cols) * (size + gap) + 2, (k // cols) * (size + gap) + 2
                if qid in flags:
                    fill, ink = C["lv1"], C["lv1_ink"]
                elif qid in ex["ans"]:
                    fill, ink = C["lv2"], C["lv2_ink"]
                else:
                    fill, ink = C["lv0"], C["text"]
                current = k == ex["pos"] and self.screen == "exam"
                outline = C["focus"] if current else C["lv0_line"] if fill == C["lv0"] else fill
                cv.create_rectangle(x, y, x + size, y + size, fill=fill, outline=outline, width=3 if current else 1)
                if qid in flags:  # a corner mark, so flags don't rely on color alone
                    cv.create_polygon(x + size - px(9), y + 1, x + size - 1, y + 1, x + size - 1, y + px(9), fill=ink, outline="")
                cv.create_text(x + size / 2, y + size / 2, text=str(k + 1), fill=ink, font=self.f_small_bold)

        def click(e):
            col, row = e.x // (size + gap), e.y // (size + gap)
            k = row * cv.cols + col
            if 0 <= col < cv.cols and 0 <= k < len(ex["ids"]):
                on_click(k)
        cv.bind("<Configure>", lambda e: draw(e.width))
        cv.bind("<Button-1>", click)
        self.exam_nav_canvas, self.exam_nav_draw = cv, draw
        draw()
        return cv

    def _exam_status_refresh(self):
        ex = self._exam()
        n = len(ex["ids"])
        answered = sum(1 for i in ex["ids"] if i in ex["ans"])
        try:
            self.exam_bar.configure(value=answered)
            self.exam_count_label.configure(text="{} of {} answered".format(answered, n))
            self.exam_nav_draw()
        except (tk.TclError, AttributeError):
            pass

    def exam_pick(self, orig):
        ex = self._exam()
        if not ex or self.screen != "exam":
            return
        ex["ans"][ex["ids"][ex["pos"]]] = orig
        for c in self.cards:
            c.set_selected(c.orig == orig)
        self._exam_status_refresh()
        self._exam_checkpoint()
        self.save()

    def exam_go(self, delta):
        ex = self._exam()
        if not ex or self.screen != "exam":
            return
        pos = max(0, min(ex["pos"] + delta, len(ex["ids"]) - 1))
        if pos != ex["pos"]:
            ex["pos"] = pos
            self.render_exam()

    def exam_jump(self, k):
        ex = self._exam()
        if ex and 0 <= k < len(ex["ids"]):
            ex["pos"] = k
            self.render_exam()

    def exam_toggle_flag(self):
        ex = self._exam()
        if not ex or self.screen != "exam":
            return
        qid = ex["ids"][ex["pos"]]
        flags = set(ex["flags"]) ^ {qid}
        ex["flags"] = [i for i in ex["ids"] if i in flags]  # kept in question order, as saved
        self.save()
        self.render_exam()

    def pause_exam(self):
        ex = self._exam()
        if ex and ex["opts"]["pause"] == "allow":
            self.render_exam_paused()

    def render_exam_paused(self):
        ex = self._exam()
        if not ex:
            self.show_dashboard()
            return
        self._exam_clock_stop()
        self.save()
        px = self.px
        page = self._new_screen("exam_paused")
        self.label(page, "Exam paused", font=self.f_h1).pack(anchor="w")
        text, _ = self._exam_clock_text(ex)
        clock = "" if ex["opts"]["timer"] == "hidden" else " " + text + "."
        self.label(page, "The clock is stopped and the questions are hidden." + clock, wrap=True
                   ).pack(fill="x", pady=(px(8), 0))
        self.label(page, "{} of {} answered".format(sum(1 for i in ex["ids"] if i in ex["ans"]), len(ex["ids"])),
                   fg=C["muted"]).pack(anchor="w", pady=(px(4), 0))
        row = tk.Frame(page, bg=C["bg"])
        row.pack(fill="x", pady=(px(18), 0))
        resume = ttk.Button(row, text="Resume exam", style="Accent.TButton", command=self.resume_exam)
        resume.pack(side="left")
        ttk.Button(row, text="Save and exit", command=self.exit_exam).pack(side="left", padx=(px(10), 0))
        self.scroll.top()
        self._focus_later(resume)

    def exit_exam(self):
        ex = self._exam()
        if ex and ex["opts"]["pause"] == "strict" and not messagebox.askyesno(
                APP_NAME, "This is a strict exam, so the clock keeps running while you're away. Exit anyway?",
                parent=self.root):
            return
        self.show_dashboard()

    def render_exam_review(self):
        ex = self._exam()
        if not ex:
            self.show_dashboard()
            return
        px = self.px
        n = len(ex["ids"])
        page = self._new_screen("exam_review")
        self._exam_header(page, "{} questions".format(n))
        self.label(page, "Review and submit", font=self.f_h1).pack(anchor="w", pady=(px(8), 0))
        blank = [k + 1 for k, i in enumerate(ex["ids"]) if i not in ex["ans"]]
        flagged = [k + 1 for k, i in enumerate(ex["ids"]) if i in ex["flags"]]
        tiles = tk.Frame(page, bg=C["bg"])
        tiles.pack(fill="x", pady=(px(14), 0))
        for k, (val, cap) in enumerate(((n - len(blank), "Answered"), (len(blank), "Unanswered"), (len(flagged), "Flagged"))):
            t = self.stat_tile(tiles, val, cap)
            t.grid(row=0, column=k, sticky="nsew", padx=(0 if k == 0 else px(10), 0))
            tiles.columnconfigure(k, weight=1, uniform="tile")
        if blank:
            self.notice(page, "{} question{} {} no answer. Unanswered questions are scored as wrong.".format(
                len(blank), "" if len(blank) == 1 else "s", "has" if len(blank) == 1 else "have"), kind="bad")
        navc = self.card(page)
        self.label(navc, "Questions", font=self.f_h2, bg=C["surface"]).pack(anchor="w")
        self.label(navc, "Select a question to go back to it.", font=self.f_small, fg=C["muted"], bg=C["surface"]).pack(anchor="w")
        self._exam_navigator(navc, self.exam_jump)
        for title, nums in (("Flagged", flagged), ("Unanswered", blank)):
            if nums:
                self.label(navc, "{}: {}".format(title, ", ".join(str(x) for x in nums)), font=self.f_small,
                           bg=C["surface"], wrap=True).pack(fill="x", pady=(px(8), 0))
        row = tk.Frame(page, bg=C["bg"])
        row.pack(fill="x", pady=(px(18), 0))
        ttk.Button(row, text="← Return to exam", command=self.render_exam).pack(side="left")
        self.exam_submit_btn = ttk.Button(row, text="Submit exam", style="Accent.TButton", command=self.exam_submit_click)
        self.exam_submit_btn.pack(side="left", padx=(px(10), 0))
        self.scroll.top()
        self._exam_clock_start()
        self._update_exam_clock()
        self._focus_later(self.exam_submit_btn)

    def exam_submit_click(self):
        ex = self._exam()
        if not ex:
            return
        blank = sum(1 for i in ex["ids"] if i not in ex["ans"])
        if blank:
            msg = "{} question{} still {} no answer and will be scored as wrong. Submit anyway?".format(
                blank, "" if blank == 1 else "s", "has" if blank == 1 else "have")
        else:
            msg = "Submit your exam? You can't change your answers after this."
        if messagebox.askyesno(APP_NAME, msg, parent=self.root):
            self.submit_exam()

    def submit_exam(self, timed_out=False):
        ex = self._exam()
        if not ex:
            return
        if self._exam_job:
            try:
                self.root.after_cancel(self._exam_job)
            except tk.TclError:
                pass
            self._exam_job = None
        self._exam_clock_stop()
        right = score_exam(ex, self.by_id)
        rset = set(right)
        sent = 0
        if ex["opts"]["send_back"]:
            for i in ex["ids"]:
                e = self.state["q"][i]
                if i not in rset and (e["r"] or e["s"]):
                    unretire(self.state, i)
                    sent += 1
            self._prune_round()  # a paused review can't keep questions that just left retirement
        rec = {"t": now_iso(), "n": len(ex["ids"]), "ok": len(right), "secs": round(exam_elapsed(ex), 1),
               "limit": ex["limit"], "target": ex["opts"]["target"], "ids": list(ex["ids"]), "ans": dict(ex["ans"]),
               "right": right, "flags": list(ex["flags"]), "timed_out": bool(timed_out), "overtime": ex["overtime"],
               "sent_back": sent, "mix": ex["opts"]["mix"]}
        self.state.setdefault("exams", []).append(rec)
        del self.state["exams"][:-EXAM_HISTORY_LIMIT]
        self.state["exam"] = None
        self.save()
        self.exam_filter = "missed"
        self.show_exam_results(rec)

    def show_exam_results(self, rec):
        self.exam_record = rec
        px = self.px
        page = self._new_screen("exam_results")
        self.root.title("Exam results — {} — {}".format(self.profile["name"], APP_NAME))
        ttk.Button(page, text="← Back to profile", style="Link.TButton", command=self.show_dashboard).pack(anchor="w")
        self.label(page, "Practice exam results", font=self.f_h1).pack(anchor="w", pady=(px(6), 0))
        when = ""
        try:
            dt = datetime.datetime.fromisoformat(rec["t"])
            when = "{} {}, {} at {}:{:02d} {} · ".format(dt.strftime("%b"), dt.day, dt.year, (dt.hour % 12) or 12,
                                                         dt.minute, "AM" if dt.hour < 12 else "PM")
        except ValueError:
            pass
        mix = "weighted by competency" if rec["mix"] == "weighted" else "random mix"
        self.label(page, "{}{} questions · {}".format(when, rec["n"], mix), font=self.f_small, fg=C["muted"], wrap=True
                   ).pack(fill="x", pady=(px(2), 0))
        n, ok = rec["n"], rec["ok"]
        row = tk.Frame(page, bg=C["bg"])
        row.pack(anchor="w", pady=(px(8), 0))
        self.label(row, "{}/{}".format(ok, n), font=self.f_big).pack(side="left")
        self.label(row, "{}%".format(round(100 * ok / n)), font=self.f_h2, fg=C["muted"]).pack(side="left", padx=(px(14), 0), pady=(px(14), 0))
        if rec["target"]:
            need = math.ceil(rec["target"] * n / 100)
            if ok >= need:
                text, color = "✓ You met your target of {}%.".format(rec["target"]), C["ok"]
            else:
                short = need - ok
                text = "✗ {} more correct answer{} needed to reach your target of {}%.".format(
                    short, "" if short == 1 else "s", rec["target"])
                color = C["bad"]
            self.label(page, text, font=self.f_bold, fg=color, wrap=True).pack(fill="x", pady=(px(6), 0))
        lines = []
        if rec["limit"]:
            lines.append("Time: {} of {}.".format(format_duration(rec["secs"]), format_minutes(rec["limit"] // 60).lower()))
        else:
            lines.append("Time: {} (no time limit).".format(format_duration(rec["secs"])))
        if rec["timed_out"]:
            lines.append("Time ran out, so the exam was submitted automatically.")
        elif rec["overtime"] and rec["limit"]:
            lines.append("You finished {} over the time limit.".format(format_duration(max(rec["secs"] - rec["limit"], 0))))
        blank = sum(1 for i in rec["ids"] if i not in rec["ans"])
        if blank:
            lines.append("{} left unanswered (scored as wrong).".format(blank))
        for line in lines:
            self.label(page, line, fg=C["muted"], wrap=True).pack(fill="x", pady=(px(2), 0))
        if rec["sent_back"]:
            self.notice(page, "{} missed question{} sent back into practice.".format(
                rec["sent_back"], " was" if rec["sent_back"] == 1 else "s were"))

        # Score by competency and topic
        right, flags = set(rec["right"]), set(rec["flags"])
        on_exam = set(i for i in rec["ids"] if i in self.by_id)
        card = self.card(page)
        self.label(card, "Score by competency", font=self.f_h2, bg=C["surface"]).pack(anchor="w", pady=(0, px(8)))
        groups = []
        for comp, _w, topics in topic_groups(self.profile["bank"]):
            rows = [(t, [i for i in ids if i in on_exam]) for t, ids in topics]
            rows = [(t, ids) for t, ids in rows if ids]
            if rows:
                groups.append((comp, rows))
        flat = len(groups) <= 1 and not (groups and groups[0][0])
        tree = ttk.Treeview(card, columns=("correct", "score"), show="tree headings", selectmode="none", takefocus=0,
                            height=max(1, sum(len(r) for _, r in groups) + (0 if flat else len(groups))))
        tree.heading("#0", text="Topic", anchor="w")
        tree.heading("correct", text="Correct", anchor="e")
        tree.heading("score", text="Score", anchor="e")
        tree.column("#0", stretch=True, minwidth=px(200), width=px(460))
        tree.column("correct", width=px(90), minwidth=px(70), anchor="e", stretch=False)
        tree.column("score", width=px(80), minwidth=px(60), anchor="e", stretch=False)
        tree.tag_configure("comp", font=self.f_bold, background=C["surface2"], foreground=C["text"])

        def fig(ids):
            c = sum(1 for i in ids if i in right)
            return "{}/{}".format(c, len(ids)), "{}%".format(round(100 * c / len(ids)))
        comp_scores = []
        for comp, rows in groups:
            all_ids = [i for _, ids in rows for i in ids]
            parent = ""
            if not flat:
                parent = tree.insert("", "end", text=comp or "Other", values=fig(all_ids), open=True, tags=("comp",))
                comp_scores.append((sum(1 for i in all_ids if i in right) / len(all_ids), comp or "Other"))
            for t, ids in rows:
                tree.insert(parent, "end", text=t, values=fig(ids))
        tree.pack(fill="x")
        self.exam_comp_tree = tree
        low = min((sc for sc, _ in comp_scores), default=None)
        lowest = [name for sc, name in comp_scores if sc == low]
        self.exam_lowest_text = ""
        if len(comp_scores) > 1 and len(lowest) < len(comp_scores):  # ties are all named; nothing if all are equal
            self.exam_lowest_text = "Lowest: {} ({}%)".format(join_words(lowest), round(100 * low))
            self.label(card, self.exam_lowest_text, font=self.f_small, fg=C["muted"], bg=C["surface"], wrap=True
                       ).pack(fill="x", pady=(px(8), 0))

        # Answer review
        card = self.card(page)
        self.label(card, "Review your answers", font=self.f_h2, bg=C["surface"]).pack(anchor="w")
        missed_n = sum(1 for i in rec["ids"] if i not in right)
        fvar = tk.StringVar(page, value=self.exam_filter)
        frow = tk.Frame(card, bg=C["surface"])
        frow.pack(anchor="w", pady=(px(6), px(10)))
        listing = tk.Frame(card, bg=C["surface"])

        def refilter():
            self.exam_filter = fvar.get()
            self._exam_results_list(listing, rec)
        for key, text in (("missed", "Missed ({})".format(missed_n)), ("flagged", "Flagged ({})".format(len(flags))),
                          ("all", "All ({})".format(n))):
            ttk.Radiobutton(frow, text=text, value=key, variable=fvar, style="Card.TRadiobutton", command=refilter
                            ).pack(side="left", padx=(0, px(14)))
        listing.pack(fill="x")
        self._exam_filter_var = fvar
        self._exam_results_list(listing, rec)

        missed_active = [i for i in rec["ids"] if i not in right and i in self.by_id and not self.state["q"][i]["r"]]
        actions = tk.Frame(page, bg=C["bg"])
        actions.pack(fill="x", pady=(px(18), 0))
        self.exam_practice_btn = ttk.Button(
            actions, text="Practice the questions I missed ({})".format(len(missed_active)), style="Accent.TButton",
            command=lambda: self.start_focused("Missed on practice exam", missed_active))
        self.exam_practice_btn.pack(side="left", padx=(0, px(10)))
        back = ttk.Button(actions, text="Back to profile", command=self.show_dashboard)
        back.pack(side="left")
        if not missed_active:
            self.exam_practice_btn.state(["disabled"])
            if missed_n:
                self.label(page, "The questions you missed are all retired, so they aren't in practice rounds. Spaced "
                                 "review brings them back, or turn on \"Send the questions I miss back into practice\" "
                                 "next time.", font=self.f_small, fg=C["muted"], wrap=True).pack(fill="x", pady=(px(8), 0))
        self.scroll.top()
        self._focus_later(self.exam_practice_btn if missed_active else back)

    def _exam_results_list(self, frame, rec):
        px = self.px
        for w in frame.winfo_children():
            w.destroy()
        right, flags, f = set(rec["right"]), set(rec["flags"]), self.exam_filter
        items = [(k, i) for k, i in enumerate(rec["ids"]) if i in self.by_id and
                 (f == "all" or (f == "missed" and i not in right) or (f == "flagged" and i in flags))]
        self.exam_result_count = len(items)
        if not items:
            empty = {"missed": "No missed questions. Nice work.", "flagged": "You didn't flag any questions."}
            self.label(frame, empty.get(f, "Nothing to show."), fg=C["muted"], bg=C["surface"]).pack(anchor="w")
        for idx, (k, i) in enumerate(items):
            q = self.by_id[i]
            if idx:
                tk.Frame(frame, bg=C["border"], height=1).pack(fill="x", pady=px(12))
            meta = "Question {} · {}".format(k + 1, q["topic"]) + (" · Flagged" if i in flags else "")
            self.label(frame, meta, font=self.f_small, fg=C["muted"], bg=C["surface"], wrap=True).pack(fill="x")
            self.label(frame, q["stem"], font=self.f_bold, bg=C["surface"], wrap=True).pack(fill="x", pady=(px(2), 0))
            picked = rec["ans"].get(i)
            text = q["options"][picked] if isinstance(picked, int) and picked < len(q["options"]) else None
            if i in right:
                self.label(frame, "✓ Your answer: " + (text or "–"), fg=C["ok"], bg=C["surface"], wrap=True).pack(fill="x", pady=(px(6), 0))
            else:
                self.label(frame, "✗ Your answer: " + text if text else "✗ No answer", fg=C["bad"], bg=C["surface"],
                           wrap=True).pack(fill="x", pady=(px(6), 0))
                self.label(frame, "Correct answer: " + q["options"][q["answer"]], fg=C["ok"], bg=C["surface"],
                           wrap=True).pack(fill="x", pady=(px(2), 0))
            if q.get("explanation"):
                self.label(frame, q["explanation"], fg=C["muted"], bg=C["surface"], wrap=True).pack(fill="x", pady=(px(6), 0))

    # ---------- question browser ----------
    def browse_shortcut(self):
        if self.screen == "quiz":
            self.toast("Finish the question or Save and exit to browse questions.")
            return
        if self.screen in EXAM_SCREENS:
            self.toast("Submit or exit the practice exam to browse questions.")
            return
        if self.screen == "browser":
            if getattr(self, "search_entry", None) is not None and self.search_entry.winfo_exists():
                self.search_entry.focus_set()
            return
        if self.profile is None:
            self.toast("Open a profile first.")
            return
        self.show_browser()

    def show_browser(self, keep=False):
        if self.profile is None:
            return
        px = self.px
        if not (keep and self.browser):
            self.browser = {"query": "", "topic": ALL_TOPICS, "status": ALL_STATUSES, "answers": True, "sel": None}
        bs = self.browser
        page = self._new_screen("browser", scroll=False)
        self.root.title("Browse — {} — {}".format(self.profile["name"], APP_NAME))

        ttk.Button(page, text="← Back to profile", style="Link.TButton", command=self.show_dashboard).pack(anchor="w")
        head = tk.Frame(page, bg=C["bg"])
        head.pack(fill="x", pady=(px(4), 0))
        self.label(head, "Browse questions", font=self.f_h1).pack(side="left")
        self.browser_count = self.label(head, "", fg=C["muted"])
        self.browser_count.pack(side="right")

        controls = tk.Frame(page, bg=C["bg"])
        controls.pack(fill="x", pady=(px(10), px(8)))
        self.label(controls, "Search").grid(row=0, column=0, sticky="w", padx=(0, px(6)))
        qvar = tk.StringVar(page, value=bs["query"])
        self.search_entry = ttk.Entry(controls, textvariable=qvar, font=self.f_body)
        self.search_entry.grid(row=0, column=1, sticky="ew", padx=(0, px(12)))
        topics = []
        for q in self.profile["bank"]["questions"]:
            if q["topic"] not in topics:
                topics.append(q["topic"])
        tvar = tk.StringVar(page, value=bs["topic"] if bs["topic"] in topics else ALL_TOPICS)
        tbox = ttk.Combobox(controls, textvariable=tvar, values=[ALL_TOPICS] + topics, state="readonly",
                            font=self.f_body, width=24)
        tbox.grid(row=0, column=2, sticky="ew", padx=(0, px(12)))
        svar = tk.StringVar(page, value=bs["status"])
        sbox = ttk.Combobox(controls, textvariable=svar, values=list(STATUS_FILTERS), state="readonly",
                            font=self.f_body, width=15)
        sbox.grid(row=0, column=3, sticky="ew", padx=(0, px(12)))
        avar = tk.BooleanVar(page, value=bs["answers"])
        ttk.Checkbutton(controls, text="Show answers", variable=avar).grid(row=0, column=4, sticky="w")
        controls.columnconfigure(1, weight=3)
        controls.columnconfigure(2, weight=2)
        self._browser_vars = (qvar, tvar, svar, avar)

        split = tk.Frame(page, bg=C["bg"])
        split.pack(fill="both", expand=True)
        split.rowconfigure(0, weight=3)
        split.rowconfigure(1, weight=2)
        split.columnconfigure(0, weight=1)
        lf = tk.Frame(split, bg=C["border"], padx=1, pady=1)
        lf.grid(row=0, column=0, sticky="nsew")
        tree = ttk.Treeview(lf, columns=("num", "question", "topic", "status", "record"), show="headings",
                            selectmode="browse")
        for col, text, w, stretch, anchor in (("num", "#", 44, False, "e"), ("question", "Question", 240, True, "w"),
                                              ("topic", "Topic", 170, False, "w"), ("status", "Status", 128, False, "w"),
                                              ("record", "Right", 60, False, "e")):
            tree.heading(col, text=text, anchor=anchor)
            tree.column(col, width=px(w), minwidth=px(min(w, 60)), stretch=stretch, anchor=anchor)
        vsb = ttk.Scrollbar(lf, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        df = tk.Frame(split, bg=C["border"], padx=1, pady=1)
        df.grid(row=1, column=0, sticky="nsew", pady=(px(10), 0))
        detail = tk.Text(df, wrap="word", bg=C["surface"], fg=C["text"], relief="flat", padx=px(14), pady=px(12),
                         font=self.f_body, highlightthickness=0, insertbackground=C["text"],
                         selectbackground=C["accent_soft"], selectforeground=C["text"], cursor="arrow", height=8)
        dsb = ttk.Scrollbar(df, orient="vertical", command=detail.yview)
        detail.configure(yscrollcommand=dsb.set)
        dsb.pack(side="right", fill="y")
        detail.pack(side="left", fill="both", expand=True)
        detail.tag_configure("stem", font=self.f_h2, spacing3=px(8))
        detail.tag_configure("opt", lmargin1=px(8), lmargin2=px(30), spacing1=px(3))
        detail.tag_configure("correct", foreground=C["ok"], font=self.f_bold, lmargin1=px(8), lmargin2=px(30), spacing1=px(3))
        detail.tag_configure("expl", foreground=C["muted"], spacing1=px(10))
        detail.tag_configure("meta", foreground=C["muted"], font=self.f_small, spacing1=px(10))
        self.browser_tree, self.browser_detail = tree, detail

        def changed(*_):
            bs.update(query=qvar.get(), topic=tvar.get(), status=svar.get(), answers=bool(avar.get()))
            self._browser_fill()
        for var in (qvar, tvar, svar, avar):  # react to every change, however it's made
            var.trace_add("write", changed)
        tree.bind("<<TreeviewSelect>>", lambda e: self._browser_select())
        self._browser_fill()
        self._focus_later(self.search_entry)

    def _browser_rows(self):
        bs = self.browser
        needle = bs["query"].strip().lower()
        due = set(due_reviews(self.state, self.ids, self.settings["review_schedule"], self.settings["review_after"]))
        rows = []
        for n, q in enumerate(self.profile["bank"]["questions"], start=1):
            e = self.state["q"][q["id"]]
            status = question_status(e)
            if bs["topic"] != ALL_TOPICS and q["topic"] != bs["topic"]:
                continue
            if bs["status"] == STATUS_REVIEW_DUE:
                if q["id"] not in due:
                    continue
            elif bs["status"] != ALL_STATUSES and status != bs["status"]:
                continue
            if needle:
                hay = " ".join([q["stem"], q["topic"], q.get("explanation", "")] + q["options"]).lower()
                if needle not in hay:
                    continue
            rows.append((q, n, STATUS_REVIEW_DUE if q["id"] in due else status, e))
        return rows
    def _browser_fill(self):
        tree = self.browser_tree
        rows = self._browser_rows()
        tree.delete(*tree.get_children())
        for q, n, status, e in rows:
            tree.insert("", "end", iid=q["id"], values=(n, q["stem"], q["topic"], status,
                                                        "{}/{}".format(e["c"], e["a"]) if e["a"] else "–"))
        total = len(self.profile["bank"]["questions"])
        self.browser_count.configure(text="Showing {} of {}".format(len(rows), total) if len(rows) != total
                                     else "{} questions".format(total))
        sel = self.browser.get("sel")
        if rows:
            target = sel if sel in {q["id"] for q, _, _, _ in rows} else rows[0][0]["id"]
            tree.selection_set(target)
            self.root.after_idle(lambda: tree.winfo_exists() and tree.exists(target) and tree.see(target))
        self._browser_select()

    def _browser_select(self):
        tree, detail, bs = self.browser_tree, self.browser_detail, self.browser
        sel = tree.selection()
        detail.configure(state="normal")
        detail.delete("1.0", "end")
        if not sel:
            detail.insert("end", "No questions match these filters.", "expl")
            detail.configure(state="disabled")
            return
        bs["sel"] = sel[0]
        q = self.by_id[sel[0]]
        e = self.state["q"][q["id"]]
        detail.insert("end", q["stem"] + "\n", "stem")
        for k, opt in enumerate(q["options"]):
            if bs["answers"] and k == q["answer"]:
                detail.insert("end", "✓ {}. {}\n".format(LETTERS[k], opt), "correct")
            else:
                detail.insert("end", "   {}. {}\n".format(LETTERS[k], opt), "opt")
        if bs["answers"] and q.get("explanation"):
            detail.insert("end", q["explanation"] + "\n", "expl")
        record = "answered {} time{}, {} correct".format(e["a"], "" if e["a"] == 1 else "s", e["c"]) if e["a"] else "not answered yet"
        status = question_status(e)
        if e["r"]:
            rv = self.state.get("review", {}).get(q["id"])
            sched, after = self.settings["review_schedule"], self.settings["review_after"]
            nxt = review_due_date(rv, sched, after)
            if is_mastered(rv, sched, after):
                status += " (mastered)"
            elif nxt is not None:
                status += " (review due)" if nxt <= datetime.date.today() else " (next review {})".format(fmt_day(nxt))
        detail.insert("end", "{} · {} · {}".format(q["topic"], status, record), "meta")
        detail.configure(state="disabled")

    # ---------- keyboard ----------
    def _key(self, event):
        if event.state & 0x000C:  # Control or Mod1 held
            return
        ch = (event.char or "").lower()
        if self.screen == "exam":
            ex = self._exam()
            if not ex:
                return
            if event.keysym in ("Left", "Right"):
                self.exam_go(-1 if event.keysym == "Left" else 1)
                return "break"
            if len(ch) != 1:
                return
            n = len(ex["order"].get(ex["ids"][ex["pos"]]) or [])
            if ch == "f" and n < 6:
                self.exam_toggle_flag()
                return "break"
            pos = "123456"[:n].find(ch)
            if pos == -1:
                pos = "abcdef"[:n].find(ch)
            if pos != -1:
                self.exam_pick(ex["order"][ex["ids"][ex["pos"]]][pos])
                return "break"
            return
        cur = self.current
        if self.screen != "quiz" or not cur or cur["answered"]:
            return
        if not cur.get("revealed", True):
            if event.keysym == "space":
                self.reveal()
                return "break"
            return
        if len(ch) != 1:
            return
        if cur.get("style") == "recall":
            if ch in ("y", "n"):
                self.self_grade(ch == "y")
                return "break"
            return
        n = len(cur["order"])
        pos = "123456"[:n].find(ch)
        if pos == -1:
            pos = "abcdef"[:n].find(ch)
        if pos != -1:
            self.answer(cur["order"][pos])
            return "break"
    def _enter(self, event):
        w = self.root.focus_get()
        if isinstance(w, ttk.Button) and "disabled" not in w.state():
            w.invoke()
            return "break"
        if self.screen == "quiz" and self.current:
            if self.current["answered"]:
                self.next_question()
                return "break"
            if not self.current.get("revealed", True):
                self.reveal()
                return "break"
    def _escape(self, _event):
        if self.screen == "quiz":
            self.exit_round()
        elif self.screen == "exam":
            self.exit_exam()
        elif self.screen == "exam_review":
            self.render_exam()
        elif self.screen == "exam_paused":
            self.resume_exam()
        elif self.screen in ("summary", "browser", "exam_setup", "exam_results"):
            self.show_dashboard()
        elif self.screen == "dashboard":
            self.show_profiles()
    # ---------- misc ----------
    def open_data_folder(self):
        os.makedirs(self.store.folder, exist_ok=True)
        try:
            if sys.platform.startswith("win"):
                os.startfile(self.store.folder)  # noqa: S606 - opening a folder the app owns
            elif sys.platform == "darwin":
                subprocess.Popen(["open", self.store.folder])
            else:
                subprocess.Popen(["xdg-open", self.store.folder])
        except (OSError, AttributeError):
            messagebox.showinfo(APP_NAME, "Your data is saved in:\n" + self.store.folder, parent=self.root)

    def _text_window(self, title, text):
        win = tk.Toplevel(self.root)
        win.title(title)
        win.configure(bg=C["bg"])
        win.geometry("{}x{}".format(self.px(680), self.px(560)))
        box = tk.Text(win, wrap="word", font=self.f_body, bg=C["surface"], fg=C["text"], relief="flat",
                      padx=self.px(16), pady=self.px(14), highlightthickness=1, highlightbackground=C["border"],
                      highlightcolor=C["focus"], insertbackground=C["text"])
        box.insert("1.0", text)
        box.configure(state="disabled")
        box.pack(fill="both", expand=True, padx=self.px(14), pady=(self.px(14), self.px(8)))
        ttk.Button(win, text="Close", command=win.destroy).pack(pady=(0, self.px(14)))
        win.transient(self.root)
        win.bind("<Escape>", lambda e: win.destroy())
        return win

    def show_format_help(self):
        self._text_window("Question file format", FORMAT_HELP)

    def show_rules_help(self):
        self._text_window("How rounds work", RULES_HELP.format(n=RETIRE_AT))

    def show_shortcuts(self):
        self._text_window("Keyboard shortcuts", SHORTCUTS_HELP.format(mod=self.accel))

    def cancel_pending(self):
        """Cancel queued timers (toasts, auto-advance, exam clock, scroll restores) so nothing fires after closing."""
        try:
            for job in self.root.tk.splitlist(self.root.tk.call("after", "info")):
                self.root.after_cancel(job)
        except tk.TclError:
            pass
        self._exam_job = self._auto_job = self._toast_job = None
    def quit(self):
        try:
            if self.screen in EXAM_SCREENS:
                self._exam_leave()
            self.save()
            state = self.root.state()
            if state == "normal":
                self.settings["geometry"] = self.root.geometry()
            self.settings["zoomed"] = state == "zoomed"
            self.store.save_settings(self.settings)
        finally:
            self.cancel_pending()
            self.root.destroy()
FORMAT_HELP = """A question file is a JSON file like this:

{
  "meta": { "name": "My Course Practice" },
  "questions": [
    {
      "id": "Q001",
      "topic": "Key Components",
      "stem": "Which prompt component assigns the AI a role?",
      "options": ["Persona", "Context", "Instructions", "Tone"],
      "answer": 0,
      "explanation": "Assigning a role is the persona component."
    }
  ]
}

Required for each question
  stem      The question text.
  options   2 to 6 answer choices (no duplicates).
  answer    The correct option: its position counting from 0
            (0 = first option), or its exact text.

Optional
  id           A unique id. If left out, questions are numbered in order.
               Ids are how progress is matched when you update a profile's
               questions, so keep them stable if you edit a file.
  topic        Used for the "Performance by topic" table and focused rounds.
  competency   Groups topics in that table.
  explanation  Shown after you answer.
  meta.name    Suggested profile name (you can change it while importing).
  meta.competencies
               A list like [{"name": "...", "weight": 30, "topics": [...]}].
               Sets the order of the topic table, and the weights let a
               practice exam give each competency its share of questions.

A plain list of questions (without "meta") also works.
Answer options are shuffled every time a question is shown, so the order
in the file doesn't matter.
"""

RULES_HELP = """Each round serves the number of questions set in Settings (10 by default).

• Answer a question correctly {n} times in a row and it retires from regular rounds.
• A wrong answer resets that question's streak to zero, however high it was.
• Each round picks the lowest-streak questions first, so questions you've
  never gotten right come up before ones already at a streak of 2.
• When fewer questions are left than a full round, it serves whatever remains.
• Answer options are reshuffled every time a question appears.
• Progress saves after every answer. If you close the app mid-round,
  you can resume where you left off.

Answer styles (Settings > Practice, or the menu on a profile)
• Multiple choice: pick from the choices.
• Think first, then choose: the choices stay hidden until you reveal them,
  then you pick one and it's graded automatically.
• Self-graded recall: answer in your head, reveal the answer, and mark
  whether you got it. It counts toward your streak, so be honest.
• Mixed: each question is randomly multiple choice or recall.

Spaced review (Settings > Review)
• Retired questions come back for quick checks on a schedule. Standard
  checks after 3, 7, 14, and 30 days; Intensive and Relaxed are shorter
  and longer.
• Pass a check and the next one is further out. Miss one and, depending
  on your setting, it goes back into practice or its schedule restarts.
• "Review retired now" checks any retired question, due or not.

Practice exams
• Choose the length, time limit, clock display, what happens when time
  runs out, whether pausing is allowed, which questions, and a target score.
• No feedback until you submit. Move between questions, change answers,
  and flag questions to come back to.
• Results show your score by competency and topic and let you review every
  answer. Exam answers don't change your streaks unless you turn on
  "Send the questions I miss back into practice".

Focused rounds
• Practice a single topic from Focus areas or the topic table on a profile.
  They follow the same streak rules and count toward the same progress.

Undo
• Clicked the wrong answer by accident? Undo puts the question back exactly
  as it was, as long as you haven't moved on to the next question.
"""

SHORTCUTS_HELP = """Answering
  1 – 4  or  A – D     Pick an answer
  Space or Enter       Reveal the choices or the answer (recall styles)
  Y / N                I got it / I missed it (self-graded recall)
  Tab / Shift+Tab      Move between answers and buttons
  Enter                Next question (after answering)
  {mod}+Z               Undo your last answer (before moving on)
  Esc                  Save and exit the round

Practice exam
  1 – 4  or  A – D     Choose an answer (you can change it)
  ← / →                Previous / next question
  F                    Flag or unflag the question
  Esc                  Save and exit the exam

Anywhere
  {mod}++  /  {mod}+−     Zoom in / out
  {mod}+0               Actual size
  Ctrl + mouse wheel   Zoom
  {mod}+F               Browse questions (from a profile)
  {mod}+O               Import a question file
  {mod}+,               Settings
  Esc                  Go back one screen
  F1                   This list
  {mod}+Q               Quit
"""


def main():
    if sys.platform.startswith("win"):
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp text on high-DPI screens
        except Exception:  # noqa: BLE001 - older Windows versions
            pass
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
