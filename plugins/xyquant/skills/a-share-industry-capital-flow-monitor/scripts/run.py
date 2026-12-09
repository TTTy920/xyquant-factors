"""Run the original local workflow while holding the shared input-cache lock."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

from inputs import PARTS, data_path, file_lock, verify

MODES = ('observe_sw_industry_capital', 'get_sector_capital_panel', 'get_financing_review',
         'query_sw_industry_financing', 'query_stock_sample_financing')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=MODES)
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--parameters', default='{}', help='Original input parameters as JSON')
    parser.add_argument('--parameters-file', type=Path)
    parser.add_argument('--data-dir', type=Path, help='Explicit offline source directory; never copies inputs')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    try:
        node = shutil.which('node')
        if not node:
            raise ValueError('需要 Node.js 22.12 或更新版本。')
        major, minor, *_ = map(int, subprocess.check_output([node, '-p', 'process.versions.node'], text=True).strip().split('.'))
        if (major, minor) < (22, 12):
            raise ValueError('需要 Node.js 22.12 或更新版本。')
        parameters = json.loads(args.parameters_file.read_text(encoding='utf-8') if args.parameters_file else args.parameters)
        if not isinstance(parameters, dict):
            raise ValueError('参数必须是 JSON 对象。')
        folder = args.data_dir.resolve(strict=True) if args.data_dir else data_path(args.project, PARTS)
        output = args.output or data_path(args.project, ('results', 'industry-capital-flow'), create=True)
        config = dict(mode=args.mode, parameters=parameters, dataDir=str(folder), outputDir=str(output.resolve()))
        def execute():
            return subprocess.run([node, str(Path(__file__).with_suffix('.mjs'))], input=json.dumps(config).encode(), check=False).returncode
        if args.data_dir:
            return execute()
        with file_lock(folder / '.lock'):
            verify(folder, json.loads((folder / 'manifest.json').read_text(encoding='utf-8')))
            return execute()
    except Exception as error:
        print(json.dumps(dict(status='error', message=str(error)), ensure_ascii=True), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
