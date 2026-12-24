"""Local request and serve-step logging and `fuv-gemini stats` reporting.

Privacy: only counts, timings, model names, tool names, and fixed-list reason/result codes are ever
written. Prompts, replies, tool arguments, file paths, raw error text, emails, and FUV ids never
reach the log."""
import collections, datetime, json, os, threading, time
from . import config

_LOCK = threading.Lock()

CALLERS = frozenset({"serve", "ask", "agent", "web_search", "picture_look", "picture_zoom", "unknown"})
RETRY_REASONS = frozenset({
    "401", "429", "500", "502", "503", "network",
    "empty_reply", "bad_json", "unknown_tool", "bad_args", "missing_args",
    "zoom", "zoom_error",
})
RESULTS = frozenset({
    "ok", "cut", "empty", "skipped", "memory",
    "401", "429", "500", "502", "503", "http_error", "network", "error",
})
STEP_OUTCOMES = frozenset({"ok", "local_title", "local_continue", "cancelled", "error", "too_large"})
SHELL_TOOLS = frozenset({"shell", "bash"})
SERVE_CALLERS = frozenset({"serve", "picture_look", "picture_zoom"})


def _clean_model(model):
    if not model:
        return "default"
    s = str(model).strip()
    for alias, full in config.ALIASES.items():
        if full and s == full:
            return alias
    return s[:40]


def _trim_if_needed(path, now):
    try:
        if os.path.getsize(path) <= config.REQUESTS_LOG_MAX_BYTES:
            return
    except OSError:
        return
    cutoff = now - config.REQUESTS_LOG_MAX_DAYS * 86400
    kept = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if float(obj.get("ts", 0)) >= cutoff:
                    kept.append(line)
        if sum(len(x) for x in kept) > config.REQUESTS_LOG_MAX_BYTES:
            kept = kept[len(kept) // 2:]
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(kept)
        os.replace(tmp, path)
    except OSError:
        pass


def _append(entry, log_path=None):
    path = log_path or config.REQUESTS_LOG
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        line = json.dumps(entry, separators=(",", ":")) + "\n"
        with _LOCK:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
            _trim_if_needed(path, entry["ts"])
    except Exception:
        pass


def log_request(caller, model, result, seconds, *, step=None, attempt=1, retry_reason=None, log_path=None):
    """Append one Gemini HTTP request record. Never raises."""
    entry = {
        "kind": "request",
        "ts": round(time.time(), 2),
        "caller": caller if caller in CALLERS else "unknown",
        "model": _clean_model(model),
        "step": str(step)[:32] if step else None,
        "attempt": max(1, int(attempt)),
        "retry_reason": retry_reason if retry_reason in RETRY_REASONS else None,
        "result": result if result in RESULTS else "error",
        "seconds": round(max(0.0, float(seconds)), 2),
    }
    _append(entry, log_path=log_path)


def log_step(model, tools, *, step, new_user=False, repeated_shell=False, outcome="ok", seconds=0.0, log_path=None):
    """Append one serve step record. Only tool names (never args) are recorded. Never raises."""
    names = [str(t)[:40] for t in (tools or []) if isinstance(t, str) and t]
    entry = {
        "kind": "step",
        "ts": round(time.time(), 2),
        "caller": "serve",
        "model": _clean_model(model),
        "step": str(step)[:32] if step else None,
        "tools": names,
        "new_user": bool(new_user),
        "repeated_shell": bool(repeated_shell),
        "outcome": outcome if outcome in STEP_OUTCOMES else "error",
        "seconds": round(max(0.0, float(seconds)), 2),
    }
    _append(entry, log_path=log_path)


def read_entries(log_path=None, since_ts=0.0):
    path = log_path or config.REQUESTS_LOG
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict) and float(obj.get("ts", 0)) >= since_ts:
                    out.append(obj)
    except OSError:
        pass
    return out


