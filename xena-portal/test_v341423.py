# -*- coding: utf-8 -*-
"""v34.14.23 pin suite: nht-bot-lark-lite (lean lark-oapi import).

Root cause of the usage-time restarts (found by measurement): the NHT bot
child sat at ~234MB RSS almost entirely because `import lark_oapi`
executes the package __init__, which imports ~10,000 generated service
modules (+145-174MB). Worker ~150MB + bot ~234MB + overhead left only
~120MB of headroom under the 512MB cgroup, so any request spike (AI
chat, data reload +160MB peak) OOM-killed the instance -- which is why
restarts followed USAGE and card clicks showed "callback service not
online" (a restart in progress).

Fix (nht_reply_bot.py): _load_lark_lite() loads ONLY the websocket
client, the two event models and a ~30-line dispatcher replacing the
giant EventDispatcherHandler; on ANY failure it falls back to the full
SDK import. Measured here (lark-oapi 1.7.1): LARK_LITE=True, import
delta ~18MB.

Fix (api/index.py): build tag v34.14.23; bot kill-cap default
320 -> 160MB (bot is ~60MB now; 160 still kills a runaway).

T1  build tag (backend); frontend intentionally unchanged
T2  index.py cap default 160 + comment
T3  bot lite-shim static anchors
T4  byte-compile
T5  FUNCTIONAL: lean import on the installed SDK (LARK_LITE, delta < 60MB)
T6  FUNCTIONAL: shim dispatcher routes simulated message + card frames,
    ignores unknown events, ws.Client constructs
T7  carried invariants (supervisor globals, probe fields, mallopt)
"""
import os, re, sys, json, resource, py_compile, importlib.util

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "api", "index.py")
BOT = os.path.join(HERE, "api", "nht_reply_bot.py")
RUNNER = os.path.join(HERE, "api", "bot_runner.py")
HTML = os.path.join(HERE, "index.html")

src = open(PY, encoding="utf-8").read()
bot = open(BOT, encoding="utf-8").read()
html = open(HTML, encoding="utf-8").read()

passed = failed = 0
def check(name, cond):
    global passed, failed
    if cond:
        passed += 1; print("PASS", name)
    else:
        failed += 1; print("FAIL", name)

check("T1a backend tag", 'XENA_BUILD = "v34.14.23 nht-bot-lark-lite 2026-12-21"' in src)
check("T1b frontend tag carried at v34.14.22 (HTML unchanged)",
      "window.SAM19_BUILD='v34.14.22 nht-bot-supervisor-globals 2026-12-20';" in html)

check("T2a cap default 160",
      '_NHT_BOT_MAX_MB = float(os.environ.get("NHT_BOT_MAX_MB", "160"))' in src)
check("T2b cap comment cites ~60MB bot", "~60MB" in src and "160" in src)

check("T3a shim present", "def _load_lark_lite():" in bot)
check("T3b shim skips package __init__ via stub path module",
      '_types.ModuleType("lark_oapi")' in bot and "pkg.__path__ = [root]" in bot)
check("T3c shim replaces dispatcher_handler",
      '"lark_oapi.event.dispatcher_handler"' in bot and
      "_stub.EventDispatcherHandler = _Dispatcher" in bot)
check("T3d dispatcher routes exactly the two subscribed events",
      '"card.action.trigger"' in bot and '"im.message.receive_v1"' in bot)
check("T3e ws client call-site name matches SDK 1.7.1 (_do_without_validation)",
      "def _do_without_validation(self, payload):" in bot)
check("T3f fallback to full SDK present",
      "except Exception as _lite_err:" in bot and
      "import lark_oapi as lark" in bot and "LARK_LITE = False" in bot)
check("T3g models imported straight from files",
      "from lark_oapi.api.im.v1.model.p2_im_message_receive_v1 import P2ImMessageReceiveV1" in bot)
