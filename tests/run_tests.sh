#!/bin/bash
# DEX Test Runner
# Usage:
#   ./tests/run_tests.sh unit        # fast, no API calls
#   ./tests/run_tests.sh integration # real LLM, real DB
#   ./tests/run_tests.sh stress      # load/perf tests
#   ./tests/run_tests.sh e2e         # full end-to-end (uses credits)
#   ./tests/run_tests.sh all         # everything

cd "$(dirname "$0")/.."
source venv/bin/activate 2>/dev/null || true

MODE=${1:-unit}

case $MODE in
  unit)
    echo "Running unit tests (no API calls)..."
    pytest tests/unit/ -v --tb=short
    ;;
  integration)
    echo "Running integration tests (real LLM + DB)..."
    pytest tests/integration/ -v --tb=short -s
    ;;
  stress)
    echo "Running stress tests..."
    pytest tests/stress/ -v --tb=short -s
    ;;
  e2e)
    echo "Running E2E tests (uses API credits)..."
    pytest tests/e2e/ -v --tb=short -s
    ;;
  all)
    echo "Running ALL tests..."
    pytest tests/ -v --tb=short -s --ignore=tests/e2e
    echo ""
    echo "Run 'e2e' separately to avoid excess credit usage."
    ;;
  *)
    echo "Usage: $0 [unit|integration|stress|e2e|all]"
    exit 1
    ;;
esac