def summarize(entries):
    """Aggregate request and serve-step entries into counts."""
    requests = 0
    by_caller = collections.Counter()
    retries = collections.Counter()
    results = collections.Counter()
    user_messages = 0
    steps = 0
    local_steps = collections.Counter()
    cancelled_steps = 0
    single_shell_steps = 0
    max_shell_streak = 0
    cur_shell_streak = 0
    repeated_shell_steps = 0

    for e in sorted(entries, key=lambda x: float(x.get("ts", 0))):
        kind = e.get("kind")
        if kind == "request":
            requests += 1
            by_caller[e.get("caller") or "unknown"] += 1
            results[e.get("result") or "error"] += 1
            reason = e.get("retry_reason")
            if reason:
                retries[reason] += 1
        elif kind == "step":
            steps += 1
            outcome = e.get("outcome") or "ok"
            if outcome in ("local_title", "local_continue"):
                local_steps[outcome] += 1
                continue
            if outcome == "cancelled":
                cancelled_steps += 1
            if e.get("new_user"):
                user_messages += 1
                cur_shell_streak = 0
            if e.get("repeated_shell"):
                repeated_shell_steps += 1
            tools = e.get("tools") or []
            if len(tools) == 1 and tools[0] in SHELL_TOOLS:
                single_shell_steps += 1
                cur_shell_streak += 1
                if cur_shell_streak > max_shell_streak:
                    max_shell_streak = cur_shell_streak
            else:
                cur_shell_streak = 0

    serve_requests = sum(v for k, v in by_caller.items() if k in SERVE_CALLERS)
    return {
        "requests": requests,
        "serve_requests": serve_requests,
        "by_caller": dict(by_caller),
        "retries": dict(retries),
        "retries_total": sum(retries.values()),
        "results": dict(results),
        "user_messages": user_messages,
        "requests_per_user_message": round(serve_requests / user_messages, 2) if user_messages else None,
        "steps": steps,
        "local_steps": dict(local_steps),
        "cancelled_steps": cancelled_steps,
        "single_shell_steps": single_shell_steps,
        "max_shell_streak": max_shell_streak,
        "repeated_shell_steps": repeated_shell_steps,
    }


def _bucket_key(ts, period):
    dt = datetime.datetime.fromtimestamp(float(ts)).astimezone()
    if period == "week":
        iso = dt.isocalendar()
        return "%d-W%02d" % (iso[0], iso[1])
    return dt.strftime("%Y-%m-%d")


def format_stats(log_path=None, days=7, now=None):
    """Format a human-readable daily and weekly stats report."""
    now = time.time() if now is None else float(now)
    since = now - max(1, int(days)) * 86400
    entries = read_entries(log_path=log_path, since_ts=since)
    if not entries:
        return "No requests logged in the last %d days (%s)." % (days, log_path or config.REQUESTS_LOG)

    overall = summarize(entries)
    lines = ["fuv-gemini stats (last %d days)" % days, ""]
    rpm = ("%.2f" % overall["requests_per_user_message"]) if overall["requests_per_user_message"] is not None else "-"
    lines.append("Requests: %d  |  User messages: %d  |  Requests/message: %s" % (
        overall["requests"], overall["user_messages"], rpm))
    if overall["by_caller"]:
        parts = ["%s=%d" % (k, v) for k, v in sorted(overall["by_caller"].items(), key=lambda x: (-x[1], x[0]))]
        lines.append("By caller: " + ", ".join(parts))
    if overall["retries"]:
        parts = ["%s=%d" % (k, v) for k, v in sorted(overall["retries"].items(), key=lambda x: (-x[1], x[0]))]
        lines.append("Retries (%d): %s" % (overall["retries_total"], ", ".join(parts)))
    else:
        lines.append("Retries: 0")
    lines.append("Single-shell steps: %d (max in a row: %d)  |  Repeated shell: %d" % (
        overall["single_shell_steps"], overall["max_shell_streak"], overall["repeated_shell_steps"]))
    if overall["local_steps"] or overall["cancelled_steps"]:
        extra = ["%s=%d" % (k, v) for k, v in sorted(overall["local_steps"].items())]
        if overall["cancelled_steps"]:
            extra.append("cancelled=%d" % overall["cancelled_steps"])
        lines.append("Other serve steps: " + ", ".join(extra))

    for title, period in (("By day", "day"), ("By week", "week")):
        buckets = collections.defaultdict(list)
        for e in entries:
            buckets[_bucket_key(e.get("ts", now), period)].append(e)
        lines.extend(["", title + ":"])
        for key in sorted(buckets):
            s = summarize(buckets[key])
            r = ("%.2f" % s["requests_per_user_message"]) if s["requests_per_user_message"] is not None else "-"
            lines.append("  %-10s  req=%-4d  msgs=%-3d  req/msg=%-5s  retries=%-3d  1-shell=%-3d (streak %d)  repeat-shell=%d" % (
                key, s["requests"], s["user_messages"], r, s["retries_total"],
                s["single_shell_steps"], s["max_shell_streak"], s["repeated_shell_steps"]))
    return "\n".join(lines)
