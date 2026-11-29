#!/usr/bin/env python3

import os

import uvicorn

# The Nix Python wrapper that starts this server sets these for its own
# interpreter. Everything the server starts (shell commands, the IPython
# kernel, terminals) inherits os.environ, where they would turn off the user
# site (pip installs in ~/.local) or put the server's libraries on sys.path.
for _name in (
    "PYTHONNOUSERSITE",
    "NIX_PYTHONPATH",
    "NIX_PYTHONPREFIX",
    "NIX_PYTHONEXECUTABLE",
):
    os.environ.pop(_name, None)

if __name__ == "__main__":
    uvicorn.run(
        "app.main:app", host="0.0.0.0", port=8123, reload=False, log_level="info"
    )
