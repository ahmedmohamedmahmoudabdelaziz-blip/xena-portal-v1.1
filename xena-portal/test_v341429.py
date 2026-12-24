#!/usr/bin/env python3
# v34.14.29 "chat-answer-images" -- Ahmed: "how can let it include the pic"
# KB pictures + citation links in chat answers render inline instead of raw
# markdown. Covers: BE /api/chat/img SSRF allowlist regex (ast-extracted from
# the SHIPPED file), static pins on the new route + FE wiring, node --check of
# the real chat module, and a functional mdLite/xaMediaHtml test run in node.
import ast, os, re, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(ROOT, "xena-portal", "api", "index.py")
HTML = os.path.join(ROOT, "xena-portal", "index.html")

src_py = open(PY, encoding="utf-8").read()
src_html = open(HTML, encoding="utf-8").read()

results = []
def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS" if ok else "FAIL"), name, ("-- " + detail) if detail else "")

# ---------- BE: extract the shipped _AILY_IMG_RX pattern via AST ----------
tree = ast.parse(src_py)
pattern = None
for node in tree.body:
    if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "_AILY_IMG_RX" for t in node.targets):
        call = node.value
        if isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "compile":
            arg = call.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                pattern = arg.value
assert pattern, "could not extract _AILY_IMG_RX"
RX = re.compile(pattern)

REAL1 = "https://micoworld.feishu.cn/al/api/v1/aily/namespace/_system/file_ac07c2f14f84e2ebd6334114798bb43/o/image/download"
REAL2 = "https://micoworld.feishu.cn/al/api/v1/aily/namespace/_system/file_8d9c4ca0f4734e2888572dea2e12efc/o/image/download"
m1 = RX.match(REAL1); m2 = RX.match(REAL2)
check("T1 real screenshot url 1 matches", m1 and m1.group(1) == "file_ac07c2f14f84e2ebd6334114798bb43")
check("T2 real screenshot url 2 matches", m2 and m2.group(1) == "file_8d9c4ca0f4734e2888572dea2e12efc")
evil = [
    "https://evil.com/al/api/v1/aily/namespace/_system/file_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/o/image/download",
    "https://micoworld.feishu.cn.evil.com/al/api/v1/aily/namespace/_system/file_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/o/image/download",
    "http://micoworld.feishu.cn/al/api/v1/aily/namespace/_system/file_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/o/image/download",
    "https://micoworld.feishu.cn/al/api/v1/aily/namespace/../file_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/o/image/download",
    "https://micoworld.feishu.cn/al/api/v1/aily/namespace/_system/file_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/o/image/download?x=1",
    "https://micoworld.feishu.cn/al/api/v1/aily/namespace/_system/file_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/o/file/download",
    "javascript:alert(1)",
    "https://micoworld.feishu.cn/al/api/v1/aily/namespace/_system/file_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/o/image/download.evil",
]
bad = [u for u in evil if RX.match(u)]
check("T3 evil urls all rejected", not bad, "leaked: %r" % bad if bad else "")

# ---------- static pins ----------
check("S1 /api/chat/img route present", "@app.route('/api/chat/img'" in src_py)
check("S2 preview_url strategy present", "with_preview_url" in src_py)
check("S2b route auths as the aily chat app", "tat = _aily_tenant_token() or get_tenant_access_token()" in src_py)
check("S3 FE binds image fallbacks in addMsg", "xaBindImgs(d);" in src_html)
check("S4 DOMPurify allows target/rel/loading",
      "ADD_ATTR:['dir','data-k','data-id','title','target','rel','loading']" in src_html)
check("S5 media css present", ".xaChatImg{" in src_html and ".xaImgFailed .xaImgCap::before" in src_html)
TAG = "v34.14.30 chat-img-aily-token 2026-12-25"
check("S6 BE tag bumped", 'XENA_BUILD = "%s"' % TAG in src_py)
check("S7 FE tag bumped", "window.SAM19_BUILD='%s';" % TAG in src_html)
be_tag = re.search(r'XENA_BUILD = "([^"]+)"', src_py).group(1)
fe_tag = re.search(r"window\.SAM19_BUILD='([^']+)';", src_html).group(1)
check("S8 FE tag == BE tag", be_tag == fe_tag, "BE=%s FE=%s" % (be_tag, fe_tag))

# ---------- FE: node --check on the real chat module ----------
lines = src_html.split("\n")
start = next(i for i, l in enumerate(lines) if 'id="xaChatModule"' in l)
end = next(i for i in range(start + 1, len(lines)) if "</script>" in lines[i])
module_js = "\n".join(lines[start + 1:end])
with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
    f.write(module_js); mod_path = f.name
