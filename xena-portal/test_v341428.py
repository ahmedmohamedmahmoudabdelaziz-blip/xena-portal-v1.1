# v34.14.28 chat-route-word-boundary (Ahmed screenshot, Dec 25 comment
# 7722991287745383392): the bind-rules question
# "please give me the questions required for the bind request for host account"
# was answered "Today Cairo: 0 ticket(s) submitted" because the router's
# substring matcher reads "count" INSIDE "account". Fix: Latin keyword
# "count" is word-boundary matched (hasw); "how many" + Arabic/Urdu/Chinese
# keywords stay substring.
# Functional: the REAL _chat_route is ast-extracted from the shipped file and
# driven with stub globals. Plus static source pins and FE/BE tag pins.
import ast, re, sys

SRC = "../v341426/xena-portal/api/index.py"
HTML = "../v341426/xena-portal/index.html"
src_text = open(SRC, encoding="utf-8").read()
html_text = open(HTML, encoding="utf-8").read()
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

# ---- functional: real _chat_route with stubs
ns = {
    "re": re,
    "AR_DIGITS": str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789"),
    "_normalize_ar": lambda s: s,
    "_named_month_match": lambda tl, t, tn: None,
}
exec(extract({"_chat_route"}), ns)
route = ns["_chat_route"]

BUG = "please give me the questions required for the bind request for host account"

# T1: THE bug message must route to qa (KB answer), never count_tickets
r = route(BUG)
check("T1 bind-account question -> qa", r["intent"] == "qa", r["intent"])

# T2: "account" alone must not be a count
r = route("tell me about the host account")
check("T2 host account -> qa", r["intent"] == "qa", r["intent"])

# T3: genuine count questions still hit the deterministic counter
r = route("count tickets")
check("T3 'count tickets' -> count_tickets", r["intent"] == "count_tickets", r["intent"])

r = route("how many tickets today")
check("T4 'how many tickets today' -> count_tickets", r["intent"] == "count_tickets", r["intent"])

r = route("please count all requests")
check("T5 'count all requests' -> count_tickets", r["intent"] == "count_tickets", r["intent"])

# T6: punctuation-adjacent count still matches (\b works at comma)
r = route("count, tickets please")
check("T6 'count, tickets' -> count_tickets", r["intent"] == "count_tickets", r["intent"])

# T7: Arabic dialect count path untouched (substring kept for non-Latin)
r = route("كام تذكره النهارده")
check("T7 ar dialect 'كام تذكره النهارده' -> count_tickets", r["intent"] == "count_tickets", r["intent"])

r = route("عدد التذاكر")
check("T8 ar 'عدد التذاكر' -> count_tickets", r["intent"] == "count_tickets", r["intent"])

# T8b: 'recount'/'discount'/'accounting' shapes must not fire the counter
r = route("what is the discount for this agency")
check("T8b 'discount' -> not count_tickets", r["intent"] != "count_tickets", r["intent"])

# T9: temporal+ctx path (this week) still counts
r = route("how many requests this week")
check("T9 'requests this week' -> count_tickets", r["intent"] == "count_tickets", r["intent"])

# T10: a rule question with an account mention stays a rules answer
r = route("what is the rule for changing a host account name")
check("T10 rule + account -> explain_rule/qa", r["intent"] in ("explain_rule", "qa"), r["intent"])

# ---- static pins on the shipped source
check("S1 hasw helper defined", "def hasw(*words):" in src_text)
check("S2 hasw uses regex word boundary",
      're.search(r"\\b" + re.escape(w) + r"\\b", s)' in src_text)
check("S3 count line uses hasw(\"count\")",
      'if (hasw("count") or has("how many"' in src_text)
check("S4 BE tag bumped",
      'XENA_BUILD = "v34.14.28 chat-route-word-boundary 2026-12-25"' in src_text)
check("S5 FE tag bumped in lockstep",
      "window.SAM19_BUILD='v34.14.28 chat-route-word-boundary 2026-12-25';" in html_text)

n_fail = sum(1 for _, ok, _ in results if not ok)
print("---")
print("%d/%d PASS" % (len(results) - n_fail, len(results)))
sys.exit(1 if n_fail else 0)
