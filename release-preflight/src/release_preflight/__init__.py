"""Run the fail-closed release preflight script shipped with this package."""

import os
import sys
from importlib.resources import files


def main() -> None:
    """Replace this process with bash running release-preflight.sh.

    The script sees the caller's working directory, environment and arguments
    unchanged, and its exit status is the command's exit status.
    """
    script = os.fspath(files(__package__).joinpath("release-preflight.sh"))
    os.execvp("bash", ["bash", script, *sys.argv[1:]])
