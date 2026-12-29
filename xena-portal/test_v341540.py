#!/usr/bin/env python3
"""test_v341540.py -- verification suite for v34.15.4.

v34.15.4 = CRM Group design pass (Ahmed): the five action buttons become
side-by-side colored gradient pills (scoped override of the global
.btn{width:100%} so the table layout is untouched), plus a region chip
strip (🌐 All / 🇵🇰 PK / 🇮🇳 IN / NA) with live request counts and
click-to-filter. Exports keep covering every region regardless of the
view filter.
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
    check("be: XENA_BUILD v34.15.4", isinstance(build, str) and "v34.15.4" in build, build)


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
    check("fe: SAM19_BUILD v34.15.4", m and "v34.15.4" in m.group(1), m.group(1) if m else None)


def t_fe_buttons_side_by_side():
    check("fe: crm buttons override global full-width",
          "#pg-crm-group .rw-head .btn{width:auto;flex:none;}" in src_html)
    check("fe: mobile keeps stacked buttons",
          "@media (max-width:900px){#pg-crm-group .rw-head .btn{width:100%;}}" in src_html)


def t_fe_colored_buttons():
    for bid in ("crmExpBind", "crmExpGroup", "crmApply", "crmApplyFail", "crmApplyDup"):
        ok = re.search(r"#" + bid + r"\{background:linear-gradient", src_html)
        check("fe: gradient style #" + bid, ok)


def t_fe_region_strip_html():
    check("fe: region strip element present",
          '<div class="crm-regions" id="crmRegionStrip" style="display:none"></div>' in src_html)


def t_fe_region_chip_css():
    for cls in (".crm-region-chip{", ".crm-region-chip .cnt{", ".crm-region-chip.active",
                ".crm-region-hint"):
        check("fe: css " + cls, cls in src_html)


def t_fe_region_filter_state():
    check("fe: CRM_REGION_FILTER declared",
          "let CRM_REGION_FILTER = null;" in src_html)


def t_fe_region_fns():
    for fn in ("crmRegionKey", "crmRenderRegions", "crmSetRegionFilter"):
        check("fe: function " + fn + " present", ("function " + fn + "(") in src_html)


def t_fe_region_filter_flow():
    try:
        fn = extract_fn("crmRender")
    except AssertionError as e:
        check("fe: crmRender filters by region", False, e)
        return
    ok = ("CRM_REGION_FILTER ? CRM_ROWS.filter(r => crmRegionKey(r) === CRM_REGION_FILTER) : CRM_ROWS" in fn
          and "crmRenderRegions()" in fn)
    check("fe: crmRender filters by region", ok)


def t_fe_region_counts():
    try:
        fn = extract_fn("crmRenderRegions")
    except AssertionError as e:
        check("fe: chip strip shows live counts", False, e)
        return
    ok = ("counts[k] = (counts[k] || 0) + 1" in fn
          and "🌐 All regions" in fn
          and "onclick=\"crmSetRegionFilter('${key}')\"" in fn
          and "exports still cover every region" in fn)
    check("fe: chip strip shows live counts", ok)


def t_fe_mark_refreshes_strip():
    try:
        fn = extract_fn("crmMark")
    except AssertionError as e:
        check("fe: crmMark refreshes chip counts", False, e)
        return
    check("fe: crmMark refreshes chip counts", "crmRenderRegions()" in fn)


def t_fe_exports_unfiltered():
    for name in ("crmExportGroup", "crmExportBind"):
        try:
            fn = extract_fn(name)
        except AssertionError as e:
            check("fe: " + name + " exports ALL regions", False, e)
            continue
        ok = "_crmRowsByRegion(CRM_ROWS)" in fn or "_crmRowsByRegion( CRM_ROWS" in fn
        check("fe: " + name + " exports ALL regions", ok)


def t_fe_builds_match():
    be = re.search(r'XENA_BUILD = "([^"]+)"', src_be)
    fe = re.search(r"SAM19_BUILD='([^']+)'", src_html)
    check("fe/be build tags match", be and fe and be.group(1) == fe.group(1),
          (be.group(1) if be else None, fe.group(1) if fe else None))


NODE_FNS = ["crmRegionKey", "crmRenderRegions", "crmSetRegionFilter",
            "crmRender", "crmRefreshHead", "crmMark"]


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


# -------------------------------------------------------------------- run
t_be_compile()
t_be_build_tag()
t_fe_build_tag()
t_fe_buttons_side_by_side()
t_fe_colored_buttons()
t_fe_region_strip_html()
t_fe_region_chip_css()
t_fe_region_filter_state()
t_fe_region_fns()
t_fe_region_filter_flow()
t_fe_region_counts()
t_fe_mark_refreshes_strip()
t_fe_exports_unfiltered()
t_fe_builds_match()
t_fe_node_syntax()

fails = [r for r in results if not r[1]]
print("\n%d/%d passed" % (len(results) - len(fails), len(results)))
if fails:
    sys.exit(1)
print(json.dumps({"suite": "v34.15.4", "passed": len(results), "failed": 0}))
