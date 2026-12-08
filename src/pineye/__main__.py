"""支持 `python -m pineye` 方式运行。"""

import sys

from pineye.cli import main

if __name__ == "__main__":
    sys.exit(main())
