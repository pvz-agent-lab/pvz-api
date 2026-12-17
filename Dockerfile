FROM debian:trixie-slim
RUN dpkg --add-architecture i386 && apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends wine32:i386 wine xvfb xauth xdotool x11-utils ffmpeg g++-mingw-w64-i686-posix unzip ca-certificates python3 fonts-dejavu-core