r = subprocess.run(["node", "--check", mod_path], capture_output=True, text=True)
check("T4 chat module node --check", r.returncode == 0, r.stderr.strip()[:300])

# ---------- FE: functional mdLite / xaMediaHtml in node ----------
def extract_fn(name):
    idx = src_html.find("function %s(" % name)
    assert idx >= 0, name
    b = src_html.find("{", idx); depth = 0
    for i in range(b, len(src_html)):
        if src_html[i] == "{": depth += 1
        elif src_html[i] == "}":
            depth -= 1
            if depth == 0: return src_html[idx:i + 1]
    raise AssertionError("unbalanced " + name)

harness = "\n".join([
    "var loggedEmail='saleh@micous.com', loggedUser='Ahmed Samurai';",
    extract_fn("esc"),
    extract_fn("xaMediaHtml"),
    extract_fn("mdLite"),
    r"""
var fails = [];
function t(n, ok, d){ if(!ok){ fails.push(n + (d ? ' -- ' + d : '')); console.log('FAIL', n, d || ''); } else console.log('PASS', n); }
var AILY = 'https://micoworld.feishu.cn/al/api/v1/aily/namespace/_system/file_ac07c2f14f84e2ebd6334114798bb43/o/image/download';
var out1 = mdLite('Step one:\n![Wrong vs correct device name examples](' + AILY + ')');
t('F1 aily image proxied', out1.indexOf('<img class="xaChatImg"') >= 0 && out1.indexOf('/api/chat/img?u=') >= 0 && out1.indexOf(encodeURIComponent(AILY)) >= 0, out1.slice(0,200));
t('F2 caption kept', out1.indexOf('<span class="xaImgCap">Wrong vs correct device name examples</span>') >= 0);
var out2 = mdLite('See [Bind Requests Guidelines](https://micoworld.feishu.cn/docx/Q8eydrWkVoGGcOxrOUcub1dn2g) for details.');
t('F3 doc link clickable', out2.indexOf('<a class="xaLink" href="https://micoworld.feishu.cn/docx/Q8eydrWkVoGGcOxrOUcub1dn2g" target="_blank" rel="noopener noreferrer">') >= 0, out2.slice(0,240));
var out3 = mdLite('![logo](https://example.com/logo.png)');
t('F4 external image direct', out3.indexOf('src="https://example.com/logo.png"') >= 0 && out3.indexOf('/api/chat/img') < 0, out3);
var out4 = mdLite('![x](javascript:alert(1)) and [y](javascript:alert(2))');
t('F5 javascript urls stay inert text', out4.indexOf('<img') < 0 && out4.indexOf('<a ') < 0, out4);
var out5 = mdLite('![<img src=x onerror=alert(1)>](' + AILY + ')');
t('F6 alt escaped (no live tag, text inert)', out5.indexOf('<img src=x') < 0 && out5.indexOf('&lt;img src=x onerror=alert(1)&gt;') >= 0, out5.slice(0,240));
var out6 = mdLite('[click](https://example.com/"onmouseover="alert(1))');
t('F7 quote breakout escaped', out6.indexOf('&quot;') >= 0 && out6.indexOf('href="https://example.com/&quot;') >= 0, out6);
var out7 = mdLite('plain **bold** text\nsecond line');
t('F8 bold + br survive', out7.indexOf('<b>bold</b>') >= 0 && out7.indexOf('<br>') >= 0);
t('F9 no placeholder leak', out1.indexOf('\u0000M0') < 0, out1.slice(0,120));
t('F10 no null bytes', [out1,out2,out3,out4,out5,out6,out7].every(function(o){ return o.indexOf('\u0000') < 0; }));
if(fails.length){ console.log('FUNCTIONAL_FAILS', fails.length); process.exit(1); }
console.log('FUNCTIONAL_OK');
""",
])
with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
    f.write(harness); fn_path = f.name
r2 = subprocess.run(["node", fn_path], capture_output=True, text=True)
sys.stdout.write(r2.stdout)
if r2.returncode != 0:
    sys.stdout.write(r2.stderr)
check("T5 functional mdLite media tests", r2.returncode == 0 and "FUNCTIONAL_OK" in r2.stdout,
      r2.stderr.strip()[:300])

fails = [n for n, ok, _ in results if not ok]
print("=" * 60)
print("RESULT: %d/%d PASS" % (len(results) - len(fails), len(results)))
if fails:
    print("FAILING:", fails); sys.exit(1)
print("ALL GREEN -- v34.14.30 chat-img-aily-token")
