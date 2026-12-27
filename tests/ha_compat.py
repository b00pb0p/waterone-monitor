"""Loaded before the other pytest plugins (see pytest.ini).

pytest-homeassistant-custom-component 0.13.375 was made for Home Assistant 2026.10. This
lets it run on 2026.12. Remove it once a release for 2026.12 or later is used.
"""

# Importing Home Assistant first lets it replace httpx before another plugin imports it.
from homeassistant.components import logger
from homeassistant.components.logger import helpers

# Moved to a submodule since the plugin was released.
logger._clear_logger_overwrites = helpers._clear_logger_overwrites
