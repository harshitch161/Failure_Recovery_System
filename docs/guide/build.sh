#!/usr/bin/env bash
# Render docs/guide/guide.html to docs/RescueAI-Explained.pdf with headless Chrome/Chromium.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
# On Windows (Git Bash) Chrome needs native paths.
if command -v cygpath >/dev/null 2>&1; then here="$(cygpath -m "$here")"; fi
chrome="${CHROME:-$(command -v google-chrome || command -v chromium || command -v chromium-browser || echo "/c/Program Files/Google/Chrome/Application/chrome.exe")}"
"$chrome" --headless=new --disable-gpu --no-pdf-header-footer \
  --print-to-pdf="$here/../RescueAI-Explained.pdf" "file:///${here#/}/guide.html"
echo "wrote docs/RescueAI-Explained.pdf"
