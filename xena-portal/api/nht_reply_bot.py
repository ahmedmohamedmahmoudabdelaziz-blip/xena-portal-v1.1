# -*- coding: utf-8 -*-
"""
nht_reply_bot.py — NHT Chinese-card reply bot (Phase 3.5)

Real in-chat Approve/Reject for NHT cases, inside Lark only (no browser tab).

How it works:
  1. POLLER (every NHT_POLL_SECONDS): finds Main Table records where
     "Send to Chinese" = Send, "Chinese flow receivers" is set, and
     "Chinese card message ID" is empty -> sends each receiver a P2P
     interactive card (JSON 2.0) with a reason input + Confirm/Reject
     buttons -> writes the card message_id back to the record.
  2. WS CALLBACK (card.action.trigger, long-connection mode — outbound
     WebSocket from us to Feishu, no public URL, unaffected by the GFW
     block that kills webhooks): writes the decision to the record
     (Chinese Outcome / reply note / replied-at + operator) and flips the
     card in place to a result card with an Undo button.
  3. MESSAGE EVENTS (im.message.receive_v1): a text or image reply to the
     card message is filed onto the case (note append / attachment upload)
     and acknowledged with a short reply.

Designed to run as daemon threads inside the existing Render service
(memory-guarded) or standalone for live testing:
    FEISHU_APP_ID=... FEISHU_APP_SECRET=... python3 nht_reply_bot.py

Base field ids are hard-coded (stable per Base clone — verify after any
re-clone): see FIELDS below.
"""

import json
import logging
import os
import threading
import time
from collections import deque

import requests

def _load_lark_lite():
    """v34.14.23: load ONLY the parts of lark-oapi this bot uses.

    `import lark_oapi` executes the package __init__, which imports ~10,000
    generated service modules (measured 2026-12-20: +174MB RSS -- the reason
    the bot child sat at ~234MB). The bot needs just the WebSocket client, two
    event/callback models and a dispatcher for TWO event types. Here the
    package __init__ is skipped (empty module with the real __path__), the
    giant `dispatcher_handler` (imports every service's processor) is replaced
    by a ~30-line dispatcher, and the models are imported straight from their
    files. Measured: +26MB instead of +145-174MB, identical payload handling
    (verified with simulated message + card-click frames).
    Any failure here falls back to the real SDK import below."""
    import importlib.util
    import sys as _sys
    import types as _types
    spec = importlib.util.find_spec("lark_oapi")
    if spec is None or not spec.origin:
        raise ImportError("lark_oapi not installed")
    root = os.path.dirname(spec.origin)
    pkg = _types.ModuleType("lark_oapi")
    pkg.__path__ = [root]
    pkg.__file__ = spec.origin
    _sys.modules["lark_oapi"] = pkg
    for _n in ("lark_oapi.api", "lark_oapi.api.im", "lark_oapi.api.im.v1",
               "lark_oapi.api.im.v1.model"):
        _m = _types.ModuleType(_n)
        _m.__path__ = [os.path.join(root, *_n.split(".")[1:])]
        _sys.modules[_n] = _m
    from lark_oapi.core.json import JSON
    from lark_oapi.core.enum import LogLevel
    from lark_oapi.event.callback.model.p2_card_action_trigger import (
        CallBackCard, CallBackToast, P2CardActionTrigger,
        P2CardActionTriggerResponse)
    from lark_oapi.api.im.v1.model.p2_im_message_receive_v1 import P2ImMessageReceiveV1

    class _Dispatcher(object):
        def __init__(self, routes):
            self._routes = routes

        @classmethod
        def builder(cls, *_a, **_k):
            return _DispatcherBuilder()

        def _do_without_validation(self, payload):
            raw = payload.decode("utf-8")
            hdr = (json.loads(raw).get("header") or {})
            et = hdr.get("event_type")
            fn = self._routes.get(et)
            if fn is None:
                return None  # events we did not subscribe to are ignored
            if et == "card.action.trigger":
                return fn(JSON.unmarshal(raw, P2CardActionTrigger))
            if et == "im.message.receive_v1":
                fn(JSON.unmarshal(raw, P2ImMessageReceiveV1))
            return None

    class _DispatcherBuilder(object):
        def __init__(self):
            self._routes = {}

        def register_p2_card_action_trigger(self, f):
            self._routes["card.action.trigger"] = f
            return self

        def register_p2_im_message_receive_v1(self, f):
            self._routes["im.message.receive_v1"] = f
            return self

        def register_p2_im_chat_access_event_bot_p2p_chat_entered_v1(self, f):
            return self  # ignored (no-op in the bot anyway)

        def build(self):
            return _Dispatcher(self._routes)

    _stub = _types.ModuleType("lark_oapi.event.dispatcher_handler")
    _stub.EventDispatcherHandler = _Dispatcher
    _sys.modules["lark_oapi.event.dispatcher_handler"] = _stub
    import lark_oapi.event as _ev
    _ev.dispatcher_handler = _stub
    import lark_oapi.ws as _ws
    pkg.ws = _ws
    pkg.LogLevel = LogLevel
    pkg.EventDispatcherHandler = _Dispatcher
    return (pkg, P2ImMessageReceiveV1, CallBackCard, CallBackToast,
            P2CardActionTrigger, P2CardActionTriggerResponse)


try:
    (lark, P2ImMessageReceiveV1, CallBackCard, CallBackToast,
     P2CardActionTrigger, P2CardActionTriggerResponse) = _load_lark_lite()
    LARK_LITE = True
except Exception as _lite_err:  # fall back to the full SDK (works, just heavy)
    import sys as _sys2
    for _k in [k for k in _sys2.modules if k == "lark_oapi" or k.startswith("lark_oapi.")]:
        _sys2.modules.pop(_k, None)
    import lark_oapi as lark
    from lark_oapi.api.im.v1 import P2ImMessageReceiveV1
    from lark_oapi.event.callback.model.p2_card_action_trigger import (
        CallBackCard,
        CallBackToast,
        P2CardActionTrigger,
        P2CardActionTriggerResponse,
    )
    LARK_LITE = False

log = logging.getLogger("nht_reply_bot")

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
# v34.14.0: NHT_* env only, no FEISHU_* fallback -- the Render portal's
# FEISHU_APP_ID/SECRET belong to a DIFFERENT app (Audition Assistance chat);
# falling back would connect this bot's WebSocket + send cards as the wrong bot.
APP_ID = os.environ.get("NHT_FEISHU_APP_ID", "")
APP_SECRET = os.environ.get("NHT_FEISHU_APP_SECRET", "")
BASE_TOKEN = os.environ.get("NHT_BASE_TOKEN", "LSVdb58RkahnaTsvO4BcMPfDn1e")
TABLE_ID = os.environ.get("NHT_TABLE_ID", "tblM3zzUdFOYtlaV")
POLL_SECONDS = int(os.environ.get("NHT_POLL_SECONDS", "60"))
POLL_BATCH = int(os.environ.get("NHT_POLL_BATCH", "10"))
# v34.14.13: the poller touches this file once per cycle; the portal worker
# reads it into /api/health as nht.heartbeat_age_s (bot-loop liveness).
HEARTBEAT_PATH = os.environ.get("NHT_BOT_HEARTBEAT", "/tmp/nht_bot_heartbeat.json")
EVID_TABLE_ID = os.environ.get("NHT_EVID_TABLE_ID", "tblRm7HgqO6BZMEi")  # NHT Evidence Uploads
FORM_SHARE_URL = os.environ.get(
    "NHT_FORM_SHARE_URL",
    "https://micoworld.feishu.cn/share/base/shrcnDSQyxTD08sOhsbecBxt85f")
MAX_IMAGE_BYTES = int(os.environ.get("NHT_MAX_IMAGE_MB", "10")) * 1024 * 1024
HTTP_TIMEOUT = 15
OPEN_BASE = "https://open.feishu.cn/open-apis"

