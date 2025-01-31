#!/usr/bin/env python3

from lib.deduplicate import run_dataset

DATASET = 'cc12m_cleaned'

run_dataset(DATASET, start_from=5821340, dry_run=False, reset=False)
