#!/bin/zsh
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"
exec /usr/bin/env python3 "${0:A:h}/Scanner Files/scan_presets.py" "$@"
