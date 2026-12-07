"""实时数据流 WebSocket 端点：/api/v1/ws/live。

鉴权说明：浏览器 WebSocket 无法携带 Authorization 头，JWT 通过 ?token= 传入；
握手后先校验 token、权限，失败以自定义 close code（4401/4403）关闭，前端据此提示。
"""

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from app.core.exceptions import AppException, ErrorCode
from app.core.security import TOKEN_TYPE_ACCESS, decode_token
from app.core.simulator import connection_manager
from app.db.session import AsyncSessionLocal
from app.services.auth import AuthService

router = APIRouter()

# 页面菜单权限码：与 init_db 种子的「实时数据流」菜单一致
LIVE_PERM = "sys:live:list"


@router.websocket("/ws/live")
async def live_stream(websocket: WebSocket, token: str = Query(default="")) -> None:
    """实时数据流：校验 JWT 与菜单权限后注册连接，随后由模拟器循环广播事件。"""
    # 校验失败：先接受连接才能发 close 帧，用自定义码关闭，前端据此提示
    try:
        payload = decode_token(token)
        if payload.get("type") != TOKEN_TYPE_ACCESS:
            raise AppException(ErrorCode.UNAUTHORIZED, "认证凭证无效")
        async with AsyncSessionLocal() as db:
            # resolve_access_user 会校验 token_version 与 jti 撤销，与 HTTP 链路口径一致
            user = await AuthService(db).resolve_access_user(payload)
            codes = await AuthService(db).get_permission_codes(user.id, user.tenant_id)
        if "*" not in codes and LIVE_PERM not in codes:
            raise AppException(ErrorCode.FORBIDDEN, f"缺少权限: {LIVE_PERM}")
    except AppException as exc:
        # 4401 未认证 / 4403 无权限：自定义码供前端区分提示
        close_code = 4401 if exc.code == ErrorCode.UNAUTHORIZED else 4403
        await websocket.accept()
        await websocket.close(code=close_code)
        return

    # 注册连接：内部完成 accept、首帧（模拟器状态 + 近期事件回放）与发送协程启动
    await connection_manager.connect(websocket)
    try:
        # 持续读客户端消息（客户端只收不发），对端断开时退出并清理
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        await connection_manager.disconnect(websocket)
