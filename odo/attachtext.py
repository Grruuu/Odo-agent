"""附件抽文字：PDF、Word、PPT、Excel、纯文本抽成文字给 Codex 看；图片和视频返回 None，直接打开本地路径看。
PDF / Word 用 macOS 自带工具（osascript、textutil），在 Linux 上这两类返回空字符串。"""
import os
import re

from .config import DATA_DIR

ATTACH_DIR = os.path.join(DATA_DIR, "mail", "attachments")
_JXA_PDF = """function run(argv){ObjC.import('PDFKit');var d=$.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(argv[0]));
if(!d){return ''};var s=d.string;return (s&&s.js)?('pages='+d.pageCount+'\\n'+s.js):('pages='+d.pageCount+'\\n')}"""


def _office_xml_text(path, prefix):
    """pptx / xlsx：拆 zip 读 XML 里的文字（不装第三方包）"""
    import zipfile
    from xml.etree import ElementTree as ET
    out = []
    with zipfile.ZipFile(path) as z:
        names = sorted((n for n in z.namelist() if n.startswith(prefix) and n.endswith(".xml")),
                       key=lambda n: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", n)])  # slide2 在 slide10 前
        for n in names:
            root = ET.fromstring(z.read(n))
            texts = [e.text for e in root.iter() if e.tag.rsplit("}", 1)[-1] in ("t",) and e.text]
            if texts:
                out.append(f"[{n.rsplit('/', 1)[-1]}] " + " ".join(texts))
    return "\n".join(out)


def extract_text(path):
    import subprocess
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext == ".pdf":
            r = subprocess.run(["osascript", "-l", "JavaScript", "-e", _JXA_PDF, path], capture_output=True, text=True, timeout=120)
            return r.stdout.strip()
        if ext in (".docx", ".doc", ".rtf", ".html", ".htm", ".odt", ".txt", ".webarchive"):
            r = subprocess.run(["textutil", "-convert", "txt", "-stdout", path], capture_output=True, text=True, timeout=60)
            return r.stdout.strip()
    except FileNotFoundError:   # 不是 macOS
        return ""
    if ext == ".pptx":
        return _office_xml_text(path, "ppt/slides/slide")
    if ext == ".xlsx":
        return _office_xml_text(path, "xl/sharedStrings")
    if ext in (".eml", ".csv", ".md", ".json"):
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    return None  # 图片、视频：给本地路径，自己打开看
