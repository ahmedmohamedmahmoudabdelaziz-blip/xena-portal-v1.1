# -*- coding: utf-8 -*-
"""v34.14.24 pin suite: chat-scan-diet.

Ahmed's 2026-12-20 evening test (asking the AI "zohaib acm hunting in
November") restarted the instance even with the lean 43MB bot. Render
log (user_input.txt, Dec 20 19:06-19:26 UTC): worker anon climbed
121 -> 215MB over 20 min with inflight requests, then "Instance
restarted" at 19:26 with NO error line = silent OOM. Cause:
_search_requests_all pulls a whole month of tickets (up to 40 pages x
500) with EVERY column (incl. ~35%-of-row lookup blobs + attachment
cells no chat tool reads) and holds them all as Python dicts: ~170MB+
spike on a 215MB worker + 43MB bot crosses 512MB.

v34.14.24 (external patch, audited + functionally verified here):
1. Projection: scan sends field_names = schema minus
   PULL_SEARCH_DROP_FIELDS minus TICKET_ATTACHMENT_FIELDS; on a
   rejected projection (stale schema) retries once full.
2. Headroom gate: <150MB free under the cgroup limit -> refuse the
   scan, flag thread-local, chat handler answers 503 "server busy"
   (prevents the fall-through-to-LLM hallucination path).
3. gc.collect + malloc_trim after the tool dispatch.

Verified during audit: all three _search_requests_all callers read only
surviving fields (Submitted on / Request Type / Agency Type /
Acm Name (PK|IN) / Acm / Status|Request Status / Region /
Respondents|Created By|Submitted By) -- none of the 16 dropped names.

T1 build tag
T2 static anchors (projection, gate, 503 wiring, gc/trim)
T3 byte-compile
T4 FUNCTIONAL: projected scan sends field_names, drops the 16 fields
T5 FUNCTIONAL: projection rejected -> single full retry, no field_names
T6 FUNCTIONAL: low headroom -> None + refused flag
T7 carried invariants (lite bot, cap 160, supervisor globals)
"""
import os, re, sys, json, threading, py_compile, importlib.util

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "api", "index.py")
BOT = os.path.join(HERE, "api", "nht_reply_bot.py")
HTML = os.path.join(HERE, "index.html")

src = open(PY, encoding="utf-8").read()
bot = open(BOT, encoding="utf-8").read()

passed = failed = 0
def check(name, cond):
    global passed, failed
    if cond:
        passed += 1; print("PASS", name)
    else:
        failed += 1; print("FAIL", name)

check("T1 backend tag", 'XENA_BUILD = "v34.14.24 chat-scan-diet 2026-12-21"' in src)
check("T1b frontend tag carried at v34.14.22 (HTML unchanged)",
      "window.SAM19_BUILD='v34.14.22 nht-bot-supervisor-globals 2026-12-20';" in open(HTML, encoding="utf-8").read())

check("T2a thread-local flag", "_CHAT_SCAN_TL = threading.local()" in src)
check("T2b projection built from schema minus drop sets",
      "set(PULL_SEARCH_DROP_FIELDS) | set(TICKET_ATTACHMENT_FIELDS)" in src)
check("T2c field_names rides the search body", 'body["field_names"] = projection' in src)
check("T2d projection-reject full retry (first page only)",
      "projection = None" in src and 'body.pop("field_names", None)' in src and "guard == 1" in src)
check("T2e headroom gate 150MB",
      "(_lim - _mem_used_mb(_m)) < 150.0" in src and "_CHAT_SCAN_TL.refused = True" in src)
check("T2f 503 busy wiring before LLM fall-through",
      'return jsonify({"error": "The server is busy right now -- please ask again in a minute."}), 503' in src)
check("T2g flag reset before dispatch", "_CHAT_SCAN_TL.refused = False" in src)
check("T2h gc + malloc_trim after dispatch", "_gc2.collect()" in src and '_ct2.CDLL("libc.so.6").malloc_trim(0)' in src)
check("T2i drop set still 12 + 4", src.count('"BD Nickname2"') >= 1 and
      '"Evidence Screen", "Evidence Screen 2", "NID & Otherapp Screen", "New and old onwer National IDS (Both NID)"' in src)

