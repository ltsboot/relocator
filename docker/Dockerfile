# Copyright 2026 the ltsboot contributors.
# SPDX-License-Identifier: Apache-2.0
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends gnupg && rm -rf /var/lib/apt/lists/*
WORKDIR /work
ENTRYPOINT ["python3", "-I", "/opt/lts-relocator/lts_relocator.py"]
