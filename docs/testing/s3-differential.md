# S3 differential test

Run only in a disposable Kubernetes container. Use the
[lab guide](https://github.com/putgd/lab/blob/main/docs/bug-checks.md) for job commands.
The paths and commands below refer to the matching
[product tree](https://github.com/putgd/put.gd-desktop/tree/nightly) inside the job.
If the image lacks a prerequisite or the job is unavailable, report the check as blocked.

Use one seed with the same production resident and isolated synthetic fixtures.
Compare the offline S3 oracle with each admitted service separately. A legacy server
launcher or local credential file is no setup path for a Kubernetes job. If no job
can supply the servers, leave those columns untested. Keep cloud operations in a
separately authorized [private check](live-s3.md). Never change bucket policy or
versioning. Touch only objects created by the run. Keep receipt identifiers private.

## Cases

Object names (spaces, `+`, `%`, `?`, `#`, `:`, `@`, unicode in two normalisation forms, bidi and zero-width characters), long names and keys at 1024 bytes, prefix shapes (trailing and doubled slashes, a leading slash, dots), case collisions, the size ladder (1 byte, either side of the 64 MiB multipart threshold, five parts, 21 parts), the three collision policies, a name twice in one batch, History deletion (normal, already gone, replaced by someone else, twice), lost replies to PUT, to the multipart completion and to DELETE, failing parts and completion and a cancel in the middle of a multipart upload (nothing may be left incomplete, and Retry must finish a kept upload), a part altered in transit, another client creating the key between the check and the conditional PUT, content type and the publication metadata the server keeps, the stored link fetched without credentials, `public-read`, wrong regions, path and virtual-host addressing, a refused name check (`403` without `ListBucket`), and thirty one-file operations for connection failures.

Per case the run records, for every item: operation state, upload status, error code and `httpStatus`/`serviceCode`/`requestStage`, receipt key and link; and from the server, independently of put.gd, every key under the case's prefix with size, SHA-256, content type, user metadata and ETag, plus incomplete multipart uploads. A harness check flags what put.gd's documents promise and the server contradicts (an item reported uploaded under a key the server does not hold, a stored object that differs from its file, a failed item whose object is stored, a foreign object overwritten, an upload left incomplete). `report` lines the servers up per case; a difference that is only a server's own behaviour (a key length limit of a file-system backed server, a region it insists on) is for the reader to classify.

## Minisign

Check interoperability with the reference tool on fixed synthetic inputs. Keep the tool
versions and case outcomes separate from provider observations.
