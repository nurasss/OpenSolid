"""Entry point of the bundled server: started with `python -I`, so it adds its own folder itself."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.desktop import main  # noqa: E402

sys.exit(main())
