"""One-shot entry point. Without a reviewed adapter binding it always fails closed."""
import argparse
import json
from pathlib import Path
import reconciler_fixture


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixture', type=Path, help='synthetic test data only')
    parser.add_argument('--state-dir', type=Path, required=True)
    args = parser.parse_args()
    if args.fixture is None:
        print(json.dumps({'status': 'blocked', 'reason': 'production_adapters_not_configured'}))
        return 2
    try:
        result = reconciler_fixture.tick(args.state_dir, json.loads(args.fixture.read_text()))
        print(json.dumps(result, sort_keys=True))
        return 0
    except (OSError, ValueError, KeyError, TypeError):
        print(json.dumps({'status': 'error', 'reason': 'fixture_or_state_unavailable'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
