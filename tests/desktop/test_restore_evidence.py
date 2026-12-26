"""Historical frame and worker receipts, using only synthetic files under a private home."""
import base64
import gzip
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from tests.desktop.offline import setUpModule, tearDownModule  # noqa: F401
from tools.lab import desktop_lock, nightly_media as media, restore_evidence


def test_frame_receipt_requires_exact_bytes_and_metadata(tmp_path):
    frame = tmp_path / 'image.ppm'
    packed = tmp_path / 'image.ppm.gz'
    manifest = tmp_path / 'frames.jsonl'
    data = b'P6\n1 1\n255\n\x01\x02\x03'
    compressed = gzip.compress(data, mtime=0)
    packed.write_bytes(compressed)
    row = dict(original=str(frame), compressed=str(packed), originalBytes=len(data),
               compressedBytes=len(compressed), originalSha256=hashlib.sha256(data).hexdigest(),
               compressedSha256=hashlib.sha256(compressed).hexdigest(),
               originalMode=0o600, originalMtimeNs=1234567890000000000)

    def restore(*rows):
        manifest.write_text(''.join(json.dumps(record) + '\n' for record in rows))
        return subprocess.run([sys.executable, '-I', '-B', restore_evidence.__file__,
                               '--manifest', manifest, '--root', tmp_path, '--original', frame],
                              capture_output=True, check=True, timeout=10)

    for records in ((row, row), (dict(row, originalSha256='0' * 64),), (dict(row, originalBytes=1),)):
        with pytest.raises(subprocess.CalledProcessError):
            restore(*records)
        assert not frame.exists() and not list(tmp_path.glob('.restore-*'))
    assert json.loads(restore(row).stdout)['status'] == 'restored'
    assert frame.read_bytes() == data and frame.stat().st_mode & 0o777 == row['originalMode']
    assert frame.stat().st_mtime_ns == row['originalMtimeNs']
    assert json.loads(restore(row).stdout)['status'] == 'already-restored'
    frame.chmod(0o400)
    with pytest.raises(subprocess.CalledProcessError):
        restore(row)
    assert frame.stat().st_mode & 0o777 == 0o400 and packed.read_bytes() == compressed


def test_worker_restores_only_with_the_guard_and_bound_attempt(tmp_path, monkeypatch):
    def write(path, **fields):
        data = json.dumps(fields).encode()
        path.write_bytes(data)
        path.chmod(0o600)
        return data

    home = tmp_path.resolve()
    monkeypatch.setenv('HOME', str(home))
    row = home / 'ne/12345678/sample'
    attempt = row / 'copy_image-1'
    attempt.mkdir(parents=True)
    data = media.fixture()
    sha = hashlib.sha256(data).hexdigest()
    path = row / 'copy_image-1-functional' / (sha + '.png')
    path.parent.mkdir(mode=0o700)
    write(path.with_suffix('.png.json'), kind='png', bytes=len(data), sha256=sha)
    request = dict(path=str(row), id='sample', release='v26.1111.1234-nightly', build='a' * 40)
    write(row / 'result.json', runId=request['id'], evidence=str(row),
          release=request['release'], build=request['build'])
    original = write(attempt / 'receipt.json', environment=dict(placement='guest'),
                     secret_scan=dict(passed=True), interactions=[dict(note=sha)])
    request['receipts'] = {attempt.name: hashlib.sha256(original).hexdigest()}
    write(attempt / 'terminal.json', secret_scan=True, files={'receipt.json': request['receipts'][attempt.name]})
    entry = dict(name=str(path.relative_to(row)), sha256=sha, fingerprint=[1, 2, 3, len(data), 1234, 0o600])
    job = dict(action='restore', rows=[request], entry=entry, data=base64.b64encode(data).decode(), references={})

    with pytest.raises(subprocess.CalledProcessError):
        media.worker(job)
    assert not path.exists()
    # Only the pinned guard is needed at the former checkout path.
    guard = home / 'nd/tools/lab/desktop_lock.py'
    guard.parent.mkdir(parents=True)
    guard.symlink_to(Path(desktop_lock.__file__).resolve())
    (attempt / 'receipt.json').write_bytes(original + b'\n')
    with pytest.raises(ValueError):
        media.worker(job)
    assert not path.exists()
    (attempt / 'receipt.json').write_bytes(original)
    media.worker(job)
    assert path.read_bytes() == data and (attempt / 'receipt.json').read_bytes() == original
