#!/usr/bin/env bash
set -euo pipefail

OUT_DIR="dist_pages"

rm -rf "$OUT_DIR"
mkdir -p "$OUT_DIR"

cp index.html "$OUT_DIR/index.html"
cp -R css "$OUT_DIR/css"
cp -R js "$OUT_DIR/js"
cp -R logo "$OUT_DIR/logo"

if [ -f "logo/logo_ine.png" ]; then
  cp logo/logo_ine.png "$OUT_DIR/favicon.ico"
fi

if [ -f "deploy/pages/_headers" ]; then
  cp deploy/pages/_headers "$OUT_DIR/_headers"
fi

echo "Cloudflare Pages build listo en $OUT_DIR/:"
ls -la "$OUT_DIR"
