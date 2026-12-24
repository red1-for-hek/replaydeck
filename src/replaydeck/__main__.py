"""Makes ``python -m replaydeck`` work."""

import sys

from replaydeck.cli import main

if __name__ == "__main__":
    sys.exit(main())
