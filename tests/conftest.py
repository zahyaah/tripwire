import os

# Typer colours help text under GitHub Actions, splitting flag names with escape codes. Set
# before typer is imported; subprocesses inherit it.
os.environ["_TYPER_FORCE_DISABLE_TERMINAL"] = "1"
