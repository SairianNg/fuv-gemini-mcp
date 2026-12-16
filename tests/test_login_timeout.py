"""A sign-in that nobody finishes must not leave a process behind (gcloud on Windows is a .cmd that starts Python)."""
import os, subprocess, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from fuv_gemini import auth
d = tempfile.mkdtemp()
beat, child = os.path.join(d, "beat"), os.path.join(d, "child.py")
with open(child, "w") as f:
    f.write("import time\nfor i in range(60):\n    open(%r, 'w').write(str(i)); time.sleep(0.2)\n" % beat)
if sys.platform == "win32":
    cmd = os.path.join(d, "fake.cmd")
    with open(cmd, "w") as f:
        f.write('@echo off\n"%s" "%s"\n' % (sys.executable, child))
    auth.LOGIN_CMD = [cmd]
else:
    auth.LOGIN_CMD = [sys.executable, child]
auth.LOGIN_WAIT = 2
try:
    auth._run_login(dict(os.environ)); timed_out = False
except subprocess.TimeoutExpired:
    timed_out = True
started = os.path.exists(beat)
time.sleep(0.5); a = open(beat).read(); time.sleep(1); b = open(beat).read()
good = timed_out and started and a == b
print("PASS" if good else "FAIL", "timed-out sign-in leaves nothing running", (timed_out, started, a, b))
sys.exit(not good)
