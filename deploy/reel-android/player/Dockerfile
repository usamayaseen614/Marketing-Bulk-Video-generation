FROM reel-android-api-ready:poc
RUN apt-get update && apt-get install -y --no-install-recommends openjdk-17-jdk-headless && rm -rf /var/lib/apt/lists/*
RUN sdkmanager 'platforms;android-30' 'build-tools;34.0.0'
WORKDIR /src
COPY AndroidManifest.xml Player.java build.sh ./
ENTRYPOINT ["bash", "/src/build.sh"]
