"""派生函数（本体函数的确定性实现，§5 Metric/derived 的 MVP 形态）。

两个函数都是纯函数：同输入同输出、不用随机、不读时钟，公式与权重写在
注释里，factors/breakdown 把每一项贡献拆给前端展示“为什么是这个分”。
将来函数定义进元模型注册表后，这里就是 function_ref 的内置实现。
"""


def _clamp(value, lo, hi):
    return max(lo, min(hi, value))


def delay_risk_score(po, supplier, inventory, receipts):
    """延期风险分 0-100（越高越危险），四项加权、满分 100：

      延期天数  40 分：min(delay_days, 14) / 14 * 40（14 天封顶）
      供应商等级 20 分：A=20 / B=12 / C=5 / 未知=10（A 级战略供应商延期影响面最大）
      库存缺口  25 分：max(0, 1 - 可用/安全库存) * 25，取各仓库最差水位；
                        无库存记录按中性 12.5 分（数据缺失不等于安全）
      未到货比例 15 分：(1 - 已到货/订购量) * 15（到齐则此项为 0）

    单调性：延期越久、等级越高、库存越低、到货越少，分数越高（封顶项除外）。
    返回 {"score": float, "factors": {每项得分与输入}}。
    """
    delay_days = max(0, po.get("delay_days") or 0)
    delay_points = min(delay_days, 14) / 14 * 40

    tier = (supplier or {}).get("tier")
    tier_points = {"A": 20, "B": 12, "C": 5}.get(tier, 10)

    inventory = inventory or []
    if inventory:
        # 最差水位决定缺口：任一仓库可用/安全比最低者
        worst_ratio = min(
            (inv.get("available_qty") or 0) / inv["safety_stock"]
            if inv.get("safety_stock") else 1.0
            for inv in inventory)
        shortage_points = _clamp(1 - worst_ratio, 0, 1) * 25
    else:
        worst_ratio = None
        shortage_points = 12.5

    qty = po.get("qty") or 0
    received = sum(r.get("received_qty") or 0 for r in (receipts or []))
    coverage = _clamp(received / qty, 0, 1) if qty else 1.0
    uncovered_points = (1 - coverage) * 15

    score = _clamp(delay_points + tier_points + shortage_points + uncovered_points,
                   0, 100)
    return {
        "score": round(score, 1),
        "factors": {
            "delay_days": {"value": delay_days, "points": round(delay_points, 1),
                           "max_points": 40},
            "supplier_tier": {"value": tier, "points": tier_points, "max_points": 20},
            "inventory_shortage": {
                "worst_available_ratio": (round(worst_ratio, 3)
                                          if worst_ratio is not None else None),
                "points": round(shortage_points, 1), "max_points": 25},
            "receipt_coverage": {"received_qty": received, "qty": qty,
                                 "coverage": round(coverage, 3),
                                 "points": round(uncovered_points, 1),
                                 "max_points": 15},
        },
    }


def kit_rate(po, inventory, receipts):
    """齐套率 0-1：现有可用库存 + 本单已到货，能覆盖订购量的比例。

      kit_rate = min(1, (Σ available_qty + Σ received_qty) / qty)

    口径说明（演示约定）：已到货量与可用库存相加视为“手里能凑齐的量”；
    真实接入时应按物料清单（BOM）逐件取 min，MVP 样例是单物料订单，
    先用总量口径。qty<=0 时视为无需齐套，返回 1.0。
    返回 {"rate": float, "breakdown": {订购/可用/已到/已覆盖/缺口}}。
    """
    qty = po.get("qty") or 0
    available = sum(inv.get("available_qty") or 0 for inv in (inventory or []))
    received = sum(r.get("received_qty") or 0 for r in (receipts or []))
    covered = available + received
    rate = 1.0 if qty <= 0 else _clamp(covered / qty, 0, 1)
    return {
        "rate": round(rate, 3),
        "breakdown": {
            "qty": qty,
            "available_qty": available,
            "received_qty": received,
            "covered_qty": min(covered, qty) if qty > 0 else covered,
            "shortage_qty": max(0, qty - covered),
        },
    }