# Base field ids (Main Table) — grounded via +field-list 2026-12-08
F_SEND = "fldZvotgbq"        # Send to Chinese (select: Send)
F_RECEIVERS = "fldm897Ips"   # Chinese flow receivers (user)
F_CARD_MSG = "fldsyRkRlY"    # Chinese card message ID (text)
F_OUTCOME = "fldi6qGxTk"     # Chinese Outcome (select: Confirmed/Rejected)
F_SENT_AT = "fldnYvBcfH"     # Chinese sent at (datetime)
F_REPLIED_AT = "fld5CtWKAk"  # Chinese replied at (datetime)
F_NOTE = "fldNOdLF6H"        # Chinese reply note (text)
F_ATTACH = "fldvufeFEV"      # Chinese reply attachment (attachment)
# display-only
F_CASE = "fldpUNVYMo"        # Case No (auto_number)
F_HOST = "fldYGzD1XS"        # Norm host ID (text)
F_CUR_AG = "flduQDtBGN"      # Norm current agency (text)
F_NEW_AG = "fld3q4cQFk"      # Norm inviting agency (text)
F_BUYOUT = "fld9KUFveQ"      # Buyout Price (number)
F_TIER = "fldyGpE67v"        # Price Tier (select)
F_CASE_ID = "fld6xJ7GGB"     # case_id (text) — record link helper

DECISION_LABEL = {"confirm": ("Confirmed", "✅ Confirmed"), "reject": ("Rejected", "❌ Rejected")}

# Field NAMES for reads — the Bitable API returns record fields keyed by name;
# writes accept field ids (F_* above).
FN_SEND = "Send to Chinese"
FN_RECEIVERS = "Chinese flow receivers"
FN_CARD_MSG = "Chinese card message ID"
FN_SHOT_KEYS = "Chinese shot image keys"
FN_OUTCOME = "Chinese Outcome"
FN_NOTE = "Chinese reply note"
FN_ATTACH = "Chinese reply attachment"
FN_CASE = "Case No"
FN_HOST = "Norm host ID"
FN_CUR_AG = "Norm current agency"
FN_NEW_AG = "Norm inviting agency"
FN_BUYOUT = "Buyout Price"
FN_TIER = "Price Tier"
FN_SENT_AT = "Chinese sent at"
FN_REPLIED_AT = "Chinese replied at"


# ---------------------------------------------------------------------------
# Tiny tenant-token cached HTTP client (raw API keeps memory profile flat)
# ---------------------------------------------------------------------------
class LarkHTTP:
    def __init__(self, app_id, app_secret):
        self.app_id = app_id
        self.app_secret = app_secret
        self._token = None
        self._token_exp = 0.0
        self._lock = threading.Lock()
        self._s = requests.Session()

    def token(self):
        with self._lock:
            if self._token and time.time() < self._token_exp:
                return self._token
            r = self._s.post(
                OPEN_BASE + "/auth/v3/tenant_access_token/internal",
                json={"app_id": self.app_id, "app_secret": self.app_secret},
                timeout=HTTP_TIMEOUT,
            )
            d = r.json()
            if d.get("code") != 0:
                raise RuntimeError("tenant_access_token failed: %s" % d.get("msg"))
            self._token = d["tenant_access_token"]
            self._token_exp = time.time() + int(d.get("expire", 7200)) - 300
            return self._token

    def call(self, method, path, **kw):
        kw.setdefault("timeout", HTTP_TIMEOUT)
        headers = kw.pop("headers", {})
        headers["Authorization"] = "Bearer " + self.token()
        r = self._s.request(method, OPEN_BASE + path, headers=headers, **kw)
        try:
            return r.json()
        except ValueError:
            return {"code": -1, "msg": "non-json response %s" % r.status_code, "_raw": r}

    # -- Base helpers -------------------------------------------------------
    def search_records(self, conditions, field_ids, limit=POLL_BATCH, table_id=TABLE_ID):
        body = {
            "filter": {"conjunction": "and", "conditions": conditions},
            "field_names": None,
            "page_size": min(limit, 100),
        }
        d = self.call(
            "POST",
            "/bitable/v1/apps/%s/tables/%s/records/search" % (BASE_TOKEN, table_id),
            params={"user_id_type": "open_id"},
            json=body,
        )
        items = ((d.get("data") or {}).get("items")) or []
        # re-fetch projected fields are not supported by search filter on
        # names; we read full records then project locally (small batch).
        out = []
        for it in items:
            f = it.get("fields") or {}
            out.append({"record_id": it.get("record_id"), "fields": f})
            if len(out) >= limit:
                break
        return out

    def update_record(self, record_id, fields, table_id=TABLE_ID):
        # batch_update on purpose: Base automation triggers listen for
        # "openAPIBatchUpdate", not single-record PUT writes.
        d = self.call(
            "POST",
            "/bitable/v1/apps/%s/tables/%s/records/batch_update" % (BASE_TOKEN, table_id),
            json={"records": [{"record_id": record_id, "fields": fields}]},
        )
        if d.get("code") != 0:
            log.warning("update_record %s failed: %s %s", record_id, d.get("code"), d.get("msg"))
        return d.get("code") == 0

    # -- IM helpers ---------------------------------------------------------
    def send_card(self, open_id, card):
        d = self.call(
            "POST",
            "/im/v1/messages",
            params={"receive_id_type": "open_id"},
            json={"receive_id": open_id, "msg_type": "interactive",
                  "content": json.dumps(card, ensure_ascii=False)},
        )
        if d.get("code") != 0:
            log.warning("send_card to %s failed: %s %s", open_id, d.get("code"), d.get("msg"))
            return None
        return ((d.get("data") or {}).get("message_id"))

    def reply_text(self, message_id, text):
        d = self.call(
            "POST",
            "/im/v1/messages/%s/reply" % message_id,
            json={"msg_type": "text", "content": json.dumps({"text": text}, ensure_ascii=False)},
        )
        return d.get("code") == 0

    def send_text(self, open_id, text):
        d = self.call(
            "POST",
            "/im/v1/messages",
            params={"receive_id_type": "open_id"},
            json={"receive_id": open_id, "msg_type": "text",
                  "content": json.dumps({"text": text}, ensure_ascii=False)},
        )
        return d.get("code") == 0

    def get_message(self, message_id):
        d = self.call("GET", "/im/v1/messages/%s" % message_id)
        if d.get("code") != 0:
            return None
        items = ((d.get("data") or {}).get("items")) or []
        return items[0] if items else None

    def add_reaction(self, message_id, emoji_type="DONE"):
        """Silent confirmation: ✅ reaction on the user's message instead of
        a text reply. Returns False when the emoji type is rejected."""
        try:
            d = self.call("POST", "/im/v1/messages/%s/reactions" % message_id,
                          json={"reaction_type": {"emoji_type": emoji_type}})
            return d.get("code") == 0
        except Exception:
            return False

    def download_image(self, message_id, image_key):
        headers = {"Authorization": "Bearer " + self.token()}
        r = self._s.get(
            OPEN_BASE + "/im/v1/messages/%s/resources/%s" % (message_id, image_key),
            params={"type": "image"}, headers=headers, stream=True, timeout=60,
        )
        if r.status_code != 200:
            log.warning("download_image %s -> %s", image_key, r.status_code)
            return None, None
        buf = bytearray()
        for chunk in r.iter_content(65536):
            buf.extend(chunk)
            if len(buf) > MAX_IMAGE_BYTES:
                log.warning("image %s over %d bytes, skipped", image_key, MAX_IMAGE_BYTES)
                return None, None
        name = (r.headers.get("Content-Disposition") or "")
        fname = "nht_evidence.jpg"
        if "filename=" in name:
            fname = name.split("filename=", 1)[1].strip('"; ') or fname
        return bytes(buf), fname

    # -- Drive media upload (Base attachment) --------------------------------
    def upload_media(self, data, filename):
        headers = {"Authorization": "Bearer " + self.token()}
        form = {
            "file_name": (None, filename),
            "parent_type": (None, "bitable_file"),
            "parent_node": (None, BASE_TOKEN),
            "size": (None, str(len(data))),
            "file": (filename, data),
        }
        r = self._s.post(OPEN_BASE + "/drive/v1/medias/upload_all",
                         headers=headers, files=form, timeout=60)
        try:
            d = r.json()
        except ValueError:
            return None
        if d.get("code") != 0:
            log.warning("upload_media failed: %s %s", d.get("code"), d.get("msg"))
            return None
        return (d.get("data") or {}).get("file_token")

    def download_media(self, file_token):
        """Download a Drive/Base attachment. Tries direct media download,
        then the tmp-url route with bitable extra (form-uploaded files)."""
        headers = {"Authorization": "Bearer " + self.token()}
        try:
            r = self._s.get(OPEN_BASE + "/drive/v1/medias/%s/download" % file_token,
                            headers=headers, stream=True, timeout=60)
            if r.status_code == 200:
                return r.content
        except Exception as e:
            log.warning("download_media direct %s failed: %s", file_token, e)
        try:
            import urllib.parse as _up
            extra = _up.quote(json.dumps(
                {"bitablePerm": {"tableId": EVID_TABLE_ID, "rev": 0}}))
            d = self.call("GET", "/drive/v1/medias/batch_get_tmp_download_url",
                          params={"file_tokens": file_token, "extra": extra})
            urls = ((d.get("data") or {}).get("tmp_download_urls")) or []
            if urls and urls[0].get("tmp_download_url"):
                r2 = self._s.get(urls[0]["tmp_download_url"], timeout=60)
                if r2.status_code == 200:
                    return r2.content
        except Exception as e:
            log.warning("download_media tmp %s failed: %s", file_token, e)
        return None

    def upload_im_image(self, data, filename):
        """Upload bytes as an IM image -> img_key usable in card img elements."""
        headers = {"Authorization": "Bearer " + self.token()}
        form = {"image_type": (None, "message"), "image": (filename, data)}
        try:
            r = self._s.post(OPEN_BASE + "/im/v1/images",
                             headers=headers, files=form, timeout=60)
            d = r.json()
        except Exception as e:
            log.warning("upload_im_image failed: %s", e)
            return None
        if d.get("code") != 0:
            log.warning("upload_im_image: %s %s", d.get("code"), d.get("msg"))
            return None
        return (d.get("data") or {}).get("image_key")

    def update_card_message(self, message_id, card):
        d = self.call(
            "PATCH", "/im/v1/messages/%s" % message_id,
            json={"content": json.dumps(card, ensure_ascii=False)},
        )
        if d.get("code") != 0:
            log.warning("update_card_message %s failed: %s %s",
                        message_id, d.get("code"), d.get("msg"))
        return d.get("code") == 0

    # -- Contact (name resolution, optional scope) ---------------------------
    def user_name(self, open_id):
        try:
            d = self.call("GET", "/contact/v3/users/%s" % open_id,
                          params={"user_id_type": "open_id"})
            if d.get("code") == 0:
                u = (d.get("data") or {}).get("user") or {}
                return u.get("name") or open_id[:12]
        except Exception:
            pass
        return open_id[:12]


