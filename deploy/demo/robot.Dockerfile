FROM ubuntu:24.04 AS build

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    clang build-essential libmosquitto-dev libcjson-dev qt6-base-dev pkg-config \
    jq curl unzip python3 python3-pip python3-venv ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY . /src
RUN python3 -m venv robot/.venv \
    && robot/.venv/bin/pip install --no-cache-dir --upgrade pip \
    && robot/tools/setup_mujoco.sh \
    && make -C robot

FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    libmosquitto1 libcjson1 libqt6widgets6 libqt6gui6 libqt6core6t64 \
    libgl1 curl unzip ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10002 --create-home robot
WORKDIR /sim
COPY --from=build /src/build/bin/robot_client /sim/robot_client
COPY --from=build /src/robot/third_party/mujoco /sim/mujoco
COPY --from=build /src/maps /sim/maps
ENV LD_LIBRARY_PATH=/sim/mujoco/lib
USER robot
ENTRYPOINT ["/sim/robot_client"]
