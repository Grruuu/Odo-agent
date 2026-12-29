# 双机模式的服务镜像：把仓库的 odo/、agents/ 拷到和 compose.yml 同一目录再 build。
FROM python:3.12-slim
ARG PIP_INDEX=https://mirrors.aliyun.com/pypi/simple
RUN pip install --no-cache-dir -i "$PIP_INDEX" "lark-oapi==1.8.0" "requests>=2.31" "cryptography>=42"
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
