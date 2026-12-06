"""E2E-4 权限与数据闭环端到端验收测试（需求条目拆分 E2E-4）。

用四个业务角色验证「菜单可见性 + 按钮权限 + 数据范围」三层控制：
  1. 采购员：只看到采购菜单、无财务菜单；本人数据范围只能看自己的采购单，
     查他人单据详情 403；直接调财务接口 403；
  2. 销售员：只看到销售菜单；采购订单接口 403（看不到采购成本）；
     客户列表可见（信用额度可查）；
  3. 财务：应收/应付/收付款权限齐备，但修改采购订单 403（不能改业务单据）；
  4. 仓库员：库存查询/调拨/盘点/入库确认权限齐备，但审核采购订单 403。

角色与用户通过 ORM 直建（与 P-02/P-03 测试同口径），结束时物理清理。
"""

import uuid
from datetime import date

from tests.test_purchase_order import (
    API,
    PASSWORD,
    _auth,
    _cleanup,
    _client,
    _create_dept,
    _create_role_user,
    _login_token,
    _pick_seed,
    _run,
)

# 采购员按钮权限：查看/新增/修改/提交订单 + 基础资料（无审核、无财务）
BUYER_PERMS = [
    "pur:order:list",
    "pur:order:add",
    "pur:order:edit",
    "pur:order:submit",
    "base:goods:list",
    "base:supplier:list",
]
# 销售员：销售订单链路 + 客户资料（无采购、无财务）
SALES_PERMS = [
    "sal:order:list",
    "sal:order:add",
    "sal:order:submit",
    "base:customer:list",
]
# 财务：应收/应付/收付款/报表（无采购、销售单据编辑权）
FINANCE_PERMS = [
    "fin:payable:list",
    "fin:payment:list",
    "fin:payment:add",
    "fin:payment:writeoff",
    "fin:receipt:list",
    "fin:receivable:list",
    "rpt:finance:list",
]
# 仓库员：库存查询/调拨/盘点 + 入库/出库确认（无订单审核权）
KEEPER_PERMS = [
    "inv:stock:list",
    "inv:flow:list",
    "inv:transfer:list",
    "inv:check:list",
    "pur:inbound:list",
    "pur:inbound:add",
    "pur:inbound:confirm",
    "sal:outbound:list",
    "sal:outbound:confirm",
]


