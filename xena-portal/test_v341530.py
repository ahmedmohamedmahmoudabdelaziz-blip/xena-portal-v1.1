#!/usr/bin/env python3
"""test_v341530.py -- verification suite for v34.15.3.

v34.15.3 = CRM group-ops: Mark Failed + Mark Duplicated next to Mark
Created; both exports split by region and chunked at 100 rows/file with
date-stamped names.

BE: crm_groups_mark result whitelist now allows "Duplicated".
FE: three mark buttons crmApply/crmApplyFail/crmApplyDup wired to
crmMark('Created'/'Failed'/'Duplicated'); _crmToday() +
_crmRowsByRegion(); crmExportGroup/crmExportBind iterate regions and
chunks of 100.
"""
import ast, json, re, subprocess, sys, tempfile, os

if os.path.exists("api/index.py"):
    BASE = "."
elif os.path.exists("xena-portal/api/index.py"):
    BASE = "xena-portal"
else:
    sys.exit("run from the repo root")
src_be = open(os.path.join(BASE, "api", "index.py"), encoding="utf-8").read()
src_html = open(os.path.join(BASE, "index.html"), encoding="utf-8").read()
test_file = os.path.join(BASE, "test_v341530.py")

results = []


def check(name, ok, info=""):
    results.append((name, bool(ok), info))
    print(("PASS " if ok else "FAIL ") + name + (" -- " + str(info)[:160] if info else ""))


# ---------------------------------------------------------------- backend
def t_be_compile():
    try:
        compile(src_be, "api/index.py", "exec")
        check("be: api/index.py compiles", True)
    except SyntaxError as e:
        check("be: api/index.py compiles", False, e)


def t_be_build_tag():
    tree = ast.parse(src_be)
    build = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "XENA_BUILD":
            build = node.value.value
    check("be: XENA_BUILD v34.15.3", isinstance(build, str) and "v34.15.3" in build, build)


def t_be_whitelist():
    m = re.search(r'if result not in \(([^)]*)\):\s*# the select\'s options', src_be)
    ok = m and '"Created"' in m.group(1) and '"Failed"' in m.group(1) and '"Duplicated"' in m.group(1)
    check('be: whitelist allows Created/Failed/Duplicated', ok, m.group(1) if m else "pattern not found")


# --------------------------------------------------------------- frontend
def extract_fn(name):
    marker = "function " + name + "("
    i = src_html.find(marker)
    if i < 0:
        i = src_html.find("async " + marker)
        if i < 0:
            raise AssertionError("function " + name + " not found in index.html")
        i += len("async ")
    j = src_html.find("{", i)
    depth = 0
    k = j
    while k < len(src_html):
        c = src_html[k]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return src_html[i:k + 1]
        k += 1
    raise AssertionError("unbalanced braces in " + name)


def t_fe_build_tag():
    m = re.search(r"SAM19_BUILD='([^']+)'", src_html)
    check("fe: SAM19_BUILD v34.15.3", m and "v34.15.3" in m.group(1), m.group(1) if m else None)


def t_fe_three_buttons():
    ok = True
    for bid, arg in (("crmApply", "Created"), ("crmApplyFail", "Failed"), ("crmApplyDup", "Duplicated")):
        pat = r'id="' + bid + r'"[^>]*onclick="crmMark\(\'' + arg + r"'\)"
        if not re.search(pat, src_html):
            ok = False
            check("fe: button " + bid + " wired to crmMark('" + arg + "')", False)
    if ok:
        check("fe: 3 mark buttons wired (Created/Failed/Duplicated)", True)


def t_fe_helpers():
    check("fe: _crmToday() present", "function _crmToday(" in src_html)
    check("fe: _crmRowsByRegion() present", "function _crmRowsByRegion(" in src_html)


def t_fe_export_templates():
    check("fe: group export filename region+date",
          "batch_create_groups_${g.region}_${today}" in src_html)
    check("fe: bind export filename region+date",
          "bind_user_to_acm_${g.region}_${today}" in src_html)


def t_fe_builds_match():
    be = re.search(r'XENA_BUILD = "([^"]+)"', src_be)
    fe = re.search(r"SAM19_BUILD='([^']+)'", src_html)
    check("fe/be build tags match", be and fe and be.group(1) == fe.group(1),
          (be.group(1) if be else None, fe.group(1) if fe else None))


NODE_FNS = ["crmMark", "crmRefreshHead", "_crmToday", "_crmRowsByRegion",
            "crmExportGroup", "crmExportBind"]


def t_fe_node_syntax():
    for name in NODE_FNS:
        try:
            fn = extract_fn(name)
        except AssertionError as e:
            check("fe node: " + name, False, e)
            continue
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as tmp:
            tmp.write("async " + fn if not fn.startswith("async") else fn)
            path = tmp.name
        r = subprocess.run(["node", "--check", path], capture_output=True, text=True)
        os.unlink(path)
        check("fe node: " + name, r.returncode == 0, r.stderr.strip()[:160])


def t_fe_export_chunks():
    for name in ("crmExportGroup", "crmExportBind"):
        try:
            fn = extract_fn(name)
        except AssertionError as e:
            check("fe: " + name + " chunks by 100 & region", False, e)
            continue
        ok = ("_crmRowsByRegion(" in fn and "i += 100" in fn
              and "slice(i, i + 100)" in fn and "g.region" in fn and "today" in fn)
        check("fe: " + name + " chunks by 100 & region", ok)


def t_fe_mark_result_flow():
    try:
        fn = extract_fn("crmMark")
    except AssertionError as e:
        check("fe: crmMark passes result & refreshes", False, e)
        return
    ok = ("result = result || 'Created'" in fn and "result: result" in fn
          and "marked as ${result}" in fn and "CRM_ROWS = CRM_ROWS.filter" in fn
          and "crmRefreshHead()" in fn)
    check("fe: crmMark passes result & refreshes", ok)


# -------------------------------------------------------------------- run
t_be_compile()
t_be_build_tag()
t_be_whitelist()
t_fe_build_tag()
t_fe_three_buttons()
t_fe_helpers()
t_fe_export_templates()
t_fe_builds_match()
t_fe_node_syntax()
t_fe_export_chunks()
t_fe_mark_result_flow()

fails = [r for r in results if not r[1]]
print("\n%d/%d passed" % (len(results) - len(fails), len(results)))
if fails:
    sys.exit(1)
print(json.dumps({"suite": "v34.15.3", "passed": len(results), "failed": 0}))
