"""Run the plugin's shared futures calculations locally."""
from pathlib import Path
import sys
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[3]/'shared/futures'))
from run import main
if __name__ == '__main__':
    raise SystemExit(main())
