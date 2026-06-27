#!/bin/bash

# Navigate to the directory where this script is located
cd "$(dirname "$0")"

# Activate the virtual environment and run the module
source venv/bin/activate && python3 -m dex
