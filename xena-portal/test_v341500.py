#!/usr/bin/env python3
# v34.15.0 "archive-live-query" -- Ahmed: "yes please proceed" (archiving plan
# step 1). Live search/query + duplicate radar fan out across the Grand Table
# + the 4 archive tables; /api/requests/single + pictures fall back to the
# archives; the analytics snapshot view merges per-archive daily snapshots
# with cross-table content-signature dedupe.
#
# Covers: py_compile of both shipped python files, AST extraction +
# functional test of the SHIPPED signature/tag/dedupe helpers (with stubbed
# field helpers), AST check of the shipped ARCHIVE_TABLES constant, static
# pins on BE + refresh_snapshot.py, refresh TABLES import check (8 tables,
# daily gates), node --check of the touched FE functions, a functional
# auditDupCardHtml chip test in node, and the FE/BE build-tag match.
import ast, importlib.util, os, py_compile, re, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
# The suite ships inside xena-portal/ but historically expected repo-root
# placement -- auto-detect so it runs from either spot.
CAND = [os.path.join(HERE, "xena-portal"), HERE]
BASE = next(c for c in CAND if os.path.exists(os.path.join(c, "api", "index.py")))
PY = os.path.join(BASE, "api", "index.py")
HTML = os.path.join(BASE, "index.html")
REFRESH = os.path.join(BASE, "refresh_snapshot.py")

src_py = open(PY, encoding="utf-8").read()
src_html = open(HTML, encoding="utf-8").read()
src_rs = open(REFRESH, encoding="utf-8").read()

results = []
def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS" if ok else "FAIL"), name, ("-- " + detail) if detail else "")

# ---------- 1. py_compile both shipped python files ----------
for label, path in (("api/index.py", PY), ("refresh_snapshot.py", REFRESH)):
    try:
        py_compile.compile(path, doraise=True)
        check("C1 py_compile %s" % label, True)
    except Exception as e:
        check("C1 py_compile %s" % label, False, str(e)[:200])

tree = ast.parse(src_py)

# ---------- 2. shipped ARCHIVE_TABLES constant (AST-exec, literal only) ----
arch_tables = None
for node in tree.body:
    if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "ARCHIVE_TABLES" for t in node.targets):
        ns = {}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), PY, "exec"), ns)
        arch_tables = ns["ARCHIVE_TABLES"]
        break
check("A1 ARCHIVE_TABLES extracted", isinstance(arch_tables, list) and len(arch_tables) == 4)
EXPECTED_ARCH = {
    "tblOz2eQvRP4QpxK": ("Archive 2026 H1", "requests_archive_2026h1.json"),
    "tbl7t5xNjBPNErS2": ("Archive 2026 H2", "requests_archive_2026h2.json"),
    "tblzHOQmsOJitGAA": ("Archive 2027 H1", "requests_archive_2027h1.json"),
    "tbleaLlK24VS7Def": ("Archive 2027 H2", "requests_archive_2027h2.json"),
}
got = {t["id"]: (t["name"], t["file"]) for t in (arch_tables or [])}
check("A2 archive ids/names/files match the real base", got == EXPECTED_ARCH,
      "" if got == EXPECTED_ARCH else repr(got))

# ---------- 3. functional: shipped signature/tag/dedupe helpers ----------
want = {}
for node in tree.body:
    if isinstance(node, ast.FunctionDef) and node.name in ("_request_row_signature", "_tag_query_items", "_dedupe_across_tables"):
        want[node.name] = node
check("H1 helpers found in shipped file", len(want) == 3, repr(sorted(want)))

from datetime import datetime
def get_field_local(fields, *names):
    for n in names:
        if n in fields and fields[n] not in (None, ""):
            return fields[n]
    return None
def extract_field_text(v):
    if v is None: return ""
    if isinstance(v, list): return " ".join(extract_field_text(x) for x in v)
    if isinstance(v, dict): return str(v.get("text") or v.get("name") or "")
    return str(v)
