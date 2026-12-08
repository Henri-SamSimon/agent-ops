# Spec: keep only the newest 7 daily backups

Goal line: S7 (reliability). `prune.py` deletes daily backup folders older than the newest 7.
Folders are named YYYY-MM-DD under the backup root. Never delete anything else.
Verifier: `python3 -m unittest test_prune` (10 folders in, the 7 newest stay).
