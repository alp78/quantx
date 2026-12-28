"""The operator's tools: one module per ``quantx`` subcommand.

These were loose files under ``scripts/``, which was fine while the only way to
run QuantX was from a checkout. Installed from a wheel there is no ``scripts/``
directory, and an operator who cannot run ``flatten`` does not have a trading
system, they have half of one. So the tools that touch a live account ship
inside the package; the research scripts, which need the full research
environment and a bar store built from paid data, stay where they were.
"""
