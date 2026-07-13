# Python runtime
FROM python:3.11-slim
WORKDIR /app

# Python deps（全部有预编译 wheel，无需 gcc；国内机用腾讯云 pypi 镜像）
COPY requirements.prod.txt ./
RUN pip install --no-cache-dir -i https://mirrors.cloud.tencent.com/pypi/simple \
    -r requirements.prod.txt

# App code
COPY scanner/ ./scanner/
COPY portfolio/ ./portfolio/
COPY cli/ ./cli/
COPY alerts/ ./alerts/
COPY main.py config.yaml ./

# Data directories
RUN mkdir -p logs results

CMD ["python", "main.py", "serve"]
