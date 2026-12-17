# Octop PostgreSQL 镜像（含 pgvector 扩展）
# 由 .cnb.yml 的 v* tag_push 在 CNB 构建并推送到制品库，
# 服务器上只需从 CNB 制品库拉取，无需访问 Docker Hub。
#
# 构建上下文：deploy/docker/postgres
#   docker build -f deploy/docker/postgres/Dockerfile deploy/docker/postgres
#
# 把 init-vector.sql 烤进镜像的 initdb.d 目录，数据卷首次初始化时
# 自动执行 CREATE EXTENSION vector；compose 里无需再挂载该 SQL 文件。

FROM pgvector/pgvector:pg16

COPY init-vector.sql /docker-entrypoint-initdb.d/01-vector.sql
