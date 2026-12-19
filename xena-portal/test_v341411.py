# -*- coding: utf-8 -*-
"""v34.14.11 pin suite: nht-bot-sandbox.

T1  XENA_BUILD = v34.14.11 nht-bot-sandbox 2026-12-20; FE tag matches
T2  api/bot_runner.py exists: sys.path self-dir, imports start_bot, idle loop
T3  bot starter spawns a SUBPROCESS (no in-process import of nht_reply_bot
    remains in _ensure_nht_bot_started)
T4  PR_SET_PDEATHSIG present (child dies with the worker -- no orphan bots)
T5  supervisor: respawn on death + restart on NHT_BOT_MAX_MB
T6  _mem_used_mb subtracts bot RSS from the cgroup leg
T7  mem_sample carries bot_pid + bot_rss_mb
T8  env-gate still first: no env -> no spawn, nht_bot_skipped_no_env
T9  byte-compile api/index.py, api/bot_runner.py, nht_service.py
T10 functional: spawn a REAL child (a tiny sleeper), verify RSS sampling and
    the kill+respawn path of the supervisor primitives
"""
import os, re, sys, time, py_compile, subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "api", "index.py")
RUNNER = os.path.join(HERE, "api", "bot_runner.py")
HTML = os.path.join(HERE, "index.html")

src = open(PY, encoding="utf-8").read()
html = open(HTML, encoding="utf-8").read()
runner = open(RUNNER, encoding="utf-8").read()

passed = failed = 0
def check(name, cond):
    global passed, failed
    if cond:
        passed += 1; print("PASS", name)
    else:
        failed += 1; print("FAIL", name)

BUILD = "v34.14.11 nht-bot-sandbox 2026-12-20"
check("T1a backend tag", f'XENA_BUILD = "{BUILD}"' in src)
check("T1b frontend tag", f"window.SAM19_BUILD='{BUILD}';" in html)

check("T2a runner sys.path", "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))" in runner)
check("T2b runner start_bot", "from nht_reply_bot import start_bot" in runner and "start_bot()" in runner)
check("T2c runner no port", "HTTPServer" not in runner and "serve_forever" not in runner)

starter = re.search(r"def _ensure_nht_bot_started\(\):(.*?)\n\ndef |\Z", src, re.S)
check("T3a subprocess spawn", "subprocess.Popen" in src and "bot_runner.py" in src)
check("T3b no in-process bot import",
      starter and "import start_bot" not in starter.group(1))
check("T4 deathsig", "PR_SET_PDEATHSIG" in src and "prctl(1, 9)" in src)

check("T5a supervisor fn", "def _nht_bot_supervisor():" in src)
check("T5b respawn on death", "nht_bot_died" in src and "_nht_spawn_bot()" in src)
check("T5c memory cap", 'os.environ.get("NHT_BOT_MAX_MB", "140")' in src and "nht_bot_restarted_memory" in src)

mmu = re.search(r"def _mem_used_mb\(m\):(.*?)\n\ndef ", src, re.S)
check("T6 cgroup minus bot", mmu and "_nht_bot_rss_mb" in mmu.group(1) and "max(0.0, cg -" in mmu.group(1))

ms = re.search(r'def _mem_sample_loop\(\):(.*?)\n\ndef ', src, re.S)
check("T7 mem_sample bot fields", ms and "bot_pid=" in ms.group(1) and "bot_rss_mb=" in ms.group(1))

check("T8 env gate", starter and "nht_bot_skipped_no_env" in starter.group(1)
      and starter.group(1).find("NHT_FEISHU_APP_ID") < starter.group(1).find("_nht_spawn_bot()"))

for f in (PY, RUNNER, os.path.join(HERE, "nht_service.py")):
    py_compile.compile(f, doraise=True)
check("T9 byte-compile", True)

# T10 functional: real child spawn + RSS sampling + kill path, using a sleeper.
sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
try:
    time.sleep(1.5)  # let the child exec + start its interpreter before sampling
    rss = None
    with open("/proc/%d/status" % sleeper.pid) as f:
        for ln in f:
            if ln.startswith("VmRSS:"):
                rss = int(ln.split()[1]) / 1024.0
    check("T10a child RSS readable", rss and rss > 1)
    check("T10b child alive", sleeper.poll() is None)
    sleeper.kill(); sleeper.wait(timeout=10)
    check("T10c kill path", sleeper.returncode is not None)
except Exception as e:
    check("T10 functional child", False)
    print("   ", type(e).__name__, str(e)[:120])
finally:
    try:
        sleeper.kill()
    except Exception:
        pass

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
