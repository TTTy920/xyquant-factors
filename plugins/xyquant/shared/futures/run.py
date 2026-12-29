"""Run original futures actions against the current authorized local publication."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

sys.dont_write_bytecode = True
from queried_data import Reader, NeedData, data_path, file_lock, prepare

ACTIONS = ('universe', 'diagnose', 'roll_hedge', 'crowding', 'heatmap', 'member_pair', 'signals', 'compare', 'basis_history', 'board', 'pairs', 'attribution')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=ACTIONS)
    parser.add_argument('--project', required=True, type=Path)
    parser.add_argument('--params', default='{}', help='Research parameters as a JSON object; contains no download credentials')
    args = parser.parse_args()
    if not args.project.is_absolute() or not args.project.is_dir():parser.error('existing absolute project required')
    try:
        params = json.loads(args.params)
        if not isinstance(params, dict):raise ValueError('参数须为JSON对象')
        runtime = data_path(args.project, ('results', 'futures'), create=True)
        reader = Reader(args.project, 'query_futures_data')
        with file_lock(reader.lock, deadline=time.time()+30):
            data = prepare(reader, args.action, params)
            env = dict(os.environ, FUTURES_PUBLISHED_ROOT=data['data_root'], XYQUANT_FUTURES_RUNTIME=str(runtime),
                       PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1')
            process = subprocess.run([sys.executable, '-B', str(Path(__file__).parent/'_service/engine.py'), args.action],
                                     input=json.dumps(params, ensure_ascii=False), capture_output=True, encoding='utf-8',
                                     env=env, timeout=1200)
            if process.returncode:
                raise ValueError('本地运行环境或依赖异常，请检查 Python 和 shared/futures/requirements.txt')
            result = json.loads(process.stdout)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get('ok') else 2
    except NeedData as error:
        print(json.dumps(error.payload, ensure_ascii=False))
        return 3
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        print(json.dumps({'ok': False, 'error': str(error)}, ensure_ascii=False))
        return 2


if __name__ == '__main__':raise SystemExit(main())
