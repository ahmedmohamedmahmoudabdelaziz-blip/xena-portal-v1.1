# -*- coding: utf-8 -*-
"""v34.14.17 pin suite: nht-note-fail-notice (quality over speed).

USER QUESTION (2026-12-20): "what is the save failsss ??? ... i don't want
the speed come over the quality". Audit of the v34.14.16 react-first path
found ONE silent-failure hole: the DONE reaction fires first, then the
note append runs in the background -- and if that Base write failed, the
result was only logged. The user saw DONE and believed the reply was
saved. Image saves already spoke up on failure; note saves did not.

Fix: _append_note returns the update_record result; _record_reply_async
replies with a visible warning when the note write returns False, and
also on any unexpected exception in the background worker.

Carried forward: everything from v34.14.13..16 (import sys in spawner,
no preexec_fn, cap 220MB + hysteresis, backoff, max-age self-heal,
react-first ordering, mid/fields caches, drop-on-write, note lock).

T1  build tags v34.14.17 (BE + FE)
T2  _append_note returns the update_record result
T3  _record_reply_async warns the user on note-write failure
T4  _record_reply_async warns the user on background exception
T5  _attach_image failure notices intact (image path unchanged)
T6  byte-compile all four python files
T7  functional: fake bot with failing update_record -> warning reply sent
T8  functional: fake bot with ok update_record -> NO warning reply
"""
import os, re, sys, py_compile, types, threading

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "api", "index.py")
RUNNER = os.path.join(HERE, "api", "bot_runner.py")
BOT = os.path.join(HERE, "api", "nht_reply_bot.py")
HTML = os.path.join(HERE, "index.html")

src = open(PY, encoding="utf-8").read()
html = open(HTML, encoding="utf-8").read()
bot = open(BOT, encoding="utf-8").read()

passed = failed = 0
def check(name, cond):
    global passed, failed
    if cond:
        passed += 1; print("PASS", name)
    else:
        failed += 1; print("FAIL", name)

BUILD = "v34.14.17 nht-note-fail-notice 2026-12-20"
check("T1a backend tag", f'XENA_BUILD = "{BUILD}"' in src)
check("T1b frontend tag", f"window.SAM19_BUILD='{BUILD}';" in html)

anote = re.search(r"def _append_note\(self.*?\):(.*?)(?:\n    def |\Z)", bot, re.S)
check("T2a _append_note exists", bool(anote))
check("T2b returns update_record result",
      anote and "return self.api.update_record(rid, {FN_NOTE: new})" in anote.group(1))

async_fn = re.search(r"def _record_reply_async\(self.*?\):(.*?)(?:\n    def |\Z)", bot, re.S)
check("T3a async worker captures note result",
      async_fn and "note_ok = self._append_note(" in async_fn.group(1))
check("T3b warns on note failure",
      async_fn and "if not note_ok:" in async_fn.group(1)
      and "saving the note failed" in async_fn.group(1)
      and "self.api.reply_text(mid," in async_fn.group(1))
check("T4 warns on background exception",
      async_fn and 'log.warning("record reply %s failed: %s", rid, e)' in async_fn.group(1)
      and async_fn.group(1).rstrip().endswith(
          'self.api.reply_text(mid, "Received, but saving failed \\u2014 please resend or contact admin")'))

attach = re.search(r"def _attach_image\(self.*?\):(.*?)(?:\n    def |\Z)", bot, re.S)
check("T5a image save failure notice kept",
      attach and "Received, but saving failed" in attach.group(1))
check("T5b upload failure notice kept",
      attach and "Upload failed" in attach.group(1))

for p in (PY, RUNNER, BOT, os.path.join(HERE, "test_v341417.py")):
    try:
        py_compile.compile(p, doraise=True)
        check("T6 byte-compile " + os.path.basename(p), True)
    except Exception as e:
        check("T6 byte-compile " + os.path.basename(p) + " " + str(e), False)

# ---- T7/T8 functional: run the REAL _record_reply_async against fakes ----
def run_async(update_result):
    """Execute the real NHTBot._record_reply_async with stubbed deps.
    Returns list of reply texts sent."""
    # import the bot module with lark_oapi stubbed out
    sys.modules.setdefault("lark_oapi", types.ModuleType("lark_oapi"))
    import importlib.util
    lark = sys.modules["lark_oapi"]
    for name in ("Client", "WsClient"):
        if not hasattr(lark, name):
            setattr(lark, name, type(name, (), {}))
    api_pkg = types.ModuleType("lark_oapi.api")
    im_pkg = types.ModuleType("lark_oapi.api.im")
    v1_pkg = types.ModuleType("lark_oapi.api.im.v1")
    v1_pkg.P2ImMessageReceiveV1 = type("P2ImMessageReceiveV1", (), {})
    event_pkg = types.ModuleType("lark_oapi.event")
    cb_pkg = types.ModuleType("lark_oapi.event.callback")
    cbm_pkg = types.ModuleType("lark_oapi.event.callback.model")
    p2_pkg = types.ModuleType("lark_oapi.event.callback.model.p2_card_action_trigger")
    for n in ("CallBackCard", "CallBackToast", "P2CardActionTrigger", "P2CardActionTriggerResponse"):
        setattr(p2_pkg, n, type(n, (), {}))
    for mod in (api_pkg, im_pkg, v1_pkg, event_pkg, cb_pkg, cbm_pkg, p2_pkg):
        sys.modules.setdefault(mod.__name__, mod)
    lark.api = api_pkg; api_pkg.im = im_pkg; im_pkg.v1 = v1_pkg
    lark.event = event_pkg; event_pkg.callback = cb_pkg
    cb_pkg.model = cbm_pkg; cbm_pkg.p2_card_action_trigger = p2_pkg

    spec = importlib.util.spec_from_file_location("nht_bot_under_test", BOT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)

    bot_obj = m.NHTBot.__new__(m.NHTBot)  # skip __init__ (no network)
    replies = []
    class FakeAPI:
        def update_record(self, rid, flds):
            return update_result
        def reply_text(self, mid, text):
            replies.append(text)
            return True
    bot_obj.api = FakeAPI()
    bot_obj._name_cache = {}
    bot_obj._pending_lock = threading.Lock()
    bot_obj._note_locks = {}
    bot_obj._fields_cache = {}
    bot_obj._get_field = lambda rid, f: ""
    bot_obj._actor_name = lambda oid, rid=None, fields=None: "Tester"
    m.NHTBot._record_reply_async(
        bot_obj, "recX", "om_x", "hello", [], "ou_test", "2026-12-20 12:00 (UTC+8)")
    return replies

try:
    r_fail = run_async(False)
    check("T7 failing note write -> warning reply",
          any("saving the note failed" in t for t in r_fail))
except Exception as e:
    check("T7 functional run raised " + repr(e), False)

try:
    r_ok = run_async(True)
    check("T8 ok note write -> no warning reply", r_ok == [])
except Exception as e:
    check("T8 functional run raised " + repr(e), False)

print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
