"""``python -m quantx`` is the ``quantx`` command.

The scheduler uses this form: it knows which interpreter QuantX is installed in
and nothing about where a ``quantx`` launcher might have been put on the path.
"""

import sys

from quantx.cli import main

sys.exit(main())