def parse_feishu_date(v):
    if v is None: return None
    if isinstance(v, (int, float)): return datetime.utcfromtimestamp(v / 1000)
    s = str(v).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try: return datetime.strptime(s, fmt)
        except ValueError: pass
    return None

ns = {"get_field_local": get_field_local, "extract_field_text": extract_field_text,
      "parse_feishu_date": parse_feishu_date, "ARCHIVE_TABLES": arch_tables}
mod = ast.Module(body=[want[n] for n in ("_request_row_signature", "_tag_query_items", "_dedupe_across_tables")], type_ignores=[])
exec(compile(ast.fix_missing_locations(mod), PY, "exec"), ns)
sig = ns["_request_row_signature"]; ded = ns["_dedupe_across_tables"]
GT = "tblFMYa3dP3Ciu0V"; H1 = "tblOz2eQvRP4QpxK"; H2 = "tbl7t5xNjBPNErS2"

base = {"Submitted on Copy": "2026-05-14 12:34:07", "User ID": "123456",
        "Otherapp ID": "9988", "Agency Code": "PK-100", "Request Type": "Agency",
        "Respondents": "Ahmed"}
twin = dict(base); twin["Submitted on Copy"] = "2026-05-14 12:34:59"  # copy-job truncation
check("F1 minute floor absorbs sub-second truncation", sig(base) == sig(twin) and sig(base) != "")
diff = dict(base); diff["User ID"] = "654321"
check("F2 different identity -> different signature", sig(base) != sig(diff))
check("F3 empty fields -> empty signature (never deduped)", sig({}) == "")

merged = ded([(GT, [{"record_id": "recGT1", "fields": base}]),
              (H1, [{"record_id": "recARCH1", "fields": twin},
                    {"record_id": "recARCH2", "fields": {"Submitted on Copy": "2026-06-01 09:00:00", "User ID": "777"}}])])
check("F4 archive twin dropped while GT original lives",
      [m["record_id"] for m in merged] == ["recGT1", "recARCH2"], repr([m["record_id"] for m in merged]))
check("F5 surviving archive row tagged with source",
      merged[1].get("_src_name") == "Archive 2026 H1" and merged[1].get("_src_table_id") == H1)
both = ded([(H1, [{"record_id": "a", "fields": twin}]), (H2, [{"record_id": "b", "fields": dict(twin)}])])
check("F6 H1/H2 double copy deduped to one", len(both) == 1)
nosig = ded([(GT, [{"record_id": "r1", "fields": {}}]), (H1, [{"record_id": "r2", "fields": {}}])])
check("F7 signature-less rows always kept", len(nosig) == 2)
only_arch = ded([(GT, []), (H1, [{"record_id": "solo", "fields": base}])])
check("F8 archive-only row flows through after GT deletion", [m["record_id"] for m in only_arch] == ["solo"])

# v34.15.1 regression (live-observed 2026-12-29): the copy job CANNOT write the
# auto CreatedTime field "Submitted on Copy" in the archive, so the twin's
# "Submitted on Copy" = copy date (e.g. 2026-12-27) while the GT original's =
# the real submission date -- signatures mismatched and the twin was NOT
# deduped (live query user_id=28824241 returned GT #1474 + Archive H1 #2).
# Fix: "Original Submitted On" (written by the copy job with the real date,
# 0 rows missing it in H1/H2) takes priority in the signature date.
arch_twin = dict(base)
arch_twin["Original Submitted On"] = "2026-05-14 12:34:07"   # real date, carried by copy job
arch_twin["Submitted on Copy"] = "2026-12-27 17:18:42"       # archive row creation = copy date
check("F9 archive twin w/ copy-date Submitted on Copy still matches GT original",
      sig(base) == sig(arch_twin), sig(base) + " vs " + sig(arch_twin))
merged9 = ded([(GT, [{"record_id": "recGT9", "fields": base}]),
               (H1, [{"record_id": "recARCH9", "fields": arch_twin}])])
