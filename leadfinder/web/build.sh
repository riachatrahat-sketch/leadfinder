#!/bin/sh
# Builds the dashboard into web/dist (needs TypeScript: npm i -g typescript)
set -e
cd "$(dirname "$0")"
rm -rf dist && mkdir -p dist/assets
tsc -p tsconfig.json
cp public/index.html dist/index.html
cp public/app.css public/icon.svg dist/assets/
echo "built web/dist"
