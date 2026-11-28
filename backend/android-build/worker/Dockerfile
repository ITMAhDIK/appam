FROM eclipse-temurin:17-jdk-jammy

ARG ANDROID_CMDLINE_TOOLS_REV=15859902
ARG ANDROID_CMDLINE_TOOLS_SHA256=4e4c464f145a7512b57d088ac6c278c03c9eea610886b35a5e0804e74eedf583
ARG GRADLE_VERSION=9.6.0

ENV ANDROID_HOME=/opt/android-sdk \
    ANDROID_SDK_ROOT=/opt/android-sdk \
    PATH=/opt/gradle/gradle-${GRADLE_VERSION}/bin:/opt/android-sdk/cmdline-tools/latest/bin:/opt/android-sdk/platform-tools:${PATH} \
    GRADLE_USER_HOME=/tmp/gradle \
    HOME=/tmp/home

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl unzip zip bash coreutils \
    && rm -rf /var/lib/apt/lists/*

RUN mkdir -p "${ANDROID_HOME}/cmdline-tools" /tmp/android-tools \
    && curl -fsSL "https://dl.google.com/android/repository/commandlinetools-linux-${ANDROID_CMDLINE_TOOLS_REV}_latest.zip" -o /tmp/android-tools.zip \
    && echo "${ANDROID_CMDLINE_TOOLS_SHA256}  /tmp/android-tools.zip" | sha256sum -c - \
    && unzip -q /tmp/android-tools.zip -d /tmp/android-tools \
    && mv /tmp/android-tools/cmdline-tools "${ANDROID_HOME}/cmdline-tools/latest" \
    && yes | "${ANDROID_HOME}/cmdline-tools/latest/bin/sdkmanager" --sdk_root="${ANDROID_HOME}" --licenses >/dev/null \
    && "${ANDROID_HOME}/cmdline-tools/latest/bin/sdkmanager" --sdk_root="${ANDROID_HOME}" \
       "platform-tools" "platforms;android-36" "build-tools;36.0.0" \
    && rm -rf /tmp/android-tools /tmp/android-tools.zip

RUN curl -fsSL "https://services.gradle.org/distributions/gradle-${GRADLE_VERSION}-bin.zip" -o /tmp/gradle.zip \
    && curl -fsSL "https://services.gradle.org/distributions/gradle-${GRADLE_VERSION}-bin.zip.sha256" -o /tmp/gradle.sha256 \
    && echo "$(cat /tmp/gradle.sha256)  /tmp/gradle.zip" | sha256sum -c - \
    && mkdir -p /opt/gradle \
    && unzip -q /tmp/gradle.zip -d /opt/gradle \
    && rm -f /tmp/gradle.zip /tmp/gradle.sha256 \
    && chmod -R a+rX /opt/gradle "${ANDROID_HOME}"

RUN groupadd --gid 10001 appam \
    && useradd --uid 10001 --gid 10001 --home-dir /tmp/home --no-create-home appam \
    && mkdir -p /tmp/home /tmp/gradle \
    && chown -R 10001:10001 /tmp/home /tmp/gradle

COPY --chown=10001:10001 appam-build-worker /usr/local/bin/appam-build-worker
RUN chmod 0555 /usr/local/bin/appam-build-worker

USER 10001:10001
WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/appam-build-worker"]
