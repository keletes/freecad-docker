FROM ubuntu:noble

LABEL org.opencontainers.image.source=https://github.com/keletes/freecad-docker \
      org.opencontainers.image.description="FreeCAD running under XVFB"

ARG DEBIAN_FRONTEND=noninteractive
ARG TZ=Europe/Berlin
ARG FREECAD_VERSION=26.3
ARG TARGETARCH

ENV FREECAD_PATH=/usr/lib

# Single layer: download, extract, install and clean up, so the AppImage and
# squashfs-root are never stored in any image layer.
# The AppImage extracts directories with mode 700: chmod before copying, or only
# root can use FreeCAD and its Python.
RUN set -e; \
    apt update && apt install -y curl xvfb; \
    ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone; \
    case "$TARGETARCH" in \
      amd64) FC_ARCH=x86_64 ;; \
      arm64|aarch64) FC_ARCH=aarch64 ;; \
      *) echo "unsupported arch: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    curl -L https://github.com/FreeCAD/FreeCAD/releases/download/${FREECAD_VERSION}/FreeCAD_${FREECAD_VERSION}-Linux-${FC_ARCH}.AppImage > FreeCAD.AppImage; \
    chmod a+x ./FreeCAD.AppImage; \
    ./FreeCAD.AppImage --appimage-extract; \
    rm -rf ./FreeCAD.AppImage ./squashfs-root/usr/share/X11/xkb; \
    chmod -R a+rX ./squashfs-root/usr; \
    cp -rf ./squashfs-root/usr /; \
    rm -rf ./squashfs-root; \
    apt remove -y curl; \
    rm -rf /var/lib/apt/lists/*

# Static FCStd checker (stdlib only): `import fcstd_check` from FreeCAD's Python, or
# `fcstd-check <file>...` (JSON on stdout, exit 1 on findings). `import fcstd_materials` opens and
# saves files with unknown materials without losing objects (needs FreeCAD). See README.
COPY fcstd_check/fcstd_check.py /tmp/fcstd_check.py
COPY fcstd_check/fcstd-check /usr/local/bin/fcstd-check
COPY fcstd_materials/fcstd_materials.py /tmp/fcstd_materials.py
# Install into the site-packages of the Python bundled with FreeCAD (its minor version changes per release).
RUN SP=$(/usr/bin/python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])') \
    && mkdir -p "$SP" && mv /tmp/fcstd_check.py /tmp/fcstd_materials.py "$SP/" && echo "$SP"
# Fail the build if the wrapper or FreeCAD's own Python cannot run the module.
RUN fcstd-check /dev/null | grep -q "not a readable zip" \
    && freecadcmd -c "import sys, fcstd_check; sys.__stdout__.write('FCSTD_IMPORT_OK\\n')" 2>&1 | grep -q FCSTD_IMPORT_OK \
    && freecadcmd -c "import sys, Materials, fcstd_materials; Materials.MaterialManager().getMaterial(fcstd_materials.DEFAULT_MATERIAL); sys.__stdout__.write('MATERIALS_IMPORT_OK\\n')" 2>&1 | grep -q MATERIALS_IMPORT_OK
# Fail the build if a non-root user cannot read the installed files or use FreeCAD.
RUN UNREADABLE=$(find /usr ! -type l ! -perm -o+r -print) && [ -z "$UNREADABLE" ] \
    || { echo "$UNREADABLE" | head; exit 1; }
# A uid without a passwd entry needs HOME and FREECAD_USER_HOME (see README).
RUN --mount=type=tmpfs,target=/tmp \
    HOME=/tmp FREECAD_USER_HOME=/tmp setpriv --reuid=10001 --regid=10001 --clear-groups \
    /usr/bin/python -c "import os, sys; sys.path.append(os.environ['FREECAD_PATH']); import FreeCAD"

CMD ["xvfb-run", "freecad"]
