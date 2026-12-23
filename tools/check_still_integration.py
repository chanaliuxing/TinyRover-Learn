"""Offline only. Point PYTHONPATH at deck/deckai-linux (520d142) and
TINYROVER_HOST at RC1 host (aa660b8). Run python3 tools/check_still_integration.py.
"""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from test_tinyrover_shadow_diag import FakeStation, HOST
from tinyrover_still import run
from cores3_still_audit import audit


class Both(FakeStation):
    def advance(self):
        super().advance()
        with self.lock:
            self.frame['rear'] = [620, self.ms - 40]


def check(cls):
    station = cls()
    try:
        with TemporaryDirectory() as d:
            root = Path(d).resolve()
            f = root / 'diag.jsonl'
            run(HOST, station.url, f, 23, allowed=[str(root) + '/'])
            result = audit([json.loads(x) for x in f.read_text().splitlines()])
            print(cls.__name__, result)
            assert not station.bad
            assert result["reasons"] == (['rear_invalid'] if cls == FakeStation else [])
    finally:
        station.close()


if __name__ == '__main__':
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(check, [Both, FakeStation]))
