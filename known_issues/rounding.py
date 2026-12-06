import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def run():
    with TemporaryDirectory() as scratch:
        root = Path(scratch)

        def cli(*args):
            return subprocess.run([sys.executable, '-B', '-m', 'scoring_room', *args, '--store',
                                   str(root / 'store')], cwd=ROOT, capture_output=True, text=True)

        for args in (('market', 'add', 'examples/one_bar/market.json'),
                     ('declaration', 'add', 'examples/one_bar/declarations.json')):
            added = cli(*args)
            assert added.returncode == 0, added.stderr
        case = root / 'batch.json'
        case.write_text(json.dumps(dict(batch_id='near-one', market_version_id='mv-one-bar-oh',
                         order_ids=['OB-UP-1', 'OB-DOWN-0'], budget='0.99999999999999999')))
        first = cli('review', 'run', str(case), '--mode', 'direct', '--json')
        assert first.returncode == 0, first.stderr
        record = json.loads(first.stdout)
        assert record['result']['worst_loss'] == 1 and not record['result']['signed']
        print('Control: online calculation correctly withheld the record at a ceiling smaller than 1.', flush=True)
        again = cli('review', 'verify', record['review_id'])
        assert again.returncode == 0 and json.loads(again.stdout)['ok'], (
            'D1_REOPEN: the accepted precision contract changed when the record reopened'
        )


if __name__ == '__main__':
    run()