check("F10 twin deduped via Original Submitted On", [m["record_id"] for m in merged9] == ["recGT9"])
# v34.15.2 regression (live-observed 2026-12-29): the snapshot pipeline's
# field projection dropped "Original Submitted On", so archive SNAPSHOT rows
# only carried "Submitted on Copy" = the COPY date -> all ~28k archived rows
# counted in the analytics "Current Month" (Ahmed's screenshot: 10,542
# December Agency Creations for PK). The archive rows DO carry "Submitted
# on" with the real date (verified: 28,277/28,277 rows, 0 suspicious), and
# GT rows have "Submitted on" == "Submitted on Copy" in all 23,846 rows --
# so "Submitted on" now outranks "Submitted on Copy" everywhere.
arch_legacy = dict(base)
arch_legacy["Submitted on"] = "2026-05-14 12:34:07"        # real date, present in snapshots
arch_legacy["Submitted on Copy"] = "2026-12-27 17:18:42"   # copy date (snapshot lacked Orig field)
check("F11 snapshot row w/o Original Submitted On still matches via Submitted on",
      sig(base) == sig(arch_legacy), sig(base) + " vs " + sig(arch_legacy))
merged11 = ded([(GT, [{"record_id": "recGT11", "fields": base}]),
                (H2, [{"record_id": "recARCH11", "fields": arch_legacy}])])
check("F12 legacy snapshot twin deduped", [m["record_id"] for m in merged11] == ["recGT11"])


# ---------- 4. BE static pins ----------
check("S1 BE build tag", 'XENA_BUILD = "v34.15.2 archive-snapshot-date-fix 2026-12-29"' in src_py)
check("S2 query table order constant", "_QUERY_TABLE_ORDER = [REQUESTS_TABLE_ID]" in src_py)
check("S3 archive snapshot loader", "def _get_archive_snapshot_items():" in src_py)
check("S4 merge wrapper keeps the old name", "def get_requests_table_snapshot(from_dt=None):" in src_py
      and "_get_requests_table_snapshot_grand(from_dt=from_dt)" in src_py)
check("S5 multi-table record fetch", "def _fetch_record_multi_table(record_id, tat, table_hint=\"\"):" in src_py)
check("S6 query url helper takes table_id", "def _query_search_url_and_headers(tat, table_id=None):" in src_py
      or "def _query_search_url_and_headers(tat, table_id=" in src_py)
check("S7 results carry source fields", '"source_table":' in src_py and '"source":' in src_py)
check("S8 batch OR fan-out across tables", "def _or_for_table(tid):" in src_py)
check("S9 single endpoint archive-aware", 'table_hint = sanitize_text(request.args.get(\'table\', \'\'))' in src_py)

# ---------- 5. refresh_snapshot.py pins + import ----------
check("R1 daily gate constant", "DAILY_REFRESH_INTERVAL_S = 23 * 3600" in src_rs)
check("R2 archive entries via daily builder loop",
      '"daily": True' in src_rs and "for _arch_id, _arch_file, _arch_label in [" in src_rs)
for f in ("requests_archive_2026h1.json", "requests_archive_2026h2.json",
          "requests_archive_2027h1.json", "requests_archive_2027h2.json"):
    check("R3 archive filename %s" % f, f in src_rs)
check("R4 fetch pool widened", "max_workers=6" in src_rs)
spec = importlib.util.spec_from_file_location("rs_shipped", REFRESH)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
check("R5 TABLES has 8 entries", len(m.TABLES) == 8, str(len(m.TABLES)))
arch_entries = {t["id"]: t for t in m.TABLES if t.get("daily")}
check("R6 archive tables daily-gated full mode",
      set(arch_entries) == set(EXPECTED_ARCH) and all(t["mode"] == "full" for t in arch_entries.values()))
req = next(t for t in m.TABLES if t["filename"] == "requests.json")
check("R7 archive projection inherits Requests aliases",
      all(t["aliases"] == req["aliases"] for t in arch_entries.values()))

# ---------- 6. FE static pins ----------
check("P1 FE build tag", "window.SAM19_BUILD='v34.15.2 archive-snapshot-date-fix 2026-12-29';" in src_html)
check("P2 chip css", ".qy-src-chip{" in src_html)
check("P3 source chip on 3 card spots", src_html.count("📦 ${escHtml(r.source)}") == 3,
      str(src_html.count("📦 ${escHtml(r.source)}")))
