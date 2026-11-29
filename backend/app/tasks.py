"""Celery 应用入口：供 docker-compose 的 worker / beat 使用。

当前异步导出仍由应用内任务表与后台线程执行；Celery 仅承载运维心跳和
周期性轻量任务，broker/result backend 均为 REDIS_URL。导入本模块不触发
配置校验或数据库连接，便于 worker/beat 在依赖未就绪时启动。
"""

from __future__ import annotations

import os

from celery import Celery

REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")

celery_app = Celery("erp", broker=REDIS_URL, backend=REDIS_URL)
celery_app.conf.update(
    task_ignore_result=True,
    timezone="Asia/Shanghai",
    enable_utc=False,
    beat_schedule={
        "erp-heartbeat": {
            "task": "erp.heartbeat",
            "schedule": 300.0,
            "options": {"expires": 60},
        }
    },
)


@celery_app.task(name="erp.heartbeat")
def heartbeat() -> str:
    """每 5 分钟一次的心跳任务，用于确认 worker/beat 链路可用。"""
    return "ok"
