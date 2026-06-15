# Playwright base already ships Chromium + all its runtime deps + python.
FROM mcr.microsoft.com/playwright/python:v1.49.0-jammy

ENV DEBIAN_FRONTEND=noninteractive \
    DISPLAY=:99 \
    PROFILE_DIR=/data/profile

# Xvfb (virtual display) + a tiny WM + VNC + noVNC so the user can log in by hand
# the first time (and to solve a captcha if Generac ever shows one).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        xvfb x11vnc fluxbox novnc websockify ca-certificates jq \
    && rm -rf /var/lib/apt/lists/*

# The playwright/python base ships the Chromium binaries (under /ms-playwright)
# but NOT the python package — install it pinned to the image's browser build.
RUN pip install --no-cache-dir playwright==1.49.0

COPY run.sh /run.sh
COPY refresher.py /refresher.py
RUN chmod +x /run.sh

CMD [ "/run.sh" ]
