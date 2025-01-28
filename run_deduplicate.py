#!/usr/bin/env python3

from lib.deduplicate import run_dataset

DATASET = 'vintage_450k'

run_dataset(DATASET, start_from=0, reset=False)
