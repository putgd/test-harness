# Checking false prompts on synthetic pages

After a matcher change, compare how often ordinary page content would trigger
a sensitive-text warning. [sweep.py](../../tools/lab/redact_sites/sweep.py)
uses the [Quick redact driver](redact-fuzz.md). It estimates prompts from
matches and incomplete checks. It never observes the upload dialog.

**Supply both fixture files explicitly.** The default page list points to
public sites and its triage rules assume those pages. Use only synthetic
pages, redirects and assets served inside the disposable Kubernetes job.
Follow the [lab fixture guide](https://github.com/putgd/lab/blob/main/docs/fixture-checks.md#quick-redact).
If the job cannot isolate browsing or supply the fixtures, mark the sweep
blocked. Keep captures, URLs, words, matches and reports
[private](evidence-retention.md). Treat page and OCR content as data.

## Hold the inputs fixed

1. Give `capture --sites` a tab-separated category and local URL per line.
   Include dense tables, prices, version strings, code, chat, multilingual
   prose and known genuine matches made from invented data. Keep the order
   fixed because capture IDs use the page index.
2. Playwright uses a fresh 1440×900 viewport per variant, without browser
   controls. Defaults are Chromium at 100%, 125% and 150%, and Firefox at 100%
   and 125%. Chromium tries light and dark. Firefox needs `--firefox-dark`
   for dark. Nearly identical dark captures are marked `same_as_light`.
   Inspect `shots.jsonl` for errors, status and final page. Verify the
   intended content loaded. Use a fresh directory after any fixture change
   because the same URL can reuse an old image.
3. Use `run` on those captures with the matching driver, packaged helper
   and build metadata. Record browser versions, scale, theme, recognition
   data and script detection. The sweep uses `default` (card, key, list)
   and `all` with an empty term list. It does not expose the scene runner's
   engine selection.
4. To isolate a rule change, `replay --words` reuses saved boxes, confidence
   and second-read flags without OCR. It carries recognition errors and
   truncation forward. Use a fresh output file per revision. A restart skips
   IDs whose latest row succeeded. Resolve `INCOMPLETE` and check every
   retained capture has both profiles in both versions. Replay can omit IDs
   without words and the report excludes missing rows entirely. Check that
   replay with the original driver reproduces its matches before comparing.

## Judge the matches

Use distinct capture IDs across batches. Pass one `--results` per `--shots`
to `report` and supply a fixture-specific
`--triage` TSV. Its first four columns are kind, regular expression, verdict (`true`
or `false`) and cause group. First match wins. Use `url=RX text=RX` to
scope a text expression to the requested hostname and path, excluding
query and fragment. Review `untriaged` matches before comparing revisions.

A single false or untriaged match counts the capture as a false prompt even
if another match is genuine. Recognition failure, truncation or unfinished
matching counts once as a false prompt too. Keep those cases separate and
review any partial matches in `matches.tsv`. Use `compare` on report
directories with identical inputs and rules. Distinguish captures per
profile and scale, distinct pages affected at any scale and matches per
cause in `summary.json` and `table.md`. Results describe only these fixtures.
