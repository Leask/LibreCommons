#!/usr/bin/env python3

from lib.deduplicate import run_dataset

DATASET = 'cc12m'

run_dataset(DATASET, reset=True)
