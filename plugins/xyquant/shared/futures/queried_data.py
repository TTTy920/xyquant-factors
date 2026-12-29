"""Adapt complete MCP table queries to the original local futures readers."""
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile

import pandas as pd

PLUGIN = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(PLUGIN/'shared'), str(PLUGIN), str(Path(__file__).parent/'_service')]
from inline_data import Reader, NeedData, data_path, file_lock
from member_offline import PublicError, resolve_symbol

TITLES = {'equity': '股指期货会员持仓策略', 'commodity': '商品期货会员持仓策略', 'bond': '国债期货高频时间策略'}


def prepare(reader, action, params):
    reader.require_catalog()
    files = {}
    publication = None

    def get(dataset, *, full=True, **selectors):
        nonlocal publication
        value = (reader.history if full else reader.query)(dataset=dataset, **selectors)
        if publication is not None and publication != value['publication']:
            raise ValueError('发布批次口径不一致')
        publication = value['publication']
        return value

    def add_table(name, value, sheet=None):
        frame = pd.DataFrame(value['rows'], columns=value['columns'])
        if sheet:
            frame[frame.columns[0]] = pd.to_datetime(frame.iloc[:, 0])
        elif 'source_index_name' in value:
            frame = frame.rename(columns={frame.columns[0]: value['source_index_name'] or ''})
        files[name] = (frame, sheet)

    def strategy(kind, strategy):
        title = TITLES.get(strategy, TITLES['bond']+'因子')
        folder, suffix, sheet = {'nav': ('strategies', '净值', '净值'),
            'signals': ('strategies', '信号', '每日信号'),
            'attribution': ('attribution', '收益归因', '收益归因')}[kind]
        value = get('strategy_'+kind, strategy=strategy)
        add_table(folder+'/'+title+suffix+'.xlsx', value, sheet)

    def universe():
        value = get('universe', full=False)
        files['universe.json'] = {**value['universe'], 'products': value['rows']}
        return value['rows']

    def product_symbol(products):
        try:
            symbol = resolve_symbol(params['symbol'], products, reader.catalog.get('member_symbols'))
        except PublicError as error:
            raise ValueError(str(error)) from error
        if not (symbol.isascii() and symbol.isalpha() and symbol.isupper() and len(symbol) <= 3):
            raise ValueError('品种代码无效')
        return symbol

    def diagnosis_history(symbol):
        # Count published sessions, including days without an indicator, exactly as in the calculation.
        windows = params.get('windows') or [60, 120, 250]
        if len(windows) > 8 or any(not isinstance(w, int) or not 3 <= w <= 750 for w in windows):
            raise ValueError('分位窗口范围3至750交易日，至多8个')
        target = {'date': pd.Timestamp(params['date']).date().isoformat()} if params.get('date') else {}
        last = get('crowding', full=False, symbol=symbol, **target)
        if not last['rows']:
            raise ValueError('所选日期的拥挤度没有发布' if target else '指标历史为空')
        end = date.fromisoformat(last['rows'][-1][last['date_column']])
        sessions, parts = [], []
        while len(sessions) < max(windows):
            start = end - timedelta(days=365)
            bounds = {'start': start.isoformat(), 'end': end.isoformat()}
            calendar = get('calendar', full=False, **bounds)
            sessions[:0] = [row['date'] for row in calendar['rows']]
            parts.append(get('crowding', full=False, symbol=symbol, **bounds))
            earliest = calendar['available_range']['start']
            if not earliest or bounds['start'] <= earliest:
                break
            end = start - timedelta(days=1)
        files['calendar.json'] = sessions
        return {**last, 'rows': [row for part in reversed(parts) for row in part['rows']]}

    if action == 'universe':
        universe()
    elif action in ('crowding', 'heatmap', 'member_pair', 'diagnose'):
        weekly = action == 'diagnose' or 'universe' in reader.catalog.get('datasets', [])
        symbol = product_symbol(universe() if weekly else None)
        folder = 'members/'+symbol+'/'
        kinds = ['crowding', 'member_positions'] if action == 'diagnose' else [
            'crowding' if action == 'crowding' else 'member_positions']
        for kind in kinds:
            value = diagnosis_history(symbol) if action == 'diagnose' and kind == 'crowding' else get(kind, symbol=symbol)
            files[folder+'meta.json'] = {'symbol': symbol, **value['published_scope']}
            add_table(folder+('crowding1.csv' if kind == 'crowding' else 'net.csv'), value)
        if action == 'crowding':
            files['calendar.json'] = [r['date'] for r in get('calendar')['rows']]
    elif action == 'signals':
        selected = params.get('strategy', 'all')
        for code in TITLES if selected == 'all' else [selected]:
            strategy('signals', code)
    elif action == 'compare':
        for code in TITLES:
            strategy('nav', code)
    elif action == 'attribution':
        code = params.get('strategy', 'commodity')
        strategy('nav', code)
        key = 'bond_factors' if params.get('dimension') == 'factor' and code == 'bond' else code
        # The original calculation reconciles every published day before selecting the requested interval.
        strategy('attribution', key)
    elif action == 'basis_history':
        symbol = params.get('symbol', 'IF')
        add_table('strategies/'+symbol+'剔除分红基差数据.xlsx', get('basis_history', symbol=symbol), symbol)
    elif action in ('board', 'pairs', 'roll_hedge'):
        history_filter = {}
        if action == 'roll_hedge' and params.get('symbol', 'all').strip().upper() not in ('ALL', '全部', '股指', '四个股指'):
            code = product_symbol(universe())
            if code not in ('IH', 'IF', 'IC', 'IM'):
                raise ValueError('仅支持 IH、IF、IC、IM 或对应中文名')
            history_filter['symbol'] = code
        value = get('market_board', full=False, **({'date': params['date']} if params.get('date') else {}))
        if not value['rows']:
            raise ValueError('所选真实合约快照未发布')
        dates = {r['date'] for r in value['rows']}
        if len(dates) != 1:
            raise ValueError('一次计算只支持一个真实合约快照日')
        selected = next(iter(dates))
        context = dict(value['boards'][selected])
        order = context.pop('contract_order')
        contracts = [{k: v for k, v in r.items() if k != 'date'} for r in value['rows']]
        if {r['contract'] for r in contracts} != set(order) or len(contracts) != len(order):
            raise ValueError('真实合约快照不完整')
        contracts.sort(key=lambda row: order.index(row['contract']))
        files['market/'+selected+'/board.json'] = {**context, 'contracts': contracts}
        if action == 'roll_hedge':
            add_table('market/adjusted_history.csv', get('adjusted_history', **history_filter))
        # Calendar spreads use adjusted rates. The original reader accepts the board's published volatility.
        if action != 'roll_hedge' or context.get('vol_window') != 60 or not all('lagged_spot_daily_vol' in r for r in contracts):
            for symbol in ('IH', 'IF', 'IC', 'IM'):
                name = 'market/'+symbol+'_spot.csv'
                if name in publication['available_files']:
                    add_table(name, get('spot_prices', symbol=symbol))
    else:
        raise ValueError('不支持的期货动作')

    parent = data_path(reader.project, ('inputs', 'futures'), create=True)
    current = data_path(reader.project, ('inputs', 'futures', 'queried'))
    previous = data_path(reader.project, ('inputs', 'futures', '.queried-previous'))
    with tempfile.TemporaryDirectory(prefix='.inline-', dir=parent) as temporary:
        root = Path(temporary)/'ready'
        root.mkdir()
        hashes = {}
        for name, item in files.items():
            path = root/name
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(item, tuple):
                frame, sheet = item
                if sheet:
                    frame.to_excel(path, index=False, sheet_name=sheet, engine='openpyxl')
                else:
                    frame.to_csv(path, index=False, encoding='utf-8-sig')
            else:
                path.write_text(json.dumps(item, ensure_ascii=False, allow_nan=False), encoding='utf-8')
            hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest = {k: v for k, v in publication.items() if k != 'available_files'}
        manifest['files'] = hashes
        (root/'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')
        if previous.exists():
            shutil.rmtree(previous)
        if current.exists():
            current.rename(previous)
        try:
            root.rename(current)
        except BaseException:
            if previous.exists():
                previous.rename(current)
            raise
        if previous.exists():
            shutil.rmtree(previous)
    return {'data_root': str(current), 'data_version': reader.version}
