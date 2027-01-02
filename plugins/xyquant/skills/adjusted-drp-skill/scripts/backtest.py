import numpy as np
import pandas as pd



class AllocationBackTester:

    def __init__(self, prices, weights_monthly,
                 initial_nav=1.0, freq=250, cost=0.0, rf=0.02,
                 start_date=None, end_date=None):

        self.initial_nav = float(initial_nav)
        self.freq = int(freq)
        self.cost = float(cost)
        self.rf = float(rf)
        self.start_date = start_date
        self.end_date = end_date

        # ===== 1. 价格 =====
        self.prices = prices.copy()
        self.prices.index = pd.to_datetime(self.prices.index)
        self.prices = self.prices.sort_index()

        self.returns = self.prices.pct_change()

        # ===== 2. 月度权重 =====
        w_m = weights_monthly.copy()
        w_m.index = pd.to_datetime(w_m.index)
        w_m = w_m.sort_index()

        common_cols = self.prices.columns.intersection(w_m.columns)
        self.prices = self.prices[common_cols]
        self.returns = self.returns[common_cols]
        w_m = w_m[common_cols]

        # ===== 3. 回测区间 =====
        if start_date is None:
            start_date = self.returns.index[0]
        if end_date is None:
            end_date = self.returns.index[-1]

        mask = (self.returns.index >= start_date) & (self.returns.index <= end_date)
        self.returns = self.returns.loc[mask]

        # ===== 4. 确定调仓日 =====
        valid_reb_dates = w_m.index.intersection(self.returns.index)
        if len(valid_reb_dates) == 0:
            raise ValueError("权重日期与价格数据无交集。")

        self.rebalance_weights = w_m.loc[valid_reb_dates].copy().sort_index()

        # ===== 容器 =====
        self.nav = None
        self.port_ret = None
        self.turnover = None
        self.metrics_overall = None
        self.metrics_annual = None


    # =======================================================================
    def run_backtest(self):

        rets = self.returns.fillna(0.0)
        dates = rets.index
        n_assets = rets.shape[1]

        rebalance_map = {
            dt: self.rebalance_weights.loc[dt].values.astype(float)
            for dt in self.rebalance_weights.index
        }
        rebalance_dates = list(sorted(rebalance_map.keys()))

        # ===== 初始化 =====
        first_date = dates[0]
        candidate = [d for d in rebalance_dates if d <= first_date]
        init_w = rebalance_map[max(candidate)] if candidate else self.rebalance_weights.iloc[0].values.astype(float)

        last_value = init_w * self.initial_nav

        nav_list = []
        ret_list = []
        turnover_list = []
        lev_list = []

        nav_prev = last_value.sum()
        nav_list.append(nav_prev)
        ret_list.append(0.0)
        turnover_list.append(0.0)
        lev_list.append(1.0)


        # ====================================================================
        #                      日度循环
        # ====================================================================
        for t in range(1, len(dates)):
            dt = dates[t]
            r_t = rets.iloc[t].values.astype(float)

            # ★ 杠杆作用于日收益（下一周期）
            r_t_effective = r_t

            # ===== 自然漂移 =====
            now_value = last_value * (1 + r_t_effective)
            total_now = now_value.sum()
            now_weights = now_value / (total_now + 1e-16)

            total_prev = nav_prev
            new_value = now_value.copy()
            turnover = 0.0

            # ===== 今天是否调仓日 =====
            if dt in rebalance_dates:

                # ===== 原本的调仓逻辑 =====
                target_w = rebalance_map[dt]
                turn_vec = np.abs(target_w - now_weights)
                turnover = float(turn_vec.sum())

                total_after_cost = total_now * (1 - turnover * self.cost)
                new_value = target_w * total_after_cost

            # ===== 计算当日收益 =====
            nav_today = new_value.sum()
            port_ret_today = nav_today / total_prev - 1.0

            nav_list.append(nav_today)
            ret_list.append(port_ret_today)
            turnover_list.append(turnover)

            last_value = new_value
            nav_prev = nav_today

        self.nav = pd.Series(nav_list, index=dates, name="NAV")
        self.port_ret = pd.Series(ret_list, index=dates, name="ret")
        self.turnover = pd.Series(turnover_list, index=dates, name="turnover")

        self.metrics_overall = self._calc_metrics(self.port_ret)
        self.metrics_annual = self._calc_annual_metrics(self.port_ret)

        return self.nav

