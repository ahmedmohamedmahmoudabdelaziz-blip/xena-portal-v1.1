import ast, sys, time

SRC = "xena-portal/api/index.py"
tree = ast.parse(open(SRC, encoding="utf-8").read())
fn = None
for node in tree.body:
    if isinstance(node, ast.FunctionDef) and node.name == "aily_chat":
        fn = node
        break
assert fn, "aily_chat not found"
fn.decorator_list = []  # strip @app.route / @rate_limit
code = compile(ast.Module(body=[fn], type_ignores=[]), SRC, "exec")

results = []
def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + ("  " + str(detail)[:160] if detail else ""))

class FakeLogger:
    def __init__(self): self.events = []
    def warn(self, event, **kw): self.events.append((event, kw))
    def error(self, event, **kw): self.events.append((event, kw))
    def info(self, event, **kw): self.events.append((event, kw))

def fake_jsonify(payload=None, **kw):
    return ("json", payload if payload is not None else kw)

class FakeRequest:
    def __init__(self, body):
        self.headers = {"X-User-Email": "saleh@micous.com", "X-User-Name": "ahmed"}
        self._body = body
    def get_json(self, silent=True): return self._body

def make_env(create_fn, await_fn, stream_fn, body=None):
    logger = FakeLogger()
    calls = {"create": [], "stream": [], "own_acid": [], "redis_set": []}
    def _create(tat, message, session_id):
        calls["create"].append(session_id)
        return create_fn(tat, message, session_id)
    def _stream(tat, message, session_id):
        calls["stream"].append(session_id)
        return stream_fn(tat, message, session_id)
    g = {
        "request": FakeRequest(body or {"message": "if the account is stolen what is the required ?", "session_id": "stale_sid"}),
        "sanitize_text": lambda s, n: s,
        "has_ai_access": lambda e, n: True,
        "_ai_access": lambda e, n: ("full", None),
        "_chat_kill_switch": lambda: False,
        "_chat_budget": lambda e: (True, 199),
        "_chat_idem_seen": lambda e, k: None,
        "MOCK_MODE": False,
        "_chat_fast_path": lambda m, p: None,
        "_chat_route": lambda m: {"intent": "qa", "entities": None, "language": "en"},
        "_is_date_correction": lambda m: False,
        "_aily_tenant_token": lambda: "tok",
        "_chat_tool_answer": lambda *a, **k: None,
        "_chat_agent_identity": lambda e, n: "x",
        "_CHAT_SCAN_TL": type("TL", (), {"refused": False})(),
        "_chat_log_request": lambda *a, **k: None,
        "_chat_cache_get": lambda e, m: None,
        "_chat_cache_set": lambda *a, **k: None,
        "_chat_session_key": lambda e: "k",
        "redis_get_json": lambda k: {} if k == "k" else None,
        "redis_set_json": lambda k, v, ttl=0: calls["redis_set"].append((k, v)) or True,
        "CHAT_SESSION_TTL": 3600,
        "CHAT_PERSONALITIES": set(),
        "_chat_history_get": lambda e, s: [],
        "_chat_system_prompt": lambda p, h: "",
        "_chat_ground_message": lambda p, m, e, live=False: m,
        "_chat_history_append": lambda *a: None,
        "_chat_own_acid": lambda e, a: calls["own_acid"].append(a),
        "_aily_chat_create": _create,
        "_aily_chat_await": lambda tat, acid, budget: await_fn(tat, acid, budget),
        "_aily_chat_stream": _stream,
        "jsonify": fake_jsonify,
        "logger": logger,
        "time": time,
        "audit": type("A", (), {"log": staticmethod(lambda *a, **k: None)})(),
    }
    ns = dict(g)
    exec(code, ns)
    return ns["aily_chat"], calls, logger

# T1 baseline: create succeeds, poll answers
f, calls, logger = make_env(lambda t, m, s: ("acid1", "sid1"), lambda t, a, b: "answer", None)
resp = f()
check("T1 baseline poll answer", resp[0] == "json" and resp[1].get("reply") == "answer" and resp[1].get("via") == "poll", resp)
check("T1 create called once with stale sid", calls["create"] == ["stale_sid"], calls["create"])

# T2 create fails once (99992402) -> fresh-session retry succeeds
def create_flaky(t, m, s):
    if len(calls2["create"]) == 1:
        raise RuntimeError('chat create failed: {"code": 99992402, "msg": "field validation failed"}')
    return ("acid2", "sid2")
f, calls2, logger = make_env(lambda t, m, s: create_flaky(t, m, s), lambda t, a, b: "answer2", None)
resp = f()
check("T2 fresh-session retry answers", resp[0] == "json" and resp[1].get("reply") == "answer2", resp)
check("T2 second create used empty session", calls2["create"] == ["stale_sid", ""], calls2["create"])
check("T2 retry logged", any(e == "aily_chat_create_retry_fresh_session" for e, _ in logger.events), logger.events)

# T3 create fails twice -> stream fallback answers
def create_dead(t, m, s):
    raise RuntimeError('chat create failed: {"code": 99992402}')
f, calls, logger = make_env(create_dead, None, lambda t, m, s: ("stream-answer", "sidS", "acidS"))
resp = f()
check("T3 stream fallback answers", resp[0] == "json" and resp[1].get("reply") == "stream-answer" and resp[1].get("via") == "stream", resp)
check("T3 stream called with empty session", calls["stream"] == [""], calls["stream"])
check("T3 own_acid bound", calls["own_acid"] == ["acidS"], calls["own_acid"])
check("T3 create tried twice", calls["create"] == ["stale_sid", ""], calls["create"])

# T4 create dead + stream dead -> 502 busy
def stream_dead(t, m, s):
    raise RuntimeError("stream status=500")
f, calls, logger = make_env(create_dead, None, stream_dead)
resp = f()
check("T4 502 busy when all lanes fail",
      isinstance(resp, tuple) and resp[1] == 502 and "busy" in resp[0][1].get("error", ""), resp)
check("T4 fallback failure logged", any(e == "aily_chat_stream_fallback_failed" for e, _ in logger.events))

# T5 create OK but await fails -> 502, NO stream fallback (no double-spend)
f, calls, logger = make_env(lambda t, m, s: ("acid9", "sid9"),
                            lambda t, a, b: (_ for _ in ()).throw(RuntimeError("boom")),
                            lambda t, m, s: (_ for _ in ()).throw(AssertionError("stream must not run")))
resp = f()
check("T5 await failure -> 502", isinstance(resp, tuple) and resp[1] == 502, resp)
check("T5 stream never called (no double-spend)", calls["stream"] == [], calls["stream"])
check("T5 create called once", calls["create"] == ["stale_sid"], calls["create"])

# T6 PermissionError -> no fresh retry, existing no_read_scope stream path
f, calls, logger = make_env(lambda t, m, s: (_ for _ in ()).throw(PermissionError("no scope")),
                            None,
                            lambda t, m, s: ("perm-answer", "sidP", "acidP"))
resp = f()
check("T6 PermissionError answers via stream lane", resp[0] == "json" and resp[1].get("reply") == "perm-answer", resp)
check("T6 create called once (no fresh retry on PermissionError)", calls["create"] == ["stale_sid"], calls["create"])
check("T6 stream got original session (existing behaviour)", calls["stream"] == ["stale_sid"], calls["stream"])
check("T6 no_read_scope cached", any(k == "xena:aily_no_read_scope" for k, _ in calls["redis_set"]), calls["redis_set"])

fails = [n for n, ok, _ in results if not ok]
print("\n%d/%d passed" % (len(results) - len(fails), len(results)))
sys.exit(1 if fails else 0)
