#!/bin/sh
# Fetch pinned copies of PDF.js and KaTeX into src/redline/web/vendor.
# Run from the repository root. The result is committed; the app never loads from a CDN.
set -eu
PDFJS=4.10.38
KATEX=0.16.22
dest="$(pwd)/src/redline/web/vendor"
tmp="$(mktemp -d)"
cd "$tmp"
npm pack --silent "pdfjs-dist@$PDFJS" "katex@$KATEX" >/dev/null
mkdir pdfjs katex
tar -xzf "pdfjs-dist-$PDFJS.tgz" -C pdfjs
tar -xzf "katex-$KATEX.tgz" -C katex
rm -rf "$dest"
mkdir -p "$dest/pdfjs" "$dest/katex/fonts"
cp pdfjs/package/build/pdf.min.mjs pdfjs/package/build/pdf.worker.min.mjs pdfjs/package/LICENSE "$dest/pdfjs/"
cp katex/package/dist/katex.min.js katex/package/dist/katex.min.css katex/package/dist/contrib/auto-render.min.js katex/package/LICENSE "$dest/katex/"
cp katex/package/dist/fonts/*.woff2 "$dest/katex/fonts/"
printf 'pdfjs-dist %s\nkatex %s\n' "$PDFJS" "$KATEX" > "$dest/VERSIONS"
rm -rf "$tmp"
