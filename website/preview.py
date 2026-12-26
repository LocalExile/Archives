"""Serve the Archives example site on this computer only."""

import os
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parent
ASSETS = (
    "index.html", "style.css", "app.js", "navigation.js", "candle.svg",
    "fonts/literata-latin-wght-normal.woff2", "fonts/literata-latin-wght-italic.woff2",
    "fonts/OFL.txt",
)


class PreviewHandler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".js": "text/javascript"}

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def list_directory(self, path):
        self.send_error(404)


class PreviewServer(ThreadingHTTPServer):
    # Windows would let a second preview share the port while the first keeps answering.
    allow_reuse_address = os.name != "nt"


@contextmanager
def preview(port=0):
    with TemporaryDirectory(prefix=".preview-", dir=ROOT) as folder:
        files = {name: ROOT / "site" / name for name in ASSETS}
        files["data.json"] = ROOT / "fixtures/data.json"
        for name, source in files.items():
            if source.resolve(strict=True) != source or not source.is_file():
                raise ValueError(f"Expected a regular preview file for {name}")
            target = Path(folder, name)
            target.parent.mkdir(exist_ok=True)
            copyfile(source, target)

        handler = partial(PreviewHandler, directory=folder)
        with PreviewServer(("127.0.0.1", port), handler) as server:
            yield server, Path(folder)


if __name__ == "__main__":
    from argparse import ArgumentParser

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8847, help="Use 0 for a free port.")
    args = parser.parse_args()
    with preview(args.port) as (server, _):
        print(f"Example data at http://127.0.0.1:{server.server_port}/", flush=True)
        print("Press Ctrl+C to stop. Restart after editing the site.")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
