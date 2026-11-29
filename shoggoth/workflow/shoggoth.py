#!/usr/bin/env python3
"""Shoggoth workflow + maintenance: entrypoint shim forwarding to
``shoggoth.main()``.

The implementation lives in the ``shoggoth`` package alongside this
file.
"""
import sys

from shoggoth.cli import main

if __name__ == "__main__":
    sys.exit(main())