# ---------------------------------------------------------------------------
# Card builders
# ---------------------------------------------------------------------------
# Custom gradient banner strips (generated, uploaded as IM images) -
# state-coded, replaces the standard header templates.


def _inject_shots(card, shot_keys_str, note_str=None, max_show=6, max_notes=5):
    """Evidence section AFTER the buttons, just before the footer: tiny
    thumbnails (tap to enlarge) PLUS the written notes. [Screenshot] note
    lines are skipped - the thumbnails already represent them. Long note
    history is capped to the last few lines."""
    keys = [k.strip() for k in (shot_keys_str or "").split(",") if k.strip()]
    note_lines = [l.strip() for l in (note_str or "").split("\n")
                  if l.strip() and not l.strip().startswith("[Screenshot]")]
    if not keys and not note_lines:
        return card
    elems = card.get("body", {}).get("elements", [])
    block = [{"tag": "hr"}]
    if keys:
        show = keys[-max_show:]
        block.append({"tag": "markdown",
                      "content": ("\U0001f4ce **Evidence (%d)** \u2014 tap to enlarge"
                                  % len(keys))})
        if len(show) == 1:
            block.append({"tag": "img", "img_key": show[0], "custom_width": 120,
                          "alt": {"tag": "plain_text", "content": "screenshot"}})
        else:
            block.append({"tag": "img_combination", "combination_mode": "trisect",
                          "corner_radius": "6px",
                          "img_list": [{"img_key": k} for k in show]})
    if note_lines:
        show_n = note_lines[-max_notes:]
        hidden = len(note_lines) - len(show_n)
        content = "\U0001f4dd **Notes**\n" + "\n".join(show_n)
        if hidden > 0:
            content += ("\n<font color='nht_muted'>\u2026 %d earlier note(s) "
                        "in the case record</font>" % hidden)
        block.append({"tag": "markdown", "content": content})
    insert_at = max(len(elems) - 2, 0)   # before the footer; buttons are last
    for i, el in enumerate(block):
        elems.insert(insert_at + i, el)
    return card

def _txt(fields, fid, default=""):
    v = fields.get(fid)
    if v is None:
        return default
    if isinstance(v, list):  # rich text segments
        return "".join(seg.get("text", "") if isinstance(seg, dict) else str(seg) for seg in v) or default
    if isinstance(v, dict):
        return str(v.get("name") or v.get("text") or default)
    return str(v)


def _form_url(case_no):
    """Evidence form link with the case number prefilled (and the question
    hidden is NOT used - receivers may still need to see/edit it)."""
    from urllib.parse import quote
    return FORM_SHARE_URL + "?prefill_" + quote("案件号 Case No") + "=" + quote(case_no or "")


# v34.14.3: card shape mirrors the NHT console handover card (owner's
# reference design): colored header + subtitle, 2-column fact grid,
# bold guidance block, Approve / Reject / Open case button row.
# State -> header template color.
_STATE_STYLE = {
    "pending":   "turquoise",
    "reminder":  "orange",
    "confirmed": "green",
    "rejected":  "red",
    "expired":   "grey",
}

_MUTED_STYLE = {"color": {"nht_muted": {"light_mode": "#6B7280",
                                        "dark_mode": "#9AA4B2"}}}

# Stage -> flow phrase for the header subtitle.
_STAGE_FLOW = {
    "Awaiting Payment": "execute payment / gift flow",
    "Awaiting Gift": "execute gift flow",
}

# Current Agency Decision -> suffix on the paying-agency guidance line.
_DECISION_SUFFIX = {
    "Accepted": "(CURRENT agency approved it)",
    "Rejected": "(CURRENT agency declined it)",
}


def _num_txt(fields, fid):
    """Number field -> clean int string (Bitable numbers arrive as floats)."""
    v = fields.get(fid)
    if isinstance(v, (int, float)):
        return str(int(v)) if float(v).is_integer() else str(v)
    return _txt(fields, fid, "")


def _fmt_int(v):
    """100000 -> '100,000'; empty/non-numeric passes through."""
    if v in (None, ""):
        return ""
    try:
        return "{:,}".format(int(float(str(v).replace(",", ""))))
    except (TypeError, ValueError):
        return str(v)


def _grid_cell(label, value):
    """Fact-grid cell: muted caps label above a bold value."""
    return {"tag": "markdown",
            "content": "<font color='nht_muted'>%s</font>\n**%s**" % (label, value)}


def _grid_row(pairs):
    """One row of the 2-column fact grid."""
    return {"tag": "column_set", "flex_mode": "bisect", "columns": [
        {"tag": "column", "width": "weight", "weight": 1,
         "elements": [_grid_cell(label, value)]} for label, value in pairs]}


def _open_case_button(record_id):
    url = ("https://micoworld.feishu.cn/base/%s?table=%s&record=%s"
           % (BASE_TOKEN, TABLE_ID, record_id))
    return {"tag": "button", "type": "default", "name": "btn_open_case",
            "text": {"tag": "plain_text", "content": "Open case"},
            "behaviors": [{"type": "open_url", "value": {"url": url}}]}


