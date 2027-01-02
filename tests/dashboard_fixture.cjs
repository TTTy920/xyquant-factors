const assert = require("node:assert/strict");
const { readDashboard } = require("../plugins/xyquant/skills/xyquant-market-dashboard/scripts/xyquant.cjs");

async function example(report, stale) {
  let attempt = 0;
  const result = await readDashboard(async (name, args) => {
    if (name === "query_market_observation") return { datasets: [] };
    assert.equal(name, "query_strategy_research");
    const search = args.search ?? (args.strategy_id === "s_1" ? "成长价值" : "大小盘");
    const first = search === "成长价值";
    const title = search + "轮动策略";
    const id = first ? "s_1" : "s_2";
    if (first && args.search) {
      assert.equal(args.version, undefined);
      attempt++;
    } else {
      assert.equal(args.version, String(attempt));
    }
    if (args.search) {
      return { structuredContent: { version: String(attempt), strategies: [
        { id, title, has_signals: true, has_holdings: true }
      ] } };
    }
    assert.deepEqual(args.sections, ["signals", "holdings"]);
    return {
      title, strategy_id: id, version: !first && attempt <= stale ? "changed" : String(attempt),
      signals: { columns: ["日期", "时点", first ? "合成信号（1成长，-1价值）" : "合成信号（1小盘，-1大盘）", "动量"],
        rows: [["2020-02-28", "月末", -1, attempt], ["2020-01-31", "月末", 1, null]] },
      holdings: { columns: first ? ["日期", "成长", "价值"] : ["日期", "大盘", "小盘"],
        rows: [["2020-02-28", 0.25, 0.75]] }
    };
  }, report);
  assert.equal(attempt, 2);
  assert.equal(result.missing.includes("style"), stale === 2);
  assert.equal(result.style.length, stale === 2 ? 0 : 2);
  return result;
}

(async () => {
  const report = process.argv[2];
  const good = await example(report, 1);
  const bad = await example(report, 2);
  process.stdout.write(JSON.stringify([good, bad]));
})().catch(e => { console.error(e); process.exitCode = 1; });
