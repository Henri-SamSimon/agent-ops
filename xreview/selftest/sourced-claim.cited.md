Read-only copies of repo files the diff cites, taken from the PR head commit; they are already on the branch and not part of the change.

=== daybrief/model.py (cited: line 6) ===
"""Shared data types and config for daybrief (morning brief + evening journal, increment 02).

Python 3 standard library only. Contract: docs/increments/02-spec.md. Every module passes these
plain types around, so sources.py and compose.py can be tested on their own.

Config order: DEFAULTS, then the env file (~/.config/daybrief/daybrief.env), then the process
environment. There is no calendar here (the owner, 4 Nov 2026): the calendar agent owns it.
"""
