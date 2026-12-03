#!/bin/bash

# Worker count: WORKERS env (set by test.sh), else first argument, else 4
WORKERS="${WORKERS:-${1:-4}}"

# worksteal rebalances long tests across idle workers
pytest -n "$WORKERS" --dist worksteal --reruns 3 --reruns-delay 1 larpmanager/tests/playwright
