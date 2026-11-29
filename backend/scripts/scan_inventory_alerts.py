"""库存呆滞预警扫描脚本（I-05）。

使用方式：
  1. 直接运行：python scripts/scan_inventory_alerts.py
  2. 配置到每日定时任务（cron / Celery beat / APScheduler 等）

口径：
  - 呆滞天数读取 sys_config.inventory.alert.stale_days，默认 90 天；
  - 最近出库日优先取 inv_stock.last_out_date，历史数据回退 inv_stock_flow；
  - 无出库记录时按首次入库日期起算；
  - 同一仓库+商品+类型未处理预警去重，条件消失自动关闭。
"""

import asyncio
import sys
from pathlib import Path

# 添加项目根目录到 Python 路径
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from app.db.session import AsyncSessionLocal  # noqa: E402
from app.services.inventory_alert import InventoryAlertService  # noqa: E402


async def scan_all() -> None:
    """扫描所有租户的呆滞库存并生成/关闭预警。"""
    async with AsyncSessionLocal() as db:
        # 系统任务按租户逐个扫描：先从库存表取活跃租户
        from sqlalchemy import select

        from app.models.inventory import InvStock

        tenant_ids = list(
            (await db.execute(select(InvStock.tenant_id).distinct().order_by(InvStock.tenant_id)))
            .scalars()
            .all()
        )
        if not tenant_ids:
            print("没有库存数据，跳过呆滞扫描")
            return

        for tenant_id in tenant_ids:
            service = InventoryAlertService(db, int(tenant_id))
            result = await service.scan_stale(operator_id=None, commit=True)
            print(
                f"租户 {tenant_id}: 扫描 {result.scanned} 行，"
                f"新建 {result.created}，更新 {result.updated}，关闭 {result.closed}，"
                f"阈值 {result.days} 天"
            )


if __name__ == "__main__":
    asyncio.run(scan_all())
