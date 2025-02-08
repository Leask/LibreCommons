#!/usr/bin/env python3

from lib.deduplicate import run_dataset

DATASET = 'pd12m'

run_dataset(DATASET, start_from=0, dry_run=False, reset=False)
