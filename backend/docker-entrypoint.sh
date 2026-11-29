#!/bin/sh
set -e

# 启动时把结构迁移推进到 head；应用 lifespan 的 init_db() 只负责空库种子与
# 后续权限补齐。迁移失败时容器直接退出，避免带着旧结构提供服务。
alembic upgrade head

exec "$@"