check("T3h no top-level heavy import left",
      not re.search(r"^import lark_oapi as lark\s*$", bot, re.M) or "LARK_LITE = False" in bot)

for p in (PY, BOT, RUNNER, os.path.join(HERE, "test_v341423.py")):
    try:
        py_compile.compile(p, doraise=True)
        check("T4 byte-compile " + os.path.basename(p), True)
    except Exception as e:
        check("T4 byte-compile " + os.path.basename(p) + " " + str(e), False)

# T5: real lean import on the installed SDK
before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
spec = importlib.util.spec_from_file_location("nht_bot_under_test", BOT)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
check("T5a LARK_LITE active", getattr(m, "LARK_LITE", None) is True)
check("T5b import delta < 60MB", (after - before) < 60.0)
check("T5c shim exposes ws / LogLevel / EventDispatcherHandler",
      hasattr(m.lark, "ws") and hasattr(m.lark, "LogLevel")
      and hasattr(m.lark, "EventDispatcherHandler"))

# T6: functional dispatcher routing
hits = []
def _on_msg(ev): hits.append(("msg", type(ev).__name__))
def _on_card(ev):
    hits.append(("card", type(ev).__name__))
    return m.P2CardActionTriggerResponse()
disp = (m.lark.EventDispatcherHandler.builder()
        .register_p2_im_message_receive_v1(_on_msg)
        .register_p2_card_action_trigger(_on_card)
        .build())
msg_frame = json.dumps({"schema": "2.0", "header": {"event_type": "im.message.receive_v1", "event_id": "e1"},
    "event": {"sender": {"sender_id": {"open_id": "ou_x"}},
              "message": {"message_id": "om_1", "chat_id": "oc_1",
                          "message_type": "text", "content": "{\"text\":\"hi\"}"}}}).encode()
card_frame = json.dumps({"event": {"operator": {"open_id": "ou_x"}, "token": "t1",
    "action": {"value": {"action": "approve", "record_id": "rec1"}}, "message_id": "om_2"},
    "header": {"event_type": "card.action.trigger"}}).encode()
r_msg = disp._do_without_validation(msg_frame)
r_card = disp._do_without_validation(card_frame)
r_unk = disp._do_without_validation(json.dumps({"header": {"event_type": "some.other"}, "event": {}}).encode())
check("T6a message frame -> P2ImMessageReceiveV1", ("msg", "P2ImMessageReceiveV1") in hits)
check("T6b card frame -> P2CardActionTrigger + response",
      ("card", "P2CardActionTrigger") in hits and isinstance(r_card, m.P2CardActionTriggerResponse))
check("T6c msg handler returns None", r_msg is None)
check("T6d unknown event ignored", r_unk is None)
cli = m.lark.ws.Client("fake_app_id", "fake_secret", event_handler=disp,
                       log_level=m.lark.LogLevel.INFO)
check("T6e ws.Client constructs with shim dispatcher", type(cli).__name__ == "Client")

# T7: carried invariants
check("T7a supervisor globals kept",
      "global _nht_bot_proc, _nht_bot_spawn_failures" in src)
check("T7b loop probe kept", '_nht_bot_last_error = "loop: %s"' in src)
check("T7c samples exposed", '"samples": _nht_bot_samples' in src)
check("T7d mallopt kept both", "mallopt(-8, 2)" in src and
      "mallopt(-8, 2)" in open(RUNNER, encoding="utf-8").read())
check("T7e spawn defer kept", "_HYDRATE_DONE.wait(timeout=240)" in src)
check("T7f spawner keeps local import sys",
      bool(re.search(r"def _nht_spawn_bot\(\):(.*?)(?=\ndef _|\Z)", src, re.S)) and
      "import sys" in re.search(r"def _nht_spawn_bot\(\):(.*?)(?=\ndef _|\Z)", src, re.S).group(1))

print("=" * 40)
print(f"v34.14.23 suite: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
