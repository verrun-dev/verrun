"""Give synthetic repositories their own Git settings, independent of the user's ignore file."""
import os
from unittest.mock import patch


def isolated_git(home):
    home.mkdir()
    return patch.dict(os.environ, {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    })
