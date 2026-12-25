# Copyright (C) 2016-2027 Sergree
# GPLv3, see LICENSE for more details.

"""Self-hosted web app and local API for Matchering."""

import importlib.metadata

__version__ = importlib.metadata.version("matchering-web")
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
