"""Replay a saved run without changing its original artifacts."""
import argparse
import json
from pathlib import Path
from control_plane import analyze
from log_crosscheck import crosscheck


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    meta = json.loads((args.directory / 'run.json').read_text())
    with (args.directory / 'observations.jsonl').open() as stream:
        records = [json.loads(line) for line in stream if line.strip()]
    result = analyze(meta, records)
    result['run_id'] = meta['run_id']
    result['log_check'] = crosscheck(args.directory, meta, result['moves'])
    text = json.dumps(result, indent=2)
    if args.output:
        args.output.write_text(text + '\n')
    else:
        print(text)


if __name__ == '__main__':
    main()
