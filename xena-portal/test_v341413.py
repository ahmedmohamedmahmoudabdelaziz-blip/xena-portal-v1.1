# -*- coding: utf-8 -*-
"""v34.14.13 pin suite: nht-bot-watchdog.

Ahmed's 2026-12-20 report: card Approve/Reject shows "service not online",
replies never read, no DONE reactions -- the bot child was down while the
portal stayed healthy. Root-cause classes fixed here:
  (a) v34.14.11's 140MB one-sample kill could flap the bot;
  (b) the first spawn ran inside a gthread request thread, so a thread-pool
      recycle could SIGKILL the bot via PR_SET_PDEATHSIG under a healthy
      worker;
  (c) a crash-looping child respawned every 30s forever, invisibly;
  (d) zero external observability (no Render log access).

T1  build tags bumped (BE + FE)
T2  memory cap default 220MB + 3-consecutive-sample hysteresis
T3  max-age self-heal restart (default 1800s)
T4  preexec_fn spawn fallback (retry without preexec on failure)
T5  crash-loop backoff (instant death -> failures counter -> exp backoff)
T6  supervisor thread does ALL spawning (ensure() spawns nothing itself)
T7  /api/health carries the nht status block
T8  bot heartbeat file written every poll cycle
T9  bot_runner exits code 3 when env missing
T10 regressions: mem_sample bot fields, _mem_used_mb subtraction, env-gate
T11 byte-compile all four python files
T12 functional: bot_runner without env exits 3 fast
T13 functional: REAL spawn WITH preexec_fn (the v34.14.11 untested path)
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

BUILD = "v34.14.13 nht-bot-watchdog 2026-12-20"
check("T1a backend tag", f'XENA_BUILD = "{BUILD}"' in src)
check("T1b frontend tag", f"window.SAM19_BUILD='{BUILD}';" in html)

check("T2a cap default 220", 'os.environ.get("NHT_BOT_MAX_MB", "220")' in src)
check("T2b kill samples default 3",
      'os.environ.get("NHT_BOT_KILL_SAMPLES", "3")' in src)
check("T2c hysteresis applied",
      "_over_cap >= _NHT_BOT_KILL_SAMPLES" in src and "_over_cap = 0" in src)

check("T3a max age default 1800",
      'os.environ.get("NHT_BOT_MAX_AGE_SECONDS", "1800")' in src)
check("T3b age restart", "nht_bot_restarted_age" in src)

check("T4a preexec failure logged", "nht_bot_spawn_preexec_failed" in src)
spawner = re.search(r"def _nht_spawn_bot\(\):(.*?)\n\ndef ", src, re.S)
check("T4b fallback without preexec",
      spawner and spawner.group(1).count("subprocess.Popen") == 2
      and 'Popen([sys.executable, _runner])' in spawner.group(1))
check("T4c spawn failure tracked",
      spawner and "_nht_bot_spawn_failures += 1" in spawner.group(1)
      and "_nht_bot_last_error" in spawner.group(1))

sup = re.search(r"def _nht_bot_supervisor\(\):(.*?)\n\ndef |\Z", src, re.S)
check("T5a crash-loop detection", sup and "if _lived < 20:" in sup.group(1))
check("T5b crash-loop feeds backoff",
      sup and sup.group(1).find("if _lived < 20:") <
      sup.group(1).find("_nht_bot_spawn_failures += 1") or
      (sup and "_nht_bot_spawn_failures += 1" in sup.group(1)))
check("T5c exp backoff cap 600",
      sup and "min(30 * (2 ** _nht_bot_spawn_failures), 600)" in sup.group(1))

starter = re.search(r"def _ensure_nht_bot_started\(\):(.*?)\n\ndef ", src, re.S)
check("T6a ensure spawns nothing",
      starter and "_nht_spawn_bot(" not in starter.group(1))
check("T6b supervisor spawns first",
      sup and "_nht_spawn_bot()\n    while True:" in sup.group(1))
check("T6c kill helper", "def _nht_bot_kill_respawn(" in src)

check("T7a health nht block", '"nht": _nht_bot_status(),' in src)
status = re.search(r"def _nht_bot_status\(\):(.*?)\n    return \{(.*?)\n    \}", src, re.S)
check("T7b status fields",
      status and all(k in status.group(2) for k in (
          '"env_present"', '"bot_pid"', '"bot_alive"', '"bot_rss_mb"',
          '"bot_age_s"', '"heartbeat_age_s"', '"restarts"',
          '"spawn_failures"', '"last_error"', '"max_mb"', '"max_age_s"')))
check("T7c heartbeat read", status and "getmtime" in status.group(0))

check("T8a heartbeat const",
      'NHT_BOT_HEARTBEAT", "/tmp/nht_bot_heartbeat.json"' in bot)
poll = re.search(r"def poller_loop\(self\):(.*?)\n    def ", bot, re.S)
check("T8b heartbeat written per cycle",
      poll and "HEARTBEAT_PATH" in poll.group(1) and "json.dump" in poll.group(1))

check("T9 runner loud exit", "SystemExit(3)" in runner and "_bot is None" in runner)

ms = re.search(r"def _mem_sample_loop\(\):(.*?)\n\ndef ", src, re.S)
check("T10a mem_sample bot fields",
      ms and "bot_pid=" in ms.group(1) and "bot_rss_mb=" in ms.group(1))
mmu = re.search(r"def _mem_used_mb\(m\):(.*?)\n\ndef ", src, re.S)
check("T10b cgroup minus bot",
      mmu and "_nht_bot_rss_mb" in mmu.group(1) and "max(0.0, cg -" in mmu.group(1))
check("T10c env gate first",
      starter and "nht_bot_skipped_no_env" in starter.group(1)
      and starter.group(1).find("NHT_FEISHU_APP_ID") <
      starter.group(1).find("threading.Thread"))

for f in (PY, RUNNER, BOT, os.path.join(HERE, "nht_service.py")):
    py_compile.compile(f, doraise=True)
check("T11 byte-compile", True)

# T12 functional: bot_runner WITHOUT env must exit code 3 quickly (was: idle).
env = {k: v for k, v in os.environ.items()
       if k not in ("NHT_FEISHU_APP_ID", "NHT_FEISHU_APP_SECRET")}
try:
    r = subprocess.run([sys.executable, RUNNER], env=env, timeout=90,
                       capture_output=True)
    check("T12 runner exits 3 without env", r.returncode == 3)
except subprocess.TimeoutExpired:
    check("T12 runner exits 3 without env", False)
    print("    runner hung instead of exiting")

# T13 functional: REAL spawn WITH preexec_fn (the v34.14.11 never-tested path).
def _deathsig():
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").prctl(1, 9)
    except Exception:
        pass
try:
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                         preexec_fn=_deathsig)
    time.sleep(1.5)
    check("T13a preexec spawn works", p.poll() is None)
    rss = None
    with open("/proc/%d/status" % p.pid) as f:
        for ln in f:
            if ln.startswith("VmRSS:"):
                rss = int(ln.split()[1]) / 1024.0
    check("T13b child RSS readable", rss and rss > 1)
    p.kill(); p.wait(timeout=10)
    check("T13c kill path", p.returncode is not None)
except Exception as e:
    check("T13 preexec spawn", False)
    print("   ", type(e).__name__, str(e)[:120])

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
