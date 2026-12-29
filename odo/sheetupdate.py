"""以本人身份改飞书电子表格的格子（含覆盖已有内容）、往格子里插图片：先发确认卡片，本人点了才写，写完读回核对。

起因：Codex 不该绕开 Odo 直接往同事的表里填东西：没有身份、审计和确认。
sheet-fill 只填空格子（不用确认）；要覆盖已有内容、插图片，走这里。

    python3 -m odo sheet-update --user ou_… --spreadsheet <token 或 sheets / wiki 链接> --sheet <sheet_id> \\
        --file edits.json --reason "补配件和产品图" --flow crm.transfer_fill [--image 图.png …] [--dry-run]
    python3 -m odo sheet-update --status <id 或确认卡片 om_…> [--wait 600]

edits.json：[{"cell": "C21", "value": "配件 A"},
             {"key_column": "型号", "key": "A-123", "column": "产品图", "image": "@1"},
             {"cell": "B24", "formula": "=SUMIF(A3:A20,A24,I3:I20)"}]
- 一格用 cell（A1 写法）或 key_column + key + column（按表头找行，像 sheet-fill；一个 key 对上几行就报错，不猜）。
- 要写的值放 value；公式放 formula（以 = 开头，按飞书原生公式写入，不是文字）；图片放 image：本机路径，或 "@1" "@2" 指第几个 --image（命令默认转到服务端跑，JSON 里的本机路径
  在那边不存在，图片要用 --image 带过去）。

规矩（和 bitable-update 一样）：
- 确认卡片只认本人点；卡片里逐格列「原来 → 改成」，原来有内容的标「覆盖」，原来是公式的标出来。已经是要改成的值的不改。
- 本人点「确认写入」后再读一遍：哪一格在发卡之后被人改过（或按 key 找的那一行挪了），整批都不写，告诉他。
- formula：格子里已经是同一个公式（不计空格、大小写、小数末尾的 0）就只核对不写；写完读回公式本身和算出来的值，
  公式对不上或算出 #REF! 这类错误值都算没改成。发卡后只比公式有没有被人改，算出来的值跟着别的格子变不算冲突。
- 写完等几秒读回核对，结果原地更新确认卡片（有对不上的另发一张）；每次以谁的身份改了什么记在 user_writes。
- 只要 sheets:spreadsheet（sheet-fill 已经在要的）；缺了发授权卡片（userauth.send_auth_card），他授权完自动接着发
  确认卡片（userauth._resume_all → resume），也可以再查一次 --status。

往表末尾加行：--file 给对象而不是列表，--sheet-name 按分页名找分页
    {"append": [{"日期": "2026/12/10", "B": "全球站", "订单号": "BX-1024", …}],   键是表头名，表头空着的列写列字母
     "notes": ["卡片里这一行下面的灰字（依据），不写进表"], "keys": ["订单号", "SKU", "退款金额"],
     "review": ["要本人自己看、不写进表的条目"],
     "auto_after": 3}   最近 3 天加的都是本人点了确认、到现在一格没被改过，就直接加，发一张不用点的卡说加了什么
     "apart": [{"columns": ["细分原因", "积分"], "groups": [["credit", "积分"]]},
               {"columns": ["备注"], "groups": [["美元", "USD"], ["欧元", "EUR"]], "unknown": "any"}]   keys 一样也算两笔的
- apart：看那几列的字里带哪一组词，组不一样就不算重复（人手填的写法不一，不能整格比）。哪组都不带的自成一类；
  "unknown": "any" 时哪组都不带算「说不清」，不拿它分。列在表里没有就当空着。
- 表头空了一列：拿以前往这一页写进去的值去对，表头空着的列里只有一列、每个值都对得上才认，卡片上写明；
  认不准就停，报错只列真缺的列。认出来的一律先发确认卡，点了之后写之前再认一次。
- 同样的行已经在他还没点的卡里，不再发一张；那张撤回了才重发。
- 表里已经有一行这几列（keys）都一样的，不加；本人点确认后重新找末尾、再查一遍重复（等卡片那会儿可能有人手填了），
  加在当时的末尾，不算冲突。卡片按行列，不按格。

给一块区域设单选下拉：--file 给 {"dropdown": {"range": "I2:V35", "options": ["已完成", "未完成"]}}，
也可以按表头找列（from + to 或 columns），写法和规矩见 sheetdropdown.py。

整行标红：--file 给 {"mark": {"rows": [{"row": 23, "has": "这一行的单号或名称"}]}}，写法和规矩见 sheetmark.py。
"""
import json
import os
import re
import shutil
import threading
import time

from . import confirmtitle, sheetdropdown, sheetmark, store, userauth, usersheet
from .config import DATA_DIR
from .feishu import FeishuError
from .send import send_card
from .usersheet import SHEET_SCOPE, SheetError, cell_text, col_name
from . import identity

IDENTITY = identity.FOOT
FINAL = ("done", "partial", "failed", "cancelled", "conflict", "denied")
CONFIRM, CANCEL = "confirm", "cancel"
MAX_EDITS = 100                     # 一次要改的放一张卡，清单折叠着列，不拆成几张卡
BATCH_READ = 20                     # 超过这么多格就整块读，不一格一格读
MAX_APPEND = 60                     # 一次加的行数（卡片里折叠列）
MIN_LOCATE = 3                      # 表头空着的列，至少要有这么多行以前写进去的值对得上才认
MAX_FORMULA = 1000
FORMULA_ERROR_RE = re.compile(r"#(REF!|N/A|VALUE!|DIV/0!|NAME\?|NUM!|NULL!|ERROR!?|SPILL!|CALC!)")
MAX_IMAGE = 10 * 1024 * 1024        # 图片按字节数组整个塞进请求体，太大的不收
IMAGE_EXT = {"png", "jpg", "jpeg", "gif", "bmp", "jfif", "exif", "tiff", "bpg", "heic"}
TOKEN_INVALID = userauth.TOKEN_INVALID
SCOPE_MISSING = {99991679}
NO_PERMISSION = {91403, 1254302, 1310213, 1310214}
CELL_RE = re.compile(r"([A-Z]{1,3})([1-9]\d*)")
IMG_DIR = os.path.join(DATA_DIR, "sheet_update")
_lock = threading.RLock()
_ready = False

SCHEMA = """
CREATE TABLE IF NOT EXISTS sheet_updates (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    open_id            TEXT,      -- 以谁的身份写
    spreadsheet        TEXT,      -- 电子表格 token
    sheet_id           TEXT,
    edits              TEXT,      -- 调用方给的（图片已换成本地留存的路径）
    plan               TEXT,      -- {cells: [{ref, label, kind(value/formula/image), before, sig, formula, overwrite, after|image, key?}], unchanged, missing}
    result             TEXT,      -- {written, verified, mismatch, conflict, values: {格: 公式算出来的值}}
    reason             TEXT,
    flow               TEXT,
    identity           TEXT,
    requested_by       TEXT,
    reply_to           TEXT,
    settle             INTEGER,
    status             TEXT,      -- pending / waiting_auth / waiting_confirm / running / done / partial / failed / cancelled / conflict
    auth_message_id    TEXT,
    confirm_message_id TEXT,
    result_message_id  TEXT,
    confirmed_at       INTEGER,
    error              TEXT,
    created_at         INTEGER,
    finished_at        INTEGER,
    said_message       TEXT       -- 本人让改的那条消息：值都在里面、只填空格，就直接写，不发卡
);
CREATE INDEX IF NOT EXISTS idx_sheet_updates_confirm ON sheet_updates(confirm_message_id);
"""


class UpdateError(RuntimeError):
    pass


def _db():
    global _ready
    c = store.db()
    if not _ready:
        c.executescript(SCHEMA)
        if "said_message" not in {r[1] for r in c.execute("PRAGMA table_info(sheet_updates)")}:
            c.execute("ALTER TABLE sheet_updates ADD COLUMN said_message TEXT")
            c.commit()
        if "asked_message" not in {r[1] for r in c.execute("PRAGMA table_info(sheet_updates)")}:
            c.execute("ALTER TABLE sheet_updates ADD COLUMN asked_message TEXT")
            c.commit()
        _ready = True
    return c


def _j(v):
    return json.dumps(v, ensure_ascii=False)


# ---------------- 记录 ----------------
def _row(wid):
    return _db().execute("SELECT * FROM sheet_updates WHERE id=?", (wid,)).fetchone()


def _set(wid, **f):
    _db().execute(f"UPDATE sheet_updates SET {', '.join(k + '=?' for k in f)} WHERE id=?", (*f.values(), wid))
    store.db().commit()


def get(ref):
    """按 id 或确认卡片的 message_id 查"""
    if isinstance(ref, str) and ref.startswith("om_"):
        r = _db().execute("SELECT id FROM sheet_updates WHERE confirm_message_id=?", (ref,)).fetchone()
        if not r:
            return None
        ref = r[0]
    row = _row(int(ref))
    if not row:
        return None
    out = {k: row[k] for k in ("id", "open_id", "spreadsheet", "sheet_id", "reason", "flow", "status", "confirm_message_id",
                               "result_message_id", "auth_message_id", "confirmed_at", "created_at", "finished_at", "error")}
    out["plan"] = json.loads(row["plan"]) if row["plan"] else None
    out["result"] = json.loads(row["result"]) if row["result"] else None
    return out


def status(ref, wait=0, interval=3):
    """看一次改到哪了；还在等授权的，授权够了就接着发确认卡片。wait>0 等到有结果或超时。"""
    r = get(ref)
    if r and r["status"] == "waiting_auth":
        with _lock:
            _run(r["id"])
        r = get(r["id"])
    end = time.time() + (wait or 0)
    while r and r["status"] not in FINAL and time.time() < end:
        time.sleep(interval)
        r = get(r["id"])
    return r


# ---------------- 输入 ----------------
def parse_target(spreadsheet, sheet=None, title=None, token=None):
    """--spreadsheet 可以是 token、sheets 链接或知识库链接（知识库链接要 --title 表名，用本人身份搜出对象令牌）。
    返回 (spreadsheet_token, sheet_id)"""
    s = (spreadsheet or "").strip()
    if not s:
        raise ValueError("要给 --spreadsheet")
    if "/" not in s:
        if not sheet:
            raise ValueError("要给 --sheet（链接里 sheet= 后面那段）")
        return s, sheet
    from .knowledge import parse_url, _wiki_target
    p = parse_url(s)
    sheet = sheet or p.get("sheet")
    if not sheet:
        raise ValueError("链接里没有 sheet=，要给 --sheet")
    if p["type"] == "sheet":
        return p["token"], sheet
    if p["type"] == "wiki":
        if not title:
            raise ValueError("知识库链接要加 --title 表名（全名），才找得到表格本身")
        if not token:
            raise NeedToken()
        kind, obj = _wiki_target(token, p["token"], title)
        if kind != "sheet":
            raise ValueError(f"这个知识库节点是 {kind}，不是电子表格")
        return obj, sheet
    raise ValueError(f"这个链接不是电子表格：{s}")


