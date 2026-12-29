#!/usr/bin/env python3
"""test_v341550.py -- verification suite for v34.15.5.

v34.15.5 = roster sync (Ahmed: "i added new acm in IN and new group for
him so sync that"). Live Grand Table options (verified 2026-12-30):
Acm Name (IN) = Holy/Vihan/Rudra/Ravikant/Ansh/Rocky/Saam (BELLA gone);
Mentioned Group gained IN-Holy-Audition group + IN-Saam-Audition Group
(IN-Ritu-Audition group gone). Sync targets:
- FE: inAcms, FIELD_SCHEMA + form-config "Acm Name (IN)" options,
  FIELD_SCHEMA + form-config "Mentioned Group" options, AUDIT_ACM_ROSTER
  (holy -> IN-Holy-Audition group; +saam group-only entry).
- BE: IN_ACMS + saam (bella/shivam kept for historical inference),
  ACM_CANONICAL + saam, ACM_AR_ALIASES + سام.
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
    check("be: XENA_BUILD v34.15.5", isinstance(build, str) and "v34.15.5" in build, build)


def t_be_in_acms():
    m = re.search(r"IN_ACMS\s*=\s*\{([^}]*)\}", src_be)
    ok = m and '"saam"' in m.group(1) and '"bella"' in m.group(1)
    check("be: IN_ACMS has saam (+bella kept for history)", ok, m.group(1) if m else None)


def t_be_canonical():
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


def t_fe_build_tag():
    m = re.search(r"SAM19_BUILD='([^']+)'", src_html)
    check("fe: SAM19_BUILD v34.15.5", m and "v34.15.5" in m.group(1), m.group(1) if m else None)


def t_fe_in_acm_lists():
    ok1 = 'const inAcms=["Holy","Vihan","Rudra","Ravikant","Ansh","Rocky","Saam"];' in src_html
    check("fe: inAcms synced (Saam in, BELLA out)", ok1)
    ok2 = '"Acm Name (IN)": { type: "select", options: ["Holy","Vihan","Rudra","Ravikant","Ansh","Rocky","Saam"]' in src_html
    check("fe: form Acm Name (IN) synced", ok2)
    ok3 = '"Acm Name (IN)": {"field_id": "fldyyFdl5i", "ui_type": "SingleSelect", "options": ["Holy", "Vihan", "Rudra", "Ravikant", "Ansh", "Rocky", "Saam"]}' in src_html
    check("fe: FIELD_SCHEMA Acm Name (IN) synced", ok3)
    check("fe: BELLA fully gone", "BELLA" not in src_html)


def t_fe_group_lists():
    n_holy = src_html.count("IN-Holy-Audition group")
    n_saam = src_html.count("IN-Saam-Audition Group")
    check("fe: IN-Saam-Audition Group in both group lists (+roster)", n_saam >= 3, n_saam)
    check("fe: IN-Holy-Audition group present (both lists + roster)", n_holy >= 3, n_holy)
    # IN-Ritu must be gone from the two select option lists; the only allowed
    # remaining reference is the historical 'ritu pant' audit-roster entry.
    n_ritu = src_html.count("IN-Ritu-Audition group")
    check("fe: IN-Ritu only left in historical ritu-pant roster entry", n_ritu == 1, n_ritu)


def t_fe_audit_roster():
    ok_h = re.search(r"'holy':\s*\{ person: 'Holy',\s*group: 'IN-Holy-Audition group' \}", src_html)
    check("fe: audit roster holy -> IN-Holy-Audition group", ok_h)
    ok_s = re.search(r"'saam':\s*\{ person: '',\s*group: 'IN-Saam-Audition Group' \}", src_html)
    check("fe: audit roster has saam (group autofill only)", ok_s)


def t_fe_builds_match():
    be = re.search(r'XENA_BUILD = "([^"]+)"', src_be)
    fe = re.search(r"SAM19_BUILD='([^']+)'", src_html)
    check("fe/be build tags match", be and fe and be.group(1) == fe.group(1),
          (be.group(1) if be else None, fe.group(1) if fe else None))


def t_fe_prior_features_intact():
    # v34.15.4 pins must survive the sync
    check("fe: crm region strip still present", 'id="crmRegionStrip"' in src_html)
    check("fe: crm colored buttons css still present",
          "#pg-crm-group .rw-head .btn{width:auto;flex:none;}" in src_html)
    check("fe: mark Duplicated button still wired",
          'id="crmApplyDup"' in src_html and "crmMark('Duplicated')" in src_html)


NODE_FNS = ["crmRender", "crmRenderRegions", "crmMark"]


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
t_be_in_acms()
t_be_canonical()
t_fe_build_tag()
t_fe_in_acm_lists()
t_fe_group_lists()
t_fe_audit_roster()
t_fe_builds_match()
t_fe_prior_features_intact()
t_fe_node_syntax()

fails = [r for r in results if not r[1]]
print("\n%d/%d passed" % (len(results) - len(fails), len(results)))
if fails:
    sys.exit(1)
print(json.dumps({"suite": "v34.15.5", "passed": len(results), "failed": 0}))
