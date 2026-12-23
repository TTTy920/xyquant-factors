"""Offline daily ledger using the screen-v2 ranking kernel."""
from math import isfinite
from zoneinfo import ZoneInfo
from datetime import date, datetime

from screen_engine import calculate, codes, require, validate
from screen_io import iso_date

VERSION = "screen-backtest-v2.0"
SHANGHAI = ZoneInfo("Asia/Shanghai")
BIWEEKLY_ANCHOR = date(1970, 1, 5)


def schedule(calendar, start, end, frequency, lag, every):
    require(calendar == sorted(set(calendar)), "交易日历顺序或唯一性错误")
    require(calendar and calendar[0] <= start <= end < calendar[-1],
            "日历必须覆盖请求全期及结束日之后至少一个交易日")
    require(type(lag) is int and lag >= 1, "收盘后信号成交延迟至少一个交易日")
    require(frequency in {"daily", "weekly", "biweekly", "monthly", "quarterly", "every_n"},
            "调仓频率无效")
    require(frequency != "every_n" or type(every) is int and every >= 1, "N 必须为正整数")

    def bucket(day):
        if frequency == "weekly":
            return day.isocalendar()[:2]
        if frequency == "biweekly":
            return (day - BIWEEKLY_ANCHOR).days // 14
        if frequency == "monthly":
            return day.year, day.month
        return day.year, (day.month - 1) // 3

    days = [d for d in calendar if start <= d <= end]
    require(days, "范围内无交易日")
    base = calendar.index(days[0])
    signals = {}
    for offset, day in enumerate(days):
        i = base + offset
        if frequency == "daily" or (
            (offset + 1) % every == 0 if frequency == "every_n" else bucket(day) != bucket(calendar[i+1])
        ):
            signals[day] = calendar[i+lag] if i+lag < len(calendar) else None
    return days, signals


def price(row, key, day, code):
    value = row.get(key)
    require(value is not None and isfinite(value) and value > 0, f"{day} {code} 缺有效 {key} 价格")
    return float(value)


def rebalance(holdings, cash, target, rows, previous_closes, day, signal, execution, buy_fee, sell_fee, trades):
    active = sorted(set(holdings) | set(target))
    marks = {}
    for code in active:
        row = rows.get(code, {})
        require(type(row.get("buy")) is bool and type(row.get("sell")) is bool, f"{day} {code} 缺双向交易状态")
        if row.get("buy") or row.get("sell"):
            marks[code] = price(row, execution, day, code)
        else:
            valuation = row if execution == "close" else previous_closes.get(code, {})
            marks[code] = price(valuation, "close", day, code) if code in holdings else 0
    values = {code: qty * marks[code] for code, qty in holdings.items()}
    equity = cash + sum(values.values())

    def orders(net_equity):
        weight = net_equity / target.slots
        orders = {}
        for code in active:
            delta = (weight if code in target else 0) - values.get(code, 0)
            side = "buy" if delta > 0 else "sell"
            if abs(delta) > 1e-10 and rows.get(code, {}).get(side):
                orders[code] = delta
        return orders

    # Solve for equal target dollars after costs. Blocked sells can leave too little
    # cash for the resulting buy orders, in which case the buy side scales pro rata.
    low, high = 0.0, equity
    for _ in range(52):
        net = (low + high) / 2
        cost = sum(abs(v) * (buy_fee if v > 0 else sell_fee) for v in orders(net).values())
        if net + cost > equity:
            high = net
        else:
            low = net
    proposed = orders(low)
    cash_after_sales = cash - sum(v * (1 - sell_fee) for v in proposed.values() if v < 0)
    buy_need = sum(v * (1 + buy_fee) for v in proposed.values() if v > 0)
    scale = min(1.0, max(0.0, cash_after_sales) / buy_need) if buy_need else 1.0
    for code, raw in sorted(proposed.items(), key=lambda item: (item[1] > 0, item[0])):
        value = raw * scale if raw > 0 else raw
        if abs(value) <= 1e-10:
            continue
        fee = abs(value) * (buy_fee if value > 0 else sell_fee)
        quantity = value / marks[code]
        qty_after = holdings.get(code, 0) + quantity
        if abs(qty_after * marks[code]) <= 1e-10:
            holdings.pop(code, None)
        else:
            holdings[code] = qty_after
        cash -= value + fee
        trades.append(dict(date=day, signal_date=signal, code=code, side="buy" if value > 0 else "sell",
                           quantity=quantity, price=marks[code], amount=abs(value), fee=fee))
    require(cash >= -1e-8 * max(equity, 1), "资金对账失败")
    blocked = []
    for code in active:
        delta = (low / target.slots if code in target else 0) - values.get(code, 0)
        side = "buy" if delta > 0 else "sell"
        if abs(delta) > 1e-10 and not rows[code][side]:
            blocked.append(dict(code=code, side=side, requested_amount=abs(delta),
                                reason=rows[code].get(side + "_reason") or "该方向当日不可成交"))
    return max(cash, 0.0), blocked, scale


class Target(set):
    def __init__(self, selected, slots):
        super().__init__(selected)
        self.slots = slots


