# Python runtime
FROM python:3.11-slim
WORKDIR /app

# System deps
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc g++ && \
    rm -rf /var/lib/apt/lists/*

# Python deps (split for better caching)
COPY requirements.prod.txt ./
RUN pip install --no-cache-dir -r requirements.prod.txt

# App code
COPY scanner/ ./scanner/
COPY portfolio/ ./portfolio/
COPY cli/ ./cli/
COPY alerts/ ./alerts/
COPY main.py config.yaml ./

# Data directories
RUN mkdir -p logs results

CMD ["python", "main.py", "serve"]
