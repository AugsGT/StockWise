"""Settings for migrations and tests: the same application, connected as the owner role.

Never run the application itself with these settings.
"""

from config.env import require
from config.settings import *  # noqa: F403
from config.settings import DATABASES as RUNTIME_DATABASES

# A new dictionary, so the runtime settings are not changed.
DATABASES = {
    "default": {
        **RUNTIME_DATABASES["default"],
        "USER": require("DB_OWNER_USER"),
        "PASSWORD": require("DB_OWNER_PASSWORD"),
    }
}