check("P4 radar scope label both verdicts",
      src_html.count("const dupScope = anyArchiveHit ? 'in Grand Table + Archives Ticket' : 'in Grand Table Ticket';") == 2)
check("P5 clean bubble covers archives", "all clear across the Grand Table + Archives." in src_html)

# ---------- 7. FE: node --check the touched functions ----------
def extract_fn(name):
    idx = src_html.find("function %s(" % name)
    assert idx >= 0, name
    # keep a leading "async " -- dropping it leaves top-level awaits invalid
    if src_html[max(0, idx - 6):idx] == "async ":
        idx -= 6
    b = src_html.find("{", idx); depth = 0
    for i in range(b, len(src_html)):
        if src_html[i] == "{": depth += 1
        elif src_html[i] == "}":
            depth -= 1
            if depth == 0: return src_html[idx:i + 1]
    raise AssertionError("unbalanced " + name)

for fname in ("twRadarCheck", "auditCheckDuplicates", "auditDupCardHtml", "runQuery"):
    try:
        fn_src = extract_fn(fname)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
            f.write(fn_src); p = f.name
        r = subprocess.run(["node", "--check", p], capture_output=True, text=True)
        check("N1 node --check %s" % fname, r.returncode == 0, r.stderr.strip()[:200])
    except Exception as e:
        check("N1 node --check %s" % fname, False, str(e)[:200])

# ---------- 8. FE functional: auditDupCardHtml chip in node ----------
harness = "\n".join([
    "function escHtml(s){ return String(s==null?'':s); }",
    "function qyStatusClass(s){ return ''; }",
    "function qyRow(k,v){ return ''; }",
    extract_fn("auditDupCardHtml"),
    r"""
var fails = [];
function t(n, ok, d){ if(!ok){ fails.push(n); console.log('FAIL', n, d || ''); } else console.log('PASS', n); }
var c1 = auditDupCardHtml({numbering:'123', source:'Archive 2026 H1', request_type:'Agency', status:'Done'}, new Set(['User ID']));
t('Q1 archive hit shows source chip', c1.indexOf('qy-src-chip') >= 0 && c1.indexOf('📦 Archive 2026 H1') >= 0, c1.slice(0,200));
var c2 = auditDupCardHtml({numbering:'123', source:'Grand Table', request_type:'Agency', status:'Done'}, new Set(['User ID']));
t('Q2 grand-table hit shows no chip', c2.indexOf('qy-src-chip') < 0);
var c3 = auditDupCardHtml({numbering:'123', request_type:'Agency', status:'Done'}, new Set(['User ID']));
t('Q3 missing source (old cached rows) shows no chip', c3.indexOf('qy-src-chip') < 0);
if(fails.length){ console.log('FUNCTIONAL_FAILS', fails.length); process.exit(1); }
console.log('FUNCTIONAL_OK');
""",
])
with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
    f.write(harness); hp = f.name
r2 = subprocess.run(["node", hp], capture_output=True, text=True)
sys.stdout.write(r2.stdout)
check("Q0 functional auditDupCardHtml", r2.returncode == 0 and "FUNCTIONAL_OK" in r2.stdout,
      r2.stderr.strip()[:200])

# ---------- 9. FE tag == BE tag ----------
be_tag = re.search(r'XENA_BUILD = "([^"]+)"', src_py).group(1)
fe_tag = re.search(r"window\.SAM19_BUILD='([^']+)';", src_html).group(1)
check("S10 FE tag == BE tag", be_tag == fe_tag, "BE=%s FE=%s" % (be_tag, fe_tag))

fails = [n for n, ok, _ in results if not ok]
print("=" * 60)
print("RESULT: %d/%d PASS" % (len(results) - len(fails), len(results)))
if fails:
    print("FAILING:", fails); sys.exit(1)
print("ALL GREEN -- v34.15.2 archive-snapshot-date-fix")
