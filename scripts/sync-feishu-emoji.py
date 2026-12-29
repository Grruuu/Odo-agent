#!/usr/bin/env python3
"""从本机飞书客户端取表情图，生成平台用的 odo/static/feishu-emoji/*.png 和 odo/static/feishu-emoji.js。

    python3 scripts/sync-feishu-emoji.py        # 飞书出了新表情时，升级客户端后重跑

emoji_type → 图片文件的对照取自客户端代码（不按名字猜：OK 是橙色字样，OKHand 才是手势）；
同一个表情中英文图不一样的（GET / GOT IT），取中文版。要装 Pillow。
"""
import glob
import json
import os
import re
import shutil
import sys

from PIL import Image

APPS = ("/Applications/Lark.app", "/Applications/Feishu.app", "/Applications/LarkSuite.app")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "odo", "static")
HEIGHT = 64  # 页面上显示约 20px，高分屏够用


def resources():
    for app in APPS:
        for p in sorted(glob.glob(app + "/Contents/Frameworks/Lark Framework.framework/Versions/*/Resources"), reverse=True):
            if os.path.exists(p + "/assets/emoji/sprite-meta.json"):
                return p
    sys.exit("没找到飞书客户端的表情资源")


def main():
    res = resources()
    with open(res + "/assets/emoji/sprite-meta.json", encoding="utf-8") as f:
        coords = json.load(f)["coords"]
    with open(res + "/assets/emoji/emojiKeyToI18n.json", encoding="utf-8") as f:
        names = {k: v.get("zh-CN") or k for k, v in json.load(f).items()}
    with open(res + "/webcontent/messenger.asar", "rb") as f:
        code = f.read().decode("latin1")
    files = {}
    for key, name in re.findall(r'["\']?([A-Za-z0-9_]+)["\']?:"(emoji_[A-Za-z0-9_]+\.png)"', code):
        if key in names and name in coords:
            files.setdefault(key, name)  # 中文版排在英文版前面
    lost = sorted(set(names) - set(files))
    if lost:
        sys.exit(f"这些表情没对上图片，客户端代码可能变了：{lost}")

    sprite = Image.open(res + "/assets/emoji/sprite-min.png").convert("RGBA")
    out_dir = os.path.join(OUT, "feishu-emoji")
    shutil.rmtree(out_dir, ignore_errors=True)
    os.makedirs(out_dir)
    for name in sorted(set(files.values())):
        c = coords[name]
        img = sprite.crop((c["x"], c["y"], c["x"] + c["width"], c["y"] + c["height"]))
        img = img.resize((round(c["width"] * HEIGHT / c["height"]), HEIGHT), Image.LANCZOS)
        img = img.quantize(256, method=Image.Quantize.FASTOCTREE)
        img.save(os.path.join(out_dir, name), optimize=True)
    table = {k: [files[k], names[k]] for k in sorted(files)}
    with open(os.path.join(OUT, "feishu-emoji.js"), "w", encoding="utf-8") as f:
        f.write("// scripts/sync-feishu-emoji.py 生成，别手改。emoji_type: [图片, 中文名]\nvar FEISHU_EMOJI = {\n")
        f.write("".join(f"  {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)},\n" for k, v in table.items()))
        f.write("};\n")
    print(f"{len(table)} 个表情，{len(os.listdir(out_dir))} 张图")


if __name__ == "__main__":
    main()
