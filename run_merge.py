#!/usr/bin/env python3

from lib.deduplicate import absorb_dataset

DATASET = 'cc12m_woman'

absorb_dataset(DATASET, start_from=0)
