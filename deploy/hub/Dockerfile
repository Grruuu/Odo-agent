# 双机模式的服务镜像：把仓库的 odo/、agents/ 拷到和 compose.yml 同一目录再 build。
FROM python:3.12-slim
ARG PIP_INDEX=https://mirrors.aliyun.com/pypi/simple
# resvg_py：邮件签名里的 SVG 图标转成 PNG（mailsign.py）
RUN pip install --no-cache-dir -i "$PIP_INDEX" "lark-oapi==1.8.0" "requests>=2.31" "cryptography>=42" "resvg_py==0.5.0"
# lark-cli：表格的通用口子用（larkrun.py）。固定版本、核对校验和（官方 npm 包 @larksuite/cli 里的 checksums.txt）；
# 换版本先重核 larkrun.py 的命令名单和 HIGH
ARG LARK_CLI_VERSION=1.0.100
ARG LARK_CLI_MIRROR=https://registry.npmmirror.com/-/binary/lark-cli
RUN python -c "import hashlib,io,platform,sys,tarfile,urllib.request as u; v,m=sys.argv[1:]; arch,sha={'x86_64':('amd64','cd7363f731c9e5dd2becd909837922cffea8aad229d581a84eb13c6aa0ce6808'),'aarch64':('arm64','166e95ffaec34f82123f50316480250329884c09e71a6f92313047e2c5c3fa5d')}[platform.machine()]; b=u.urlopen(f'{m}/v{v}/lark-cli-{v}-linux-{arch}.tar.gz',timeout=120).read(); assert hashlib.sha256(b).hexdigest()==sha,'校验和不对'; tarfile.open(fileobj=io.BytesIO(b)).extract('lark-cli','/usr/local/bin',filter='data')" "$LARK_CLI_VERSION" "$LARK_CLI_MIRROR" && chmod 755 /usr/local/bin/lark-cli && lark-cli --version
COPY odo /app/odo
COPY agents /app/agents
# 先编译好：容器里的账号写不了 /app，没有这步每条命令都把源码重新编译一遍，白等半秒
RUN python -m compileall -q /app/odo
WORKDIR /app
ENV PYTHONUNBUFFERED=1 ODO_DATA_DIR=/data
# 和宿主的普通用户同号，./data 直接能读写
USER 1000:1000
EXPOSE 8765
# 长连接、Typing、写表 / 授权任务都在这里；Mac 上配了 ODO_HUB_URL，命令行转过来
CMD ["python", "-m", "odo", "serve", "--port", "8765"]
