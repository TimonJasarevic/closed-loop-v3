import sys
from pathlib import Path

# services/decision, for `import decision`
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