def _header(state, case_no, subtitle=None):
    h = {"template": _STATE_STYLE[state],
         "title": {"tag": "plain_text",
                   "content": "NHT \u00b7 Host Transfer Handover"}}
    if subtitle:
        h["subtitle"] = {"tag": "plain_text", "content": subtitle}
    return h


def _action_button(name, label, btype, record_id, case_no, action):
    return {"tag": "button", "type": btype, "name": name,
            "text": {"tag": "plain_text", "content": label},
            "behaviors": [{"type": "callback", "value": {
                "nht": 1, "a": action, "rid": record_id, "case": case_no}}]}


def _fact_lines(pairs):
    """Audit-page style details: one `Label: Value` line per row, muted label
    + bold value. Empty values are skipped."""
    return {"tag": "markdown", "content": "\n".join(
        "<font color='nht_muted'>%s:</font> **%s**" % (k, v)
        for k, v in pairs if v and v != "\u2014")}


def build_card(record_id, fields):
    case_no = _txt(fields, "Case No", record_id)
    host_id = _num_txt(fields, "host_user_id") or _txt(fields, "Norm host ID", "\u2014")
    current = _txt(fields, "Norm current agency", "\u2014")
    amount = _fmt_int(_num_txt(fields, "Buyout Price")) or "\u2014"
    tier = _txt(fields, "Price Tier", "\u2014")
    region = _txt(fields, "Region", "\u2014")
    stage = _txt(fields, "Stage", "\u2014")
    fee = _txt(fields, "Fee status", "") or "\u2014"
    decision = _txt(fields, "Current Agency Decision", "")
    suffix = _DECISION_SUFFIX.get(decision, "(awaiting CURRENT agency approval)")
    op_note = _txt(fields, "Decision note", "")
    flow = _STAGE_FLOW.get(stage) or (
        stage if stage != "\u2014" else "execute payment / gift flow")
    ts_str = time.strftime("%Y-%m-%d %H:%M", time.gmtime(time.time() + 8 * 3600))

    elements = [
        _grid_row([("CASE NO", case_no), ("HOST ID", host_id)]),
        _grid_row([("PAYING AGENCY", current),
                   ("REQUESTED GIFT AMOUNT", amount)]),
        _grid_row([("TIER", tier), ("REGION", region)]),
        {"tag": "markdown",
         "content": "<font color='nht_muted'>STAGE</font>\n**%s**" % stage},
        {"tag": "hr"},
        {"tag": "markdown", "content": "\n".join([
            "**Case: %s \u00b7 Stage: %s**" % (case_no, stage),
            ("**Paying agency: %s \u2014 the ONLY agency charged for "
             "this payment %s.**" % (current, suffix)),
            "**Promise fee: %s**" % fee,
        ])},
    ]
    if op_note:
        elements.append({"tag": "markdown",
                         "content": ("<font color='nht_muted'>Note from "
                                     "operator: %s</font>" % op_note)})
    elements.append({"tag": "markdown",
                     "content": ("<font color='nht_muted'>NHT bot \u00b7 sent %s "
                                 "(UTC+8) \u00b7 reply to this card to add "
                                 "notes</font>" % ts_str)})
    elements.append({"tag": "column_set", "flex_mode": "trisect", "columns": [
        {"tag": "column", "width": "weight", "weight": 1, "elements": [
            _action_button("btn_confirm", "Approve",
                           "primary", record_id, case_no, "confirm")]},
        {"tag": "column", "width": "weight", "weight": 1, "elements": [
            _action_button("btn_reject", "Reject",
                           "default", record_id, case_no, "reject")]},
        {"tag": "column", "width": "weight", "weight": 1, "elements": [
            _open_case_button(record_id)]},
    ]})

    return {
        "schema": "2.0",
        "config": {"update_multi": True, "wide_screen_mode": True,
                   "style": _MUTED_STYLE,
                   "summary": {"content": "[NHT] %s \u00b7 Response needed" % case_no}},
        "header": _header("pending", case_no,
                          "Case %s \u2014 %s" % (case_no, flow)),
        "body": {"elements": elements},
    }


def build_result_card(record_id, case_no, decision_key, actor, reason, ts_str):
    confirmed = decision_key == "confirm"
    state = "confirmed" if confirmed else "rejected"
    mark = "\u2705" if confirmed else "\u274c"
    word = "Confirmed" if confirmed else "Rejected"
    elements = [
        # Result banner first - nobody should scroll to see what happened.
        {"tag": "markdown",
         "content": "**%s %s by %s** \u00b7 %s"
                    % (mark, word, actor or "\u2014", ts_str or "\u2014")},
    ]
    if reason:
        elements.append({"tag": "markdown",
                         "content": "<font color='nht_muted'>Reason: %s</font>"
                                    % reason})
    elements.append({"tag": "markdown",
                     "content": ("<font color='nht_muted'>NHT bot \u00b7 reply "
                                 "to this card to add notes</font>")})
    elements.append({"tag": "column_set", "flex_mode": "bisect", "columns": [
        {"tag": "column", "width": "weight", "weight": 1, "elements": [
            _action_button("btn_undo", "\u21a9\ufe0f Undo (misclick)",
                           "default", record_id, case_no, "undo")]},
        {"tag": "column", "width": "weight", "weight": 1, "elements": [
            _open_case_button(record_id)]},
    ]})
    return {
        "schema": "2.0",
        "config": {"update_multi": True, "wide_screen_mode": True,
                   "style": _MUTED_STYLE,
                   "summary": {"content": "[NHT] %s \u00b7 %s" % (case_no, word)}},
        "header": _header(state, case_no,
                          "Case %s \u2014 %s" % (case_no, word)),
        "body": {"elements": elements},
    }

