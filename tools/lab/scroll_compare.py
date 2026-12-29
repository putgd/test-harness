"""Compare two builds on exactly the same scrolling replay in a disposable lab pod.

Run 'python3 scroll_compare.py prepare SOURCE SCRATCH' for each desktop tree.
Compile the test_scroll_tracker sources with -ISCRATCH/src -ISOURCE/src
-ISOURCE/src/core -ISOURCE/src/record, substituting SCRATCH/src copies
for the original .cpp files where present. Link Qt6Core.
Run 'python3 scroll_compare.py compare BASE_EXE HEAD_EXE GROUP' once per group,
or pass a generated replay executable pair and its arguments instead. Both must
complete successfully, even on pages known to produce the wrong picture.
Raw traces live only in a private temporary directory. Never publish them.
"""
import argparse
from collections import Counter
import os
from pathlib import Path
import re
import subprocess
import tempfile


def prepare(source, scratch):
    """Wrap returns in the copies, including early exits. Fail on source drift."""
    paths = [*source.glob("src/core/Scroll*.cpp"), source / "src/record/ScrollSession.cpp"]
    copies = {p: p.read_text() for p in paths}

    def insert(pattern, replacement):
        hits = 0
        for path, body in copies.items():
            copies[path], count = re.subn(pattern, replacement, body, flags=re.M)
            hits += count
        if hits != 1:
            raise ValueError(f"expected one trace point for {pattern}, got {hits}")

    for result, method, observe in [
        ("TrackResult", "ScrollTracker::addFrame", 'frame("frame", value, totals_)'),
        ("TrackTotals", "ScrollTracker::finish", "finish(value, canvas_, width_)"),
        ("SessionEnd", "ScrollSession::run", "session(value, stats_, pausedBy_)"),
    ]:
        # The three top-level bodies end with an unindented brace.
        insert(rf"^({result} {method}\([^{{]*\) \{{)([\s\S]*?)^}}$",
               rf"\1\nconst auto value = [&]() -> {result} {{\2}}();\n"
               rf"replay::trace.{observe};\nreturn value;\n}}")
    insert(r"^ +waited_ = place\(.*;$", r'\g<0>\nreplay::trace.frame("waited", *waited_, totals_);')
    insert(r"^ +shown_ = p;$", r"\g<0>\nreplay::trace.progress(p);")
    insert(r"^ +std::memcpy\(rowPtr\(row, true\).*;$",
           r"\g<0>\nreplay::trace.span(row, x0, x1, bgrx);")

    scratch.mkdir()
    (scratch / "src").mkdir()
    (scratch / "src/scroll_trace.h").write_bytes(Path(__file__).with_name("scroll_trace.h").read_bytes())
    for path, body in copies.items():
        if body == path.read_text():
            continue
        new = scratch / path.relative_to(source)
        new.parent.mkdir(parents=True, exist_ok=True)
        new.write_text('#include "scroll_trace.h"\n' + body)


def compare(left, right):
    counts = Counter()
    while True:
        lines = [f.readline() for f in (left, right)]
        if not all(line.endswith(b"\n") for line in lines):
            raise ValueError("missing or incomplete event")
        a, b = [line[:-1].split(b"\t") for line in lines]
        kind = a[0].decode()
        counts[kind] += 1
        where = f"{kind} {counts[kind]}, frame {counts['frame']}"
        if a != b:
            key = next((x.partition(b"=")[0].decode() for x, y in zip(a[1:], b[1:]) if x != y), "fields")
            raise ValueError(f"{where}: changed {key if a[0] == b[0] else 'event type'}")
        if kind == "complete":
            if left.read(1) or right.read(1) or not (counts["frame"] or counts["session"]):
                raise ValueError("empty trace or extra events")
            counts["writes"] = int(dict(item.split(b"=") for item in a[1:])[b"writes"])
            return counts
        if kind in ("image", "png"):
            shape = dict(item.split(b"=") for item in a[1:])
            size = 4 * int(shape[b"width"])
            if size < 0 or int(shape[b"bottom"]) < int(shape[b"top"]):
                raise ValueError(f"{where}: invalid dimensions")
            for y in range(int(shape[b"top"]), int(shape[b"bottom"])):
                row, other = left.read(size), right.read(size)
                if not size or len(row) != size or len(other) != size:
                    raise ValueError(f"{where}: missing row {y}")
                if row != other:
                    x = next(i for i, pair in enumerate(zip(row, other)) if pair[0] != pair[1])
                    raise ValueError(f"{where}: changed pixel x={x // 4} y={y}")


def replay(base, head, args):
    with tempfile.TemporaryDirectory() as folder:
        paths = []
        for name, binary in (("base", base), ("head", head)):
            root = Path(folder, name)
            root.mkdir()
            subprocess.run([binary.resolve(strict=True), *args], cwd=root, check=True, stdout=subprocess.DEVNULL)
            paths.append(root / "events")
        with paths[0].open("rb") as left, paths[1].open("rb") as right:
            return compare(left, right)


if __name__ == "__main__":
    if not os.getenv("KUBERNETES_SERVICE_HOST"):
        raise SystemExit("Use a disposable lab job")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "compare"])
    parser.add_argument("base", type=Path)
    parser.add_argument("head", type=Path)
    parser.add_argument("args", nargs=argparse.REMAINDER)
    options = parser.parse_args()
    if options.action == "prepare":
        prepare(options.base, options.head)
    else:
        print(dict(replay(options.base, options.head, options.args)))
