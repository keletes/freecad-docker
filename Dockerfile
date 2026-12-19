FROM ubuntu:noble

ARG DEBIAN_FRONTEND=noninteractive
ARG TZ=Europe/Berlin
ARG FREECAD_VERSION=26.3
ARG TARGETARCH

ENV FREECAD_PATH=/usr/lib

# Single layer: download, extract, install and clean up, so the AppImage and
# squashfs-root are never stored in any image layer.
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
    cp -rf ./squashfs-root/usr /; \
    rm -rf ./squashfs-root; \
    apt remove -y curl; \
    rm -rf /var/lib/apt/lists/*

# Static FCStd checker (stdlib only): `import fcstd_check` from FreeCAD's Python, or
# `fcstd-check <file>...` (JSON on stdout, exit 1 on findings). See README.
COPY fcstd_check/fcstd_check.py /tmp/fcstd_check.py
COPY fcstd_check/fcstd-check /usr/local/bin/fcstd-check
# Install into the site-packages of the Python bundled with FreeCAD (its minor version changes per release).
RUN SP=$(/usr/bin/python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])') \
    && mkdir -p "$SP" && mv /tmp/fcstd_check.py "$SP/" && echo "$SP"
# Fail the build if the wrapper or FreeCAD's own Python cannot run the module.
RUN fcstd-check /dev/null | grep -q "not a readable zip" \
    && freecadcmd -c "import sys, fcstd_check; sys.__stdout__.write('FCSTD_IMPORT_OK\\n')" 2>&1 | grep -q FCSTD_IMPORT_OK

CMD ["xvfb-run", "freecad"]
