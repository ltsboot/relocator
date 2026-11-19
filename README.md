<!--
  Copyright 2026 the ltsboot contributors.
  SPDX-License-Identifier: Apache-2.0
-->
# lts-relocator

This repository holds the two consumption tools of ltsboot:
- **`lts_relocator.py`** (this page): republish to an internal Nexus/Artifactory under the original coordinates.
- **[`gradle-plugin/`](gradle-plugin/README.md)**: Gradle settings plugin `io.github.ltsboot.substitution` that substitutes
  `org.springframework*` with `io.github.ltsboot.*` when consuming straight from Maven Central.

ltsboot is an independent project, not affiliated with, endorsed by or sponsored by Broadcom Inc. or VMware.

Re-publishes ltsboot artifacts (`io.github.ltsboot.*:<artifactId>:X.Y.Z.N`, see ADR-000/ADR-002) to a private Maven
repository (Nexus / Artifactory) under the **original** coordinates `org.springframework[.boot|.security]:<artifactId>:X.Y.Z.N`,
so an organization can adopt the fork by changing only the version number.

Python 3 standard library only; the `gpg` binary is needed only for signing. A containerized runner is provided.

```
./relocator.sh relocate --source /work/in --dest /work/out [--version 5.3.39.1] \
    [--sign-key KEYID --gpg-home DIR --gpg-passphrase-file FILE]
LTS_DEPLOY_USER=... LTS_DEPLOY_PASSWORD=... ./relocator.sh --network net deploy --repo-dir /work/out --url https://nexus/repository/releases
```

* `relocate`: walks a Maven repository layout (any `groupId` listed in `mapping.json`), rewrites every POM
  (`<parent>`, `<dependency>`, `<dependencyManagement>`, `<exclusion>`, plugins, the project itself) and Gradle `.module`
  files, preserves POM formatting and comments, copies jars/sources/javadoc **byte-for-byte**, drops stale
  `.asc`/checksums, regenerates `.md5/.sha1/.sha256/.sha512` and optionally writes `.asc` signatures.
  Properties (`${project.version}`) are left alone; third-party coordinates are never touched.
* `relocate --reverse [--version-map 5.3.39=5.3.39.1]`: the inverse (original groupIds -> public groupIds, version
  mapped). Only artifacts present in the input are rewritten. Used to synthesize test input from Maven Central.
* `deploy`: HTTP PUT of every file (checksums and signatures included) with Basic auth. Release repositories must
  allow the upload; an existing release is not overwritten unless the repository allows redeploy.
* `fetch`: helper that downloads pom/jar/sources (+ upstream `.sha1`) from a repository (default Maven Central).
* `mapping.json`: public groupId -> original groupId (derived from ADR-002).

Tests: `tests/test_relocator.py` (unit) and `it/run-it.sh` (end-to-end with a throwaway Nexus 3 + JDK 8 Maven app, Docker only).
The GPG home must be on a filesystem that supports unix sockets (not a macOS/Docker bind mount).

Limitations: see `docs`-level notes in the T-8.1 report; notably Boot/Security POMs that depend on `org.springframework:*`
external coordinates (ADR-002 section 6) are kept as they are.
