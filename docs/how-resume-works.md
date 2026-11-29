# How resume works

RDownloader never writes a half-finished file under its final name. Data goes to a
partial file first, and the final name only appears after the transfer is complete and
verified.

## The two partial files

For a destination file such as `Disc 1/Game.7z` the downloader uses:

| File | Purpose |
| --- | --- |
| `Game.7z.rdpart` | The bytes received so far. |
| `Game.7z.rdpart.json` | Resume metadata: source URL, `ETag`, `Last-Modified`, expected total size and the time it was updated. |

Both live next to the final file. Stopping a run, a network error or a crash leaves them
in place, so the next attempt can continue instead of starting over. When the transfer
finishes, the `.rdpart` is renamed to `Game.7z` with an atomic `os.replace`, and the
metadata sidecar is deleted.

Older versions sometimes left a partial transfer at the final path. Those files are
still resumed in place for backwards compatibility; new transfers always use
`.rdpart`.

## Resuming a transfer

On the next attempt the downloader:

1. Reads the size of the existing `.rdpart` file and uses it as the starting byte.
2. Loads `.rdpart.json` to find the previous validator.
3. Sends `Range: bytes=<start>-` to ask for the rest of the file.
4. Also sends `If-Range` with the strong `ETag`, or with `Last-Modified` when the server
   only provides a weak `ETag`. Weak validators are not used as `If-Range` values.

The server then decides what happens:

| Response | Meaning | Action |
| --- | --- | --- |
| `206 Partial Content` | The range was accepted. | Append the new bytes and continue. |
| `200 OK` | The server ignored the range, or the file changed. | Discard the partial file and restart from zero. |
| `416 Range Not Satisfiable` | The requested start is at or beyond the remote end. | If the remote total equals the local size, finish the file. Otherwise delete the partial file and restart from zero. |

`If-Range` is what makes a changed remote file safe. If the `ETag` or modification date
no longer matches, the server sends the whole file instead of a range, and the
downloader restarts rather than appending bytes from two different versions.

## Finishing and verifying

Before the rename:

- The received byte count is compared with the server's `Content-Length` or
  `Content-Range` total. A short or oversized transfer is retried.
- If a checksum manifest is configured, the complete `.rdpart` is hashed and compared
  with the expected digest. A mismatch deletes the partial file and retries from zero
  (at most twice), so a bad file is never renamed into place.
- After those checks pass, `os.replace` moves the partial file onto the final name.

Without a checksum manifest, integrity is based on the byte count reported by the
server. A resume is only attempted when the local size is below the remote size; an
existing file at or above the remote size is treated as complete (and checked against
the manifest when one is available).

## The saved queue

`queue.json` (handled by `rdownloader/resume.py`) is separate from the byte-level
resume files. It records the URLs and run settings of unfinished downloads so the next
launch can offer to continue them. It stores no file content; the actual progress lives
in the `.rdpart` and `.rdpart.json` files.
