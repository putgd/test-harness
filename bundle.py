"""Stream a reproducible desktop bundle with the source manifest of the same Git tree."""
import gzip
import io
import json
import subprocess
import sys
import tarfile

from tools.lab.map_suite import source


def bundle(root, commit):
    manifest = json.dumps(source.note(root, commit)).encode()
    files = subprocess.check_output(['git', '-C', root, 'archive', '--format=tar', commit, *source.FOLDERS])
    archive = io.BytesIO(files)
    with tarfile.open(fileobj=archive, mode='a') as tar:
        if source.NOTE in tar.getnames():
            raise ValueError('a source manifest cannot be tracked')
        entry = tarfile.TarInfo(source.NOTE)
        entry.size = len(manifest)
        tar.addfile(entry, io.BytesIO(manifest))
    return gzip.compress(archive.getvalue(), compresslevel=1, mtime=0)


if __name__ == '__main__':
    head = source.head(source.ROOT)
    if not head or sys.argv[1:] != [head]:
        raise SystemExit('Expected the checked out test-harness revision')
    sys.stdout.buffer.write(bundle(source.ROOT, head))
