FROM python:3.11.14-slim

WORKDIR /app

# Copy and install dependencies from root pyproject.toml
COPY pyproject.toml constraints.txt /app/
RUN pip install --no-cache-dir --timeout 120 -c /app/constraints.txt -e /app

# Copy and install shared library
COPY libs/common /app/libs/common
RUN pip install --no-cache-dir --timeout 120 -c /app/constraints.txt -e /app/libs/common

# Copy service code
COPY services/recorder /app/services/recorder

# Create non-root user for security
RUN useradd -m -u 1000 opendt && chown -R opendt:opendt /app

USER opendt

# Set working directory to service for proper module resolution
WORKDIR /app/services/recorder

CMD ["python", "-m", "recorder.main"]
