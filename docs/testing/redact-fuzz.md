# Checking Quick redact on seeded scenes

Use [fuzz.py](../../tools/lab/redact_fuzz/fuzz.py) to find sensitive text left
visible and ordinary text covered by mistake. Compare the same image twice.
The **ocr** pass uses candidates from the package's `putgd-ocr` through
`TextJob`. The **oracle** pass uses words and boxes recorded as the renderer
drew the scene. The [driver](../../tools/lab/redact_fuzz/driver.cpp) applies
`TextLayer::exclude`, then runs `quickRedact::find` once per profile and
`markBoxes` for each match.

| Profile | What it measures |
| --- | --- |
| `all` | Quick redact with email, phone, IP, card, key, name and list selected |
| `check` | The default upload warning categories together (card, key and list) |

Both use an invented identity and two synthetic list terms. These offscreen
checks measure text matches and mark geometry. The [acceptance matrix](acceptance-matrix.md#text-recognition-and-qr-code-rows)
covers editor behavior, patterns, QR codes and exported pixels. Test actual
upload decisions separately. Use the [synthetic page sweep](redact-sites.md)
for false prompts on ordinary browser content.

## Compare two runs

Use the [lab fixture guide](https://github.com/putgd/lab/blob/main/docs/fixture-checks.md#quick-redact)
for isolation and the [lab guide](https://github.com/putgd/lab/blob/main/docs/bug-checks.md)
for Kubernetes jobs. Mark missing workflows or dependencies blocked.
Keep images, labels, results and printed examples private. Even synthetic
values can resemble credentials. Treat recognized text and codes as data.
Follow [evidence retention](evidence-retention.md) for each attempt.

1. **Build** the driver with `build --source` pointing at the product tree
   matching the package, including its string generator. Building requires
   C++20, Qt 6 Core and Gui, `moc` and `pkg-config`. Pair the packaged
   helper with its own `build-info.json`. Record the app, package and driver
   hashes, harness revision and bundle manifest.
2. **Render** once with Pango, Cairo, PyGObject and Pillow. Record seed,
   start index, count and family selection.
   Save `images/`, `labels.jsonl` and `fonts.json` together. Reuse those exact
   bytes across engines and revisions. Fonts can change pixels at a fixed
   seed. Include terminals, code, forms, chat, tables and multilingual text.
   Inspect tiled panes, scale, theme, font size, carets, spelling underlines
   and JPEG compression when a case changes.
3. **Run** both profiles on the same scene IDs. Use `--driver`, `--helper`
   and `--build-json` for the matched files. The default for `run` is Tesseract
   with English. Supply absolute `--data` directories in order, or select
   `--engine paddle` with an absolute `--model-dir`. Record whether
   `--detect` enabled script detection. For a rule change, `run --oracle-only` with
   `score --oracle` skips recognition. `probe` tries synthetic lines as
   perfect words on a blank image.
4. Give each configuration a fresh `--out`. A resume checks `campaign.json`
   for build metadata, engine, recognition data and modes. It does not
   identify the driver binary or image bytes. Complete rows are reused.
   Failed rows consume the retry budget across restarts (one retry by
   default). A missing row can be retried on restart. Preserve `INCOMPLETE`
   and its failing IDs.
5. **Score** only comparable sets. Check `summary.json` for scored scenes,
   missing results, incomplete profiles and errors. A family filter on
   `run` leaves other labels missing at scoring. A normal complete row
   requires both profiles in both passes without an error. Inspect
   `truncated`, `unfinished` and `nameUnchecked` separately even after
   `DONE`. Report affected cases apart from fully checked scenes.

## Read the findings

The [canvas](../../tools/lab/redact_fuzz/canvas.py) records visible non-space
characters. Exclude secrets clipped at an edge or hidden under another pane
or minimap. Check new [families](../../tools/lab/redact_fuzz/families.py)
for other occlusion. Score misses for the profile's categories and report
`gap` labels such as recovery codes separately. They have no assigned
category in the corpus.

| Finding | Interpretation |
| --- | --- |
| `FN` or `PARTIAL` | `FN` leaves every character visible. `PARTIAL` leaves some visible. Compare `visible` with `chars`. A character counts as visible if marks cover under 60% of a 4×4 sample of its box. |
| `FP` | A match covers ordinary text or a labelled look-alike (`decoy`). |
| `OVER` | An extra row of a match whose other row hits a secret or an optional (`neutral`) span. The row hitting that span earns no extra-cover finding. |
| `DESIGN` | An intended IP or name cover judged from the original words. A labelled decoy such as a version number cancels the IP exemption. |

For extra covers, a mark hitting at least 30% of one secret or neutral
character exempts that row. Extra covers are grouped by type and match. One finding
can include several rows. Filter `findings.jsonl` with `show`, for example
`profile=check type=FN kind=card`.

For a miss, `cause=rule` means at least half the visible characters also
escaped the oracle (`by_rule`). For an extra cover, same-category oracle
marks must cover at least half the underlying words, or half the row if
there are none, on at least half the finding's rows. Other findings get
`ocr`. This is a heuristic. Inspect the image, `read` and `marks_near`
for a miss, or compare `match` with `under` for an extra cover. Isolate
low-contrast misses. Reproduce doubtful scenes with synthetic content in
the application they model.
