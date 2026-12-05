"""N-04 关键接口压测：统计 P95 延迟与错误率，对照验收阈值给出结论。

验收阈值（N-04）：
  - 普通页面/接口 P95 < 2 秒
  - 报表接口 P95 < 5 秒
  - 错误率 < 0.1%

用法（需先启动后端，建议配合 scripts/perf_seed.py 造数）：

    python scripts/perf_load.py --concurrency 50 --requests 500
    python scripts/perf_load.py --base-url http://127.0.0.1:8000 --concurrency 50

脚本不写任何业务数据，只做只读请求；登录用的账号密码来自环境变量
PERF_USERNAME / PERF_PASSWORD（默认 admin/admin123）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

API = "/api/v1"
P95_NORMAL_MS = 2000.0
P95_REPORT_MS = 5000.0
MAX_ERROR_RATE = 0.001


@dataclass
class Case:
    """一个压测用例：名称、路径、是否报表类（决定阈值）。"""

    name: str
    path: str
    params: dict[str, Any] = field(default_factory=dict)
    is_report: bool = False

    @property
    def threshold_ms(self) -> float:
        return P95_REPORT_MS if self.is_report else P95_NORMAL_MS


CASES: list[Case] = [
    Case("库存列表-默认", "/inventory/stocks", {"page": 1, "pageSize": 20}),
    Case("库存列表-翻页", "/inventory/stocks", {"page": 50, "pageSize": 20}),
    Case("库存流水-默认", "/inventory/flows", {"page": 1, "pageSize": 20}),
    Case("库存流水-翻页", "/inventory/flows", {"page": 200, "pageSize": 20}),
    Case("销售订单-默认", "/sales/orders", {"page": 1, "pageSize": 20}),
    Case("销售订单-翻页", "/sales/orders", {"page": 100, "pageSize": 20}),
    Case("采购订单-默认", "/purchase/orders", {"page": 1, "pageSize": 20}),
    Case("应收列表", "/finance/receivables", {"page": 1, "pageSize": 20}),
    Case("应付列表", "/finance/payables", {"page": 1, "pageSize": 20}),
    Case("经营看板", "/dashboard/overview", {}, is_report=True),
    Case("库存报表", "/reports/inventory", {"page": 1, "pageSize": 50}, is_report=True),
    Case("销售报表", "/reports/sales", {"page": 1, "pageSize": 50}, is_report=True),
    Case("财务报表", "/reports/finance", {"page": 1, "pageSize": 50}, is_report=True),
]


@dataclass
class Result:
    case: Case
    latencies_ms: list[float] = field(default_factory=list)
    errors: int = 0
    total: int = 0

    @property
    def p95(self) -> float:
        if not self.latencies_ms:
            return 0.0
        ordered = sorted(self.latencies_ms)
        # 向上取整的 P95 位置，避免样本少时低估
        index = min(len(ordered) - 1, max(0, int(len(ordered) * 0.95)))
        return ordered[index]

    @property
    def error_rate(self) -> float:
        return self.errors / self.total if self.total else 0.0

    @property
    def passed(self) -> bool:
        return (
            self.total > 0
            and self.p95 < self.case.threshold_ms
            and self.error_rate < MAX_ERROR_RATE
        )


async def _login(client: httpx.AsyncClient, username: str, password: str) -> str:
    response = await client.post(
        f"{API}/auth/login", json={"username": username, "password": password}
    )
    response.raise_for_status()
    body = response.json()
    token = body.get("data", {}).get("accessToken")
    if not token:
        raise RuntimeError(f"登录响应缺少 accessToken：{body}")
    return str(token)


async def _run_case(
    client: httpx.AsyncClient, case: Case, concurrency: int, requests: int
) -> Result:
    result = Result(case=case)
    semaphore = asyncio.Semaphore(concurrency)

    async def _one() -> None:
        async with semaphore:
            started = time.perf_counter()
            try:
                response = await client.get(f"{API}{case.path}", params=case.params)
                elapsed = (time.perf_counter() - started) * 1000
                result.total += 1
                if response.status_code >= 400:
                    result.errors += 1
                    if result.errors <= 3:
                        print(
                            f"    [{case.name}] HTTP {response.status_code}: {response.text[:160]}",
                            flush=True,
                        )
                else:
                    result.latencies_ms.append(elapsed)
            except httpx.HTTPError as exc:
                result.total += 1
                result.errors += 1
                if result.errors <= 3:
                    print(f"    [{case.name}] 请求异常：{exc}", flush=True)

    await asyncio.gather(*(_one() for _ in range(requests)))
    return result


def _print_report(results: list[Result], concurrency: int) -> bool:
    print(f"\n{'=' * 94}")
    print(f"N-04 压测结果（并发 {concurrency}）")
    print(f"{'=' * 94}")
    header = (
        f"{'用例':<20}{'样本':>7}{'错误':>7}{'错误率':>10}"
        f"{'P95(ms)':>11}{'阈值(ms)':>11}{'结论':>8}"
    )
    print(header)
    print("-" * 94)
    all_passed = True
    for item in results:
        verdict = "通过" if item.passed else "未达标"
        all_passed = all_passed and item.passed
        print(
            f"{item.case.name:<20}{item.total:>7}{item.errors:>7}"
            f"{item.error_rate * 100:>9.2f}%{item.p95:>11.1f}"
            f"{item.case.threshold_ms:>11.0f}{verdict:>8}"
        )
    print("-" * 94)
    total_samples = sum(item.total for item in results)
    total_errors = sum(item.errors for item in results)
    if total_samples:
        print(
            f"合计：{total_samples} 次请求，错误 {total_errors} 次，"
            f"整体错误率 {total_errors / total_samples * 100:.2f}%"
        )
    print(f"整体结论：{'全部达标' if all_passed else '存在未达标项'}")
    return all_passed


async def main() -> int:
    parser = argparse.ArgumentParser(description="N-04 关键接口压测")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="后端地址")
    parser.add_argument("--concurrency", type=int, default=50, help="并发数（验收要求 50）")
    parser.add_argument("--requests", type=int, default=200, help="每个用例的请求数")
    parser.add_argument("--timeout", type=float, default=30.0, help="单请求超时秒数")
    parser.add_argument("--json", dest="json_path", help="把结果写入 JSON 文件")
    args = parser.parse_args()

    username = os.getenv("PERF_USERNAME", "admin")
    password = os.getenv("PERF_PASSWORD", "admin123")

    limits = httpx.Limits(
        max_connections=args.concurrency * 2, max_keepalive_connections=args.concurrency
    )
    async with httpx.AsyncClient(
        base_url=args.base_url, timeout=args.timeout, limits=limits
    ) as client:
        try:
            token = await _login(client, username, password)
        except Exception as exc:  # noqa: BLE001
            print(f"登录失败：{exc}", file=sys.stderr)
            return 2

        headers = {"Authorization": f"Bearer {token}"}
        client.headers.update(headers)

        results: list[Result] = []
        for case in CASES:
            print(f"压测 {case.name} …", flush=True)
            results.append(await _run_case(client, case, args.concurrency, args.requests))

    all_passed = _print_report(results, args.concurrency)

    if args.json_path:
        payload = [
            {
                "case": item.case.name,
                "path": item.case.path,
                "params": item.case.params,
                "isReport": item.case.is_report,
                "samples": item.total,
                "errors": item.errors,
                "errorRate": item.error_rate,
                "p95Ms": item.p95,
                "meanMs": statistics.fmean(item.latencies_ms) if item.latencies_ms else 0.0,
                "thresholdMs": item.case.threshold_ms,
                "passed": item.passed,
            }
            for item in results
        ]
        with open(args.json_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        print(f"结果已写入 {args.json_path}")

    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
