"""Local request and serve-step logging and `fuv-gemini stats` reporting.

Privacy: only counts, timings, known model/tool labels, and fixed-list reason/result codes are ever
written. Prompts, replies, tool arguments, file paths, raw error text, emails, and FUV ids never
reach the log."""
import collections, contextlib, datetime, json, math, os, tempfile, threading, time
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
# What a serve step answers: a message the person typed, a tool's result, or something OpenCode or an agent sent.
STEP_STARTS = frozenset({
    "typed", "tool", "background", "summary", "after_summary", "continue", "notice", "subagent", "title", "unknown",
})
SHELL_TOOLS = frozenset({"shell", "bash"})
SERVE_CALLERS = frozenset({"serve", "picture_look", "picture_zoom"})
KNOWN_TOOLS = frozenset({
    "shell", "bash", "read", "write", "edit", "glob", "grep", "list", "search",
    "question", "subagent", "task", "webfetch", "websearch", "execute",
    "apply_patch", "patch", "multiedit", "batch", "codesearch", "skill", "plan_enter", "plan_exit", "invalid",
    "todoread", "todowrite", "todo_read", "todo_write", "lsp",
    "zoom_picture", "run", "check", "web_search",
    "read_file", "write_file", "edit_file", "list_files", "grep_files", "find_files",
})


def _clean_model(model):
    if not model:
        return "default"
    s = str(model).strip()
    if s in config.ALIASES:
        return s
    for alias, full in config.ALIASES.items():
        if full and s == full:
            return alias
    return "other"


def _clean_tool(name):
    if isinstance(name, str) and name in KNOWN_TOOLS:
        return name
    return "other"


def _valid_ts(val):
    try:
        ts = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(ts):
        return None
    try:
        datetime.datetime.fromtimestamp(ts)
    except (ValueError, OverflowError, OSError):
        return None
    return ts


def _try_lock(fd):
    """Take the lock now, or raise OSError when another process holds it."""
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(fd):
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def _file_lock(path):
    """Lock out this process's threads and other processes (sidecar .lock file) around append/trim.
    Waits REQUESTS_LOG_LOCK_WAIT at most, then raises: losing a log line is better than stalling a request."""
    deadline = time.monotonic() + config.REQUESTS_LOG_LOCK_WAIT
    if not _LOCK.acquire(timeout=config.REQUESTS_LOG_LOCK_WAIT):
        raise TimeoutError("log is busy")
    try:
        fd = os.open(path + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            while True:
                try:
                    _try_lock(fd)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.01)
            try:
                yield
            finally:
                _unlock(fd)
        finally:
            os.close(fd)
    finally:
        _LOCK.release()


def _needs_trim(path, cutoff):
    try:
        size = os.path.getsize(path)
    except OSError:
        return False
    if size > config.REQUESTS_LOG_MAX_BYTES:
        return True
    if size == 0:
        return False
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            first = f.readline()
        if not first:
            return False
        obj = json.loads(first)
        ts = _valid_ts(obj.get("ts")) if isinstance(obj, dict) else None
        return ts is None or ts < cutoff
    except (OSError, ValueError):
        return True


def _trim_if_needed(path, now):
    """Drop old lines once the log passes a limit. Trims a bit below both limits (80% of the size, one day
    less), so a full log is rewritten now and then, not on every request."""
    cutoff = now - config.REQUESTS_LOG_MAX_DAYS * 86400
    if not _needs_trim(path, cutoff):
        return
    cutoff += 86400
    max_bytes = config.REQUESTS_LOG_MAX_BYTES * 8 // 10
    kept = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                ts = _valid_ts(obj.get("ts"))
                if ts is not None and ts >= cutoff:
                    kept.append(line)
        sizes = [len(x.encode("utf-8")) for x in kept]
        total = sum(sizes)
        drop = 0
        while total > max_bytes and drop < len(kept):
            total -= sizes[drop]
            drop += 1
        if drop:
            kept = kept[drop:]
        parent = os.path.dirname(path) or "."
        fd, tmp = tempfile.mkstemp(dir=parent, prefix=".requests-", suffix=".tmp")
        try:
            if os.name != "nt":
                try:
                    os.chmod(tmp, 0o600)
                except OSError:
                    pass
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.writelines(kept)
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError:
        pass


def _number(val, low, kind=float):
    try:
        return max(low, kind(val))
    except (TypeError, ValueError, OverflowError):
        return low


def _append(entry, log_path=None):
    path = log_path or config.REQUESTS_LOG
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        line = json.dumps(entry, separators=(",", ":")) + "\n"
        with _file_lock(path):
            fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8", newline="\n") as f:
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
        "attempt": _number(attempt, 1, int),
        "retry_reason": retry_reason if retry_reason in RETRY_REASONS else None,
        "result": result if result in RESULTS else "error",
        "seconds": round(_number(seconds, 0.0), 2),
    }
    _append(entry, log_path=log_path)


