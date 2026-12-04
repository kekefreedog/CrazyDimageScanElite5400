#!/bin/sh
# Build the components used by the macOS launcher. Accept a local SANE tarball for offline builds.
set -eu
project_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
software="$project_dir/Scanner Files/Software"
driver="$project_dir/Scanner Files/Driver"
python="$(brew --prefix python@3.11)/bin/python3.11"
jpeg="$(brew --prefix jpeg-turbo)"
"$python" -m venv "$software/dust-env"
"$software/dust-env/bin/python" -m pip install 'numpy==2.4.6' 'opencv-python-headless==5.1.0.95'

stage=$(mktemp -d "$software/.setup.XXXXXXXX")
trap 'rm -rf "$stage"' EXIT
xcrun clang -O2 -fobjc-arc -framework Foundation -framework CoreGraphics -framework CoreText \
    -framework ImageIO -I"$jpeg/include" -L"$jpeg/lib" "$software/contact_sheet.m" \
    -ljpeg -o "$stage/minolta-contact-sheet"
# Export the host's linear sRGB profile for Little CMS.
xcrun swift - "$stage/Linear sRGB.icc" <<'SWIFT'
import CoreGraphics
import Foundation
guard let space = CGColorSpace(name: CGColorSpace.linearSRGB),
      let profile = space.copyICCData() else { exit(1) }
try (profile as Data).write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
SWIFT
"$driver/build.sh" "$@"
mv -f "$stage/minolta-contact-sheet" "$software/minolta-contact-sheet"
mv -f "$stage/Linear sRGB.icc" "$software/Linear sRGB.icc"
mkdir -p "$project_dir/Scanner Files/Official Minolta/Profiles"
printf '%s\n' 'Build complete. See README.md for the Minolta firmware and profiles.'
