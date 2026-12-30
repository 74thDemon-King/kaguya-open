"""Tests never read the terminal they are started from: standard input is empty here, so a command
that would ask a question refuses at once instead of waiting for an answer. A test about a prompt
says so itself, by patching ``sys.stdin.isatty`` and ``builtins.input``."""

import os
import sys

sys.stdin = open(os.devnull, encoding="utf-8")