def run(rule, config, calendar, market, factors, universe, benchmark=None, industries=None):
    start, end = (iso_date(config[k]) for k in ("start", "end"))
    require(end <= datetime.now(SHANGHAI).date(), "结束日不能晚于今天")
    execution = config.get("price", "close")
    require(execution in {"close", "open", "vwap"}, "成交价格仅支持 close、open、vwap")
    capital = float(config.get("capital", 1_000_000))
    buy_fee, sell_fee = (float(config.get(k, 0)) / 10000 for k in ("buy_bps", "sell_bps"))
    require(isfinite(capital) and capital > 0 and 0 <= buy_fee < 1 and 0 <= sell_fee < 1, "初始资金或费率无效")
    ties = config.get("ties", "cash")
    require(ties in {"cash", "code"}, "同分规则无效")
    rule = dict(rule, date=str(start))
    _, names = validate(rule)
    days, signals = schedule(calendar, start, end, config.get("frequency", "weekly"),
                             config.get("delay", 1), config.get("every_n", 1))
    benchmark_status = "not_requested"
    benchmark_missing = []
    if config.get("benchmark"):
        benchmark = benchmark or {}
        benchmark_missing = [d for d in days if benchmark.get(d) is None
                             or not isfinite(benchmark[d]) or benchmark[d] <= 0]
        benchmark_status = "unavailable" if benchmark_missing else "complete"
    if benchmark_status != "complete":
        benchmark = None
    holdings, orders, audit = {}, {}, {}
    daily, positions, trades = [], [], []
    cash, previous, peak = capital, capital, capital
    previous_closes = {}
    for day in days:
        require(day in market, f"{day} 缺市场交易日")
        rows = market[day]
        trade_start = len(trades)
        for code in sorted(set(holdings) & set(rows)):
            settlement = rows[code].get("settlement")
            require(not rows[code].get("delisted") or settlement is not None, f"{day} {code} 已退市但缺结算记录")
            if settlement is not None:
                require(isfinite(settlement) and settlement >= 0 and
                        not rows[code]["buy"] and not rows[code]["sell"], f"{day} {code} 退市结算与交易状态冲突")
                qty = holdings.pop(code)
                value = qty * settlement
                cash += value
                trades.append(dict(date=day, signal_date=None, code=code, side="settlement",
                                   quantity=-qty, price=settlement, amount=value, fee=0))
        if day in orders:
            signal, target = orders.pop(day)
            cash, blocked, scale = rebalance(
                holdings, cash, target, rows, previous_closes, day, signal, execution, buy_fee, sell_fee, trades
            )
            audit[signal].update(blocked=[r["code"] for r in blocked], blocked_orders=blocked, buy_scale=scale)
        equity = cash
        mark_rows = []
        for code, qty in sorted(holdings.items()):
            close = price(rows.get(code, {}), "close", day, code)
            value = qty * close
            equity += value
            mark_rows.append(dict(date=day, code=code, quantity=qty, close=close, value=value))
        require(isfinite(equity) and equity >= 0, f"{day} 权益为负或非有限")
        positions.extend(dict(row, weight=row["value"]/equity) for row in mark_rows)
        peak = max(peak, equity)
        executed = trades[trade_start:]
        nav = equity / capital
        reference = benchmark[day] / benchmark[days[0]] if benchmark else None
        daily.append(dict(date=day, cash=cash, cash_weight=cash/equity if equity else None, equity=equity, nav=nav,
                          daily_return=equity/previous-1 if previous else None, drawdown=equity/peak-1,
                          turnover=(sum(t["amount"] for t in executed if t["side"] != "settlement")/previous
                                    if previous else None),
                          fees=sum(t["fee"] for t in executed), benchmark=reference,
                          relative_nav=nav/reference if reference else None))
        previous = equity
        previous_closes = rows
        if day in signals:
            fill = signals[day]
            if fill is None or fill > end:
                audit[day] = dict(date=day, execution=fill, status="outside_window")
                continue
            require(day in universe and universe[day], f"{day} 无历史有效的股票池")
            require(day in factors and set(factors[day]) == set(names), f"{day} 缺同日已可得因子")
            pool = codes(universe[day])
            if rule["pool"]["type"] == "custom":
                permitted = set(codes(rule["pool"]["codes"]))
                pool = sorted(permitted.intersection(pool))
                require(pool, f"{day} 自选池无历史在市股票")
            labels = (industries or {}).get(day, {})
            if rule.get("industry") in {"snapshot", "mcp-sw1", "mcp-zx1"}:
                require(day in (industries or {}), f"{day} 缺历史有效的行业快照")
            result = calculate(dict(rule, date=str(day)), factors[day], pool, labels)
            require(result["common"] >= result["minimum"], f"{day} 共同有效样本不足")
            selected = [r["code"] for r in result["candidates"]]
            if ties == "code":
                selected += [r["code"] for r in result["boundary"][:result["remaining_slots"]]]
            audit[day] = dict(date=day, execution=fill, status=result["status"], selected=selected, screen=result)
            orders[fill] = (day, Target(selected, rule["top"]))
    return dict(daily=daily, positions=positions, trades=trades, signals=list(audit.values()),
                benchmark_status=benchmark_status, benchmark_missing=benchmark_missing)
