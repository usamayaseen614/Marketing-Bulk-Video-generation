#!/bin/bash
set -eu
export DISPLAY=:88
test -c /dev/kvm
# This volume also carries the Instagram installation and signed-in Android profile.
avd_config=/root/.android/avd/reel.avd/config.ini
test -f "$avd_config"
# Match the recorder's logical display so the framebuffer and touch coordinates align.
sed -i -E 's/^hw.keyboard *=.*/hw.keyboard = yes/; s/^hw.lcd.width *=.*/hw.lcd.width = 720/; s/^hw.lcd.height *=.*/hw.lcd.height = 1900/' "$avd_config"
rm -f /tmp/.X88-lock /tmp/.X11-unix/X88
Xvfb :88 -screen 0 1000x1400x24 -nolisten tcp &
for i in {1..30}; do [ -S /tmp/.X11-unix/X88 ] && break; sleep 1; done
x11vnc -display :88 -localhost -forever -shared -nopw -rfbport 5900 &
websockify --web /usr/share/novnc 6080 127.0.0.1:5900 &
# Only the worker network can reach this daemon. The emulator registers on localhost.
adb -a -P 5037 nodaemon server &
for i in {1..30}; do (echo >/dev/tcp/127.0.0.1/5037) 2>/dev/null && break; sleep 1; done
exec emulator -avd reel -port 5554 -grpc 8554 -accel on -cores 4 -memory 4096 -feature -Vulkan \
  -gpu swiftshader -no-boot-anim -no-audio -no-snapshot -no-skin -no-metrics \
  -camera-back none -camera-front none
