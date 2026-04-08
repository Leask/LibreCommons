import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
API_ROOT = ROOT / 'services' / 'api'

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if str(API_ROOT) not in sys.path:
    root_index = sys.path.index(str(ROOT))
    sys.path.insert(root_index + 1, str(API_ROOT))
