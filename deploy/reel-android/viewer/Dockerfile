ARG ANDROID_IMAGE=reel-android-api-ready:poc
FROM ${ANDROID_IMAGE} AS emulator
RUN apt-get update && apt-get install -y --no-install-recommends openjdk-17-jdk-headless && rm -rf /var/lib/apt/lists/*
RUN sdkmanager 'platforms;android-30' 'build-tools;34.0.0'
WORKDIR /build
COPY SelectAll.java .
RUN javac -source 8 -target 8 -bootclasspath "$ANDROID_HOME/platforms/android-30/android.jar" SelectAll.java && \
    "$ANDROID_HOME/build-tools/34.0.0/d8" --min-api 30 --lib "$ANDROID_HOME/platforms/android-30/android.jar" --output select-all.jar SelectAll.class

FROM python:3.12-slim
WORKDIR /viewer
RUN apt-get update && apt-get install -y --no-install-recommends adb && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir grpcio-tools pillow starlette 'uvicorn[standard]'
COPY --from=emulator /opt/android/emulator/lib/emulator_controller.proto .
RUN python -m grpc_tools.protoc -I. --python_out=. --grpc_python_out=. emulator_controller.proto
COPY --from=emulator /build/select-all.jar .
COPY server.py index.html ./
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "6081", "--no-access-log"]
