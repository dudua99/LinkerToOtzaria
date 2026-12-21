import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import engine_cache_isolation  # noqa: E402,F401  (installs itself)
