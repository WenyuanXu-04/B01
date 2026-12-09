FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app/program/solution
COPY requirements.txt .
RUN python3 -m pip install --no-cache-dir -r requirements.txt
COPY src ./src
COPY scripts/p0_task1.py scripts/p1_assertions.py scripts/p1_retrieval.py scripts/p2_assertions.py scripts/p5_candidates.py scripts/p5_graphs.py scripts/p5_retrieval.py scripts/p7_retrieval.py scripts/p7_scoring.py ./scripts/
COPY run.sh ./run.sh
RUN chmod 0755 ./run.sh

ENTRYPOINT ["/app/program/solution/run.sh"]
