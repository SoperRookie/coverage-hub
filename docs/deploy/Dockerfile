# 在仓库根目录构建。使用项目随附的 web/dist，前端变更后请先运行 npm --prefix web run build。
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/home/covhub
WORKDIR /opt/coverage-hub
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates git openssh-client openjdk-17-jre-headless \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 covhub \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin covhub \
    && install -d -m 0700 -o covhub -g covhub /var/lib/coverage-hub
COPY pyproject.toml README.md covhub.py ./
COPY covhub/ ./covhub/
RUN python -m pip install --no-cache-dir . && python -m pip check
COPY lib/jacocoagent.jar lib/jacococli.jar lib/covhub-agent.jar ./lib/
COPY web/dist/ ./web/dist/
RUN test -s web/dist/index.html && test -d web/dist/assets
USER 10001:10001
EXPOSE 8900 6400
ENTRYPOINT ["python", "covhub.py", "-c", "/var/lib/coverage-hub/covhub.yaml"]
CMD ["serve", "--with-watch"]
