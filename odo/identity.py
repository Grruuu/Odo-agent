"""机器人是谁：只有这一份，内容来自 odo.config.json（botconfig.py）。

对谁、替哪个系统办事都是同一个机器人；flow 照旧分系统，只用来统计和审计。
各处传进来的旧身份（别的仓库的手册、已排进库里的卡片）在发出去之前统一换成 FOOT。
"""
import re

from . import botconfig

NAME = botconfig.NAME
FOOT = botconfig.BOT.get("signature") or NAME          # 卡片底部灰字
WHO = botconfig.BOT.get("intro") or f"我是 {NAME}"     # 自我介绍第一句
INTRO = f"{WHO}。{botconfig.BOT.get('tagline') or ''}".rstrip("。") if botconfig.BOT.get("tagline") else WHO
HELLO = f"你好，{WHO}，找我什么事呀？"
# 对说英文的同事（people.lang == "en"）
WHO_EN = botconfig.BOT.get("lang_en_intro") or f"I'm {NAME}"
HELLO_EN = f"Hi! {WHO_EN}. What can I help you with?"
MANUAL_TITLE = f"{NAME} 个人说明书"   # 私聊顶部的标签、被问「你是谁」时附的链接
MANUAL_URL = botconfig.BOT.get("manual_url") or ""

_OLD = re.compile(r"^\s*(?:我是\s*)?\S{1,20}\s*是.{0,20}?AI\s*助手")


def foot(identity):
    """身份灰字：旧的「XX 是……的 AI 助手」换成统一的，后面的「，这次替某某问」留着；空的和别的不动"""
    return _OLD.sub(FOOT, identity) if identity else identity
