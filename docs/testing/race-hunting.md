# Hunting data races and ordering bugs

Run only in a disposable Kubernetes container. Use the
[lab guide](https://github.com/putgd/lab/blob/main/docs/bug-checks.md) for job commands.
Run the Python drivers from the root of a private **test-harness** copy in the job.
The harness supplies `tools/lab/`. Set `APP` to the absolute path of the matching
[product tree](https://github.com/putgd/put.gd-desktop/tree/nightly) in the container.
Use that tree for CTest, `build/`, `work/` and the sanitizer suppression file.

Both `race_loop.py` and `rr_loop.py` need a running systemd user manager and
a reachable user bus inside the container. Every run uses
`systemd-run --user --scope` for cleanup, even without `--stress`.
A headless job with only a private session bus cannot run these loops.
If the job cannot start and stop user scopes or lacks another prerequisite,
report the affected check as blocked.

Two tools find what an ordinary test run does not: ThreadSanitizer with the instrumented Qt
of [thread-sanitizer.md](thread-sanitizer.md), and `rr record --chaos`, which runs every
thread of the recorded processes one at a time in a randomized order and replays a failing
run exactly.

| Tool | What it does |
| --- | --- |
| `race_loop.py tsan` | Loops `action_fuzz.py` seeds against a ThreadSanitizer resident, optionally under busy loops. |
| `race_loop.py rr` | The same under `rr record --chaos`; a clean seed's complete traces are removed with `rr rm`, a finding keeps them. |
| `rr_loop.py` | Loops one CTest test (or one test function) under `rr record --chaos` and keeps the trace of a failing run. |
| `tsan_summary.py` | Groups TSan report files: put.gd frames first, other reports next, excused Qt-internal races last. |
| `ctest` under `setarch x86_64 -R` | The unit and integration suites against the instrumented build. |

## ThreadSanitizer

Follow [thread-sanitizer.md](thread-sanitizer.md) for the instrumented Qt and the
`build/tsan-instrumented-qt` build, and run CTest as it shows, with
`ignore_noninstrumented_modules=1` and `GST_REGISTRY_FORK=no` in the command itself.

`ignore_noninstrumented_modules=1` stops reports that exist only because GStreamer, FFmpeg,
libcurl, OpenSSL or the AWS SDK are distribution builds without TSan. It has a cost. TSan then
ignores the memory and synchronization calls (`memcpy`, `free`, mutexes) those libraries make
through its interceptors. So a race in which one access is put.gd's and the other happens
inside such a library is not reported, and runs with the option do not cover those mixed races.
The option stays because a run without it is unusable: on the earlier run a fuzzer seed failed at step 9 on
12 reports from the recording helper's GStreamer plugins (mutex misuse, `new`/`delete` and
`getrandom` races). With the option, the same seed ran to step 20. `GST_REGISTRY_FORK=no` keeps GStreamer from starting its distribution
`gst-plugin-scanner`, which would load the instrumented GLib without libtsan and crash.
`halt_on_error=0` with `log_path` collects every report of a run in its own file.

The action fuzzer sets its own `TSAN_OPTIONS` (the same options, `halt_on_error=0`, and
`log_path` under each seed's `san/`), so do not export them for it. A seed fails on any report
except one on the known list (below). GCC's TSan makes the resident exit with status 66 when
it reported anything, and also after a fatal error such as an allocator diagnostic. The fuzzer
accepts exit 66 only when all of this holds:
- the seed has TSan report files;
- every report in them is on the known list;
- no file in its `san/` holds a line that shows a sanitizer stopped rather than reported:
  `ERROR:` or `FATAL:` followed by a sanitizer name, `<X>Sanitizer: CHECK failed`,
  `<X>Sanitizer:DEADLYSIGNAL`, or `Sanitizer has encountered a fatal error`.

Exit 66 with no recognised report, and any other non-zero exit, still fails the seed.

What is excused, and how:

- **One D-Bus lock-order report** is suppressed in `tests/sanitizer/tsan.supp`: the
  `deadlock:_dbus_connection_new_for_transport` entry, a construction edge of a connection no
  other thread can reach yet. Its diagnosis is in [thread-sanitizer.md](thread-sanitizer.md),
  in the paragraph on the dependency-only lock-order report.
- **Qt-internal races are not suppressed.** A `race:` rule would match its symbol anywhere in
  either access stack, or in a thread-creation stack, and could hide put.gd racing with Qt.
  Reports are captured whole, and `tools/lab/tsan_summary.py` excuses only reports on an
  exact, checked-in known list (`KNOWN_QT_RACES`). A report is excused when all of this holds:
  - it is a data race with two racing access stacks;
  - the top six frames of the first stack, and of the second, are exactly the symbols of one
    known entry, in that order. Symbols are the demangled names TSan prints, with arguments,
    never paths;
  - neither stack has a put.gd frame above `main()`. A put.gd frame is one whose module is a
    put.gd binary or library (`putgd`, `putgd-*`, `libputgd*`), or whose symbol is in the
    `putgd` namespace. Frames below `main()` are not read.

  Everything else is shown, and it fails a fuzzer seed. Thread-creation, mutex and allocation
  stacks are not read.

  The list starts with the three report shapes of the `QThread::started` hand-off in
  `QNetworkAccessManager`, seen on the earlier run (Qt 6.4.2, GCC 13 TSan). Because no put.gd frame may
  appear above `main()`, the same hand-off is shown whenever put.gd code (not `main()`
  itself) started the request, which is how the resident starts requests.

  To add an entry:
  1. Diagnose the report and write the diagnosis down in
     [thread-sanitizer.md](thread-sanitizer.md).
  2. Print its signature with
     `python3 -I tools/lab/tsan_summary.py --signatures "$report_dir"`.
  3. Copy that signature into `KNOWN_QT_RACES` with a comment that names the diagnosis.

  The list proves nothing beyond that exact match: a report with the same top frames, reached
  another way, is excused too. Never add a report whose stacks hold put.gd code.

A passing run cannot rule out races inside uninstrumented GStreamer.
Record missing desktop services, missing helpers and timeouts separately.
Keep the original report and diagnose it before attributing a failure to a race.

### Run action sequences under ThreadSanitizer

`race_loop.py` starts the [action fuzzer](action-fuzzing.md) without a
`--fixture-server` option. It uses the harness copy of the HTTP receiver
(or its sibling `s3_server.py` for S3). Verify it matches the product fixture.
The fuzzer also looks for `tests/sanitizer/tsan.supp` relative to the harness.
Stage the product file there in the disposable copy only. Allow room for
the run and check that the longest resolved socket path fits in 107 UTF-8
bytes. The example allows up to five digits in a seed number.

```sh
set -e
cmp tests/fixtures/http_uploader_server.py "${APP:?Set APP to the product root}/tests/fixtures/http_uploader_server.py"
mkdir -p tests/sanitizer
cp "$APP/tests/sanitizer/tsan.supp" tests/sanitizer/
systemd-run --user --scope --quiet --collect -- true
d=$(mktemp -d /tmp/pgr.XXXXXX)
out="$d/tsan"
python3 -c 'import os, sys; sys.exit(len(os.fsencode(os.path.realpath(sys.argv[1]))) > 107)' "$out/s99999/r/rt/putgd/session.sock"
ACTION_FUZZ_SLOW=4 python3 -I tools/lab/race_loop.py tsan \
  --build "$APP/build/tsan-instrumented-qt" --tsan-prefix "$APP/work/sanitizer-diagnosis" \
  --out "$out" --first-seed 1 --steps 120 --hours 3 --stress 2
```

`ACTION_FUZZ_SLOW` scales driver waits. `--stress N` starts N busy loops,
each in its own user scope. A seed that finds a report stops there and
keeps `finding.json`, `steps.jsonl` and the reports in `san/`. A clean seed
keeps only its small records. Use the actual failing seed's report folder
or the CTest log directory. For example, if seed 17 produced reports, run

```sh
report_dir="$out/s17/san"
ls "$report_dir"/tsan.* && python3 -I tools/lab/tsan_summary.py "$report_dir"
```

It lists reports with a put.gd frame first, then other reports, then the excused known ones.
`--signatures` prints the exact signature of each report that is not excused, ready to add to
the known list once it is diagnosed.

## rr

Only consider replay where an isolated job supports the required counters,
tracing permissions and filesystem. Keep traces private. Missing permissions,
quota failures or incomplete traces block reproduction. Never change node
policy to enable tracing. Record the failing seed, command, binary hashes,
first error and whether replay reached that same failure.

## What the first hunt found (2026-11-17)

These historical findings used Qt 6.4.2 with ThreadSanitizer and Qt 6.10.2 with rr 5.10.

- The suite under ThreadSanitizer showed one data race in put.gd code: the log writer read the
  retention without the lock while a settings change replaced it (#1587, fixed in #1590).
- Two tests shared data with a server thread without synchronization, in `test_hyprland` and
  in `test_s3` (#1595, fixed in #1599).
- `rr record --chaos` reproduced the `http_uploader_integration` flake of #1393 in 2 of 35 runs
  and the replay showed its order: the stored outcome is visible in the history database
  before the operation is released, so an immediate Retry gets `operation_busy` (#1578, test
  fixed in #1580).
- Fuzzer seeds under ThreadSanitizer (default and S3 destinations, `crash` mode, with and
  without busy loops) and under rr found nothing else in the resident, `putgd-ui` or the
  S3 worker. A report from a helper that ThreadSanitizer cannot see into (GStreamer in
  `putgd-record`) is a limit of the tool; a recording-pipeline race needs another way to be found.
