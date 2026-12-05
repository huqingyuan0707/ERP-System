"""Gunicorn N-06：在 worker 导入应用之前准备独立的指标目录。"""

import os
import shutil
from tempfile import mkdtemp

preload_app = False


def on_starting(server):
    # 每个 master 单独创建目录，重启不继承旧计数。HUP 重载继续使用同一目录。
    # 不使用带 atexit 清理器的 TemporaryDirectory：它会被 fork 出来的 worker 继承。
    server.prometheus_dir = mkdtemp(prefix="erp-prometheus-")
    os.environ["PROMETHEUS_MULTIPROC_DIR"] = server.prometheus_dir


def child_exit(server, worker):
    from prometheus_client.multiprocess import mark_process_dead

    # 活跃 gauge 移除退出 worker 的值；计数器和直方图保留累计值。
    mark_process_dead(worker.pid, path=server.prometheus_dir)


def on_exit(server):
    if directory := getattr(server, "prometheus_dir", None):
        shutil.rmtree(directory)
