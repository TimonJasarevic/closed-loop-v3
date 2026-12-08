import sys
from pathlib import Path

# services/recorder, for `import recorder`
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