async def _me_permissions(client, headers: dict[str, str]) -> tuple[set[str], set[str]]:
    """取 /auth/me 的权限码集合与菜单 routePath 集合（含一级目录）。"""
    resp = await client.get(f"{API}/auth/me", headers=headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    paths = set()

    def _walk(nodes: list[dict]) -> None:
        """递归收集菜单树所有 routePath，目录与页面都算。"""
        for node in nodes:
            if node.get("routePath"):
                paths.add(str(node["routePath"]))
            _walk(node.get("children") or [])

    _walk(data["menus"])
    return set(data["permissions"]), paths


async def _create_order_draft(
    client, headers: dict[str, str], supplier_id: int, goods_id: int, unit_id: int
) -> int:
    """以当前身份建一张 1 行采购订单草稿，返回订单 ID。"""
    resp = await client.post(
        f"{API}/purchase/orders",
        headers=headers,
        json={
            "supplierId": supplier_id,
            "orderDate": date.today().isoformat(),
            "items": [{"goodsId": goods_id, "unitId": unit_id, "qty": "1", "price": "10"}],
        },
    )
    assert resp.status_code == 200, resp.text
    return int(resp.json()["data"]["id"])


async def _e2e_permission_scenario() -> None:
    """E2E-4 主流程：四角色菜单/按钮/数据范围三层校验。"""
    suffix = uuid.uuid4().hex[:8]
    dept_id = await _create_dept(f"E2E-4采购部{suffix}")
    goods_a, _goods_b, unit_id, supplier_id = await _pick_seed()
    order_ids: list[int] = []
    user_ids: list[int] = []
    role_ids: list[int] = []
    try:
        # 两个采购员同部门、本人数据范围，用于互查越权断言
        buyer_role, buyer_user = await _create_role_user(
            f"e2e_buyer{suffix}", dept_id, BUYER_PERMS, data_scope=1
        )
        buyer2_role, buyer2_user = await _create_role_user(
            f"e2e_buyer2{suffix}", dept_id, BUYER_PERMS, data_scope=1
        )
        sales_role, sales_user = await _create_role_user(
            f"e2e_sales{suffix}", dept_id, SALES_PERMS, data_scope=3
        )
        fin_role, fin_user = await _create_role_user(
            f"e2e_finance{suffix}", dept_id, FINANCE_PERMS, data_scope=3
        )
        keeper_role, keeper_user = await _create_role_user(
            f"e2e_keeper{suffix}", dept_id, KEEPER_PERMS, data_scope=3
        )
        role_ids += [buyer_role, buyer2_role, sales_role, fin_role, keeper_role]
        user_ids += [buyer_user, buyer2_user, sales_user, fin_user, keeper_user]

        async with _client() as client:
            buyer_h = _auth(await _login_token(client, f"e2e_buyer{suffix}", PASSWORD))
            buyer2_h = _auth(await _login_token(client, f"e2e_buyer2{suffix}", PASSWORD))
            sales_h = _auth(await _login_token(client, f"e2e_sales{suffix}", PASSWORD))
            fin_h = _auth(await _login_token(client, f"e2e_finance{suffix}", PASSWORD))
            keeper_h = _auth(await _login_token(client, f"e2e_keeper{suffix}", PASSWORD))

            # ========== 1. 采购员：菜单只见采购、无财务；能建单不能审核 ==========
            perms, paths = await _me_permissions(client, buyer_h)
            assert "pur:order:list" in perms
            assert not any(p.startswith("fin:") for p in perms), "采购员不应有财务权限"
            # /auth/me 只返回叶子菜单，目录节点无 routePath，按页面路径断言
            assert "/purchase/order" in paths, "应有采购订单菜单"
            assert not any(p.startswith("/finance") for p in paths), "采购员不应看到财务菜单"
            order_id = await _create_order_draft(client, buyer_h, supplier_id, goods_a, unit_id)
            order_ids.append(order_id)
            resp = await client.post(
                f"{API}/purchase/orders/{order_id}/audit",
                headers=buyer_h,
                json={"result": "approved"},
            )
            assert resp.status_code == 403, "无 pur:order:audit 不应能审核"

            # 本人数据范围：列表只见自己、查他人详情 403
            resp = await client.get(
                f"{API}/purchase/orders", params={"pageSize": 50}, headers=buyer2_h
            )
            assert resp.status_code == 200, resp.text
            listed_ids = {int(i["id"]) for i in resp.json()["data"]["items"]}
            assert order_id not in listed_ids, "本人范围不应看到他人单据"
            resp = await client.get(f"{API}/purchase/orders/{order_id}", headers=buyer2_h)
            assert resp.status_code == 403, "查他人单据详情应 403"

            # 采购员 Token 直接调财务接口 → 403
            resp = await client.get(f"{API}/finance/payables", headers=buyer_h)
            assert resp.status_code == 403, resp.text

            # ========== 2. 销售员：采购接口 403，客户列表可见 ==========
            perms, paths = await _me_permissions(client, sales_h)
            assert "/sales/order" in paths and not any(
                p.startswith("/purchase") for p in paths
            ), "销售员不应有采购菜单"
            resp = await client.get(f"{API}/purchase/orders", headers=sales_h)
            assert resp.status_code == 403, "销售员看不到采购成本"
            resp = await client.get(f"{API}/base/customers", headers=sales_h)
            assert resp.status_code == 200, "销售员可查客户（信用额度可见）"

            # ========== 3. 财务：有核销权但不能改采购单据 ==========
            perms, paths = await _me_permissions(client, fin_h)
            assert "fin:payment:writeoff" in perms and "pur:order:edit" not in perms
            assert "/finance/payment" in paths, "财务应有付款单菜单"
            resp = await client.put(
                f"{API}/purchase/orders/{order_id}",
                headers=fin_h,
                json={"remark": "财务改单"},
            )
            assert resp.status_code == 403, "财务不能修改采购单据"

            # ========== 4. 仓库员：库存/入库确认可见，订单审核 403 ==========
            perms, paths = await _me_permissions(client, keeper_h)
            assert "pur:inbound:confirm" in perms and "pur:order:audit" not in perms
            assert "/inventory/stock" in paths, "仓库员应有实时库存菜单"
            resp = await client.get(
                f"{API}/inventory/stocks", params={"pageSize": 1}, headers=keeper_h
            )
            assert resp.status_code == 200, "仓库员可查库存"
            resp = await client.post(
                f"{API}/purchase/orders/{order_id}/audit",
                headers=keeper_h,
                json={"result": "approved"},
            )
            assert resp.status_code == 403, "仓库员不能审核订单"
    finally:
        await _cleanup(order_ids, [], [dept_id], [supplier_id], user_ids, role_ids)


def test_e2e_permission_flow() -> None:
    """E2E-4：四角色菜单 / 按钮 / 数据范围三层权限闭环。"""
    _run(_e2e_permission_scenario())
