"""Run pytest on a Home Assistant newer than the test library supports.

pytest-homeassistant-custom-component pins one Home Assistant release, and may
lag behind the current one for months. This closes the gaps between both, so
the tests can run on the release that users are installing today.
"""

import sys

# First of all: since 2026.12, Home Assistant must be imported before httpx
import homeassistant.components.logger as ha_logger
from homeassistant.components.logger import helpers as ha_logger_helpers
import pytest

# Moved in 2026.12, and still imported by the test library from the old place
if not hasattr(ha_logger, "_clear_logger_overwrites"):
    ha_logger._clear_logger_overwrites = ha_logger_helpers._clear_logger_overwrites

sys.exit(pytest.main(sys.argv[1:]))
