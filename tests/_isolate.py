"""每个测试文件第一个导入：清掉 shell 带进来的 Odo / 飞书凭证和服务地址（~/.zshenv 会 source odo.env），
强制 ODO_LOCAL=1、数据放临时目录，免得在本机直接跑单测时把命令转到真的服务端、调真的飞书或写进真的库。
发版脚本用 env -i 跑单测本来就干净；这里保证手动跑也一样。"""
import atexit
import os
import shutil
import tempfile

for _k in [k for k in os.environ if k.startswith(("FEISHU_", "ODO_"))]:
    del os.environ[_k]
for _k in ("CLAUDE_CODE_HOST_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID"):  # 在 Claude 会话里跑单测时，别把这个会话当成发送人（send.guard_claude 会拦）
    os.environ.pop(_k, None)
os.environ["ODO_LOCAL"] = "1"
os.environ["ODO_SYSTEMS_FILE"] = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "systems.json")  # 测试用的示例系统
os.environ["ODO_GROUPS_FILE"] = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "groups.json")
os.environ["ODO_CONFIG"] = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "odo.config.json")   # 不读本机的机器人设定
os.environ["ODO_SCOPES_L2"] = "1"  # 第二批权限当成已经开通，没开通时的样子在 test_scopes_l2 里另起进程看
os.environ["ODO_TODO_PREFETCH"] = "0"  # 在办提示不真去 digest 提的人单聊（codexreply.todo_chat_lines），要测它的自己开
os.environ["ODO_FRONTDESK_DELAY"] = "0"  # 前台不真等半分钟再招呼
os.environ["ODO_BUSY"] = "0"  # 「在忙」时段按日期随机，单测里关掉，要测的自己开
os.environ["ODO_CARD_GAP"] = "0"  # 确认卡点完不真等回调卡片贴上（choices.CALLBACK_GAP）
os.environ["ODO_REACT_DELAY"] = "0"  # 自动表情不真等 5–40 秒
os.environ["ODO_TYPING_CPS"] = "0"  # 单测里不真等打字时间（send.typing_wait），要测它的自己 patch
os.environ["ODO_DATA_DIR"] = tempfile.mkdtemp(prefix="odo-test-")
os.environ["ODO_OPENCODEX_USAGE"] = os.path.join(os.environ["ODO_DATA_DIR"], "proxy-usage.jsonl")  # 不读本机真的代理日志
atexit.register(shutil.rmtree, os.environ["ODO_DATA_DIR"], True)


# 单测一律不连外网：没打桩的飞书请求马上失败，不等超时，也不会拿本机的真凭证去调接口。本机地址照常。
import socket as _socket  # noqa: E402

for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):   # 走本机代理也会连出去
    os.environ.pop(_k, None)
    os.environ.pop(_k.lower(), None)
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "*"

_getaddrinfo = _socket.getaddrinfo


def _local_only(host, *a, **k):
    h = host.decode() if isinstance(host, bytes) else host
    if h in (None, "", "localhost", "127.0.0.1", "::1", "0.0.0.0"):
        return _getaddrinfo(host, *a, **k)
    raise _socket.gaierror(_socket.EAI_NONAME, f"单测里不连外网：{h}")


_socket.getaddrinfo = _local_only