def log_step(model, tools, *, step, start="unknown", repeated_shell=False, outcome="ok", seconds=0.0, repo_map=False, log_path=None):
    """Append one serve step record. Only known tool names (never args) are recorded. Never raises."""
    names = [_clean_tool(t) for t in (tools or []) if isinstance(t, str) and t]
    entry = {
        "kind": "step",
        "ts": round(time.time(), 2),
        "caller": "serve",
        "model": _clean_model(model),
        "step": str(step)[:32] if step else None,
        "tools": names,
        "start": start if start in STEP_STARTS else "unknown",
        "new_user": start == "typed",
        "repeated_shell": bool(repeated_shell),
        "repo_map": None if repo_map is None else bool(repo_map),
        "outcome": outcome if outcome in STEP_OUTCOMES else "error",
        "seconds": round(_number(seconds, 0.0), 2),
    }
    _append(entry, log_path=log_path)


def read_entries(log_path=None, since_ts=0.0):
    path = log_path or config.REQUESTS_LOG
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                ts = _valid_ts(obj.get("ts"))
                if ts is not None and ts >= since_ts:
                    obj["ts"] = ts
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
    starts = collections.Counter()
    cancelled_steps = 0
    single_shell_steps = 0
    max_shell_streak = 0
    cur_shell_streak = 0
    repeated_shell_steps = 0
    mapped_steps = 0
    mapped_user_messages = 0
    unmapped_steps = 0
    unmapped_user_messages = 0

    valid = [(ts, e) for e in entries if isinstance(e, dict) for ts in (_valid_ts(e.get("ts")),) if ts is not None]
    for _ts, e in sorted(valid, key=lambda x: x[0]):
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
            if isinstance(e.get("start"), str):     # entries from before it was logged have none
                starts[e["start"]] += 1
            if outcome in ("local_title", "local_continue"):
                local_steps[outcome] += 1
                continue
            if outcome == "cancelled":
                cancelled_steps += 1
            if e.get("start") != "summary":
                rmap = e.get("repo_map", False)
                if rmap is True:
                    mapped_steps += 1
                    if e.get("new_user"):
                        mapped_user_messages += 1
                elif rmap is False:
                    unmapped_steps += 1
                    if e.get("new_user"):
                        unmapped_user_messages += 1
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
        "starts": dict(starts),
        "cancelled_steps": cancelled_steps,
        "single_shell_steps": single_shell_steps,
        "max_shell_streak": max_shell_streak,
        "repeated_shell_steps": repeated_shell_steps,
        "mapped_steps": mapped_steps,
        "mapped_user_messages": mapped_user_messages,
        "unmapped_steps": unmapped_steps,
        "unmapped_user_messages": unmapped_user_messages,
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
    lines.append("Requests: %d (%d from OpenCode)  |  User messages: %d  |  Requests/message: %s" % (
        overall["requests"], overall["serve_requests"], overall["user_messages"], rpm))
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
    if overall["starts"]:
        parts = ["%s=%d" % (k, v) for k, v in sorted(overall["starts"].items(), key=lambda x: (-x[1], x[0]))]
        lines.append("Steps started by: " + ", ".join(parts))
    if overall["mapped_steps"]:
        m_rpm = ("%.2f" % (overall["mapped_steps"] / overall["mapped_user_messages"])) if overall["mapped_user_messages"] else "-"
        u_rpm = ("%.2f" % (overall["unmapped_steps"] / overall["unmapped_user_messages"])) if overall["unmapped_user_messages"] else "-"
        lines.append("Repo map: on=%d steps (%s/msg)  |  off=%d steps (%s/msg)" % (
            overall["mapped_steps"], m_rpm, overall["unmapped_steps"], u_rpm))
    if overall["local_steps"] or overall["cancelled_steps"]:
        extra = ["%s=%d" % (k, v) for k, v in sorted(overall["local_steps"].items())]
        if overall["cancelled_steps"]:
            extra.append("cancelled=%d" % overall["cancelled_steps"])
        lines.append("Other serve steps: " + ", ".join(extra))

    for title, period in (("By day", "day"), ("By week", "week")):
        buckets = collections.defaultdict(list)
        for e in entries:
            buckets[_bucket_key(e["ts"], period)].append(e)
        lines.extend(["", title + ":"])
        for key in sorted(buckets):
            s = summarize(buckets[key])
            r = ("%.2f" % s["requests_per_user_message"]) if s["requests_per_user_message"] is not None else "-"
            lines.append("  %-10s  req=%-4d  opencode=%-4d  msgs=%-3d  req/msg=%-5s  retries=%-3d  1-shell=%-3d (streak %d)  repeat-shell=%d" % (
                key, s["requests"], s["serve_requests"], s["user_messages"], r, s["retries_total"],
                s["single_shell_steps"], s["max_shell_streak"], s["repeated_shell_steps"]))
    return "\n".join(lines)