class NHTBot:
    def __init__(self, mem_guard=None):
        self.api = LarkHTTP(APP_ID, APP_SECRET)
        self._seen_msgs = deque(maxlen=500)     # dedupe im events
        self._seen_set = set()
        self._pending_lock = threading.Lock()
        self._pending = {}                       # record_id -> message_id (send in flight)
        self._inflight = set()                   # record_ids with a card action being written
        self._name_cache = {}                    # open_id -> display name
        self._user_cases = {}                    # open_id -> {rid: last_touch_ts}
        self._attach_pref = {}                   # open_id -> (rid, ts) from 📎 button
        # v34.14.16: latency caches. Replies and card clicks previously did
        # up to ~8 SEQUENTIAL Feishu API calls before any user feedback
        # (search -> record GET -> contact -> note GET+PUT -> reaction),
        # 300-800ms each from Render -> multi-second DONE reactions and
        # card-callback "server timeout" toasts.
        self._mid_cache = {}                     # card message_id -> record_id
        self._mid_cache_order = deque(maxlen=1000)
        self._fields_cache = {}                  # record_id -> (fields, ts)
        self._note_locks = {}                    # record_id -> Lock (note append serialization)
        self._last_event_ts = 0.0                # last WS event (health probe)
        self.mem_guard = mem_guard or (lambda: True)
        self._stop = threading.Event()
        # drop the fields cache on ANY write through the api handle so the
        # conflict check in on_card_action never acts on stale data we wrote
        _orig_update = self.api.update_record
        def _update_drop_cache(_rid, _flds):
            _r = _orig_update(_rid, _flds)
            with self._pending_lock:
                self._fields_cache.pop(_rid, None)
            return _r
        self.api.update_record = _update_drop_cache

    # ---- memory-bounded dedupe ----
    def _mark_seen(self, mid):
        if mid in self._seen_set:
            return False
        if len(self._seen_msgs) == self._seen_msgs.maxlen:
            self._seen_set.discard(self._seen_msgs[0])
        self._seen_msgs.append(mid)
        self._seen_set.add(mid)
        return True

    # ---- v34.14.16 latency caches -------------------------------------------
    _FIELDS_CACHE_TTL = 30   # seconds; writes drop the entry immediately

    def _mid_cache_put(self, mid, rid):
        if not mid or not rid:
            return
        with self._pending_lock:
            if mid not in self._mid_cache:
                if len(self._mid_cache_order) == self._mid_cache_order.maxlen:
                    self._mid_cache.pop(self._mid_cache_order[0], None)
                self._mid_cache_order.append(mid)
            self._mid_cache[mid] = rid

    def _get_record_fields_fast(self, rid):
        """Cache-first record read for the card-callback sync path. A card
        click previously waited on a live Base GET before the toast/card
        response could go out; with the poller-seeded cache the response is
        usually instant. Entries expire after TTL and are dropped on any
        write (see __init__), so the conflict check stays honest."""
        now = time.time()
        with self._pending_lock:
            ent = self._fields_cache.get(rid)
            if ent and (now - ent[1]) < self._FIELDS_CACHE_TTL:
                return ent[0]
        fields = self._get_record_fields(rid)
        if fields is not None:
            with self._pending_lock:
                if len(self._fields_cache) > 200:
                    oldest = min(self._fields_cache,
                                 key=lambda k: self._fields_cache[k][1])
                    self._fields_cache.pop(oldest, None)
                self._fields_cache[rid] = (fields, now)
        return fields

    # ---- 1. poller ---------------------------------------------------------
    def poll_once(self):
        if not self.mem_guard():
            log.info("poll skipped (memory guard)")
            return 0
        conds = [
            {"field_name": "Send to Chinese", "operator": "is", "value": ["Send"]},
            {"field_name": "Chinese card message ID", "operator": "isEmpty", "value": []},
            {"field_name": "Chinese flow receivers", "operator": "isNotEmpty", "value": []},
        ]
        try:
            recs = self.api.search_records(conds, None, POLL_BATCH)
        except Exception as e:
            log.warning("poll search failed: %s", e)
            return 0
        sent = 0
        for rec in recs:
            rid = rec["record_id"]
            fields = rec["fields"]
            receivers = fields.get(FN_RECEIVERS) or []
            open_ids = [u.get("id") for u in receivers if isinstance(u, dict) and u.get("id")]
            if not open_ids:
                continue
            with self._pending_lock:
                if rid in self._pending:
                    continue
                self._pending[rid] = "sending"
            try:
                card = _inject_shots(build_card(rid, fields), fields.get(FN_SHOT_KEYS), fields.get(FN_NOTE))
                mid = self.api.send_card(open_ids[0], card)  # primary receiver
                if not mid:
                    continue
                self.api.update_record(rid, {
                    FN_CARD_MSG: mid,
                    FN_SENT_AT: int(time.time() * 1000),
                })
                # v34.14.16: seed the latency caches -- a reply to this card
                # and the first click on it are then instant (no Base read).
                self._mid_cache_put(mid, rid)
                with self._pending_lock:
                    self._fields_cache[rid] = (fields, time.time())
                sent += 1
                for oid in open_ids:
                    self._touch_case(oid, rid)
                log.info("card sent for %s -> %s (%s)", _txt(fields, FN_CASE, "?"), open_ids[0][:12], mid)
            finally:
                with self._pending_lock:
                    self._pending.pop(rid, None)
        return sent

    def poller_loop(self):
        log.info("poller started (%ds interval)", POLL_SECONDS)
        _polls = 0
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception as e:
                log.warning("poll cycle error: %s", e)
            try:
                self.poll_evidence()
            except Exception as e:
                log.warning("evidence cycle error: %s", e)
            # v34.14.13: heartbeat file the portal worker reads into
            # /api/health -- proves the bot LOOP is alive, not just the
            # process (a stuck/crashed WS or poller is then visible from
            # outside without Render log access).
            _polls += 1
            try:
                # v34.14.18: report our OWN RSS. Render's sandbox blocks the
                # parent from reading /proc/<child>, so without this the
                # supervisor's 220MB cap was blind (bot_rss_mb always 0.0).
                _rss_mb = 0.0
                try:
                    with open("/proc/self/status") as _pf:
                        for _ln in _pf:
                            if _ln.startswith("VmRSS:"):
                                _rss_mb = round(int(_ln.split()[1]) / 1024.0, 1)
                                break
                except Exception:
                    pass
                # v34.14.19: live, rss_mb STILL read 0.0 -- so also report
                # ru_maxrss. getrusage is a bare syscall (no /proc at all),
                # proven on Render by the worker's own peak_rss_mb. The
                # supervisor prefers current RSS and falls back to this peak
                # (conservative for a kill-cap; a bot restart loses nothing).
                _rss_peak_mb = 0.0
                try:
                    import resource as _res
                    _rss_peak_mb = round(
                        _res.getrusage(_res.RUSAGE_SELF).ru_maxrss / 1024.0, 1)
                except Exception:
                    pass
                with open(HEARTBEAT_PATH, "w") as _hb:
                    json.dump({"ts": time.time(), "pid": os.getpid(),
                               "polls": _polls,
                               "rss_mb": _rss_mb,
                               "rss_peak_mb": _rss_peak_mb,
                               "last_event_ts": self._last_event_ts}, _hb)
            except Exception:
                pass
            self._stop.wait(POLL_SECONDS)

    # ---- 2. card callback --------------------------------------------------
    # Feishu drops the callback response after a few seconds and shows the
    # user a "timed out" toast — so this handler does ONE read (conflict
    # check + actor name + card data) and returns immediately; all writes
    # run in a background thread (_decide_async / _undo_async).
    def on_card_action(self, data: P2CardActionTrigger) -> P2CardActionTriggerResponse:
        try:
            value = (data.event.action.value or {}) if data and data.event and data.event.action else {}
        except AttributeError:
            value = {}
        if not isinstance(value, dict) or value.get("nht") != 1:
            return None  # not ours — shared app may have other cards
        action = value.get("a")
        rid = value.get("rid")
        case_no = value.get("case", "?")
        log.info("card callback: a=%s rid=%s case=%s", action, rid, case_no)
        operator = (data.event.operator.open_id if data.event.operator else "") or ""
        form = data.event.action.form_value or {}
        reason = (form.get("reason") or "").strip()
        ts_ms = int(time.time() * 1000)
        ts_str = time.strftime("%Y-%m-%d %H:%M", time.gmtime(ts_ms / 1000 + 8 * 3600)) + " (UTC+8)"

        if action not in DECISION_LABEL and action not in ("undo", "attach"):
            return self._resp("Unknown action", "error", None)

        if action == "attach":
            # 📎 button: pin this case as the user's attach target for 10 min,
            # so the next image sent plain to the chat lands on THIS case.
            self._touch_case(operator, rid)
            with self._pending_lock:
                self._attach_pref[operator] = (rid, time.time())
            return self._resp("For the next 10 min, images sent to this chat attach to case %s automatically" % case_no,
                              "info", None)

        # single-flight: a second click while the first is still being
        # written gets a gentle toast instead of a double write
        with self._pending_lock:
            if rid in self._inflight:
                return self._resp("Processing, one moment\u2026", "info", None)
            self._inflight.add(rid)

        self._touch_case(operator, rid)
        self._last_event_ts = time.time()
        fields = self._get_record_fields_fast(rid)  # cache-first (v34.14.16): the ONLY sync read, usually a hit
        if fields is None:
            self._done_inflight(rid)
            return self._resp("Failed to read the case, please retry", "error", None)
        cur = fields.get(FN_OUTCOME)
        if isinstance(cur, dict):
            cur = cur.get("name")
        actor = self._actor_name(operator, rid, fields)

        if action == "undo":
            if not cur:
                self._done_inflight(rid)
                return self._resp("Nothing to undo", "info", _inject_shots(build_card(rid, fields), fields.get(FN_SHOT_KEYS), fields.get(FN_NOTE)))
            threading.Thread(target=self._undo_async,
                             args=(rid, actor, ts_str, operator), daemon=True).start()
            return self._resp("Undone \u2014 please decide again", "success", _inject_shots(build_card(rid, fields), fields.get(FN_SHOT_KEYS), fields.get(FN_NOTE)))

        outcome = DECISION_LABEL[action][0]
        if cur == outcome:
            log.info("duplicate callback for %s (%s) ignored", rid, outcome)
            self._done_inflight(rid)
            card = _inject_shots(build_result_card(rid, case_no, action, actor, reason, ts_str),
                                 fields.get(FN_SHOT_KEYS), fields.get(FN_NOTE))
            return self._resp("Already marked as \u2018%s\u2019" % cur, "info", card)
        if cur:
            self._done_inflight(rid)
            card = _inject_shots(build_result_card(rid, case_no,
                                     "confirm" if cur == "Confirmed" else "reject",
                                     actor, "(already handled: %s)" % cur, ts_str),
                                 fields.get(FN_SHOT_KEYS), fields.get(FN_NOTE))
            return self._resp("This case is already \u2018%s\u2019" % cur, "warning", card)

        threading.Thread(target=self._decide_async,
                         args=(rid, action, actor, reason, ts_ms, ts_str, operator),
                         daemon=True).start()
        card = _inject_shots(build_result_card(rid, case_no, action, actor, reason, ts_str),
                             fields.get(FN_SHOT_KEYS), fields.get(FN_NOTE))
        return self._resp("%s \u2014 applicant notified" % DECISION_LABEL[action][1], "success", card)

    # ---- active-case tracking (enables attaching WITHOUT replying) --------
    _CASE_WINDOW = 12 * 3600  # a case stays "active" for 12h after last touch

    def _touch_case(self, open_id, rid):
        if not open_id or not rid:
            return
        now = time.time()
        with self._pending_lock:
            cases = self._user_cases.setdefault(open_id, {})
            cases[rid] = now
            for k in [k for k, ts in cases.items() if now - ts > self._CASE_WINDOW]:
                cases.pop(k, None)

    def _single_active_case(self, open_id):
        """Attach target for a plain (non-reply) message: the case the user
        pinned via the 📎 button (10 min), else the only active case."""
        now = time.time()
        with self._pending_lock:
            pref = self._attach_pref.get(open_id)
            if pref and now - pref[1] <= 600:
                return pref[0]
            cases = self._user_cases.get(open_id) or {}
            fresh = [r for r, ts in cases.items() if now - ts <= self._CASE_WINDOW]
        return fresh[0] if len(fresh) == 1 else None

    def _done_inflight(self, rid):
        with self._pending_lock:
            self._inflight.discard(rid)

    def _decide_async(self, rid, action, actor, reason, ts_ms, ts_str, operator):
        try:
            ok = self.api.update_record(rid, {FN_OUTCOME: DECISION_LABEL[action][0],
                                              FN_REPLIED_AT: ts_ms})
            if ok:
                note = "[Bot] %s \u00b7 %s \u2014 %s%s" % (actor, ts_str, DECISION_LABEL[action][1],
                                                 (" \u2014 reason: %s" % reason) if reason else "")
                self._append_note(rid, note)
            else:
                self._notify_op(operator, "\u26a0\ufe0f NHT case %s: write failed \u2014 please retry or contact admin" % rid)
        except Exception as e:
            log.warning("decide_async %s failed: %s", rid, e)
            self._notify_op(operator, "\u26a0\ufe0f NHT case %s: write error (%s) \u2014 please retry" % (rid, e))
        finally:
            self._done_inflight(rid)

    def _undo_async(self, rid, actor, ts_str, operator):
        try:
            ok = self.api.update_record(rid, {FN_OUTCOME: None})
            if ok:
                self._append_note(rid, "[Bot] %s undid the decision \u00b7 %s" % (actor, ts_str))
            else:
                self._notify_op(operator, "\u26a0\ufe0f NHT case %s: undo write failed \u2014 please retry" % rid)
        except Exception as e:
            log.warning("undo_async %s failed: %s", rid, e)
            self._notify_op(operator, "\u26a0\ufe0f NHT case %s: undo error (%s) \u2014 please retry" % (rid, e))
        finally:
            self._done_inflight(rid)

    def _notify_op(self, open_id, text):
        try:
            if open_id:
                self.api.send_text(open_id, text)
        except Exception as e:
            log.warning("notify_op failed: %s", e)

    def _resp(self, toast_content, toast_type, card):
        r = P2CardActionTriggerResponse()
        r.toast = CallBackToast({"type": toast_type, "content": toast_content})
        if card is not None:
            r.card = CallBackCard({"type": "raw", "data": card})
        return r

    def _get_field(self, rid, fid):
        d = self.api.call("GET", "/bitable/v1/apps/%s/tables/%s/records/%s" % (BASE_TOKEN, TABLE_ID, rid))
        if d.get("code") != 0:
            return None
        v = ((d.get("data") or {}).get("record") or {}).get("fields", {}).get(fid)
        if isinstance(v, list) and v and isinstance(v[0], dict):
            v = v[0].get("text") or v[0].get("name")
        return v

    def _get_record_fields(self, rid):
        try:
            d = self.api.call("GET", "/bitable/v1/apps/%s/tables/%s/records/%s"
                              % (BASE_TOKEN, TABLE_ID, rid))
        except Exception as e:
            log.warning("get_record_fields %s failed: %s", rid, e)
            return None
        if d.get("code") != 0:
            return None
        return ((d.get("data") or {}).get("record") or {}).get("fields") or {}

    def _actor_name(self, open_id, rid=None, fields=None):
        # Prefer the record's receivers field: it carries name/en_name
        # without needing any contact scope. Cached — names don't change.
        if open_id in self._name_cache:
            return self._name_cache[open_id]
        name = None
        if fields is None and rid:
            fields = self._get_record_fields(rid)
        for u in (fields or {}).get(FN_RECEIVERS) or []:
            if isinstance(u, dict) and u.get("id") == open_id:
                name = u.get("name") or u.get("en_name")
                break
        if not name:
            name = self.api.user_name(open_id)
        self._name_cache[open_id] = name
        return name

    def _note_lock(self, rid):
        # v34.14.16: reply processing moved to background threads, so two
        # replies to the SAME case can append notes concurrently -- the
        # read-modify-write below would lose one line. Serialize per rid.
        with self._pending_lock:
            lk = self._note_locks.get(rid)
            if lk is None:
                lk = threading.Lock()
                if len(self._note_locks) > 1000:
                    self._note_locks.pop(next(iter(self._note_locks)))
                self._note_locks[rid] = lk
            return lk

    def _append_note(self, rid, line):
        with self._note_lock(rid):
            cur = self._get_field(rid, FN_NOTE)
            cur = cur if isinstance(cur, str) else ""
            new = (cur + "\n" + line).strip() if cur else line
            if len(new) > 9000:
                new = new[-9000:]
            # v34.14.17: return the write result so callers can TELL the user
            # a DONE-reacted reply failed to save -- a silent loss would make
            # the fast DONE reaction a lie.
            return self.api.update_record(rid, {FN_NOTE: new})

    def _reload_card(self, rid):
        d = self.api.call("GET", "/bitable/v1/apps/%s/tables/%s/records/%s" % (BASE_TOKEN, TABLE_ID, rid))
        if d.get("code") != 0:
            return None
        fields = ((d.get("data") or {}).get("record") or {}).get("fields") or {}
        return _inject_shots(build_card(rid, fields), fields.get(FN_SHOT_KEYS), fields.get(FN_NOTE))

    # ---- 3. message events (text / image replies as evidence) --------------
    def on_message(self, data: P2ImMessageReceiveV1) -> None:
        try:
            msg = data.event.message
            sender = data.event.sender
        except AttributeError:
            return
        mid = getattr(msg, "message_id", None)
        if not mid or not self._mark_seen(mid):
            return
        # ignore our own messages
        stype = ((getattr(sender, "sender_type", "") or ""))
        if stype == "app":
            return
        root = getattr(msg, "root_id", None) or getattr(msg, "parent_id", None)
        if root:
            rid = self._record_by_card_msg(root)
            if not rid:
                return  # reply to something else
        else:
            # not a reply: if the sender has exactly ONE active case, attach
            # straight to it — no reply gesture needed. Ambiguous -> guide.
            mtype0 = getattr(msg, "message_type", "")
            if mtype0 not in ("text", "image", "post"):
                return
            open_id0 = getattr(sender.sender_id, "open_id", "") or ""
            rid = self._single_active_case(open_id0)
            if not rid:
                with self._pending_lock:
                    n_cases = len(self._user_cases.get(open_id0) or {})
                if n_cases > 1:
                    self.api.reply_text(mid, "You have several open cases \U0001f647 please **reply to the right case card** so I know which one this belongs to.")
                return  # no tracked case -> stay silent
        log.info("message reply: type=%s rid=%s", getattr(msg, "message_type", ""), rid)
        self._last_event_ts = time.time()
        mtype = getattr(msg, "message_type", "")
        content = getattr(msg, "content", "") or ""
        ts_str = time.strftime("%Y-%m-%d %H:%M", time.gmtime(time.time() + 8 * 3600)) + " (UTC+8)"

        # ---- parse first: collect (text, img_keys) for every type ----------
        text, img_keys = "", []
        if mtype == "text":
            try:
                text = (json.loads(content).get("text") or "").strip()
            except ValueError:
                text = ""
        elif mtype == "image":
            try:
                ikey = json.loads(content).get("image_key")
            except ValueError:
                ikey = None
            if ikey:
                img_keys = [ikey]
        elif mtype == "post":
            text_parts = []
            try:
                body = json.loads(content)
                post = body.get("content") or body
                for para in post:
                    for seg in para:
                        if not isinstance(seg, dict):
                            continue
                        if seg.get("tag") == "text":
                            text_parts.append(seg.get("text", ""))
                        elif seg.get("tag") == "img" and seg.get("image_key"):
                            img_keys.append(seg["image_key"])
            except ValueError:
                pass
            text = "".join(text_parts).strip()
        else:
            return
        if not text and not img_keys:
            return

        # v34.14.16: DONE reaction FIRST -- before ANY Base write. This is the
        # user's only feedback that the reply was captured; previously it came
        # after up to ~8 sequential API calls (search/GET/PUT/upload), i.e.
        # many seconds. The writes run in ONE background thread per message
        # (keeps note+image ordering, avoids read-modify-write races).
        if not self.api.add_reaction(mid):
            self.api.reply_text(mid, "Added to case \u2705")
        sender_open_id = getattr(sender.sender_id, "open_id", "") or ""
        threading.Thread(target=self._record_reply_async,
                         args=(rid, mid, text, img_keys, sender_open_id, ts_str),
                         daemon=True).start()

    def _record_reply_async(self, rid, mid, text, img_keys, sender_open_id, ts_str):
        """Background half of on_message: name resolution + note + image
        attach -- the slow Base writes the user no longer waits on."""
        try:
            who = self._actor_name(sender_open_id, rid)
            if text:
                note_ok = self._append_note(rid, "[Reply] %s \u00b7 %s: %s" % (who, ts_str, text[:1000]))
                if not note_ok:
                    # v34.14.17: the DONE reaction already fired -- if the
                    # note write failed, say so instead of silently losing it.
                    self.api.reply_text(mid, "Received, but saving the note failed \u2014 please resend or contact admin")
            for ikey in img_keys[:3]:
                self._attach_image(rid, mid, ikey, who, ts_str)
        except Exception as e:
            log.warning("record reply %s failed: %s", rid, e)
            self.api.reply_text(mid, "Received, but saving failed \u2014 please resend or contact admin")

    def _patch_card_shots(self, rid, case_no, img_keys):
        """Insert a 📷 banner + thumbnails into the case card. Best effort."""
        if not img_keys:
            return
        try:
            mid = self._get_field(rid, FN_CARD_MSG)
            if not mid:
                return
            fields = self._get_record_fields(rid) or {}
            cur = fields.get(FN_OUTCOME)
            if isinstance(cur, dict):
                cur = cur.get("name")
            if cur:
                card = build_result_card(
                    rid, case_no,
                    "confirm" if cur == "Confirmed" else "reject",
                    _txt(fields, FN_RECEIVERS, "—"), None, "")
            else:
                card = build_card(rid, fields)
            elems = card.get("body", {}).get("elements", [])
            insert_at = 0  # straight under the header, above the fact grid
            elems.insert(insert_at, {"tag": "markdown",
                                     "content": "\U0001f4f7 **%d screenshot(s) attached**" % len(img_keys)})
            for i, k in enumerate(img_keys):
                elems.insert(insert_at + 1 + i,
                             {"tag": "img", "img_key": k,
                              "alt": {"tag": "plain_text", "content": "screenshot"}})
            self.api.update_card_message(mid, card)
        except Exception as e:
            log.warning("card thumb patch %s failed: %s", rid, e)

    def _attach_tokens(self, rid):
        """Raw attachment file_tokens for a record. _get_field flattens lists
        into a scalar, which silently DROPPED existing screenshots on merge."""
        try:
            d = self.api.call("GET", "/bitable/v1/apps/%s/tables/%s/records/%s"
                              % (BASE_TOKEN, TABLE_ID, rid))
        except Exception:
            return []
        if d.get("code") != 0:
            return []
        v = (((d.get("data") or {}).get("record") or {})
             .get("fields") or {}).get(FN_ATTACH)
        if not isinstance(v, list):
            return []
        return [a.get("file_token") for a in v
                if isinstance(a, dict) and a.get("file_token")]

    def _record_shots(self, rid, img_keys):
        """Persist thumbnail img_keys on the record, then refresh the card."""
        keys = [k for k in img_keys if k]
        if not keys:
            return
        try:
            cur = self._get_field(rid, FN_SHOT_KEYS)
            cur = cur if isinstance(cur, str) else ""
            merged = (cur + "," + ",".join(keys)).strip(",") if cur else ",".join(keys)
            if len(merged) > 9000:
                merged = merged[-9000:]
            self.api.update_record(rid, {FN_SHOT_KEYS: merged})
            card = self._render_card(rid)
            if card:
                mid = self._get_field(rid, FN_CARD_MSG)
                if mid:
                    self.api.update_card_message(mid, card)
        except Exception as e:
            log.warning("record shots %s failed: %s", rid, e)

    def _render_card(self, rid):
        """Build the current card for a record (pending or result) WITH its
        persistent screenshot thumbnails."""
        fields = self._get_record_fields(rid)
        if fields is None:
            return None
        case_no = _txt(fields, FN_CASE, rid)
        cur = fields.get(FN_OUTCOME)
        if isinstance(cur, dict):
            cur = cur.get("name")
        if cur:
            card = build_result_card(
                rid, case_no,
                "confirm" if cur == "Confirmed" else "reject",
                _txt(fields, FN_RECEIVERS, "—"), None, "")
        else:
            card = build_card(rid, fields)
        return _inject_shots(card, fields.get(FN_SHOT_KEYS), fields.get(FN_NOTE))

    def _attach_image(self, rid, mid, image_key, who, ts_str):
        if not self.mem_guard():
            self.api.reply_text(mid, "Server busy \u2014 please resend in a moment \U0001f647")
            return
        data, fname = self.api.download_image(mid, image_key)
        if data is None:
            self.api.reply_text(mid, "Couldn\u2019t read the image (maybe too large) \u2014 please compress and resend")
            return
        im_key = self.api.upload_im_image(data, fname)  # for the card thumbnail
        token = self.api.upload_media(data, fname)
        del data  # free promptly
        if not token:
            self.api.reply_text(mid, "Upload failed \u2014 please resend")
            return
        # merge with existing attachment tokens
        tokens = self._attach_tokens(rid)
        tokens.append(token)
        ok = self.api.update_record(rid, {FN_ATTACH: [{"file_token": t} for t in tokens]})
        self._append_note(rid, "[Screenshot] %s uploaded 1 image \u00b7 %s" % (who, ts_str))
        if ok and im_key:
            try:
                self._record_shots(rid, [im_key])
            except Exception as e:
                log.warning("attach card patch %s failed: %s", rid, e)
        # v34.14.16: no success reaction here -- on_message already reacted
        # FIRST (before this background work started). Only failures speak.
        if not ok:
            self.api.reply_text(mid, "Received, but saving failed \u2014 please contact admin")

    # ---- 4. evidence form submissions (screenshots never touch the chat) --
    def _record_by_case_no(self, case_no):
        # 'Case No' is an auto_number field: the search API silently returns
        # nothing for filters on it, so scan pages and match client-side.
        want = (case_no or "").strip()
        if not want:
            return None
        try:
            page_token = None
            for _ in range(20):  # up to 2000 records
                body = {"page_size": 100}
                if page_token:
                    body["page_token"] = page_token
                d = self.api.call(
                    "POST",
                    "/bitable/v1/apps/%s/tables/%s/records/search"
                    % (BASE_TOKEN, TABLE_ID),
                    json=body)
                data = d.get("data") or {}
                for it in data.get("items") or []:
                    v = (it.get("fields") or {}).get(FN_CASE)
                    if isinstance(v, list):  # rich-text segments
                        v = "".join(s.get("text", "") for s in v
                                    if isinstance(s, dict))
                    if str(v or "").strip() == want:
                        return it.get("record_id")
                if not data.get("has_more"):
                    return None
                page_token = data.get("page_token")
        except Exception as e:
            log.warning("case scan failed: %s", e)
        return None

    def poll_evidence(self):
        """Merge unprocessed rows from the evidence table into case records."""
        if not self.mem_guard():
            return 0
        conds = [
            {"field_name": "截图 Screenshot", "operator": "isNotEmpty", "value": []},
            {"field_name": "案件号 Case No", "operator": "isNotEmpty", "value": []},
        ]
        try:
            recs = self.api.search_records(conds, None, POLL_BATCH,
                                           table_id=EVID_TABLE_ID)
        except Exception as e:
            log.warning("evidence poll failed: %s", e)
            return 0
        merged = 0
        for rec in recs:
            fields = rec["fields"] or {}
            if fields.get("Processed"):
                continue
            evid_rid = rec["record_id"]
            case_no = (_txt(fields, "案件号 Case No", "") or "").strip()
            shots = fields.get("截图 Screenshot") or []
            tokens = [a.get("file_token") for a in shots
                      if isinstance(a, dict) and a.get("file_token")]
            if not case_no or not tokens:
                self.api.update_record(evid_rid, {"Processed": True},
                                       table_id=EVID_TABLE_ID)
                continue
            rid = self._record_by_case_no(case_no)
            if not rid:
                log.warning("evidence %s: case %s not found, will retry",
                            evid_rid, case_no)
                continue
            cur_tokens = self._attach_tokens(rid)
            ok = self.api.update_record(
                rid, {FN_ATTACH: [{"file_token": t} for t in cur_tokens + tokens]})
            ts_str = time.strftime("%Y-%m-%d %H:%M",
                                   time.gmtime(time.time() + 8 * 3600)) + " (UTC+8)"
            self._append_note(rid, "[Screenshot] %s submitted %d image(s) via upload page"
                              % (ts_str, len(tokens)))
            if not ok:
                log.warning("evidence %s: merge into %s failed", evid_rid, rid)
                continue
            self.api.update_record(evid_rid, {"Processed": True},
                                   table_id=EVID_TABLE_ID)
            merged += 1
            log.info("evidence merged: %s -> %s (%d img)", case_no, rid, len(tokens))
            self._after_evidence_merged(rid, case_no, tokens)
        return merged

    def _after_evidence_merged(self, rid, case_no, tokens):
        """Show the screenshots on the card + ping the receivers. Best effort."""
        img_keys = []
        for ft in tokens[:3]:
            try:
                data = self.api.download_media(ft)
                if not data:
                    continue
                ik = self.api.upload_im_image(data, "evidence.jpg")
                del data
                if ik:
                    img_keys.append(ik)
            except Exception as e:
                log.warning("evidence thumb %s failed: %s", ft, e)
        # patch the card with the thumbnails
        try:
            mid = self._get_field(rid, FN_CARD_MSG)
            if mid and img_keys:
                fields = self._get_record_fields(rid) or {}
                cur = fields.get(FN_OUTCOME)
                if isinstance(cur, dict):
                    cur = cur.get("name")
                if cur:
                    card = build_result_card(
                        rid, case_no,
                        "confirm" if cur == "Confirmed" else "reject",
                        _txt(fields, FN_RECEIVERS, "—"), None, "")
                else:
                    card = build_card(rid, fields)
                elems = card.get("body", {}).get("elements", [])
                insert_at = 0  # straight under the header, above the fact grid
                elems.insert(insert_at, {"tag": "markdown",
                                         "content": "\U0001f4f7 **%d screenshot(s) attached**" % len(img_keys)})
                for i, k in enumerate(img_keys):
                    elems.insert(insert_at + 1 + i,
                                 {"tag": "img", "img_key": k,
                                  "alt": {"tag": "plain_text", "content": "screenshot"}})
                self.api.update_card_message(mid, card)
        except Exception as e:
            log.warning("card thumb patch %s failed: %s", rid, e)
        # notify receivers (text only - image itself never enters the chat)
        try:
            fields = self._get_record_fields(rid) or {}
            for u in fields.get(FN_RECEIVERS) or []:
                if isinstance(u, dict) and u.get("id"):
                    self.api.send_text(
                        u["id"], "\U0001f4f7 Case %s: %d new screenshot(s) attached"
                        % (case_no, len(tokens)))
        except Exception as e:
            log.warning("evidence notify %s failed: %s", rid, e)

    def _record_by_card_msg(self, message_id):
        # v34.14.12: "is" -> "contains". The field can hold MULTIPLE card
        # message IDs (one per receiver, joined) -- a reply/callback carrying
        # any one receiver's mid must still match the case. "contains" is a
        # substring match on the text field, so a single-ID field still
        # matches exactly as before (strictly more permissive, no regression).
        # v34.14.16: cache-first -- replies to cards sent since boot skip the
        # Base search entirely (it was the first of ~4 slow calls before the
        # DONE reaction).
        with self._pending_lock:
            rid = self._mid_cache.get(message_id)
        if rid:
            return rid
        conds = [{"field_name": "Chinese card message ID", "operator": "contains", "value": [message_id]}]
        try:
            recs = self.api.search_records(conds, None, 1)
        except Exception:
            return None
        if recs:
            self._mid_cache_put(message_id, recs[0]["record_id"])
            return recs[0]["record_id"]
        return None

    # ---- lifecycle ----------------------------------------------------------
    def build_ws_client(self):
        handler = (lark.EventDispatcherHandler.builder("", "")
                   .register_p2_card_action_trigger(self.on_card_action)
                   .register_p2_im_message_receive_v1(self.on_message)
                   .register_p2_im_chat_access_event_bot_p2p_chat_entered_v1(self._noop)
                   .build())
        return lark.ws.Client(APP_ID, APP_SECRET,
                              event_handler=handler, log_level=lark.LogLevel.INFO)

    @staticmethod
    def _noop(data):
        # swallows extra subscribed events (e.g. user entering the bot chat)
        return None

    def start(self):
        t = threading.Thread(target=self.poller_loop, name="nht-poller", daemon=True)
        t.start()
        threading.Thread(target=self._ws_loop, name="nht-ws", daemon=True).start()
        log.info("NHT bot started (poller + ws)")

    def _ws_loop(self):
        backoff = 5
        while not self._stop.is_set():
            try:
                self.build_ws_client().start()  # blocks; auto_reconnect inside
                backoff = 5
            except Exception as e:
                log.warning("ws client exited: %s; retry in %ds", e, backoff)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 120)

    def stop(self):
        self._stop.set()


# ---------------------------------------------------------------------------
# Standalone entry (sandbox live test / Render thread import alike)
# ---------------------------------------------------------------------------
_bot = None


def start_bot(mem_guard=None):
    """Idempotent starter for embedding into the Render service boot machinery."""
    global _bot
    if _bot is not None:
        return _bot
    if not APP_ID or not APP_SECRET:
        log.warning("NHT_FEISHU_APP_ID / NHT_FEISHU_APP_SECRET not set — NHT bot not started")
        return None
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    _bot = NHTBot(mem_guard=mem_guard)
    _bot.start()
    return _bot


if __name__ == "__main__":
    bot = start_bot()
    if bot is None:
        raise SystemExit(1)
    log.info("NHT reply bot running standalone. Ctrl-C to stop.")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        bot.stop()
