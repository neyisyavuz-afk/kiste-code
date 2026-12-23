import os
import sys

# ``python -m kiste_code`` puts the current folder first on the module path: a project's argparse.py or yaml.py would
# run as part of kcode. The package itself is imported already.
if sys.path and sys.path[0] in ('', os.getcwd()):
    del sys.path[0]

from .cli import main  # noqa: E402

raise SystemExit(main())