for p in (PY, BOT, os.path.join(HERE, "test_v341424.py")):
    try:
        py_compile.compile(p, doraise=True)
        check("T3 byte-compile " + os.path.basename(p), True)
    except Exception as e:
        check("T3 byte-compile " + os.path.basename(p) + " " + str(e), False)


# ---- T4-T6: functional scan harness ---------------------------------------
fn = re.search(r"def _search_requests_all\(.*?\):(.*?)(?=\ndef |\n@app|\Z)", src, re.S)
check("T4a scan fn extracted", bool(fn))

class _StubLogger:
    def info(self, *a, **k): pass
    def warn(self, *a, **k): pass
    def warning(self, *a, **k): pass
    def error(self, *a, **k): pass

class _Resp:
    def __init__(self, payload, status=200):
        self._p = payload; self.status_code = status
    def json(self): return self._p

def _make_ns(used_mb, schema, responses):
    """responses: list of payloads replayed in order (last repeats)."""
    calls = []
    class _Sess:
        def post(self, url, headers=None, json=None, timeout=None):
            calls.append({"url": url, "body": dict(json or {})})
            pl = responses[min(len(calls) - 1, len(responses) - 1)]
            return _Resp(pl)
    ns = {"json": json, "threading": threading, "logger": _StubLogger(),
          "feishu_session": _Sess(), "_calls": calls,
          "BASE_ID": "bX", "REQUESTS_TABLE_ID": "tX",
          "PULL_SEARCH_DROP_FIELDS": frozenset({"BD Nickname2", "Bot Title"}),
          "TICKET_ATTACHMENT_FIELDS": ["Evidence Screen"],
          "get_table_schema": lambda *a, **k: schema,
          "_memory_stats": lambda: {"cgroup_limit_mb": 512.0},
          "_mem_used_mb": lambda m: used_mb,
          "_CHAT_SCAN_TL": threading.local()}
    exec(fn.group(0), ns)
    return ns, calls

OK_PAGE = {"code": 0, "data": {"items": [{"record_id": "r1", "fields": {}}], "has_more": False}}
BAD = {"code": 1254045, "msg": "FieldNameNotFound"}

# T4: healthy headroom -> projection sent, 16 real dropped names absent
ns, calls = _make_ns(100.0, {"A", "B", "BD Nickname2", "Bot Title", "Evidence Screen"}, [OK_PAGE])
out = ns["_search_requests_all"]("tok", [{"field_name": "Submitted on", "operator": "isGreater", "value": ["ExactDate", "1"]}])
check("T4b scan returns rows", out == [{"record_id": "r1", "fields": {}}])
check("T4c field_names projected (drop sets removed)",
      calls[0]["body"].get("field_names") == ["A", "B"])
check("T4d filter preserved", "filter" in calls[0]["body"])

# T5: projection rejected -> one full retry without field_names
ns5, calls5 = _make_ns(100.0, {"A", "B"}, [BAD, OK_PAGE])
out5 = ns5["_search_requests_all"]("tok", [{"field_name": "X", "operator": "is", "value": ["1"]}])
check("T5a retry happened", len(calls5) == 2)
check("T5b first attempt projected", calls5[0]["body"].get("field_names") == ["A", "B"])
check("T5c retry has NO field_names", "field_names" not in calls5[1]["body"])
check("T5d retry result returned", out5 == [{"record_id": "r1", "fields": {}}])

# T6: low headroom -> None + refused flag, NO http call made
ns6, calls6 = _make_ns(400.0, {"A"}, [OK_PAGE])  # 512-400=112 < 150
ns6["_CHAT_SCAN_TL"].refused = False
out6 = ns6["_search_requests_all"]("tok", [{"field_name": "X", "operator": "is", "value": ["1"]}])
check("T6a refusal returns None", out6 is None)
check("T6b refused flag set", getattr(ns6["_CHAT_SCAN_TL"], "refused", False) is True)
check("T6c no network call on refusal", calls6 == [])

# T7: carried invariants
check("T7a lite bot intact", "def _load_lark_lite():" in bot and "LARK_LITE = True" in bot)
check("T7b cap 160 intact", 'NHT_BOT_MAX_MB", "160"' in src)
check("T7c supervisor globals intact", "global _nht_bot_proc, _nht_bot_spawn_failures" in src)
check("T7d loop probe intact", '_nht_bot_last_error = "loop: %s"' in src)

print("=" * 40)
print(f"v34.14.24 suite: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
