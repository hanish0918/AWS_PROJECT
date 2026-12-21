FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir -c constraints.txt -r requirements.txt \
    && useradd --create-home --uid 1000 worker
COPY shared/ shared/
COPY services/ services/
COPY tools/ tools/
COPY schemas/ schemas/
COPY tests/ tests/
COPY infra/patterns/ infra/patterns/
USER 1000
