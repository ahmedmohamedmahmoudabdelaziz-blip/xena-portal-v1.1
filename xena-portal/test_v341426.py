# v34.14.26 chat-prompt-diet: the composed Aily prompt must stay under a hard
# char budget (99992402 at msg_len=11843 -- Ahmed's Render log 2026-12-21).
# Functional: the REAL _chat_fit_prompt / _chat_system_prompt /
# _chat_history_block are ast-extracted from the shipped file and driven with
# stubs. Plus a poll-route pin that composition now goes through the fitter.
import ast, sys, time

SRC = "xena-portal/api/index.py"
src_text = open(SRC, encoding="utf-8").read()
tree = ast.parse(src_text)

def extract(names):
    fns = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            node.decorator_list = []
            fns.append(node)
    assert len(fns) == len(names), "missing: %s" % (names - {f.name for f in fns})
    return compile(ast.Module(body=fns, type_ignores=[]), SRC, "exec")

results = []
def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + ("  " + str(detail)[:160] if detail else ""))

class FakeLogger:
    def __init__(self): self.events = []
    def warn(self, event, **kw): self.events.append((event, kw))
    def error(self, event, **kw): self.events.append((event, kw))
    def info(self, event, **kw): self.events.append((event, kw))

# ---- functional: real _chat_fit_prompt + _chat_system_prompt + _chat_history_block
def make_fit_env(budget=6000, rules_len=500, persona_len=800):
    logger = FakeLogger()
    g = {
        "TRUTH_RULES_SCOPE": "R" * rules_len,
        "CHAT_PERSONALITIES": {"samurai": "P" * persona_len},
        "_esc": lambda s: s,
        "CHAT_PROMPT_BUDGET": budget,
        "logger": logger,
    }
    ns = dict(g)
    exec(extract({"_chat_fit_prompt", "_chat_system_prompt", "_chat_history_block"}), ns)
    return ns["_chat_fit_prompt"], logger

def turns(n, size, tag="T"):
    return [{"r": "user" if i % 2 == 0 else "assistant",
             "t": ("%s%d-" % (tag, i)) + "x" * size} for i in range(n)]

# T1: short history fits untouched, no trim log
fit, logger = make_fit_env()
h = turns(4, 100)
out = fit("samurai", h, "GROUNDED-QUERY")
check("T1 under budget keeps all turns", all(("T%d-" % i) in out for i in range(4)))
check("T1 grounded preserved", "GROUNDED-QUERY" in out)
check("T1 no trim/over-budget log", not logger.events, logger.events)
check("T1 system+persona present", "R" * 100 in out and "P" * 100 in out)

# T2: 8 fat turns (8 x ~1204 chars) blow the budget -> oldest dropped, fits
fit, logger = make_fit_env()
h = turns(8, 1200)
out = fit("samurai", h, "GROUNDED-QUERY")
check("T2 composed within budget", len(out) <= 6000, len(out))
check("T2 oldest turn dropped", "T0-" not in out)
check("T2 newest turn kept", "T7-" in out)
trim_logs = [kw for e, kw in logger.events if e == "aily_prompt_history_trimmed"]
check("T2 trim logged with counts", trim_logs and trim_logs[0].get("turns_before") == 8
      and trim_logs[0].get("turns_after") < 8, logger.events)
check("T2 no over-budget warn", not any(e == "aily_prompt_over_budget" for e, _ in logger.events))

# T3: grounded alone exceeds budget -> history emptied, grounded NEVER cut, warn logged
fit, logger = make_fit_env()
big_grounded = "G" * 7000
out = fit("samurai", turns(8, 1200), big_grounded)
check("T3 grounded never truncated", big_grounded in out, len(out))
check("T3 history fully dropped", "T7-" not in out)
check("T3 over-budget warn logged",
      any(e == "aily_prompt_over_budget" and kw.get("msg_len") > 6000 for e, kw in logger.events),
      logger.events)

# T4: explicit budget override respected (system alone is ~1.3k, so a 3.5k
# budget fits the newest ~2 turns of the 6 x ~810-char entries)
fit, logger = make_fit_env()
out = fit("samurai", turns(6, 800), "q", budget=3500)
check("T4 explicit budget respected", len(out) <= 3500, len(out))
check("T4 newest survives tight budget", "T5-" in out)
check("T4 oldest dropped under tight budget", "T0-" not in out)

