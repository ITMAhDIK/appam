FROM eclipse-temurin:17-jdk-jammy

ARG ANDROID_CMDLINE_TOOLS_REV=15859902
ARG ANDROID_CMDLINE_TOOLS_SHA256=4e4c464f145a7512b57d088ac6c278c03c9eea610886b35a5e0804e74eedf583

ENV ANDROID_HOME=/opt/android-sdk \
    ANDROID_SDK_ROOT=/opt/android-sdk \
    ANDROID_AVD_HOME=/data/avd \
    ANDROID_USER_HOME=/data/android-user \
    ANDROID_EMULATOR_HOME=/data/android-user \
    PATH=/opt/venv/bin:/opt/android-sdk/cmdline-tools/latest/bin:/opt/android-sdk/platform-tools:/opt/android-sdk/emulator:/opt/android-sdk/build-tools/36.0.0:/usr/local/bin:${PATH} \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    ANDROID_RUNTIME_DATA_DIR=/data

RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 python3-pip python3-venv ca-certificates curl unzip zip bash coreutils \
      libasound2 libnss3 libx11-6 libxcomposite1 libxcursor1 libxi6 libxtst6 \
      libxrandr2 libxdamage1 libxfixes3 libxrender1 libxext6 libxkbcommon0 \
      libglib2.0-0 libdbus-1-3 libfontconfig1 libgl1 libpulse0 libstdc++6 \
      libgcc-s1 libbz2-1.0 liblzma5 libz1 libxcb1 libxcb-render0 libxcb-shape0 \
      libxcb-xfixes0 libxcb-randr0 libxcb-shm0 libxcb-icccm4 libxcb-image0 \
      libxcb-keysyms1 libxcb-xkb1 libxcb-xinerama0 libxcb-cursor0 libxcb-util1 \
      libxcb-dri3-0 libxcb-glx0 libxcb-present0 libxshmfence1 \
    && rm -rf /var/lib/apt/lists/*

RUN mkdir -p "${ANDROID_HOME}/cmdline-tools" /tmp/android-tools \
    && curl -fsSL "https://dl.google.com/android/repository/commandlinetools-linux-${ANDROID_CMDLINE_TOOLS_REV}_latest.zip" -o /tmp/android-tools.zip \
    && echo "${ANDROID_CMDLINE_TOOLS_SHA256}  /tmp/android-tools.zip" | sha256sum -c - \
    && unzip -q /tmp/android-tools.zip -d /tmp/android-tools \
    && mv /tmp/android-tools/cmdline-tools "${ANDROID_HOME}/cmdline-tools/latest" \
    && yes | "${ANDROID_HOME}/cmdline-tools/latest/bin/sdkmanager" --sdk_root="${ANDROID_HOME}" --licenses >/dev/null \
    && "${ANDROID_HOME}/cmdline-tools/latest/bin/sdkmanager" --sdk_root="${ANDROID_HOME}" \
       "platform-tools" "platforms;android-35" "build-tools;36.0.0" \
       "emulator" "system-images;android-35;google_apis;x86_64" \
    && rm -rf /tmp/android-tools /tmp/android-tools.zip \
    && chmod -R a+rX "${ANDROID_HOME}"

WORKDIR /app
COPY requirements.txt .
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt
COPY app.py ./app.py
RUN mkdir -p /data/avd /data/android-user /data/sessions && chmod 0777 /data /data/avd /data/android-user /data/sessions

EXPOSE 8008
CMD ["sh","-c","uvicorn app:app --host 0.0.0.0 --port 8008"]
