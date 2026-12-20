# -*- coding: utf-8 -*-
"""v34.14.16 pin suite: nht-bot-fast-ack (bot latency fixes).

USER REPORT (2026-12-20, with Render logs): (1) DONE reaction on replies
takes many seconds; (2) Approve/Reject click shows "server timeout" while
checking the card image; (3) Confirm click feels slow. Code read showed
WHY: on_message did up to ~8 SEQUENTIAL Feishu API calls (Base search ->
record GET -> contact -> note GET+PUT -> reaction) before reacting, and
on_card_action waited on a live Base GET inside the callback window.

Fixes: DONE reaction FIRST (writes to one background thread per message,
per-rid note lock); mid->rid cache (bot-sent cards + search hits);
fields cache TTL 30s + drop-on-write for the callback conflict check;
heartbeat now carries last_event_ts and /api/health exposes
last_event_age_s; bot RSS read failures are logged (throttled) instead
of swallowed.

Carried forward from v34.14.15: `import sys` inside _nht_spawn_bot
(the outage fix); no preexec_fn; supervisor-owned spawning; cap 220MB +
3-sample hysteresis; crash-loop backoff; max-age self-heal; heartbeat;
child pdeathsig + ppid watchdog in bot_runner.py.

T1  build tags v34.14.16 (BE + FE)
T2  spawn uses NO preexec_fn (regression lock: the string is gone)
T3  bot_runner: pdeathsig in child + ppid watchdog + exit(4) reparented
T4  v34.14.13 carries forward: cap 220/3-sample hysteresis, max-age self-heal,
    crash-loop backoff, health nht block, heartbeat, runner exit(3) no-env,
    supervisor does all spawning
T5  byte-compile all four python files
T6  functional: bot_runner without env exits 3 fast
T7  functional: plain spawn (the exact worker path) + RSS + kill
T8  THE v34.14.15 bug: `import sys` present inside _nht_spawn_bot (regression lock)
T9  functional: execute the spawner body verbatim -- sys.executable resolves
T10 THE v34.14.16 latency fixes: react-first ordering, mid cache, fields
    cache + drop-on-write, note lock, no late reaction in _attach_image
T11 health/event visibility: last_event_ts in heartbeat, last_event_age_s
    in /api/health, bot RSS read failures logged throttled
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

BUILD = "v34.14.16 nht-bot-fast-ack 2026-12-20"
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

# T8 THE bug: `import sys` must be inside _nht_spawn_bot. A module-level
# grep is not enough -- the import has to be in scope where sys.executable
# is used. Check the spawner body itself.
check("T8a import sys inside spawner",
      spawner and re.search(r"^\s+import sys\b", spawner.group(1), re.M))
check("T8b spawner body has sys.executable AFTER the import",
      spawner and spawner.group(1).find("import sys") != -1
      and spawner.group(1).find("import sys")
      < spawner.group(1).find("sys.executable"))

# T9 functional: exec the spawner body in a namespace that has everything
# EXCEPT sys -- it must not raise NameError anymore. This is the exact
# failure mode that killed the bot: body ran with no `sys` in scope.
try:
    body = spawner.group(1)
    ns = {"os": os, "time": time, "logger": type("L", (), {
              "info": staticmethod(lambda *a, **k: None),
              "warning": staticmethod(lambda *a, **k: None)})(),
          "__file__": PY,
          "_nht_bot_proc": None, "_nht_bot_spawn_ts": 0.0,
          "_nht_bot_restarts": 0, "_nht_bot_spawn_failures": 0,
          "_nht_bot_last_error": ""}
    # indent the body under a def so globals decls are legal, then call it
    wrapped = "def _spawn():" + body + "\n"
    exec(compile(wrapped, "<spawner>", "exec"), ns)
    # swap in a stub Popen so no real child spawns; verify it is reached
    import subprocess as _sp
    calls = {}
    real_popen = _sp.Popen
    class _StubP:
        def __init__(self, args):
            calls["args"] = args
            self.pid = 4242
    _sp.Popen = _StubP
    try:
        ns["_spawn"]()
    finally:
        _sp.Popen = real_popen
    check("T9a spawner body runs without NameError", True)
    check("T9b Popen reached with sys.executable",
          calls.get("args", [None])[0] == sys.executable
          and calls.get("args", [None, None])[1].endswith("bot_runner.py"))
except NameError as e:
    check("T9 spawner body runs without NameError", False)
    print("    NameError:", e)
except Exception as e:
    check("T9 spawner body runs without NameError", False)
    print("   ", type(e).__name__, str(e)[:120])

# ---- T10: the v34.14.16 latency fixes -------------------------------------
omsg = re.search(r"def on_message\(self.*?\):(.*?)\n    def ", bot, re.S)
check("T10a on_message exists", bool(omsg))
body = omsg.group(1)
check("T10b reaction BEFORE async writes",
      "add_reaction(mid)" in body and "_record_reply_async" in body
      and body.find("add_reaction(mid)") < body.find("_record_reply_async"))
check("T10c no Base write before reaction",
      body.find("_append_note") == -1 or
      body.find("_append_note") > body.find("add_reaction(mid)"))
check("T10d no name resolution before reaction",
      "_actor_name" not in body)  # moved into the background thread

async_fn = re.search(r"def _record_reply_async\(self.*?\):(.*?)(?:\n    def |\Z)", bot, re.S)
check("T10e async worker does note + attach",
      async_fn and "_append_note" in async_fn.group(1)
      and "_attach_image" in async_fn.group(1)
      and "_actor_name" in async_fn.group(1))

attach = re.search(r"def _attach_image\(self.*?\):(.*?)(?:\n    def |\Z)", bot, re.S)
check("T10f attach no longer reacts late",
      attach and "add_reaction" not in attach.group(1))

check("T10g mid cache + seeded at send",
      "_mid_cache_put" in bot and "self._mid_cache_put(mid, rid)" in bot)
rbm = re.search(r"def _record_by_card_msg\(self.*?\):(.*?)(?:\n    def |\Z)", bot, re.S)
check("T10h reply lookup cache-first",
      rbm and "self._mid_cache.get(message_id)" in rbm.group(1)
      and rbm.group(1).find("_mid_cache.get") < rbm.group(1).find("search_records"))

check("T10i fields cache + fast getter",
      "_FIELDS_CACHE_TTL" in bot and "def _get_record_fields_fast" in bot
      and "_fields_cache.pop" in bot)
oca = re.search(r"def on_card_action\(self.*?\):(.*?)(?:\n    def |\Z)", bot, re.S)
check("T10j callback uses cache-first read",
      oca and "_get_record_fields_fast(rid)" in oca.group(1))
check("T10k writes drop the fields cache",
      "_update_drop_cache" in bot
      and "self.api.update_record = _update_drop_cache" in bot)

anote = re.search(r"def _append_note\(self.*?\):(.*?)(?:\n    def |\Z)", bot, re.S)
check("T10l note append serialized per rid",
      anote and "with self._note_lock(rid):" in anote.group(1))

# ---- T11: health / event visibility ----------------------------------------
poll2 = re.search(r"def poller_loop\(self\):(.*?)\n    def ", bot, re.S)
check("T11a heartbeat carries last_event_ts",
      poll2 and '"last_event_ts": self._last_event_ts' in poll2.group(1))
check("T11b health exposes last_event_age_s",
      '"last_event_age_s": _evt_age' in src)
check("T11c rss read failure logged",
      "nht_bot_rss_read_failed" in src and "_nht_rss_fail_log_ts" in src)
check("T11d event ts touched in handlers",
      "self._last_event_ts = time.time()" in bot)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
