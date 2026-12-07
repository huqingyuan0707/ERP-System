"""业务模拟器基础设施：运行状态与 WebSocket 连接管理（实时数据流功能）。

分层说明：
- 本文件只放「状态」与「连接管理」这类基础设施，不含任何业务操作；
- 业务操作（下单、入库、出库、调拨）在 app/services/simulator.py；
- WebSocket 端点在 app/api/v1/endpoints/live.py。
"""

import asyncio
from collections import deque
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

from fastapi import WebSocket

# 单客户端事件队列上限：慢客户端积压超过该值直接断开，避免阻塞事件循环
_CLIENT_QUEUE_SIZE = 200
# 近期事件环形缓冲条数：新连接首帧回放，刷新页面即可看到最近动态
_RECENT_EVENTS = 50
# 心跳间隔（秒）：服务端定期发心跳帧，客户端超过两倍间隔收不到帧即重连
HEARTBEAT_SECONDS = 30
# 控制帧类型：只服务当前连接（维持连接、刷新页面指标卡），不进回放缓冲
CONTROL_EVENT_TYPES = frozenset({"heartbeat", "sim.tick"})


def make_event(event_type: str, data: dict[str, Any]) -> dict[str, Any]:
    """统一事件信封：type + at（ISO 时间）+ data，前后端按此结构约定解析。"""
    return {
        "type": event_type,
        "at": datetime.now(UTC).isoformat(),
        "data": data,
    }


class SimulatorState:
    """模拟器运行状态（进程内单例；单 uvicorn worker 下有效，多 worker 需换 Redis 广播）。"""

    def __init__(self) -> None:
        self.running = False  # 循环是否在跑，前端状态灯据此展示
        self.started_at: datetime | None = None  # 启动时间，用于展示已运行时长
        self.interval_seconds = 5  # 每轮间隔（秒），配置项 SIMULATOR_INTERVAL_SECONDS 覆盖
        self.ticks = 0  # 累计轮次，用于展示模拟器活跃度
        self.last_tick_at: datetime | None = None  # 最近一轮完成时间，客户端可判断是否卡死
        self.last_error: str | None = None  # 最近一次异常摘要，便于排查


# 模块级单例：lifespan 启动循环、WS 端点读状态、Service 循环写状态
simulator_state = SimulatorState()


class ConnectionManager:
    """WebSocket 连接管理：注册、广播、心跳、近期事件回放。"""

    def __init__(self) -> None:
        # 每个连接配一个独立发送队列：慢客户端只堵自己的队列，不阻塞其他客户端
        self._clients: dict[WebSocket, asyncio.Queue[dict[str, Any]]] = {}
        # 每个连接的发送协程句柄：断开时据此取消，避免协程悬在 queue.get() 上泄漏
        self._senders: dict[WebSocket, asyncio.Task[None]] = {}
        # 近期事件环形缓冲：新连接首帧回放，避免页面打开时一片空白
        self._recent: deque[dict[str, Any]] = deque(maxlen=_RECENT_EVENTS)

    @property
    def connection_count(self) -> int:
        """当前连接数，用于状态展示与测试断言。"""
        return len(self._clients)

    def build_connected_frame(self) -> dict[str, Any]:
        """构造握手首帧：模拟器状态 + 近期事件回放，客户端一次拿到完整上下文。"""
        return make_event(
            "connected",
            {
                "simRunning": simulator_state.running,
                "intervalSeconds": simulator_state.interval_seconds,
                "ticks": simulator_state.ticks,
                "lastTickAt": (
                    simulator_state.last_tick_at.isoformat()
                    if simulator_state.last_tick_at
                    else None
                ),
                "recentEvents": list(self._recent),
            },
        )

    async def connect(self, websocket: WebSocket) -> None:
        """接受连接 → 登记队列 → 发首帧 → 启动发送协程。

        顺序保证：先登记再发首帧，首帧发送期间（await 点）到达的广播会进队列，
        由随后启动的发送协程排在首帧之后发出，客户端不会漏事件也不会乱序。
        """
        await websocket.accept()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=_CLIENT_QUEUE_SIZE)
        self._clients[websocket] = queue
        await websocket.send_json(self.build_connected_frame())
        # 登记协程句柄：disconnect 时据此取消，否则断开后协程仍悬在 queue.get() 上
        self._senders[websocket] = asyncio.create_task(self._sender(websocket, queue))

    async def disconnect(self, websocket: WebSocket) -> None:
        """断开清理：移除队列并取消发送协程；重复调用安全。"""
        self._clients.pop(websocket, None)
        task = self._senders.pop(websocket, None)
        # 发送协程自身退出时也会走到这里：不能取消自己，否则 finally 里再抛取消异常
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    def broadcast(self, event: dict[str, Any]) -> None:
        """广播事件：业务帧入近期缓冲回放，再投递到各客户端队列（不 await，不阻塞调用方）。"""
        # 控制帧（心跳/轮次）不进回放缓冲：它们没有业务文案，刷新页面后会在事件流里显示成英文垃圾行
        if event.get("type") not in CONTROL_EVENT_TYPES:
            self._recent.append(event)
        for websocket, queue in list(self._clients.items()):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                # 队列满说明客户端长期不消费：直接断开，由客户端退避重连
                self._clients.pop(websocket, None)
                sender = self._senders.pop(websocket, None)
                if sender is not None:
                    sender.cancel()  # 一并取消发送协程，避免悬空任务泄漏
                asyncio.create_task(self._safe_close(websocket))

    async def _sender(self, websocket: WebSocket, queue: asyncio.Queue[dict[str, Any]]) -> None:
        """单连接发送协程：从队列取事件发往客户端，异常或关闭时清理登记。"""
        try:
            while True:
                event = await queue.get()
                await websocket.send_json(event)
        except Exception:  # noqa: BLE001 - 连接断开/发送失败都走统一清理
            pass
        finally:
            await self.disconnect(websocket)

    @staticmethod
    async def _safe_close(websocket: WebSocket) -> None:
        """尽力关闭连接，避免关闭异常影响事件循环。"""
        # 连接可能已由对端先行关闭，close 抛错也不影响主流程
        with suppress(Exception):
            await websocket.close()

    async def heartbeat_loop(self) -> None:
        """心跳循环：定期广播心跳帧，维持连接并让前端状态灯感知存活。"""
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            self.broadcast(make_event("heartbeat", {"ts": datetime.now(UTC).isoformat()}))


# 模块级单例：WS 端点注册连接、模拟器循环广播事件、lifespan 管理心跳任务
connection_manager = ConnectionManager()
