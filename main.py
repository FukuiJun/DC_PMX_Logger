"""PyInstaller の入口（ソースからは `python main.py` または `python -m psu_charger`）。"""

import sys

from psu_charger.gui.app import main

if __name__ == "__main__":
    sys.exit(main())
