import io
import os
import re
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from fuv_gemini import config, repl

fails = []


def ok(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        fails.append(msg)


class FakeTTY(io.StringIO):
    def isatty(self):
        return True


class FakePipe(io.StringIO):
    def isatty(self):
        return False


def render_terminal(raw):
    """Simulate carriage-return overwrites to get the final visible lines."""
    lines = []
    buf = []
    pos = 0
    for ch in raw:
        if ch == "\r":
            pos = 0
        elif ch == "\n":
            lines.append("".join(buf).rstrip())
            buf = []
            pos = 0
        else:
            if pos < len(buf):
                buf[pos] = ch
            else:
                buf.append(ch)
            pos += 1
    if buf:
        tail = "".join(buf).rstrip()
        if tail:
            lines.append(tail)
    return lines


def run_chat(inputs, fake_agent, write=False, tty=True, tick=0.05):
    stream = FakeTTY() if tty else FakePipe()
    it = iter(inputs)
    prompts = []

    def fake_input(prompt=""):
        prompts.append(prompt)
        nxt = next(it)
        if isinstance(nxt, BaseException):
            raise nxt
        if isinstance(nxt, type) and issubclass(nxt, BaseException):
            raise nxt()
        return nxt

    apply_calls = []

    def fake_apply(folder, diff):
        apply_calls.append((folder, diff))
        return True, "applied"

    old_stdout = sys.stdout
    old_agent = repl.agent
    old_renew = repl.renew_if_old
    old_prefetch = repl.prefetch_token
    old_input = getattr(repl, "input", None)
    old_apply = repl.apply_diff
    old_tick = repl.TIMER_TICK
    old_data = config.DATA_DIR
    tmp_data = tempfile.mkdtemp()
    try:
        sys.stdout = stream
        repl.agent = fake_agent
        repl.renew_if_old = lambda: None
        repl.prefetch_token = lambda: None   # never the real gcloud
        repl.input = fake_input
        repl.apply_diff = fake_apply
        repl.TIMER_TICK = tick
        config.DATA_DIR = tmp_data
        repl.chat(folder=tmp_data, write=write)
    finally:
        sys.stdout = old_stdout
        repl.agent = old_agent
        repl.renew_if_old = old_renew
        repl.prefetch_token = old_prefetch
        if old_input is None:
            if hasattr(repl, "input"):
                delattr(repl, "input")
        else:
            repl.input = old_input
        repl.apply_diff = old_apply
        repl.TIMER_TICK = old_tick
        config.DATA_DIR = old_data
    return stream.getvalue(), prompts, apply_calls


# 1. _Waiter on TTY: draws thinking... Ns, resets N after step, clears cleanly, daemon thread stops
tty = FakeTTY()
w = repl._Waiter(stream=tty, tick=0.05)
w.start()
ok(w._thread is not None and w._thread.daemon, "timer thread is a daemon")
time.sleep(0.12)
w._since -= 3.0
time.sleep(0.08)
w.step("t1 read_file a.py")
time.sleep(0.12)
w.stop()
ok(not w._thread.is_alive(), "timer thread stops after stop()")
raw = tty.getvalue()
ok("\rthinking... " in raw, "TTY draws thinking... Ns with \\r")
step_idx = raw.index("  t1 read_file a.py\n")
before_step = raw[:step_idx]
after_step = raw[step_idx:]
ok(bool(re.search(r"thinking\.\.\. [3-9]s", before_step)), "timer advances seconds before step")
ok("thinking... 0s" in after_step, "timer N resets to 0s after step")
vis = render_terminal(raw)
ok(vis == ["  t1 read_file a.py"], "TTY waiting line cleared cleanly around step: %r" % (vis,))

# 2. _Waiter on non-TTY: never draws timer, never starts thread, steps still print
pipe = FakePipe()
w2 = repl._Waiter(stream=pipe, tick=0.02)
w2.start()
ok(w2._thread is None, "non-TTY does not start timer thread")
time.sleep(0.06)
w2.step("t1 list_dir .")
w2.stop()
praw = pipe.getvalue()
ok("thinking..." not in praw and "\r" not in praw, "non-TTY output has no timer or \\r")
ok(praw == "  t1 list_dir .\n", "non-TTY prints step cleanly: %r" % (praw,))

# 3. chat() on TTY: live timer, step line, and answer never mix on one line
def agent_with_step(task, folder, **kw):
    time.sleep(0.12)
    kw["progress"]("t1 read_file x.py")
    time.sleep(0.12)
    return {"result": "final", "answer": "all good", "turns": 1, "seconds": 1}

raw, prompts, _ = run_chat(["hello", "exit"], agent_with_step, write=False, tty=True, tick=0.04)
ok("\rthinking... " in raw, "chat() on TTY draws waiting timer")
vis = render_terminal(raw)
ok("  t1 read_file x.py" in vis, "step printed on its own line")
ok("all good" in vis, "answer printed cleanly")
ok(all("thinking..." not in line for line in vis), "no leftover thinking... text in visible lines: %r" % (vis,))

# 4. chat() on non-TTY: no timer drawn at all
raw, _, _ = run_chat(["hello", "exit"], agent_with_step, write=False, tty=False, tick=0.04)
ok("thinking..." not in raw and "\r" not in raw, "chat() on non-TTY stays clean")
ok("  t1 read_file x.py\n" in raw and "all good" in raw, "chat() on non-TTY still prints step and answer")

# 5. Ctrl+C while waiting in read mode: clears line, prints cancelled, keeps earlier history, returns to you>
seen_tasks = []
call_n = [0]

def agent_cancel_read(task, folder, **kw):
    seen_tasks.append(task)
    call_n[0] += 1
    if call_n[0] == 1:
        return {"result": "final", "answer": "first answer", "turns": 1, "seconds": 1}
    if call_n[0] == 2:
        time.sleep(0.12)
        raise KeyboardInterrupt()
    return {"result": "final", "answer": "third answer", "turns": 1, "seconds": 1}

raw, prompts, _ = run_chat(["first q", "cancel me", "third q", "exit"], agent_cancel_read, write=False, tty=True, tick=0.04)
vis = render_terminal(raw)
ok("\rthinking... " in raw, "timer drew before Ctrl+C in read mode")
ok("cancelled" in vis, "prints cancelled on Ctrl+C while waiting")
ok(all("thinking..." not in line for line in vis), "waiting line cleared before cancelled: %r" % (vis,))
ok(prompts == ["you> ", "you> ", "you> ", "you> "], "returns to you> after Ctrl+C: %r" % (prompts,))
ok(len(seen_tasks) == 3, "three agent calls made")
ok("first q" in seen_tasks[2] and "first answer" in seen_tasks[2], "earlier conversation preserved after Ctrl+C")
ok("cancel me" not in seen_tasks[2], "cancelled message not added to history")

# 6. Ctrl+C while waiting in write mode: prints cancelled, never offers to apply, returns to you>, not in history
write_tasks = []
write_n = [0]

def agent_cancel_write(task, folder, **kw):
    write_tasks.append(task)
    write_n[0] += 1
    if write_n[0] == 1:
        time.sleep(0.12)
        raise KeyboardInterrupt()
    return {"result": "final", "answer": "done", "turns": 1, "seconds": 1, "diff": "", "diffstat": "", "snapshot": "/tmp/s"}

raw, prompts, apply_calls = run_chat(["edit foo", "second edit", "exit"], agent_cancel_write, write=True, tty=True, tick=0.04)
vis = render_terminal(raw)
ok("cancelled" in vis, "write mode prints cancelled on Ctrl+C")
ok(all("thinking..." not in line for line in vis), "write mode clears waiting line on Ctrl+C")
ok(all("Apply to your real files" not in p for p in prompts), "write mode does not offer to apply after Ctrl+C")
ok(not apply_calls, "apply_diff not called after Ctrl+C")
ok(len(write_tasks) == 2 and "edit foo" not in write_tasks[1], "cancelled write message not added to history")

# 7. Ctrl+C at an empty you> prompt still leaves chat
raw, prompts, _ = run_chat([KeyboardInterrupt], agent_with_step, write=False, tty=True, tick=0.04)
vis = render_terminal(raw)
ok(prompts == ["you> "], "Ctrl+C at empty you> exits immediately")
ok("cancelled" not in vis, "Ctrl+C at empty you> does not print cancelled")

# 8. Error while waiting on TTY clears waiting line cleanly before printing error
def agent_err(task, folder, **kw):
    time.sleep(0.12)
    raise RuntimeError("boom")

raw, prompts, _ = run_chat(["oops", "exit"], agent_err, write=False, tty=True, tick=0.04)
vis = render_terminal(raw)
ok("error: boom" in vis, "error printed cleanly on its own line")
ok(all("thinking..." not in line for line in vis), "waiting line cleared before error: %r" % (vis,))

print("\n" + ("ALL PASS" if not fails else "FAILED (%d): %s" % (len(fails), fails)))
sys.exit(1 if fails else 0)