# T5: default budget comes from CHAT_PROMPT_BUDGET global (env-tunable knob)
fit, logger = make_fit_env(budget=3000)
out = fit("samurai", turns(8, 1200), "q")
check("T5 global budget knob honored", len(out) <= 3000, len(out))

# ---- functional: poll route composes through the fitter
fn = None
for node in tree.body:
    if isinstance(node, ast.FunctionDef) and node.name == "aily_chat":
        fn = node; break
fn.decorator_list = []
poll_code = compile(ast.Module(body=[fn], type_ignores=[]), SRC, "exec")

def fake_jsonify(payload=None, **kw):
    return ("json", payload if payload is not None else kw)

class FakeRequest:
    def __init__(self, body):
        self.headers = {"X-User-Email": "saleh@micous.com", "X-User-Name": "ahmed"}
        self._body = body
    def get_json(self, silent=True): return self._body

fit_calls = []
created_messages = []
def _fit_stub(personality, history, grounded):
    fit_calls.append((personality, len(history), grounded))
    return "FITTED::" + grounded
def _create(tat, message, session_id):
    created_messages.append(message)
    return ("acid1", "sid1")
g = {
    "request": FakeRequest({"message": "hello there", "session_id": "sid0", "personality": "samurai"}),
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
    "redis_set_json": lambda k, v, ttl=0: True,
    "CHAT_SESSION_TTL": 3600,
    "CHAT_PERSONALITIES": {"samurai": "P"},
    "_chat_history_get": lambda e, s: [{"r": "user", "t": "old"}],
    "_chat_ground_message": lambda p, m, e, live=False: "GROUND:" + m,
    "_chat_fit_prompt": _fit_stub,
    "_chat_system_prompt": lambda p, h: (_ for _ in ()).throw(AssertionError("route must not bypass the fitter")),
    "_chat_history_append": lambda *a: None,
    "_chat_own_acid": lambda e, a: None,
    "_aily_chat_create": _create,
    "_aily_chat_await": lambda tat, acid, budget: "answer",
    "_aily_chat_stream": lambda *a: (_ for _ in ()).throw(AssertionError("no stream in poll success")),
    "jsonify": fake_jsonify,
    "logger": FakeLogger(),
    "time": time,
    "audit": type("A", (), {"log": staticmethod(lambda *a, **k: None)})(),
}
ns = dict(g)
exec(poll_code, ns)
resp = ns["aily_chat"]()
check("T6 poll route answers", resp[0] == "json" and resp[1].get("reply") == "answer", resp)
check("T6 fitter called with persona+history+grounding",
      fit_calls == [("samurai", 1, "GROUND:hello there")], fit_calls)
check("T6 fitted message is what Aily receives",
      created_messages == ["FITTED::GROUND:hello there"], created_messages)

# ---- static source pins
check("S1 stream route composes through fitter",
      "full_message = _chat_fit_prompt(personality, history, grounded)" in src_text)
check("S2 poll route composes through fitter",
      "message = _chat_fit_prompt(personality, history," in src_text)
check("S3 LIVE TABLE injection gone",
      "[LIVE TABLE -- the only numbers you may quote" not in src_text)
check("S4 build tag bumped", 'XENA_BUILD = "v34.14.27 chat-persona-dropdown 2026-12-21"' in src_text)
check("S5 history append stores plain user message (stream)",
      '_chat_history_append(email, session_id, "user", message)' in src_text)
check("S6 history append stores original body text (poll)",
      '_chat_history_append(email, session_id, "user", str(body.get("message", "") or ""))' in src_text)
check("S7 storage cap unchanged", 'json.dumps({"r": role, "t": str(text)[:1200]})' in src_text)
check("S8 budget env knob", 'XENA_CHAT_PROMPT_BUDGET' in src_text)

# ---- FE/BE tag parity (the v34.14.25 lesson: retag in the SAME commit)
html = open("xena-portal/index.html", encoding="utf-8").read()
check("S9 FE tag matches BE tag",
      "window.SAM19_BUILD='v34.14.27 chat-persona-dropdown 2026-12-21';" in html)

fails = [n for n, ok, _ in results if not ok]
print("\n%d/%d passed" % (len(results) - len(fails), len(results)))
sys.exit(1 if fails else 0)
