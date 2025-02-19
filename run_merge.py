#!/usr/bin/env python3

from lib.deduplicate import absorb_dataset

DATASET = 'pd12m'

absorb_dataset(DATASET, start_from=12374419, dry_run=False)
