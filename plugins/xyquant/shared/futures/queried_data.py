"""Adapt complete MCP table queries to the original local futures readers."""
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
from member_offline import symbol_code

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

    if action in ('crowding', 'heatmap', 'member_pair'):
        symbol = symbol_code(params['symbol'])
        kind = 'crowding' if action == 'crowding' else 'member_positions'
        value = get(kind, symbol=symbol)
        files['members/'+symbol+'/meta.json'] = {'symbol': symbol, **value['published_scope']}
        add_table('members/'+symbol+('/crowding1.csv' if kind == 'crowding' else '/net.csv'), value)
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
    elif action in ('board', 'pairs'):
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
