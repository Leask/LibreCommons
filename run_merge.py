#!/usr/bin/env python3

from lib.deduplicate import absorb_dataset

DATASET = 'cc12m_cleaned'

absorb_dataset(DATASET, start_from=209980, dry_run=False)
