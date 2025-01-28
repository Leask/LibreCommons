#!/usr/bin/env python3

from lib.deduplicate import run_dataset

DATASET = 'cc12m'

run_dataset(DATASET, start_from=2120, reset=False)
