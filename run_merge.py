#!/usr/bin/env python3

from lib.deduplicate import absorb_dataset

DATASET = 'pd12m'

absorb_dataset(DATASET, start_from=12211250, dry_run=False)
