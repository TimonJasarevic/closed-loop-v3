FROM python:3.11.14-slim

WORKDIR /app

# kubectl, to follow the FNS observer's files (kubectl exec ... tail -F)
RUN apt-get update && apt-get install -y curl ca-certificates && \
    curl -fsSLo /usr/local/bin/kubectl "https://dl.k8s.io/release/v1.30.4/bin/linux/amd64/kubectl" && \
    chmod +x /usr/local/bin/kubectl && rm -rf /var/lib/apt/lists/*

# Copy and install dependencies from root pyproject.toml
COPY pyproject.toml constraints.txt /app/
RUN pip install --no-cache-dir --timeout 120 -c /app/constraints.txt -e /app && pip install --no-cache-dir --timeout 120 "kubernetes>=29"

# Copy and install shared library
COPY libs/common /app/libs/common
RUN pip install --no-cache-dir --timeout 120 -c /app/constraints.txt -e /app/libs/common

# Copy service code
COPY services/sampler /app/services/sampler

# Create non-root user for security
RUN useradd -m -u 1000 opendt && chown -R opendt:opendt /app

USER opendt

# Set working directory to service for proper module resolution
WORKDIR /app/services/sampler

CMD ["python", "-m", "sampler.main"]
