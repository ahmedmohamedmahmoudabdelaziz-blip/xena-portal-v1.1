# -*- coding: utf-8 -*-
"""v34.14.14 pin suite: nht-bot-spawn-fix.

LIVE DIAGNOSIS after v34.14.13 deploy: /api/health nht block showed
{bot_age_s counting, restarts:0, spawn_failures:0, last_error:null,
bot_pid:null} -- the supervisor was WEDGED inside Popen(preexec_fn): fork
from the multithreaded gthread worker copies glibc malloc/dlopen locks held
by other threads, the child hangs inside the preexec ctypes call, and the
parent blocks on the error pipe forever. No exception -> no fallback ->
bot permanently dead. This was ALSO the original v34.14.11 outage (the
first spawn ran inside a gthread request thread with preexec).

Fix: NO preexec_fn anywhere. The parent-death guarantee moved INSIDE
bot_runner.py (child sets PR_SET_PDEATHSIG itself after exec + ppid
watchdog thread + exit(4) if already reparented at start).

T1  build tags v34.14.14 (BE + FE)
T2  spawn uses NO preexec_fn (regression lock: the string is gone)
T3  bot_runner: pdeathsig in child + ppid watchdog + exit(4) reparented
T4  v34.14.13 carries forward: cap 220/3-sample hysteresis, max-age self-heal,
    crash-loop backoff, health nht block, heartbeat, runner exit(3) no-env,
    supervisor does all spawning
T5  byte-compile all four python files
T6  functional: bot_runner without env exits 3 fast
T7  functional: plain spawn (the exact worker path) + RSS + kill
"""
import os, re, sys, time, py_compile, subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "api", "index.py")
RUNNER = os.path.join(HERE, "api", "bot_runner.py")
BOT = os.path.join(HERE, "api", "nht_reply_bot.py")
HTML = os.path.join(HERE, "index.html")

src = open(PY, encoding="utf-8").read()
html = open(HTML, encoding="utf-8").read()
runner = open(RUNNER, encoding="utf-8").read()
bot = open(BOT, encoding="utf-8").read()

passed = failed = 0
def check(name, cond):
    global passed, failed
    if cond:
        passed += 1; print("PASS", name)
    else:
        failed += 1; print("FAIL", name)

BUILD = "v34.14.14 nht-bot-spawn-fix 2026-12-20"
check("T1a backend tag", f'XENA_BUILD = "{BUILD}"' in src)
check("T1b frontend tag", f"window.SAM19_BUILD='{BUILD}';" in html)

check("T2a no preexec_fn call in worker", "preexec_fn=" not in src)
spawner = re.search(r"def _nht_spawn_bot\(\):(.*?)\n\ndef ", src, re.S)
check("T2b single plain Popen",
      spawner and spawner.group(1).count("subprocess.Popen") == 1
      and "Popen([sys.executable, _runner])" in spawner.group(1))
check("T2c spawn failure still tracked",
      spawner and "_nht_bot_spawn_failures += 1" in spawner.group(1)
      and "_nht_bot_last_error" in spawner.group(1))

check("T3a runner pdeathsig in child",
      "prctl(1, 9)" in runner and "PR_SET_PDEATHSIG" in runner)
check("T3b runner ppid watchdog",
      "def _parent_watch" in runner and "os.getppid() != _PPID" in runner)
check("T3c runner reparented exit", "SystemExit(4)" in runner)
check("T3d runner exit(3) no env", "SystemExit(3)" in runner)

check("T4a cap 220", 'os.environ.get("NHT_BOT_MAX_MB", "220")' in src)
check("T4b kill samples", 'os.environ.get("NHT_BOT_KILL_SAMPLES", "3")' in src
      and "_over_cap >= _NHT_BOT_KILL_SAMPLES" in src)
check("T4c max age", 'os.environ.get("NHT_BOT_MAX_AGE_SECONDS", "1800")' in src
      and "nht_bot_restarted_age" in src)
sup = re.search(r"def _nht_bot_supervisor\(\):(.*?)\n\ndef |\Z", src, re.S)
check("T4d crash-loop backoff",
      sup and "if _lived < 20:" in sup.group(1)
      and "min(30 * (2 ** _nht_bot_spawn_failures), 600)" in sup.group(1))
starter = re.search(r"def _ensure_nht_bot_started\(\):(.*?)\n\ndef ", src, re.S)
check("T4e ensure spawns nothing",
      starter and "_nht_spawn_bot(" not in starter.group(1)
      and "nht_bot_skipped_no_env" in starter.group(1))
check("T4f health nht block", '"nht": _nht_bot_status(),' in src)
check("T4g heartbeat", 'NHT_BOT_HEARTBEAT", "/tmp/nht_bot_heartbeat.json"' in bot)
poll = re.search(r"def poller_loop\(self\):(.*?)\n    def ", bot, re.S)
check("T4h heartbeat per cycle",
      poll and "HEARTBEAT_PATH" in poll.group(1) and "json.dump" in poll.group(1))
mmu = re.search(r"def _mem_used_mb\(m\):(.*?)\n\ndef ", src, re.S)
check("T4i cgroup minus bot",
      mmu and "_nht_bot_rss_mb" in mmu.group(1) and "max(0.0, cg -" in mmu.group(1))

for f in (PY, RUNNER, BOT, os.path.join(HERE, "nht_service.py")):
    py_compile.compile(f, doraise=True)
check("T5 byte-compile", True)

# T6 functional: bot_runner WITHOUT env must exit code 3 quickly.
env = {k: v for k, v in os.environ.items()
       if k not in ("NHT_FEISHU_APP_ID", "NHT_FEISHU_APP_SECRET")}
try:
    r = subprocess.run([sys.executable, RUNNER], env=env, timeout=90,
                       capture_output=True)
    check("T6 runner exits 3 without env", r.returncode == 3)
except subprocess.TimeoutExpired:
    check("T6 runner exits 3 without env", False)
    print("    runner hung instead of exiting")

# T7 functional: plain spawn -- the exact worker path -- plus RSS + kill.
try:
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    time.sleep(1.5)
    check("T7a plain spawn works", p.poll() is None)
    rss = None
    with open("/proc/%d/status" % p.pid) as f:
        for ln in f:
            if ln.startswith("VmRSS:"):
                rss = int(ln.split()[1]) / 1024.0
    check("T7b child RSS readable", rss and rss > 1)
    p.kill(); p.wait(timeout=10)
    check("T7c kill path", p.returncode is not None)
except Exception as e:
    check("T7 plain spawn", False)
    print("   ", type(e).__name__, str(e)[:120])

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
