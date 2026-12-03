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

Re-publishes ltsboot artifacts (`io.github.ltsboot.*:<artifactId>:X.Y.Z.N`, see ADR-000/ADR-002/ADR-016) to a private Maven
repository (Nexus / Artifactory) under the **original** coordinates `org.springframework[.boot|.security|.kafka]:<artifactId>:X.Y.Z.N`,
so an organization can adopt the fork by changing only the version number.

Python 3 standard library only; the `gpg` binary is needed only for signing. A containerized runner is provided.

```
./relocator.sh relocate --source /work/in --dest /work/out [--version 5.3.39.1] \
    [--sign-key KEYID --gpg-home DIR --gpg-passphrase-file FILE]
LTS_DEPLOY_USER=... LTS_DEPLOY_PASSWORD=... ./relocator.sh --network net deploy --repo-dir /work/out --url https://nexus/repository/releases
```

* `relocate`: walks a Maven repository layout (any `groupId` listed in `mapping.json`), rewrites every POM
  (`<parent>`, `<dependency>`, `<dependencyManagement>`, `<exclusion>`, plugins, the project itself) and Gradle `.module`
  files, preserves POM formatting and comments, copies jars/sources/javadoc **byte-for-byte** (except jars containing
  `META-INF/maven/plugin.xml` or mapped `META-INF/maven/<g>/<a>/pom.{properties,xml}`, where only those Maven descriptors
  are rewritten and every other entry stays byte-identical), drops stale
  `.asc`/checksums, regenerates `.md5/.sha1/.sha256/.sha512` and optionally writes `.asc` signatures.
  Properties (`${project.version}`) are left alone; third-party coordinates are never touched.
* `relocate --reverse [--version-map 5.3.39=5.3.39.1]`: the inverse (original groupIds -> public groupIds, version
  mapped). Only artifacts present in the input are rewritten. Used to synthesize test input from Maven Central.
* `deploy`: HTTP PUT of every file (checksums and signatures included) with Basic auth. Release repositories must
  allow the upload; an existing release is not overwritten unless the repository allows redeploy.
* `relocate --reverse --pom-metadata ltsboot-metadata.json --version 5.3.39.1 --version 5.7.14.1 --version 2.7.18.1 --version 2.8.11.1`: the
  Maven Central staging step. Pass every line of a release in one run so cross-line references pointing at relocated
  versions (Boot -> Framework 5.3.39.1) are mapped while references to upstream versions (e.g. Kafka -> Framework 5.3.24)
  stay untouched; the project metadata (name, description, url, organization, developers, scm, issueManagement) is
  replaced with the ltsboot values, licenses are kept.
* `sign --repo-dir DIR [--sign-key ...]`: checksums (+ `.asc`) for every file of a layout (e.g. the `lts-bom` POMs).
* `bundle --repo-dir DIR --out X.zip [--allow-unsigned]`: checks the Central Portal requirements (POM metadata, `-sources`/
  `-javadoc` jars for non-pom packaging, md5/sha1, `.asc`, no SNAPSHOT) and writes the upload zip.
* `central-upload --bundle X.zip --name N [--publishing-type USER_MANAGED]` / `central-status --id ID`: Central Portal
  Publisher API with `LTS_CENTRAL_USER`/`LTS_CENTRAL_TOKEN`. USER_MANAGED (default) means a human must click Publish.
* `fetch`: helper that downloads pom/jar/sources (+ upstream `.sha1`) from a repository (default Maven Central).
* `mapping.json`: public groupId -> original groupId (derived from ADR-002).

Tests: `tests/test_relocator.py` (unit) and `it/run-it.sh` (end-to-end with a throwaway Nexus 3 + JDK 8 Maven app, Docker only).
The GPG home must be on a filesystem that supports unix sockets (not a macOS/Docker bind mount).

Limitations: see `docs`-level notes in the T-8.1 report; notably Boot/Security POMs that depend on `org.springframework:*`
external coordinates (ADR-002 section 6) are kept as they are.
