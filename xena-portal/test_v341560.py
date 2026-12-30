#!/usr/bin/env python3
"""test_v341560.py -- verification suite for v34.15.6.

v34.15.6 = two asks from Ahmed (comment 7724884526861667311):
1) "when i select region i want to export this region requests only" --
   crmExportGroup / crmExportBind now follow CRM_REGION_FILTER (All =
   every region as before; one region chip selected = that region only).
   Chip hint + button tooltips reworded to match.
2) "i have added Saam info" -- Contacts now has Saam (saam@micous.com,
   ACM, IN; verified live 2026-12-30) -> AUDIT_MENTION_ROSTER + Saam and
   AUDIT_ACM_ROSTER saam entry now @-mentions him (person 'Saam').
Includes the v34.15.5 roster-sync regression pins.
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
    check("be: XENA_BUILD v34.15.6", isinstance(build, str) and "v34.15.6" in build, build)


def t_be_saam_kept():
    m = re.search(r"IN_ACMS\s*=\s*\{([^}]*)\}", src_be)
    ok = m and '"saam"' in m.group(1) and '"bella"' in m.group(1)
    check("be: IN_ACMS has saam (+bella kept for history)", ok)
    check("be: ACM_CANONICAL resolves saam", '"saam":"Saam"' in src_be)
    check("be: ACM_AR_ALIASES resolves سام", '"سام":"Saam"' in src_be)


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


FILTER_LINE = ("const rows = CRM_REGION_FILTER ? "
               "CRM_ROWS.filter(r => crmRegionKey(r) === CRM_REGION_FILTER) : CRM_ROWS;")


def t_fe_build_tag():
    m = re.search(r"SAM19_BUILD='([^']+)'", src_html)
    check("fe: SAM19_BUILD v34.15.6", m and "v34.15.6" in m.group(1), m.group(1) if m else None)


def t_fe_export_follows_region():
    for name in ("crmExportGroup", "crmExportBind"):
        fn = extract_fn(name)
        check("fe: " + name + " filters rows by region chip", FILTER_LINE in fn)
        check("fe: " + name + " groups the filtered rows", "_crmRowsByRegion(rows)" in fn)
        check("fe: " + name + " toast counts the filtered rows",
              "${rows.length}" in fn and "' only'" in fn)
        check("fe: " + name + " no longer exports raw CRM_ROWS",
              "_crmRowsByRegion(CRM_ROWS)" not in fn)


def t_fe_hint_and_tooltips():
    check("fe: chip hint says exports cover this region only",
          "Viewing one region — exports cover this region only." in src_html)
    check("fe: old hint gone", "exports still cover every region" not in src_html)
    check("fe: export tooltips mention region-chip scope",
          src_html.count("when a region chip is selected, only that region is exported") == 2)


def t_fe_saam_mention():
    ok_m = re.search(
        r"\{ name: 'Saam',\s*email: 'saam@micous\.com',\s*region: 'IN' \}", src_html)
    check("fe: AUDIT_MENTION_ROSTER has Saam (saam@micous.com, IN)", ok_m)
    ok_s = re.search(r"'saam':\s*\{ person: 'Saam',\s*group: 'IN-Saam-Audition Group' \}", src_html)
    check("fe: audit roster saam now @-mentions him", ok_s)


def t_fe_v341550_regression():
    ok1 = 'const inAcms=["Holy","Vihan","Rudra","Ravikant","Ansh","Rocky","Saam"];' in src_html
    check("fe: inAcms synced (Saam in, BELLA out)", ok1)
    check("fe: BELLA fully gone", "BELLA" not in src_html)
    n_saam = src_html.count("IN-Saam-Audition Group")
    check("fe: IN-Saam-Audition Group in both group lists (+roster)", n_saam >= 3, n_saam)
    n_ritu = src_html.count("IN-Ritu-Audition group")
    check("fe: IN-Ritu only left in historical ritu-pant roster entry", n_ritu == 1, n_ritu)
    ok_h = re.search(r"'holy':\s*\{ person: 'Holy',\s*group: 'IN-Holy-Audition group' \}", src_html)
    check("fe: audit roster holy -> IN-Holy-Audition group", ok_h)


def t_fe_v341540_regression():
    check("fe: crm region strip still present", 'id="crmRegionStrip"' in src_html)
    check("fe: crm colored buttons css still present",
          "#pg-crm-group .rw-head .btn{width:auto;flex:none;}" in src_html)
    check("fe: mark Duplicated button still wired",
          'id="crmApplyDup"' in src_html and "crmMark('Duplicated')" in src_html)


def t_fe_builds_match():
    be = re.search(r'XENA_BUILD = "([^"]+)"', src_be)
    fe = re.search(r"SAM19_BUILD='([^']+)'", src_html)
    check("fe/be build tags match", be and fe and be.group(1) == fe.group(1),
          (be.group(1) if be else None, fe.group(1) if fe else None))


NODE_FNS = ["crmRender", "crmRenderRegions", "crmMark", "crmExportGroup", "crmExportBind"]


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
t_be_saam_kept()
t_fe_build_tag()
t_fe_export_follows_region()
t_fe_hint_and_tooltips()
t_fe_saam_mention()
t_fe_v341550_regression()
t_fe_v341540_regression()
t_fe_builds_match()
t_fe_node_syntax()

fails = [r for r in results if not r[1]]
print("\n%d/%d passed" % (len(results) - len(fails), len(results)))
if fails:
    sys.exit(1)
print(json.dumps({"suite": "v34.15.6", "passed": len(results), "failed": 0}))