# =====================================================================
    # ======================   指标计算 & 画图   ===========================
    # =====================================================================
    def _calc_metrics(self, r, bench_ret = None,turnover=None, include_dd_dates=True):
        r = r.dropna()
        r = r.iloc[1:]  # 去掉第一天的 0 收益
        if len(r) == 0:
            return dict(ann_ret=np.nan, ann_vol=np.nan,
                        sharpe=np.nan, max_dd=np.nan, calmar=np.nan)

        total = (1 + r).prod() - 1
        span = ((r.index[-1] - r.index[0]).days + 1) / 365
        ann_ret = (1 + total) ** (1/span) - 1
        ann_vol = r.std(ddof=1) * np.sqrt(self.freq)
        sharpe = (ann_ret - self.rf) / ann_vol if ann_vol != 0 else np.nan


        cum = (1 + r).cumprod()
        peak = cum.cummax()
        dd = cum / peak - 1
        max_dd = dd.min()

        max_dd_end = dd.idxmin()
        max_dd_start = cum.loc[:max_dd_end].idxmax()
        calmar = ann_ret / abs(max_dd) if max_dd != 0 else np.nan
        # 月度胜率
        # ========================================================
        monthly_ret = r.groupby(
            r.index.to_period("M")
        ).apply(
            lambda x: (1 + x).prod() - 1
        )

        monthly_win_rate = (
            float((monthly_ret > 0).mean())
            if len(monthly_ret) > 0
            else np.nan
        )

        ann_excess_ret = None
        if bench_ret is not None:
            b = bench_ret.reindex(r.index).dropna()
            if len(b) > 0:
                b_total = (1 + b).prod() - 1
                b_span = ((b.index[-1] - b.index[0]).days + 1) / 365
                ann_bench = (1 + b_total) ** (1 / b_span) - 1
                ann_excess_ret = ann_ret - ann_bench
        total_turnover = np.nan
        ann_turnover = np.nan
        if turnover is not None:
            t = turnover.reindex(r.index).dropna()
            if len(t)>0:
                total_turnover = float(t.sum())
                ann_turnover = float(total_turnover / span) if span != 0 else np.nan
                

        res = dict(
            ann_ret=ann_ret,
            ann_vol=ann_vol,
            sharpe=sharpe,
            max_dd=max_dd,
            calmar=calmar,
            monthly_win_rate=monthly_win_rate,
            ann_excess_ret=ann_excess_ret,
            ann_turnover=ann_turnover,
        )

        if include_dd_dates:
            res["max_dd_start"] = max_dd_start
            res["max_dd_end"] = max_dd_end

        return res
    
    def _calc_annual_metrics(self, r,bench_ret=None, turnover=None):
        r = r.dropna()
        res = {}
        for year, grp in r.groupby(r.index.year):
            b = None
            if bench_ret is not None:
                b = bench_ret.reindex(grp.index)
            t = None
            if turnover is not None:
                t = turnover.reindex(grp.index)
            res[year] = self._calc_metrics(grp, bench_ret=b, turnover=t)
        return pd.DataFrame(res).T

    def summary(self, bench_ret=None):
        """返回整体指标 + 分年度指标"""
        overall = pd.Series(
            self._calc_metrics(
                self.port_ret,
                bench_ret=bench_ret,
                turnover=self.turnover,
                include_dd_dates=True,
            ),
            name="overall",
        )
        annual = self._calc_annual_metrics(self.port_ret, bench_ret=bench_ret, turnover=self.turnover)
        return overall, annual

    def plot_nav(self, title="NAV",bench_nav=None):
        if self.nav is None:
            raise RuntimeError("请先调用 run_backtest()")

        import matplotlib.pyplot as plt
        plt.figure(figsize=(11, 4))

        plt.plot(self.nav.index, self.nav.values, label="策略净值")

        if bench_nav is not None:
            plt.plot(bench_nav.index, bench_nav.values, label="基准净值")
            plt.plot(self.nav.index, self.nav.values/bench_nav.values, label="相对超额")

        plt.title(title)
        plt.xlabel("Date")
        plt.ylabel("Net Asset Value")
        plt.grid(True)
        plt.legend()
        plt.show()
