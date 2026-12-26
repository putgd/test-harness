# Imgur browser and cleanup checks

Run only in a disposable Kubernetes container. Use the
[lab guide](https://github.com/putgd/lab/blob/main/docs/bug-checks.md) for job commands.
Treat [Imgur](https://github.com/putgd/put.gd-desktop/blob/nightly/docs/user/imgur.md) as a private, separately authorized live provider.
Use a new browser profile and synthetic test pattern. No scheduled canary is assumed.
Never answer a human challenge, log an upload URL or expose a delete key.
Before uploading, verify that cleanup can survive an interruption. Block the
check if it cannot.

Check the browser package before starting. The harness mapping `IMGUR_BROWSER`
in [`tools/lab/surface_driver/fixtures/live_outcomes.py`](../../tools/lab/surface_driver/fixtures/live_outcomes.py)
still expects `snap` on `kubuntu-kde-wayland` and `ubuntu-gnome-wayland`.
Both [lab images](https://github.com/putgd/lab/blob/main/images/README.md)
ship Mozilla’s Firefox DEB without Snap. The recipe will reject the native
browser on these profiles. Record the mismatch as a blocker before uploading.
Leave Snap coverage untested.

1. Add an anonymous Imgur destination set to Firefox. It needs no account and no credential.
2. Run **Check browser** (`setup.inspectAccount`). Imgur's page must offer its file input, no
   check may be showing, and the browser must be the container's own Firefox of the expected kind
   according to `IMGUR_BROWSER`. Record the observed kind as `imgur_browser=…`.
3. Make a real region capture of the drawn pattern. The upload runs while the container's
   processes are watched. A visible browser on the request's profile is put.gd's window for a
   person check, so the operation is cancelled at once.
4. Check the result.
   - The saved pixels equal the pattern.
   - The auto-copied link is one `https://i.imgur.com/<id>.<ext>`.
   - The job fetches the link without a browser: it answers 200 with an image type, and
     its pixels equal the saved file's. Imgur recompresses PNGs losslessly, so pixels are
     compared, not bytes.
5. Delete the image from History (**Delete from destination…**). The cell then asks the link
   for up to 90 s until Imgur says it is gone: 404, or a redirect to its removed image.

Each failure names one reason:

| Reason in the cell | Colour |
| --- | --- |
| Imgur page changed or a selector put.gd relies on is missing (`imgur_layout_changed`, `imgur_protocol`, or Check browser found no file input) | 🔴 |
| Any other upload, link or delete failure, with its code | 🔴 |
| Imgur asked for a person check (CAPTCHA); automation never answers one | ⚪, not retried |
| Imgur rate-limited this network (`imgur_rate_limited`, or the link answered 429) | ⚪, not retried |
| Network failure: the container could not reach imgur.com | ⚪ |

### Recovery and rechecks

Keep an unresolved cleanup marker until the run's own image is verified gone.
Recover through the original private History and deletion receipt. Do not repeat the
upload to mask a failure. Preserve setup failures separately. For a canary, check
the browser flow alone and report its narrower scope. It cannot prove capture,
link copying or History integration.
