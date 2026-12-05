"""N-06 请求指标中间件：记录方法、路由模板、状态码与延迟。

使用纯 ASGI 中间件而不是 BaseHTTPMiddleware，避免基类在处理流式响应时
额外创建任务带来的开销，保证「监控不影响业务性能」。
"""

from __future__ import annotations

import time

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.metrics import begin_request, end_request, record_request, route_template


class MetricsMiddleware:
    """统计每个 HTTP 请求的指标并写入全局注册表。"""

    def __init__(self, app: ASGIApp) -> None:
        # 保存被包裹的应用
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """拦截一次 ASGI 调用，统计后透传。"""
        if scope["type"] != "http" or scope.get("path") == "/metrics":
            # WebSocket、lifespan 等非 HTTP 场景不做统计
            await self.app(scope, receive, send)
            return
        # 记录开始时间，用于计算本次请求耗时
        start = time.perf_counter()
        # 状态码默认值：中途抛异常时按 500 记录
        status_code = 500
        # 在途请求数加一
        begin_request()

        async def send_wrapper(message: Message) -> None:
            """包装 send，截获响应开始消息里的状态码。"""
            nonlocal status_code
            if message["type"] == "http.response.start":
                # 记录真实状态码
                status_code = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            # 无论成功还是异常都要归还在途计数
            end_request()
            # 计算耗时（秒）
            duration = time.perf_counter() - start
            # 路由模板：成功匹配时形如 /api/v1/purchase/orders/{id}
            path = route_template(scope)
            record_request(scope.get("method", "GET"), path, status_code, duration)
