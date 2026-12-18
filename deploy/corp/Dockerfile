# =============================================================================
# Octop 企业版镜像：在官方镜像上叠一层 corp-mcp-oauth 服务端扩展
#
# 在仓库根目录构建（离线可用，扩展源码直接从本仓库复制）：
#   docker build -f deploy/corp/Dockerfile -t octop-corp:latest .
#
# 换基础镜像版本 / 国内镜像源：
#   docker build -f deploy/corp/Dockerfile \
#     --build-arg OCTOP_BASE_IMAGE=ghcr.nju.edu.cn/tencentcloud/octop:latest \
#     -t octop-corp:latest .
# =============================================================================

ARG OCTOP_BASE_IMAGE=ghcr.io/tencentcloud/octop:latest
FROM ${OCTOP_BASE_IMAGE}

ARG PIP_INDEX_URL=

COPY plugins/corp-mcp-oauth-ext /opt/octop-ext/corp-mcp-oauth-ext

RUN if [ -n "$PIP_INDEX_URL" ]; then export UV_INDEX_URL="$PIP_INDEX_URL"; fi \
    && uv pip install --python /app/.venv/bin/python --no-deps /opt/octop-ext/corp-mcp-oauth-ext \
    && /app/.venv/bin/python -c "from octop.infra.extensions import load_extensions as l; n=[e.name for e in l()]; print('extensions:', n); assert 'corp_mcp_oauth' in n"