class NeedToken(Exception):
    pass


def _sniff(data):
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:4] == b"GIF8":
        return "gif"
    if data[:2] == b"BM":
        return "bmp"
    if data[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1"):
        return "heic"
    if data[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"
    return None


def norm_edits(edits, images=()):
    """校验并整理 edits；image 里的 @N 换成第 N 个 --image 的路径。"""
    if isinstance(edits, dict) and "append" in edits:
        return norm_append(edits)
    if sheetdropdown.is_dropdown(edits):
        return sheetdropdown.norm(edits)
    if sheetmark.is_mark(edits):
        return sheetmark.norm(edits)
    if isinstance(edits, dict):
        edits = edits.get("edits") or edits.get("updates") or []
    if not isinstance(edits, list) or not edits:
        raise ValueError("edits 是空的")
    if len(edits) > MAX_EDITS:
        raise ValueError(f"一次最多改 {MAX_EDITS} 格，卡片里才列得全")
    out = []
    for i, e in enumerate(edits, 1):
        if not isinstance(e, dict):
            raise ValueError(f"第 {i} 条不是对象")
        has_v, has_i, has_f = "value" in e, bool(e.get("image")), "formula" in e
        if has_v + has_i + has_f != 1:
            raise ValueError(f"第 {i} 条要给 value、formula 或 image（只给一个）")
        item = {}
        if e.get("cell"):
            ref = str(e["cell"]).strip().upper()
            if not CELL_RE.fullmatch(ref):
                raise ValueError(f"第 {i} 条的 cell 不对：{e['cell']}（写成 C21 这样）")
            item["cell"] = ref
        elif e.get("key_column") and e.get("column") and str(e.get("key") or "").strip():
            item.update(key_column=str(e["key_column"]).strip(), key=str(e["key"]).strip(), column=str(e["column"]).strip())
        else:
            raise ValueError(f"第 {i} 条要给 cell，或 key_column + key + column")
        if has_v:
            v = e["value"]
            if v is not None and not isinstance(v, (str, int, float)) or isinstance(v, bool):
                raise ValueError(f"第 {i} 条的 value 只能是文字或数字")
            item["value"] = "" if v is None else v
        elif has_f:
            f = e["formula"]
            if not isinstance(f, str) or not f.strip().startswith("=") or len(f.strip()) < 2:
                raise ValueError(f"第 {i} 条的 formula 要以 = 开头，写成 =SUM(B24:B25) 这样")
            if len(f.strip()) > MAX_FORMULA:
                raise ValueError(f"第 {i} 条的公式太长（最多 {MAX_FORMULA} 个字）")
            item["formula"] = f.strip()
        else:
            src = str(e["image"]).strip()
            m = re.fullmatch(r"@(\d+)", src)
            if m:
                n = int(m.group(1))
                if not 1 <= n <= len(images or ()):
                    raise ValueError(f"第 {i} 条要第 {n} 张 --image，但只带了 {len(images or ())} 张")
                path, orig = images[n - 1], None
            else:
                path, orig = os.path.expanduser(src), os.path.basename(src)
            if not os.path.isfile(path):
                raise ValueError(f"第 {i} 条的图片找不到：{src}（命令转到服务端跑时，图片要用 --image 带上，JSON 里写 @1）")
            size = os.path.getsize(path)
            if not size or size > MAX_IMAGE:
                raise ValueError(f"第 {i} 条的图片大小不对（{size} 字节，最多 {MAX_IMAGE // 1024 // 1024} MB）")
            with open(path, "rb") as f:
                ext = _sniff(f.read(16))
            name = str(e.get("name") or "").strip() or orig or ""
            if not name or name.rsplit(".", 1)[-1].lower() not in IMAGE_EXT:
                if not ext:
                    raise ValueError(f"第 {i} 条认不出图片格式，给个带扩展名的 name（png / jpg …）")
                name = f"{(name or 'image').rsplit('.', 1)[0]}.{ext}"
            item["image"] = {"path": path, "name": name, "size": size}
        if e.get("label"):
            item["label"] = str(e["label"])[:40]
        out.append(item)
    return out


def _keep_images(wid, edits):
    """图片先留一份在 data/：确认卡片可能过很久才点，命令行带来的临时文件那时早没了"""
    if isinstance(edits, dict):
        return edits
    d = os.path.join(IMG_DIR, str(wid))
    for i, e in enumerate(edits):
        if e.get("image"):
            os.makedirs(d, exist_ok=True)
            dst = os.path.join(d, f"{i}_{os.path.basename(e['image']['name'])}")
            shutil.copyfile(e["image"]["path"], dst)
            e["image"]["path"] = dst
    return edits


def _drop_images(wid):
    shutil.rmtree(os.path.join(IMG_DIR, str(wid)), ignore_errors=True)


# ---------------- 表格接口（用户身份） ----------------
def _cell(token, obj, sheet_id, ref):
    v = usersheet._get(token, obj, f"{sheet_id}!{ref}:{ref}")
    return v[0][0] if v and v[0] else None


def _formula(token, obj, sheet_id, ref):
    """格子里是公式就返回公式（覆盖会把公式冲掉，卡片里要标出来）；读不到就当不是"""
    try:
        d = userauth._ureq(token, "GET", f"/sheets/v2/spreadsheets/{obj}/values/{sheet_id}!{ref}:{ref}", "以用户身份读公式",
                           params={"valueRenderOption": "Formula"})
    except FeishuError:
        return None
    v = ((d.get("valueRange") or {}).get("values") or [[None]])
    v = v[0][0] if v and v[0] else None
    return v if isinstance(v, str) and v.startswith("=") else None


def _calc(token, obj, sheet_id, ref):
    """公式格算出来的值：ToString 对公式格给的是去掉 = 的算式，要用 UnformattedValue"""
    d = userauth._ureq(token, "GET", f"/sheets/v2/spreadsheets/{obj}/values/{sheet_id}!{ref}:{ref}", "以用户身份读公式结果",
                       params={"valueRenderOption": "UnformattedValue"})
    v = ((d.get("valueRange") or {}).get("values") or [[None]])
    v = v[0][0] if v and v[0] else None
    return _round(v)


class _Reader:
    """读格子：格子少一格一格读；多了按相邻的行整块读（100 格逐格读一遍要几百次请求）"""

    def __init__(self, token, obj, sheet_id, refs):
        self.at = (token, obj, sheet_id)
        self.refs = sorted(set(refs), key=lambda r: _split_ref(r)[1])
        self.many = len(self.refs) > BATCH_READ
        self.grids = {}

    def _grid(self, render):
        if render not in self.grids:
            grid, block = {}, []
            for ref in self.refs + [None]:
                if block and (ref is None or _split_ref(ref)[1] - _split_ref(block[-1])[1] > 30):
                    cols = [usersheet.col_index(_split_ref(r)[0]) for r in block]
                    c1, r1, r2 = min(cols), _split_ref(block[0])[1], _split_ref(block[-1])[1]
                    for i, line in enumerate(_rect(*self.at, f"{col_name(c1)}{r1}:{col_name(max(cols))}{r2}", render)):
                        for j, v in enumerate(line or []):
                            grid[f"{col_name(c1 + j)}{r1 + i}"] = v
                    block = []
                if ref:
                    block.append(ref)
            self.grids[render] = grid
        return self.grids[render]

    def cell(self, ref):
        return self._grid("ToString").get(ref) if self.many else _cell(*self.at, ref)

    def formula(self, ref):
        if not self.many:
            return _formula(*self.at, ref)
        v = self._grid("Formula").get(ref)
        return v if isinstance(v, str) and v.startswith("=") else None

    def calc(self, ref):
        return _round(self._grid("UnformattedValue").get(ref)) if self.many else _calc(*self.at, ref)


def _rect(token, obj, sheet_id, rng, render):
    d = userauth._ureq(token, "GET", f"/sheets/v2/spreadsheets/{obj}/values/{sheet_id}!{rng}", "以用户身份读表格",
                       params={"valueRenderOption": render})
    return (d.get("valueRange") or {}).get("values") or []


def _round(v):
    return round(v, 4) if isinstance(v, float) and not v.is_integer() else v


def _put_image(token, obj, sheet_id, ref, path, name):
    with open(path, "rb") as f:
        data = f.read()
    userauth._ureq(token, "POST", f"/sheets/v2/spreadsheets/{obj}/values_image", "以用户身份往表格插图片",
                   json={"range": f"{sheet_id}!{ref}:{ref}", "image": list(data), "name": name}, timeout=120)


def _title(token, obj):
    try:
        d = userauth._ureq(token, "GET", f"/sheets/v3/spreadsheets/{obj}", "读表格名")
        return (d.get("spreadsheet") or {}).get("title")
    except FeishuError:
        return None


def _image_token(v):
    if isinstance(v, list):
        for x in v:
            t = _image_token(x)
            if t:
                return t
        return None
    if isinstance(v, dict) and (v.get("fileToken") or "image" in str(v.get("type") or "")):
        return v.get("fileToken") or "image"
    return None


def sig(v):
    """一格现在的样子，用来比「发卡之后有没有被人改过」"""
    t = _image_token(v)
    return f"img:{t}" if t else cell_text(v)


def show(v):
    return "图片" if _image_token(v) else cell_text(v)


def same_text(a, b):
    a, b = str(a if a is not None else "").strip(), str(b if b is not None else "").strip()
    if a == b:
        return True
    try:
        return float(a) == float(b)
    except ValueError:
        return False


# 小数末尾的 0；单引号里是分页名，原样留着
_TAIL_ZERO_RE = re.compile(r"('[^']*')|(?<![\w.$])(\d+)(?:\.0+|(\.\d*[1-9])0+)(?![\w.!])")


def norm_formula(f):
    """比公式用：引号外去掉空格、转大写、去掉小数末尾的 0（飞书把 759.00 存成 759、463195.90 存成 463195.9，
    不然全写对了也会报不一样），引号里的文字原样"""
    def norm(x):
        return _TAIL_ZERO_RE.sub(lambda m: m[1] or m[2] + (m[3] or ""), re.sub(r"\s+", "", x).upper())
    parts = str(f or "").strip().split('"')
    return '"'.join(norm(x) if i % 2 == 0 else x for i, x in enumerate(parts))


def same_formula(a, b):
    return bool(a) and bool(b) and norm_formula(a) == norm_formula(b)


def formula_error(v):
    t = cell_text(v)
    return t if FORMULA_ERROR_RE.fullmatch(t) else None


def _fsig(formula, cur):
    """要写公式的格子：发卡后只看公式有没有被人改（算出来的值会跟着别的格子变）"""
    return f"f:{norm_formula(formula)}" if formula else sig(cur)


def _split_ref(ref):
    m = CELL_RE.fullmatch(ref)
    return m.group(1), int(m.group(2))


# ---------------- 计划 ----------------
def build_plan(token, obj, sheet_id, edits, waiting=()):
    if is_append(edits):
        return build_append_plan(token, obj, sheet_id, edits, waiting)
    if sheetdropdown.is_dropdown(edits):
        return sheetdropdown.build_plan(token, obj, sheet_id, edits)
    if sheetmark.is_mark(edits):
        return sheetmark.build_plan(token, obj, sheet_id, edits)
    meta = usersheet._meta(token, obj, sheet_id)
    keyed = [e for e in edits if "key" in e]
    loc = {}
    missing = []
    if keyed:
        names = list(dict.fromkeys([x for e in keyed for x in (e["key_column"], e["column"])]))
        _, header_row, cols, data = usersheet.read_columns(token, obj, sheet_id, names)
        for e in keyed:
            keys = data[e["key_column"]]
            rows = [i for i, k in enumerate(keys) if k == e["key"]] or \
                   [i for i, k in enumerate(keys) if e["key"] in usersheet._split(k)]
            if not rows:
                missing.append({"key_column": e["key_column"], "key": e["key"], "column": e["column"]})
                continue
            if len(rows) > 1:
                raise UpdateError(f"「{e['key_column']}」是 {e['key']} 的有 {len(rows)} 行"
                                  f"（第 {'、'.join(str(header_row + 1 + i) for i in rows[:5])} 行），改用 cell 指明是哪一格")
            row_no = header_row + 1 + rows[0]
            loc[id(e)] = {"ref": f"{col_name(cols[e['column']])}{row_no}",
                          "key": {"column": e["key_column"], "value": e["key"],
                                  "ref": f"{col_name(cols[e['key_column']])}{row_no}"}}
    cells, unchanged, seen = [], [], set()
    rd = _Reader(token, obj, sheet_id, [e["cell"] for e in edits if "cell" in e] + [x["ref"] for x in loc.values()])
    for e in edits:
        if "cell" in e:
            ref, key = e["cell"], None
        elif id(e) in loc:
            ref, key = loc[id(e)]["ref"], loc[id(e)]["key"]
        else:
            continue
        if ref in seen:
            raise UpdateError(f"{ref} 这一格出现了两次")
        seen.add(ref)
        _, r = _split_ref(ref)
        if meta.get("rows") and r > meta["rows"]:
            raise UpdateError(f"{ref} 超出了表格的行数（{meta['rows']} 行）")
        cur = rd.cell(ref)
        label = e.get("label") or (f"{key['value']} · {e['column']}" if key else "")
        kind = "image" if e.get("image") else "formula" if "formula" in e else "value"
        c = {"ref": ref, "label": label, "kind": kind, "before": show(cur),
             "sig": sig(cur), "before_image": bool(_image_token(cur)), "key": key}
        if kind == "formula":
            c["after"] = e["formula"]
            c["formula"] = rd.formula(ref)
            if c["formula"]:
                val = rd.calc(ref)
                c["before"] = cell_text(val)
                if same_formula(c["formula"], e["formula"]):
                    unchanged.append({"ref": ref, "label": label, "value": c["before"], "formula": c["formula"],
                                      "error": formula_error(val)})
                    continue
            c["sig"] = _fsig(c["formula"], cur)
            c["overwrite"] = bool(c["before"]) or c["before_image"] or bool(c["formula"])
            cells.append(c)
            continue
        if c["kind"] == "value":
            c["after"] = e["value"]
            if not c["before_image"] and same_text(c["before"], e["value"]):
                unchanged.append({"ref": ref, "label": label, "value": c["before"]})
                continue
        else:
            c["image"] = e["image"]
        c["formula"] = rd.formula(ref) if c["before"] else None
        c["overwrite"] = bool(c["before"]) or c["before_image"]
        cells.append(c)
    return {"sheet_title": meta.get("title"), "cells": cells, "unchanged": unchanged, "missing": missing}


# ---------------- 卡片 ----------------
def _clip(s, n=40):
    s = " ".join(str(s if s is not None else "").split())
    return s if len(s) <= n else s[:n] + "…"


def _shown(s):
    return _clip(s) if str(s if s is not None else "").strip() else "<font color='grey'>空</font>"


def _after_show(c):
    if c["kind"] == "formula":
        return f"公式 {_clip(c['after'], 50)}"
    if c["kind"] == "image":
        return f"图片 {_clip(c['image']['name'], 30)}（{max(1, c['image']['size'] // 1024)} KB）"
    return _shown(c["after"])


def _cell_lines(cells):
    """逐格清单。一张卡最多 30 KB，格子多、字又长时把每格截短些，一格都不少列"""
    for n in (None, 16, 8):
        lines = [_cell_line(c, n) for c in cells]
        if sum(len(x.encode()) for x in lines) < 20000:
            break
    return lines


def _cell_line(c, short=None):
    if short:
        c = dict(c, label="", before=_clip(c["before"], short))
        c.update({"after": _clip(c["after"], short * 2)} if "after" in c else {})
    head = f"**{c['ref']}**" + (f"（{_clip(c['label'], 24)}）" if c.get("label") else "")
    # 12-02 照写表确认卡：原来空的直接写新值，有内容的旧值灰色划掉
    before = str(c["before"] if c["before"] is not None else "").strip()
    line = (f"{head}　<font color='grey'>~~{_clip(before, 30)}~~</font> → {_after_show(c)}" if before
            else f"{head}　{_after_show(c)}")
    if c.get("formula") and c["kind"] == "formula":
        line += f"　<font color='red'>原来是公式 {_clip(c['formula'], 30)}，会换成新公式</font>"
    elif c.get("formula"):
        line += f"　<font color='red'>原来是公式 {_clip(c['formula'], 30)}，会被冲掉</font>"
    elif c.get("overwrite"):
        line += "　<font color='orange'>覆盖</font>"
    return line


def _where(row, plan):
    title = plan.get("spreadsheet_title")
    tab = plan.get("sheet_title") or row["sheet_id"]
    return f"「{title}」的「{tab}」" if title else f"「{tab}」"


def _send_auth(row):
    return userauth.send_auth_card(row["open_id"], "需要你授权我改一下表格", [
        f"**为什么改**：{row['reason']}",
        "授权后我先把每一格要改成什么发给你看，你点了确认才会用你的身份改。在**电脑上**点下面的按钮授权就行",
    ], row["identity"], row["flow"], scope=SHEET_SCOPE)


def _send_confirm(row, plan):
    from .choices import send_choice_card
    if plan.get("append"):
        return _send_append_confirm(row, plan)
    if plan.get("dropdown"):
        d = send_choice_card(row["open_id"], sheetdropdown.confirm_title(plan), sheetdropdown.confirm_body(row, plan, _where(row, plan)),
                             [{"label": "确认设置", "value": CONFIRM, "type": "primary_filled"},
                              {"label": "先不设", "value": CANCEL}],
                             row["identity"], row["flow"], to_type="open_id", allowed=[row["open_id"]],
                             reply_to=row["reply_to"] or None)
        return d.get("message_id")
    if plan.get("mark"):
        d = send_choice_card(row["open_id"], sheetmark.confirm_title(plan), sheetmark.confirm_body(row, plan, _where(row, plan)),
                             [{"label": f"确认{sheetmark.what(plan['mark'])}", "value": CONFIRM, "type": "primary_filled"},
                              {"label": "先不动", "value": CANCEL}],
                             row["identity"], row["flow"], to_type="open_id", allowed=[row["open_id"]],
                             reply_to=row["reply_to"] or None)
        return d.get("message_id")
    cells = plan["cells"]
    over = [c for c in cells if c.get("overwrite")]
    title, told = confirmtitle.cells(plan, row["reason"], plan.get("sheet_title") or plan.get("spreadsheet_title") or "这张表")
    body = [f"<font color='grey'>用你的身份改{_where(row, plan)}{'' if told else ' · ' + row['reason']}</font>"]
    if over:
        body.append(f"<font color='orange'>其中 {len(over)} 格原来有内容，会被覆盖</font>")
    lines = _cell_lines(cells)
    # 格子多了折起来（一格一行会占满一屏，同改多维表的做法）
    from .userbitable import INLINE_ROWS, _panel
    body.append("\n".join(lines) if len(cells) <= INLINE_ROWS else _panel(f"逐格看（{len(cells)} 格）", lines))
    skipped = [f"{len(plan['unchanged'])} 格已经是要改成的值或公式" if plan["unchanged"] else "",
               f"{len(plan['missing'])} 格按表头没找到那一行" if plan["missing"] else ""]
    skipped = "，".join(s for s in skipped if s)
    if skipped:
        body.append(f"<font color='grey'>另有 {skipped}，不改。</font>")
    d = send_choice_card(row["open_id"], title, body,
                         [{"label": "确认写入", "value": CONFIRM, "type": "primary_filled"},
                          {"label": "先不写", "value": CANCEL}],
                         row["identity"], row["flow"], to_type="open_id", allowed=[row["open_id"]],
                         reply_to=row["reply_to"] or None)
    return d.get("message_id")


def fold_confirm_card(card, plan):
    """以前发的确认卡：逐格清单那一段换成折叠栏（card-restyle 用）。
    没超过折叠格数、或已经折过了返回 None"""
    from .userbitable import INLINE_ROWS, _panel
    cells = plan.get("cells") or []
    if len(cells) <= INLINE_ROWS:
        return None
    refs = [f"**{c['ref']}**" for c in cells]
    els = card.get("body", {}).get("elements", [])
    for i, e in enumerate(els):
        text = e.get("content") if isinstance(e, dict) and e.get("tag") in ("markdown", "div") else None
        if isinstance(text, str) and all(r in text for r in refs):
            els[i] = _panel(f"逐格看（{len(cells)} 格）", [_cell_line(c) for c in cells])
            return card
    return None


def _send_result(row, plan, result):
    from .userbitable import _panel, _update_confirm_done
    if plan.get("append") and not result.get("conflict"):
        return _send_append_result(row, plan, result)
    if plan.get("dropdown"):
        return _send_dropdown_result(row, plan, result)
    if plan.get("mark"):
        return _send_mark_result(row, plan, result)
    where = _where(row, plan)
    cells = {c["ref"]: c for c in plan["cells"]}
    if result.get("conflict"):
        lines = [f"**{m['ref']}**　你看到的是 {_shown(m['before'])}，现在是 {_shown(m['now'])}" if m.get("ref") in cells and "now" in m
                 else f"**{m['ref']}**　{m['why']}" for m in result["conflict"]]
        d = send_card(row["open_id"], "这次没有改", [
            f"发确认卡片之后，{where}有 {len(result['conflict'])} 格被人改过，怕盖掉别人刚填的，这一批都没动", "\n".join(lines)],
            row["identity"], flow=row["flow"], to_type="open_id", mood="problem")
        return d.get("message_id")
    ok, bad = result["verified"], result["mismatch"]
    vals = result.get("values") or {}
    # 公式上面确认卡已经写了，这里只写算出来的值；多了折起来
    from .userbitable import INLINE_ROWS
    got = [f"**{r}**　= {_shown(vals[r])}" for r in ok if r in vals and r in cells]
    calc = ("\n".join(got) if len(got) <= INLINE_ROWS else _panel(f"算出来的值（{len(got)} 格）", got)) if got else None
    had = [x for x in result.get("already") or [] if x in ok]   # 点确认之前就已经是要写的值
    if not bad and len(had) == len(plan["cells"]):
        what = f"已经是{'' if cells[had[0]]['kind'] == 'formula' else ' '}{_after_show(cells[had[0]])}" if len(had) == 1 else "已经是要改的值"
        head, extra = "你点确认之前就填好了，不用再改", [calc] if calc else []
        upd = _update_confirm_done(row, f"{where}不用再改", f"**{what}** · {head}", extra, tag=("已填好", "green"))
        if upd:
            return upd
        return send_card(row["open_id"], f"{where}不用再改", [f"{what}，{head}"] + extra, row["identity"],
                         flow=row["flow"], to_type="open_id").get("message_id")
    if not bad:
        title = f"{where}{len(ok)} 格已改好"
        extra = ([f"<font color='grey'>其中 {len(had)} 格你点确认之前就填好了，没再写</font>"] if had else []) + ([calc] if calc else [])
        upd = _update_confirm_done(row, title, "**已写入** · 改完又看了一遍，都对得上", extra)
        if upd:
            return upd
        d = send_card(row["open_id"], title, ["改完又看了一遍，都对得上"] + extra, row["identity"],
                      flow=row["flow"], to_type="open_id")
        return d.get("message_id")
    fixed = len(ok) - len(had)
    title, mood = ((f"改好 {fixed} 格，{len(bad)} 格要看一下" if fixed else f"{len(bad)} 格要看一下", "mixed") if ok else
                   ("这次没有改成", "problem"))
    body = [f"你确认了 {len(plan['cells'])} 格，" + (f"{fixed} 格改好了，" if fixed else "")
            + (f"{len(had)} 格之前就填好了，" if had else "") + f"{len(bad)} 格改完再看跟要写的不一样",
            _panel(f"跟要写的不一样（{len(bad)} 格）",
                   [f"**{m['ref']}**　要写 {_after_show(cells[m['ref']])}，现在是 {_shown(m['actual'])}" for m in bad])]
    if calc:
        body.insert(1, calc)
    d = send_card(row["open_id"], title, body, row["identity"], flow=row["flow"], to_type="open_id", mood=mood)
    return d.get("message_id")


def _send_dropdown_result(row, plan, result):
    from .userbitable import _update_confirm_done
    where = _where(row, plan)
    if result.get("conflict"):
        lines = [f"**{m['ref']}**　表头原来是 {_shown(m['before'])}，现在是 {_shown(m['now'])}" for m in result["conflict"]]
        d = send_card(row["open_id"], "这次没有设", [
            f"发确认卡片之后，{where}的表头变了（可能挪了列、插了列），怕设错地方，这一批都没动", "\n".join(lines)],
            row["identity"], flow=row["flow"], to_type="open_id", mood="problem")
        return d.get("message_id")
    title, line = sheetdropdown.result_lines(plan, result)
    if not result["mismatch"]:
        upd = _update_confirm_done(row, f"{where}{title}", line, [])
        if upd:
            return upd
        return send_card(row["open_id"], f"{where}{title}", [line.replace("**已设好** · ", "")], row["identity"],
                         flow=row["flow"], to_type="open_id").get("message_id")
    d = send_card(row["open_id"], title, [f"{where}设完又看了一遍，这几处跟要设的不一样", line], row["identity"],
                  flow=row["flow"], to_type="open_id", mood="mixed" if result["verified"] else "problem")
    return d.get("message_id")


def _send_mark_result(row, plan, result):
    from .userbitable import _update_confirm_done
    where = _where(row, plan)
    if result.get("conflict"):
        d = send_card(row["open_id"], "这次颜色没有改", [
            f"{where}的行挪了位置，怕标错行，这一批都没动", "\n".join(m["why"] for m in result["conflict"][:30])],
            row["identity"], flow=row["flow"], to_type="open_id", mood="problem")
        return d.get("message_id")
    title, line = sheetmark.result_text(plan, result)
    if not result["mismatch"]:
        upd = _update_confirm_done(row, f"{where}{title}", line, [], tag=("已改好", "green"))
        if upd:
            return upd
    d = send_card(row["open_id"], f"{where}{title}", [line], row["identity"], flow=row["flow"], to_type="open_id",
                  **({"mood": "mixed" if result["verified"] else "problem"} if result["mismatch"] else {}))
    return d.get("message_id")


def _send_failure(row, err):
    d = send_card(row["open_id"], "表格没有改成", [f"**原因**：{err}"], row["identity"], flow=row["flow"],
                  to_type="open_id", mood="problem")
    return d.get("message_id")


# ---------------- 写 ----------------
def check_fresh(token, obj, sheet_id, plan, already=None):
    """确认之后、写之前：每一格还是发卡时的样子、按 key 找的那一行没挪。返回变了的格子。
    变成的正好就是要写的值（或公式）不算变了，格子名记进 already（同多维表 userbitable._write）；图片比不出是不是同一张，照旧算变了"""
    already = [] if already is None else already
    moved = []
    rd = _Reader(token, obj, sheet_id, [c["ref"] for c in plan["cells"]])
    keys = _Reader(token, obj, sheet_id, [c["key"]["ref"] for c in plan["cells"] if c.get("key")])
    for c in plan["cells"]:
        if c.get("key"):
            k = cell_text(keys.cell(c["key"]["ref"]))
            if k != c["key"]["value"] and c["key"]["value"] not in usersheet._split(k):
                moved.append({"ref": c["ref"], "why": f"「{c['key']['column']}」{c['key']['value']} 那一行挪了（{c['key']['ref']} 现在是 {_clip(k, 20) or '空'}）"})
                continue
        now = rd.cell(c["ref"])
        if c["kind"] == "formula":
            f = rd.formula(c["ref"])
            if _fsig(f, now) == c["sig"]:
                continue
            if same_formula(f, c["after"]):
                already.append(c["ref"])
            else:
                moved.append({"ref": c["ref"], "before": c.get("formula") or c["before"], "now": f or show(now)})
        elif sig(now) == c["sig"]:
            continue
        elif c["kind"] == "value" and not _image_token(now) and same_text(cell_text(now), c["after"]):
            already.append(c["ref"])
        else:
            moved.append({"ref": c["ref"], "before": c["before"], "now": show(now)})
    return moved


def verify(token, obj, sheet_id, plan, values=None):
    if plan.get("dropdown"):
        return sheetdropdown.verify(token, obj, sheet_id, plan)
    if plan.get("mark"):
        return sheetmark.verify(token, obj, sheet_id, plan)
    verified, mismatch = [], []
    rd = _Reader(token, obj, sheet_id, [c["ref"] for c in plan["cells"]])
    for c in plan["cells"]:
        now = rd.cell(c["ref"])
        if c["kind"] == "formula":
            f = rd.formula(c["ref"])
            val = rd.calc(c["ref"]) if f else now
            err = formula_error(val)
            if values is not None:
                values[c["ref"]] = cell_text(val)
            if same_formula(f, c["after"]) and not err:
                verified.append(c["ref"])
            else:
                actual = (f"公式 {f}" if f else show(now)) + (f"，算出来是 {err}" if err else "")
                mismatch.append({"ref": c["ref"], "actual": actual})
            continue
        if c["kind"] == "image":
            t = _image_token(now)
            ok = bool(t) and (not c["before_image"] or f"img:{t}" != c["sig"] or t == "image")
        else:
            ok = not _image_token(now) and same_text(cell_text(now), c["after"])
        (verified if ok else mismatch).append(c["ref"] if ok else {"ref": c["ref"], "actual": show(now)})
    return verified, mismatch


def write(token, row, plan):
    obj, sid = row["spreadsheet"], row["sheet_id"]
    if plan.get("append"):
        return write_append(token, row, plan)
    if plan.get("dropdown"):
        return sheetdropdown.write(token, row, plan, row["settle"])
    if plan.get("mark"):
        return sheetmark.write(token, row, plan, row["settle"])
    already = []
    moved = check_fresh(token, obj, sid, plan, already)
    if moved:
        return {"written": [], "verified": [], "mismatch": [], "conflict": moved}
    vals = [c for c in plan["cells"] if c["kind"] in ("value", "formula") and c["ref"] not in already]
    usersheet._put(token, obj, [{"range": f"{sid}!{c['ref']}:{c['ref']}",
                                 "values": [[{"type": "formula", "text": c["after"]} if c["kind"] == "formula" else c["after"]]]}
                                for c in vals])
    written = [c["ref"] for c in vals]
    for c in plan["cells"]:
        if c["kind"] == "image":
            _put_image(token, obj, sid, c["ref"], c["image"]["path"], c["image"]["name"])
            written.append(c["ref"])
    if written and row["settle"]:
        time.sleep(row["settle"])
    values = {}
    verified, mismatch = verify(token, obj, sid, plan, values)
    return {"written": written, "verified": verified, "mismatch": mismatch, "conflict": [], "values": values, "already": already}


# ---------------- 往表末尾加行 ----------------
LETTER_RE = re.compile(r"[A-Z]{1,3}")


def is_append(edits):
    return isinstance(edits, dict) and "append" in edits


def norm_append(edits):
    rows = edits.get("append")
    if not isinstance(rows, list):
        raise ValueError("append 要是一个列表，每行一个对象（键是表头名）")
    if len(rows) > MAX_APPEND:
        raise ValueError(f"一次最多加 {MAX_APPEND} 行")
    out = []
    for i, r in enumerate(rows, 1):
        if not isinstance(r, dict) or not r:
            raise ValueError(f"append 第 {i} 行不是对象，或是空的")
        vals = {}
        for k, v in r.items():
            if isinstance(v, bool) or v is not None and not isinstance(v, (str, int, float)):
                raise ValueError(f"append 第 {i} 行「{k}」只能是文字或数字")
            vals[str(k).strip()] = "" if v is None else v
        out.append(vals)
    notes = edits.get("notes") or []
    if not isinstance(notes, list) or notes and len(notes) != len(out):
        raise ValueError("notes 要和 append 一样多行")
    keys = [str(k).strip() for k in edits.get("keys") or []]
    apart = []
    for rule in edits.get("apart") or []:
        if not isinstance(rule, dict) or not rule.get("columns") or not rule.get("groups") or rule.get("unknown") not in (None, "any"):
            raise ValueError('apart 每条要有 columns 和 groups，unknown 只能是 "any"')
        apart.append({"columns": [str(c).strip() for c in rule["columns"]], "unknown": rule.get("unknown"),
                      "groups": [[str(w).strip().lower() for w in g if str(w).strip()] for g in rule["groups"]]})
    if apart and not keys:
        raise ValueError("apart 要跟 keys 一起用")
    apart_cols = {c for rule in apart for c in rule["columns"]}
    review = []
    for x in edits.get("review") or []:
        if isinstance(x, dict):
            match = {str(k).strip(): str(v) for k, v in (x.get("match") or {}).items() if str(v).strip() or str(k).strip() in apart_cols}
            review.append({"text": str(x.get("text") or ""), "match": match})
        else:
            review.append({"text": str(x), "match": {}})
    if not out and not review:
        raise ValueError("append 和 review 都是空的")
    auto = edits.get("auto_after") or 0
    if isinstance(auto, bool) or not isinstance(auto, int) or auto and auto < 2:
        raise ValueError("auto_after 是天数，至少 2")
    if auto and not keys:
        raise ValueError("auto_after 要有 keys：没有查重就不能不点确认直接加")
    return {"append": [{"values": v, "note": str(notes[i]) if notes else ""} for i, v in enumerate(out)],
            "keys": keys, "apart": apart, "review": review, "auto_after": auto}


def sheet_by_name(token, obj, name):
    d = userauth._ureq(token, "GET", f"/sheets/v3/spreadsheets/{obj}/sheets/query", "以用户身份读表格分页")
    for s in d.get("sheets") or []:
        if s.get("title") == name:
            return s["sheet_id"]
    raise UpdateError(f"表格里没有叫「{name}」的分页")


MONEY_MARK = re.compile(r"^(?:[€$£¥]|kr|zł)\s*|\s*(?:[€$£¥]|kr|zł|usd|eur|gbp|cad|aud|pln|dkk|jpy)$")


def _key_text(v):
    """比重复用：订单号前面的 #、空格、粘贴带进来的看不见的占位符不算；金额 5 和 5.00、€48.76 和 48.76 算一样"""
    t = cell_text(v).replace("\ufffc", "").strip().lstrip("#").strip().lower()
    try:
        return f"{float(MONEY_MARK.sub('', t).replace(',', '')):.2f}"
    except ValueError:
        return t


def _apart_tag(rule, get):
    """这一行在这条 apart 规则里是哪一组（第几组），哪组都不带是 None"""
    text = " ".join(cell_text(get(c)) for c in rule["columns"]).lower()
    return next((i for i, words in enumerate(rule["groups"]) if any(w in text for w in words)), None)


def _apart_same(rules, a, b):
    return all(x == y or rule["unknown"] == "any" and None in (x, y) for rule, x, y in zip(rules, a, b))


def _past_values(obj, sheet_id, name):
    """以前往这一页加行、读回都对上的，这一列写过什么：[(那一行的 values, 值)]"""
    out = []
    for r in _db().execute("SELECT plan FROM sheet_updates WHERE spreadsheet=? AND sheet_id=? AND status='done' AND plan IS NOT NULL "
                           "ORDER BY id DESC LIMIT 60", (obj, sheet_id)):
        for x in (json.loads(r["plan"]).get("append") or {}).get("rows") or []:
            if cell_text(x["values"].get(name)):
                out.append((x["values"], x["values"][name]))
    return out


def _locate(past, keys, found, blank, body):
    """表头空着的一列：以前写进去的行还在表里的，值全在同一列、只有这一列对得上，才返回列号；认不准返回 None"""
    at = {}
    for r in body:
        at.setdefault(tuple(_key_text(r[found[k] - 1] if r and len(r) >= found[k] else None) for k in keys), []).append(r)
    rows = [(at[k], v) for k, v in ((tuple(_key_text(vals.get(k)) for k in keys), v) for vals, v in past) if k in at]
    if len(rows) < MIN_LOCATE:
        return None
    fits = [j for j in blank if all(any(len(r) >= j and same_text(cell_text(r[j - 1]), v) for r in rs) for rs, v in rows)]
    return fits[0] if len(fits) == 1 else None


def _open_cards(open_id, obj, sheet_id, wid=0):
    """往这一页加行、已经发给他的卡：没点的确认卡，和只有「要你自己看」的卡。撤回、作废的不算。[(id, 状态, plan)]"""
    q = """SELECT u.id, u.status, u.plan FROM sheet_updates u
             LEFT JOIN choice_cards c ON c.message_id=u.confirm_message_id
             LEFT JOIN messages m ON m.message_id=COALESCE(u.confirm_message_id, u.result_message_id)
           WHERE u.open_id=? AND u.spreadsheet=? AND u.sheet_id=? AND u.id<>? AND u.plan IS NOT NULL
             AND (u.status='waiting_confirm' OR u.status='done' AND u.confirm_message_id IS NULL AND u.result_message_id IS NOT NULL)
             AND COALESCE(c.status, '')<>'superseded' AND COALESCE(m.deleted, 0)=0 ORDER BY u.id DESC LIMIT 60"""
    out = [(r["id"], r["status"], json.loads(r["plan"])) for r in _db().execute(q, (open_id, obj, sheet_id, wid))]
    return [x for x in out if x[2].get("append")]


def _plan_rows(plan):
    """卡上要加的行，按当时定的格子摆成跟表里一样的一行行（列名写法不一样也比得上：12-28 有一张直接写的 G）"""
    rows = {}
    for c in plan["cells"]:
        col, n = _split_ref(c["ref"])
        r, j = rows.setdefault(n, []), usersheet.col_index(col)
        r.extend([None] * (j - len(r)))
        r[j - 1] = c["after"]
    return list(rows.values())


def _first_line(text):
    return str(text).split("\n")[0].strip()


def build_append_plan(token, obj, sheet_id, edits, waiting=()):
    meta = usersheet._meta(token, obj, sheet_id)
    width = max(meta["cols"], 1)
    head = usersheet._get(token, obj, f"{sheet_id}!A1:{col_name(width)}{max(meta['frozen'], 3)}")
    review = [r if isinstance(r, dict) else {"text": str(r), "match": {}} for r in edits["review"]]
    names = list(dict.fromkeys([k for r in edits["append"] for k in r["values"]] + edits["keys"] +
                               [k for r in review for k, v in r["match"].items() if str(v).strip()]))

    def is_letter(n):   # 要在表的宽度以内：「SKU」也像列字母，表头里没有它就是缺列，不能当成第 13281 列
        return bool(LETTER_RE.fullmatch(n)) and usersheet.col_index(n) <= width
    apart = edits.get("apart") or []
    apart_cols = list(dict.fromkeys(c for rule in apart for c in rule["columns"]))
    header_names = [n for n in names if not is_letter(n)]
    heads = [{cell_text(v).replace("\n", ""): j for j, v in enumerate(row or [], start=1) if cell_text(v)} for row in head]
    header_row = max(range(1, len(heads) + 1), key=lambda i: sum(n in heads[i - 1] for n in header_names), default=None)
    found = heads[header_row - 1] if header_row else {}
    missing = [n for n in header_names if n not in found]
    if not header_row or header_names and len(missing) == len(header_names):
        raise UpdateError(f"表头里找不到这些列：{'、'.join(header_names)}")
    # 分两笔要看的列（apart）表头空了，这次的行里没用到也得认出来：不然同单同额的退款会被当成表里那笔 store credit 跳过
    missing += [c for c in apart_cols if c not in found and c not in names and not is_letter(c) and _past_values(obj, sheet_id, c)]
    if len(missing) > 1 or any(n in edits["keys"] for n in missing):
        raise UpdateError(f"表头里找不到这些列：{'、'.join(missing)}")
    body = usersheet._get(token, obj, f"{sheet_id}!A{header_row + 1}:{col_name(width)}{meta['rows']}")
    located = {}
    if missing:
        n = missing[0]
        past = _past_values(obj, sheet_id, n) if edits["keys"] else []
        line = head[header_row - 1] or []
        blank = [j for j in range(1, width + 1) if len(line) < j or not cell_text(line[j - 1])]
        j = _locate(past, edits["keys"], found, blank, body)
        if not j:
            raise UpdateError(f"表头里找不到「{n}」这一列" + ("，按以前写进去的值也认不准是哪一列" if past else ""))
        located[n] = col_name(j)
        found = {**found, n: j}
    cols = {n: found[n] if n in found else usersheet.col_index(n) for n in names + [c for c in apart_cols if c in found or is_letter(c)]}
    last = header_row
    for i, r in enumerate(body, start=header_row + 1):
        if any(cell_text(v).strip() for v in r or []):
            last = i

    def in_row(r):
        return lambda k: r[cols[k] - 1] if k in cols and r and len(r) >= cols[k] else None

    def tags(get):
        return [_apart_tag(rule, get) for rule in apart]
    seen = {}
    for r in body if edits["keys"] else []:
        seen.setdefault(tuple(_key_text(in_row(r)(k)) for k in edits["keys"]), []).append(tags(in_row(r)))
    on_card = {}
    for wid, st, p in waiting if edits["keys"] else []:
        for r in _plan_rows(p) if st == "waiting_confirm" else []:
            on_card.setdefault(tuple(_key_text(in_row(r)(k)) for k in edits["keys"]), []).append((tags(in_row(r)), wid))
    rows, dups, held, held_ids = [], [], [], set()
    for r in edits["append"]:
        key, mine = tuple(_key_text(r["values"].get(k)) for k in edits["keys"]), tags(r["values"].get)
        if edits["keys"] and any(_apart_same(apart, mine, t) for t in seen.get(key, [])):
            dups.append(r)
            continue
        same = [wid for t, wid in on_card.get(key, []) if _apart_same(apart, mine, t)]
        if same:
            held.append(r)
            held_ids.update(same)
            continue
        seen.setdefault(key, []).append(mine)
        rows.append(r)

    def in_sheet(match):
        rules = [rule for rule in apart if any(c in match for c in rule["columns"])]
        plain = {k: v for k, v in match.items() if not any(k in rule["columns"] for rule in rules)}
        mine = [_apart_tag(rule, match.get) for rule in rules]
        return any(all(_key_text(in_row(r)(k)) == _key_text(v) for k, v in plain.items())
                   and _apart_same(rules, mine, [_apart_tag(rule, in_row(r)) for rule in rules]) for r in body)
    # 要看的条目：表里已经有这一单（match 那几列都一样）就是有人手填过了，不再让他看
    known = [r for r in review if r["match"] and in_sheet(r["match"])]
    review = [r for r in review if r not in known]
    told = {_first_line(r["text"]): wid for wid, _, p in waiting for r in p["append"].get("review") or []}
    review_held = [r for r in review if _first_line(r["text"]) in told]
    held_ids.update(told[_first_line(r["text"])] for r in review_held)
    review = [r for r in review if r not in review_held]
    start = last + 1
    if rows and start + len(rows) - 1 > meta["rows"]:
        raise UpdateError(f"「{meta.get('title')}」只有 {meta['rows']} 行，末尾放不下 {len(rows)} 行，先在表里加些空行")
    cells = []
    for n, r in enumerate(rows):
        label = " · ".join(str(r["values"].get(k, "")) for k in edits["keys"][:1])
        for name, v in r["values"].items():
            cells.append({"ref": f"{col_name(cols[name])}{start + n}", "label": f"{label} · {name}" if label else name,
                          "kind": "value", "before": "", "sig": "", "before_image": False, "key": None, "after": v,
                          "formula": None, "overwrite": False})
    return {"sheet_title": meta.get("title"), "cells": cells, "unchanged": [], "missing": [],
            "append": {"rows": rows, "dups": dups, "review": review, "review_known": len(known), "keys": edits["keys"], "apart": apart, "start": start,
                       "sheet_name": edits.get("sheet_name"), "auto_after": edits.get("auto_after") or 0, "located": located,
                       "held": held, "review_held": len(review_held), "held_ids": sorted(held_ids)}}


def _held_text(a):
    """没再发的是哪些、在哪张卡里；没有就返回空"""
    what = "、".join(x for x in (f"{len(a['held'])} 行要加的" if a.get("held") else "",
                                f"{a['review_held']} 条要看的" if a.get("review_held") else "") if x)
    return f"{what}已经在之前发的卡里（{'、'.join(f'#{i}' for i in a['held_ids'])}），没再发" if what else ""


def _auto_append(token, row, plan):
    """最近 auto_after 个有加行的日子都没出错：直接加。出错算这些：他点了先不写、写完对不上、加进去的行后来被人改过或删了。
    返回 "first"（第一次直接加）/ "again" / None（照旧发确认卡）"""
    need = plan["append"].get("auto_after") or 0
    if not need or not plan["append"]["rows"] or plan["append"].get("located"):
        return None
    days, first = {}, True
    for r in _db().execute("SELECT * FROM sheet_updates WHERE open_id=? AND spreadsheet=? AND flow=? AND id<>? AND plan IS NOT NULL "
                           "ORDER BY id DESC LIMIT 60", (row["open_id"], row["spreadsheet"], row["flow"], row["id"])):
        p = json.loads(r["plan"])
        rows = (p.get("append") or {}).get("rows")
        if not rows:
            continue
        if r["status"] != "done":   # 还没点的、点了先不写的、没写对的
            return None
        days.setdefault(time.strftime("%Y-%m-%d", time.gmtime(r["created_at"] + 8 * 3600)), []).append((r["sheet_id"], rows))
        first = first and bool(r["confirm_message_id"])
        if len(days) > need:
            break
    recent = sorted(days, reverse=True)[:need]
    if len(recent) < need:
        return None
    for d in recent:
        for sid, rows in days[d]:
            if not _untouched(token, row["spreadsheet"], sid, rows):
                return None
    return "first" if first else "again"


def _untouched(token, obj, sheet_id, rows):
    """加过的这些行都还在、每一格还是当时写的"""
    meta = usersheet._meta(token, obj, sheet_id)
    body = usersheet._get(token, obj, f"{sheet_id}!A1:{col_name(max(meta['cols'], 1))}{meta['rows']}")
    have = [{_key_text(v) for v in r or []} for r in body]
    return all(any({_key_text(v) for v in r["values"].values() if str(v).strip()} <= h for h in have) for r in rows)


def write_append(token, row, plan):
    """点确认后：重新找末尾、再查一遍重复（等卡片的工夫可能有人手填了），加在那时的末尾"""
    obj, sid = row["spreadsheet"], row["sheet_id"]
    a = plan["append"]
    fresh = build_append_plan(token, obj, sid, {"append": a["rows"], "keys": a["keys"], "apart": a.get("apart"), "review": a["review"]})
    late = fresh["append"]["dups"]
    plan["cells"], a["start"], a["rows"], a["late_dups"] = fresh["cells"], fresh["append"]["start"], fresh["append"]["rows"], late
    a["located"] = fresh["append"]["located"]
    usersheet._put(token, obj, [{"range": f"{sid}!{c['ref']}:{c['ref']}", "values": [[c["after"]]]} for c in plan["cells"]])
    if row["settle"]:
        time.sleep(row["settle"])
    verified, mismatch = [], []
    if plan["cells"]:
        width = max(usersheet.col_index(CELL_RE.fullmatch(c["ref"]).group(1)) for c in plan["cells"])
        end = a["start"] + len(a["rows"]) - 1
        got = usersheet._get(token, obj, f"{sid}!A{a['start']}:{col_name(width)}{end}")
        for c in plan["cells"]:
            col, r = _split_ref(c["ref"])
            line = got[r - a["start"]] if len(got) > r - a["start"] else []
            j = usersheet.col_index(col) - 1
            now = line[j] if line and len(line) > j else None
            if same_text(cell_text(now), c["after"]):
                verified.append(c["ref"])
            else:
                mismatch.append({"ref": c["ref"], "actual": show(now)})
    if mismatch:
        moved = _moved_start(token, obj, sid, plan["cells"], a["start"])
        if moved:   # 写的同时有人在上面删了 / 插了行，这几行整块挪了位置，每格都对得上（不然读回的那几行全是空的）
            shift = moved - a["start"]
            for c in plan["cells"]:
                col, r = _split_ref(c["ref"])
                c["ref"] = f"{col}{r + shift}"
            a["moved_from"], a["start"] = a["start"], moved
            verified, mismatch = [c["ref"] for c in plan["cells"]], []
    return {"written": [c["ref"] for c in plan["cells"]], "verified": verified, "mismatch": mismatch, "conflict": [],
            "late_dups": len(late)}


def _moved_start(token, obj, sid, cells, start):
    """读回全对不上时，在整页里找这几行整块挪到了哪：每一格都对得上才算，返回新的起始行号，找不到返回 None"""
    meta = usersheet._meta(token, obj, sid)
    body = usersheet._get(token, obj, f"{sid}!A1:{col_name(max(meta['cols'], 1))}{meta['rows']}")
    want = [(r - start, usersheet.col_index(col) - 1, c["after"]) for c in cells for col, r in [_split_ref(c["ref"])]]

    def fits(top):
        for dr, j, after in want:
            i = top - 1 + dr
            line = body[i] if 0 <= i < len(body) else None
            if not line or len(line) <= j or not same_text(cell_text(line[j]), after):
                return False
        return True
    hits = [top for top in range(1, len(body) + 1) if top != start and fits(top)]
    return hits[0] if len(hits) == 1 else None


def _append_line(r):
    vals = [str(v) for v in r["values"].values() if str(v).strip()]
    line = " · ".join(_clip(v, 30) for v in vals)
    return line + (f"\n<font color='grey'>{_clip(r['note'], 160)}</font>" if r.get("note") else "")


def _append_lines(rows):
    return [f"**{i}.** {_append_line(r)}" for i, r in enumerate(rows, 1)]


def _rows_block(title, rows, lines=None):
    from .userbitable import INLINE_ROWS, _panel
    lines = lines or _append_lines(rows)
    return "\n".join(lines) if len(lines) <= INLINE_ROWS // 2 else _panel(title, lines)


def _send_append_confirm(row, plan):
    from .choices import send_choice_card
    a = plan["append"]
    body = [f"<font color='grey'>用你的身份加到{_where(row, plan)}末尾 · {row['reason']}</font>",
            _rows_block(f"要加的 {len(a['rows'])} 行", a["rows"])]
    for name, col in (a.get("located") or {}).items():
        body.insert(1, f"<font color='orange'>{col} 列表头空着，按以前写进去的认作「{name}」</font>")
    if a.get("held"):
        body.append(f"<font color='grey'>另有 {len(a['held'])} 行在你还没点的那张卡里，这张不重复列。</font>")
    if a["dups"]:
        body.append(f"<font color='grey'>另有 {len(a['dups'])} 行表里已经有了（{'、'.join(a['keys'])}都一样），不加。</font>")
    if a["review"]:
        body.append(_rows_block(f"要你自己看、不会写进表（{len(a['review'])} 条）", None, [r["text"] for r in a["review"]]))
    d = send_choice_card(row["open_id"], f"往「{confirmtitle.clip(plan.get('spreadsheet_title') or plan.get('sheet_title') or '这张表', confirmtitle.TABLE)}」加 {len(a['rows'])} 行？", body,
                         [{"label": "确认写入", "value": CONFIRM, "type": "primary_filled"},
                          {"label": "先不写", "value": CANCEL}],
                         row["identity"], row["flow"], to_type="open_id", allowed=[row["open_id"]],
                         reply_to=row["reply_to"] or None)
    return d.get("message_id")


def _send_append_nothing(row, plan):
    """没有能直接加的行，只有要他自己看的：发一张不带按钮的卡片"""
    a = plan["append"]
    body = [f"**为什么发**：{row['reason']}",
            _rows_block(f"要你自己看、不会写进表（{len(a['review'])} 条）", None, [r["text"] for r in a["review"]])]
    if a["dups"]:
        body.append(f"<font color='grey'>另有 {len(a['dups'])} 行表里已经有了，不加。</font>")
    d = send_card(row["open_id"], f"{len(a['review'])} 条要你看一下", body, row["identity"], flow=row["flow"],
                  to_type="open_id")
    return d.get("message_id")


def _send_append_result(row, plan, result):
    from .userbitable import _panel, _update_confirm_done
    a = plan["append"]
    where = _where(row, plan)
    late = f"等你点的工夫表里已经有人填了 {result['late_dups']} 行一样的，那几行没再加。" if result.get("late_dups") else ""
    n = len(a["rows"])
    if not result["mismatch"]:
        title = f"{where}加好 {n} 行" if n else "这次没有加"
        rows = f"第 {a['start']}–{a['start'] + n - 1} 行" if n > 1 else f"第 {a['start']} 行"
        moved = "（写的时候上面的行有增删，跟着挪到了这里）" if a.get("moved_from") else ""
        status_line = (f"**已写入** · {rows}{moved}，写完又看了一遍，都对得上" if n else "**没有加** · ") + late
        if a.get("auto"):   # 没发确认卡、直接加的：加了什么、哪几条要他看，一张卡说完
            body = [status_line.replace("**已写入** · ", "")] + ([_rows_block(f"加的 {n} 行", a["rows"])] if n else [])
            if a["review"]:
                body.append(_rows_block(f"要你自己看、没写进表（{len(a['review'])} 条）", None, [r["text"] for r in a["review"]]))
            if a["auto"] == "first":
                body.append("前几天你点过的都没改动，从这次起直接加进表。想改回先点确认，跟我说一声就行")
            return send_card(row["open_id"], title + (f"，{len(a['review'])} 条要你看" if a["review"] else ""), body, row["identity"],
                             flow=row["flow"], to_type="open_id").get("message_id")
        upd = _update_confirm_done(row, title, status_line, [])
        if upd:
            return upd
        d = send_card(row["open_id"], title, [status_line.replace("**已写入** · ", "")], row["identity"],
                      flow=row["flow"], to_type="open_id")
        return d.get("message_id")
    cells = {c["ref"]: c for c in plan["cells"]}
    body = [f"加了 {n} 行（从第 {a['start']} 行起），有 {len(result['mismatch'])} 格写完再看跟要写的不一样" + (f"；{late}" if late else ""),
            _panel(f"跟要写的不一样（{len(result['mismatch'])} 格）",
                   [f"**{m['ref']}**　要写 {_after_show(cells[m['ref']])}，现在是 {_shown(m['actual'])}" for m in result["mismatch"]])]
    d = send_card(row["open_id"], f"{where}加了 {n} 行，{len(result['mismatch'])} 格要看一下", body, row["identity"],
                  flow=row["flow"], to_type="open_id", mood="mixed")
    return d.get("message_id")


# ---------------- 流程 ----------------
def _has_scope(open_id):
    granted = userauth.token_scopes(open_id)
    return granted is None or SHEET_SCOPE in granted


def _audit(row, plan, result, st):
    """审计也记一份进 user_writes（平台「写入」栏看得到），和 sheet-fill 同一处"""
    try:
        cells = [{"ref": c["ref"], "label": c.get("label"), "before": c["before"],
                  "after": f"[图片] {c['image']['name']}" if c["kind"] == "image" else c["after"]} for c in plan["cells"]]
        if plan.get("dropdown"):
            d = plan["dropdown"]
            cells = [{"ref": r, "label": "下拉", "before": "", "after": "下拉：" + " / ".join(d["options"])} for r in d["ranges"]]
        if plan.get("mark"):
            cells = [{"ref": f"第 {r['row']} 行", "label": r["has"], "before": "", "after": sheetmark.what(plan["mark"])} for r in plan["mark"]["rows"]]
        usersheet._audit(row["open_id"], row["spreadsheet"], row["sheet_id"], plan.get("sheet_title"), cells, result,
                         row["reason"], row["flow"], st, len(result.get("verified") or []))
    except Exception:
        pass


def _fail(wid, err, notify):
    row = _row(wid)
    mid = None
    if notify:
        try:
            mid = _send_failure(row, err)
        except Exception:
            pass
    _set(wid, status="failed", error=str(err)[:500], result_message_id=mid, finished_at=store.now())
    _drop_images(wid)


def _run(wid):
    row = _row(wid)
    if not row or row["status"] in FINAL or row["status"] == "running":
        return
    notify = bool(row["auth_message_id"] or row["confirm_message_id"])
    token = userauth.valid_token(row["open_id"])
    if not token or not _has_scope(row["open_id"]):
        if row["status"] != "waiting_auth":
            _set(wid, status="waiting_auth", auth_message_id=_send_auth(row))
        return
    try:
        if not row["confirmed_at"]:
            edits = json.loads(row["edits"])
            if not row["sheet_id"]:
                _set(wid, sheet_id=sheet_by_name(token, row["spreadsheet"], edits["sheet_name"]))
                row = _row(wid)
            waiting = _open_cards(row["open_id"], row["spreadsheet"], row["sheet_id"], wid) if is_append(edits) else ()
            plan = build_plan(token, row["spreadsheet"], row["sheet_id"], edits, waiting)
            plan["spreadsheet_title"] = _title(token, row["spreadsheet"])
            if plan.get("dropdown") and plan["dropdown"]["same"]:
                _set(wid, status="done", plan=_j(plan), finished_at=store.now(),
                     error="没有要改的：" + "、".join(plan["dropdown"]["ranges"]) + " 已经是这个下拉")
                return
            if plan.get("mark") and plan["mark"]["same"]:
                _set(wid, status="done", plan=_j(plan), finished_at=store.now(),
                     error="没有要还原的：现在都不是那次标的颜色了" if plan["mark"].get("undo") else "没有要改的：这几行已经是红的")
                return
            if not plan["cells"] and plan.get("append"):
                mid = _send_append_nothing(row, plan) if plan["append"]["review"] else None
                _set(wid, status="done", plan=_j(plan), result_message_id=mid, finished_at=store.now(),
                     error=_held_text(plan["append"]) or (None if plan["append"]["review"] else "没有要加的行"))
                return
            if not plan["cells"] and not plan.get("dropdown") and not plan.get("mark"):
                bad = [u["ref"] for u in plan["unchanged"] if u.get("error")]
                left = [f"{len(plan['unchanged'])} 格已经是要改成的值或公式" if plan["unchanged"] else "",
                        f"{len(plan['missing'])} 格按表头没找到那一行" if plan["missing"] else "",
                        f"{'、'.join(bad)} 的公式算出来是错误值" if bad else ""]
                _set(wid, status="done" if not plan["missing"] and not bad else "failed", plan=_j(plan),
                     error="没有要改的：" + "，".join(x for x in left if x), finished_at=store.now())
                _drop_images(wid)
                return
            if plan.get("append"):
                plan["append"]["auto"] = _auto_append(token, row, plan)
            _set(wid, plan=_j(plan))
            if not (plan.get("append") or {}).get("auto") and not _said_ok(row, plan) and not _asked_ok(row, plan):
                mid = _send_confirm(_row(wid), plan)
                _set(wid, status="waiting_confirm", confirm_message_id=mid, error=None)
                return
            _set(wid, confirmed_at=store.now())   # 值都是他自己那条消息里说的、只填空格：他说了就是确认
            row = _row(wid)
        plan = json.loads(row["plan"])
        _set(wid, status="running", error=None)
        result = write(token, row, plan)
    except FeishuError as e:
        if e.code in TOKEN_INVALID or e.code in SCOPE_MISSING:
            if e.code in TOKEN_INVALID:
                userauth.drop_token(row["open_id"])
            if row["confirmed_at"]:   # 已经点了确认：写到一半授权没了，不自动重来
                _fail(wid, f"授权失效了，没改成，授权后重新发起（{e}）", notify)
            else:
                _set(wid, status="waiting_auth", auth_message_id=_send_auth(_row(wid)), error=str(e))
        elif e.code in NO_PERMISSION:
            _fail(wid, f"你对这张表没有编辑权限（{e}）", notify)
        else:
            _fail(wid, e, notify)
        return
    except (UpdateError, SheetError, sheetdropdown.DropdownError, sheetmark.MarkError, OSError, ValueError) as e:
        _fail(wid, e, notify)
        return
    _finish(wid, plan, result)


def _said_ok(row, plan):
    """--said 给的那条是本人发的，改的全是空格子、填的字都在那条消息里（和 bitable-update --said 一个认法）"""
    mid = row["said_message"]
    if not mid or plan.get("append") or plan.get("dropdown") or plan.get("mark") or plan.get("missing"):
        return False
    if any(c["kind"] != "value" or c.get("overwrite") or not str(c["after"]).strip() for c in plan["cells"]):
        return False
    try:
        from . import msginfo
        m = msginfo.info(mid, " ".join(str(c["after"]) for c in plan["cells"]))
        return bool(m.get("contains")) and not m.get("deleted") and m.get("sender_open_id") == row["open_id"]
    except Exception:   # 核对不了就照旧发卡
        return False


def _asked_ok(row, plan):
    """--asked 给的那条是本人明确让补表的，这次只填空格子，同一句话累计不超过 ASKED_ROWS 行（和 bitable-update --asked 一个认法）"""
    if plan.get("mark"):
        return sheetmark.asked_ok(row, plan)
    mid = row["asked_message"]
    if not mid or plan.get("append") or plan.get("dropdown") or plan.get("missing"):
        return False
    if any(c["kind"] != "value" or c.get("overwrite") or not str(c["after"]).strip() for c in plan["cells"]):
        return False
    try:
        from . import msginfo
        from .userbitable import ASKED_ROWS
        where = {(row["spreadsheet"], row["sheet_id"], _row_no(c["ref"])) for c in plan["cells"]}
        for w in _db().execute("SELECT spreadsheet, sheet_id, plan FROM sheet_updates WHERE asked_message=? AND id<>? AND confirmed_at IS NOT NULL "
                               "AND confirm_message_id IS NULL", (mid, row["id"])).fetchall():
            where |= {(w["spreadsheet"], w["sheet_id"], _row_no(c["ref"])) for c in json.loads(w["plan"] or "{}").get("cells") or []}
        return len(where) <= ASKED_ROWS and msginfo.asked(mid, row["open_id"])
    except Exception:   # 核对不了就照旧发卡
        return False


def _row_no(ref):
    return re.sub(r"\D", "", str(ref).split("!")[-1].split(":")[0])


def _finish(wid, plan, result):
    if plan.get("append"):   # 写的时候重新查过重复，记下真写进去的那几行
        _set(wid, plan=_j(plan))
    row = _row(wid)
    if result["conflict"]:
        st = "conflict"
    elif result["mismatch"]:
        st = "partial" if result["verified"] else "failed"
    else:
        st = "done"
    try:   # 没发确认卡、全对上的：由回他的那条消息说，不另发结果卡
        mid = None if st == "done" and not row["confirm_message_id"] and not plan.get("append") else _send_result(row, plan, result)
    except Exception as e:   # 卡片没发出去不影响写入结果的记录
        mid, result["card_error"] = None, str(e)
    _set(wid, status=st, result=_j(result), result_message_id=mid, finished_at=store.now())
    if result["written"]:
        _audit(row, plan, result, st)
    _drop_images(wid)


def on_choice(message_id):
    """确认卡片被点了（choices._after_chosen 调）"""
    row = _db().execute("SELECT * FROM sheet_updates WHERE confirm_message_id=?", (message_id,)).fetchone()
    if not row:
        return
    from .choices import get_choice
    c = get_choice(message_id)
    if not c or c["status"] != "chosen" or c.get("operator") != row["open_id"]:
        return
    with _lock:
        if c["value"] == CONFIRM:
            cur = _db().execute("UPDATE sheet_updates SET confirmed_at=? WHERE id=? AND status='waiting_confirm' "
                                "AND confirmed_at IS NULL", (c.get("chosen_at") or store.now(), row["id"]))
            store.db().commit()
            if cur.rowcount:
                _run(row["id"])
        else:
            cur = _db().execute("UPDATE sheet_updates SET status='cancelled', finished_at=? WHERE id=? "
                                "AND status='waiting_confirm'", (store.now(), row["id"]))
            store.db().commit()
            if cur.rowcount:
                _drop_images(row["id"])


def resume(open_id):
    """他授权完了：等着授权的接着发确认卡片（不用再有人查一次 --status）"""
    ids = [r[0] for r in _db().execute("SELECT id FROM sheet_updates WHERE open_id=? AND status='waiting_auth' ORDER BY id",
                                       (open_id,))]
    with _lock:
        for wid in ids:
            try:
                _run(wid)
            except Exception as e:
                _fail(wid, e, True)


def recover(boot=None):
    """serve 启动时可调：停在 running 的只读回核对、不重写；serve 停着时被点了确认的接着写。
    这次启动（boot）之前登记、还没开始写也没发卡的收成失败（同 userbitable.recover）"""
    if boot:
        from .userbitable import LOST_START
        for (wid,) in _db().execute("SELECT id FROM sheet_updates WHERE status='pending' AND created_at<?", (boot,)).fetchall():
            _set(wid, status="failed", error=LOST_START, finished_at=store.now())
            _drop_images(wid)
    with _lock:
        for row in _db().execute("SELECT * FROM sheet_updates WHERE status='running'").fetchall():
            try:
                token = userauth.valid_token(row["open_id"])
                if not token:
                    raise UpdateError("写到一半我这边断了一下，授权也过期了，写没写进去得到表里看一眼")
                plan = json.loads(row["plan"])
                v, m = verify(token, row["spreadsheet"], row["sheet_id"], plan)
                _finish(row["id"], plan, {"written": None, "verified": v, "mismatch": m, "conflict": [],
                                          "note": "写到一半断了一下，没再写一遍，回头看了下表里现在的值"})
            except Exception as e:
                _fail(row["id"], e, True)
        mids = [r[0] for r in _db().execute("SELECT confirm_message_id FROM sheet_updates WHERE status='waiting_confirm' "
                                            "AND confirm_message_id IS NOT NULL").fetchall()]
    for mid in mids:
        try:
            on_choice(mid)
        except Exception:
            pass


def _check_reply_to(open_id, reply_to):
    """确认卡片只发私聊：reply_to 必须是和他的单聊里的消息，不然卡片会回到群里"""
    if not reply_to:
        return None
    r = store.db().execute("SELECT c.chat_mode, c.peer_open_id FROM messages m JOIN chats c ON c.chat_id=m.chat_id "
                           "WHERE m.message_id=?", (reply_to,)).fetchone()
    if not r or r["chat_mode"] != "p2p" or r["peer_open_id"] != open_id:
        raise ValueError("--reply-to 只能是和他私聊里的消息（确认卡片不发到群里）")
    return reply_to


def _validate(open_id, reason, identity):
    if not open_id or not open_id.startswith("ou_"):
        raise ValueError("--user 应以 ou_ 开头")
    if not reason:
        raise ValueError("要写清楚为什么改（--reason），会写在确认卡片里")
    if not identity:
        raise ValueError("要写明这次 Odo 的身份（--identity）")


def preview(open_id, spreadsheet, sheet_id, edits, title=None, sheet_name=None):
    """--dry-run：只读当前值、列出每格原来 → 改成，不发卡片。有读表格的令牌就行，没有不发授权卡片"""
    token = userauth.valid_token(open_id)
    if not token:
        raise UpdateError("他还没授权 Odo 读他的表格，去掉 --dry-run 跑会先发授权卡片")
    obj, sid = parse_target(spreadsheet, sheet_id or ("-" if sheet_name else None), title, token)
    if sheet_name:
        sid = sheet_by_name(token, obj, sheet_name)
    plan = build_plan(token, obj, sid, edits, _open_cards(open_id, obj, sid) if is_append(edits) else ())
    plan["spreadsheet_title"] = _title(token, obj)
    if plan.get("dropdown"):
        d = plan["dropdown"]
        return {"status": "dry_run", "spreadsheet": obj, "sheet_id": sid, "dropdown": d,
                "where": sheetdropdown.where_text(plan).replace("**", ""), "options": d["options"],
                "already": d["same"]}
    if plan.get("mark"):
        m = plan["mark"]
        return {"status": "dry_run", "spreadsheet": obj, "sheet_id": sid, "action": sheetmark.what(m),
                "rows": [x.replace("**", "") for x in sheetmark.lines(m)],
                "columns": f"{col_name(m['columns'][0])}:{col_name(m['columns'][1])}", "cells_to_change": m["count"],
                "kept_fill": m["kept"], "skipped_merged": m["skipped"], "already": m["same"]}
    if plan.get("append"):
        a = plan["append"]
        return {"status": "dry_run", "spreadsheet": obj, "sheet_id": sid, "start_row": a["start"],
                "rows": [_append_line(r).replace("**", "") for r in a["rows"]],
                "dups": [_append_line(r).replace("**", "") for r in a["dups"]], "review": [r["text"] for r in a["review"]],
                "review_known": a.get("review_known", 0), "located": a["located"], "held": _held_text(a)}
    checked = [f"{u['ref']} 已经是公式 {u['formula']}，现在算出来 {u['value'] or '空'}"
               + (f"（是错误值 {u['error']}）" if u.get("error") else "") for u in plan["unchanged"] if u.get("formula")]
    return {"status": "dry_run", "spreadsheet": obj, "sheet_id": sid, "plan": plan,
            "lines": [_cell_line(c).replace("**", "") for c in plan["cells"]], "checked": checked}


def request(open_id, spreadsheet, sheet_id, edits, reason, flow, identity=IDENTITY, title=None, reply_to=None,
            requested_by=None, settle=2, sheet_name=None, said=None, asked=None):
    """发起一次改格子：返回 get() 的结果（status: waiting_auth / waiting_confirm / done / failed）。
    sheet_name：按分页名找分页（拿到本人授权后才找，所以先不给 sheet_id）"""
    _validate(open_id, reason, identity)
    reply_to = _check_reply_to(open_id, reply_to)
    if sheet_name:
        if not is_append(edits):
            raise ValueError("--sheet-name 只用在往表末尾加行（append）")
        edits = dict(edits, sheet_name=sheet_name)
        sheet_id = sheet_id or "-"
    try:
        obj, sid = parse_target(spreadsheet, sheet_id, title)
        sid = "" if sheet_name and sid == "-" else sid
    except NeedToken:
        token = userauth.valid_token(open_id)
        if not token:
            raise UpdateError("知识库链接要用他的身份才找得到表格，他还没授权：先用 sheets 链接或表格 token")
        obj, sid = parse_target(spreadsheet, sheet_id, title, token)
    cur = _db().execute(
        """INSERT INTO sheet_updates(open_id, spreadsheet, sheet_id, edits, reason, flow, identity, requested_by, reply_to,
             settle, status, created_at, said_message, asked_message) VALUES(?,?,?,?,?,?,?,?,?,?, 'pending', ?, ?, ?)""",
        (open_id, obj, sid, "[]", reason, flow, identity, requested_by, reply_to, int(settle or 0), store.now(),
         (said or "").strip() or None, (asked or "").strip() or None))
    store.db().commit()
    wid = cur.lastrowid
    try:
        _set(wid, edits=_j(_keep_images(wid, edits)))
    except OSError as e:
        _fail(wid, f"图片留存失败：{e}", False)
        return get(wid)
    with _lock:
        _run(wid)
    return get(wid)


# ---------------- 命令行 ----------------
def add_parser(sub):
    s = sub.add_parser("sheet-update", help="以本人身份改电子表格的格子（可覆盖已有内容、写公式）、往格子里插图片、给一块区域设单选下拉、整行标红：先发本人确认卡片，点了才写，写完读回")
    s.add_argument("--user", help="以谁的身份写（open_id）")
    s.add_argument("--spreadsheet", help="电子表格 token，或 sheets / 知识库链接（知识库链接要加 --title）")
    s.add_argument("--sheet", help="分页 sheet_id（链接里 sheet= 后面那段；链接里有就不用给）")
    s.add_argument("--sheet-name", help="往表末尾加行时按分页名找分页（例如「26年12月」），不用 --sheet")
    s.add_argument("--title", help="知识库链接时：表格全名，用来找到表格本身")
    s.add_argument("--file", help='JSON：[{"cell":"C21","value":"…"} 或 {"cell":"B24","formula":"=SUM(B3:B20)"} 或 {"key_column":"表头","key":"值","column":"表头","image":"@1"}]；设下拉给 {"dropdown":{"range":"I2:V35" 或 "from":"表头","to":"表头","options":["已完成","未完成"]}}；整行标红给 {"mark":{"rows":[{"row":23,"has":"这一行的单号或名称"}]}}，还原给 {"mark":{"undo":当时那次的 id}}；- 表示 stdin')
    s.add_argument("--image", action="append", default=[], help="要插的图片（本机文件，可重复）；JSON 里用 @1、@2 指第几张")
    s.add_argument("--reason", help="改什么、为什么（写进确认卡片和审计）。开头一句写改什么，26 字以内，它就是卡片标题：「老品月销量按现值九折四舍五入到十位」")
    s.add_argument("--flow", help="项目.用途")
    s.add_argument("--identity", default=IDENTITY)
    s.add_argument("--reply-to", help="确认卡片回复他私聊里的哪条消息（只能是私聊）")
    s.add_argument("--requested-by")
    s.add_argument("--said", metavar="om", help="他让填的那条消息：填的字都在里面、格子原来是空的，就直接写、读回，不发卡")
    s.add_argument("--asked", metavar="om", help="他明确让补表的那条消息，值是你从系统查来的：只填空格子、累计 30 行以内，直接写、读回，不发卡；整行标红时给他让标红的那条，也是 30 行以内直接标")
    s.add_argument("--settle", type=int, default=2, help="写完等几秒再读回核对，默认 2")
    s.add_argument("--dry-run", action="store_true", help="只列出每格原来 → 改成，不发卡片、不写")
    s.add_argument("--status", help="看一次改到哪了：id 或确认卡片的 om_…")
    s.add_argument("--wait", type=int, default=0, help="发起后（或 --status 时）等本人点完、写完再返回，最多等这么多秒")


def main(a):
    """返回 (退出码, 要打印的结果)"""
    try:
        if a.status:
            r = status(a.status, a.wait)
            return (0, r) if r else (1, {"status": "failed", "message": f"没有 {a.status} 这条"})
        missing = [n for n in ("user", "spreadsheet", "file") if not getattr(a, n)]
        if not a.dry_run:
            missing += [n for n in ("reason", "flow") if not getattr(a, n)]
        if missing:
            raise ValueError("要给 " + "、".join(f"--{n}" for n in missing))
        import sys
        if a.file == "-":
            raw = sys.stdin.read()
        else:
            with open(a.file, encoding="utf-8") as f:
                raw = f.read()
        edits = norm_edits(json.loads(raw), a.image)
        if a.dry_run:
            return 0, preview(a.user, a.spreadsheet, a.sheet, edits, a.title, a.sheet_name)
        r = request(a.user, a.spreadsheet, a.sheet, edits, a.reason, a.flow, a.identity, a.title, a.reply_to,
                    a.requested_by, a.settle, a.sheet_name, a.said, a.asked)
        if a.wait and r["status"] not in FINAL and r["status"] != "waiting_auth":
            r = status(r["id"], a.wait)
        return (1 if r["status"] == "failed" else 0), r
    except (UpdateError, SheetError, sheetdropdown.DropdownError, sheetmark.MarkError, FeishuError, ValueError, OSError) as e:
        return 1, {"status": "failed", "message": str(e)[:400]}
