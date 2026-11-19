<!--
  Copyright 2026 the ltsboot contributors.
  SPDX-License-Identifier: Apache-2.0
-->
# lts-gradle-plugin

Gradle **settings** plugin `io.github.ltsboot.substitution`. It makes an application that declares
`org.springframework:*`, `org.springframework.boot:*` or `org.springframework.security:*` (directly or transitively)
resolve the ltsboot artifacts instead (ADR-000 / ADR-002), without touching any build script:

| Requested group | Replaced by | Version taken from |
|---|---|---|
| `org.springframework` | `io.github.ltsboot.framework` | `frameworkVersion` (e.g. `5.3.39.1`) |
| `org.springframework.boot` | `io.github.ltsboot.boot` | `bootVersion` (e.g. `2.7.18.1`) |
| `org.springframework.security` | `io.github.ltsboot.security` | `securityVersion` (e.g. `5.7.14.1`) |

The artifactId never changes (same table as `repos/lts-relocator/mapping.json`). Only these three exact groups are
rewritten; `org.springframework.data`, `.kafka`, `.cloud`, ... are not part of the fork and are left alone. Each version is
optional: a line without a version is not substituted.

## Usage (`settings.gradle`)

```groovy
pluginManagement {
    repositories { gradlePluginPortal(); mavenCentral() }   // or your internal mirror
}
plugins {
    id 'io.github.ltsboot.substitution' version '<plugin version>'
}
ltsboot {
    frameworkVersion = '5.3.39.1'
    bootVersion      = '2.7.18.1'
    securityVersion  = '5.7.14.1'
}
```

Kotlin DSL: `configure<io.github.ltsboot.gradle.LtsbootExtension> { frameworkVersion = "5.3.39.1" }` (or the `ltsboot { }`
accessor generated for the settings script). The plugin registers, for every project, a
`resolutionStrategy.eachDependency` action on all configurations **and** on the project's `buildscript` configurations,
using `DependencyResolveDetails.useTarget("<ltsGroup>:<artifactId>:<version>")` (available since Gradle 4; the plugin
targets 6.8+). The configured version always wins over the requested one, also for transitive dependencies, so the
Boot/Security POMs that still point at `org.springframework:*` (ADR-002 section 6) end up on the fork too.

The ltsboot artifacts must be resolvable: either Maven Central (public groupIds) or your own repository.

## Spring Boot Gradle plugin itself (plugin resolution)

`org.springframework.boot` the *Gradle plugin* (`org.springframework.boot:spring-boot-gradle-plugin`, plugin id
`org.springframework.boot`) is resolved by Gradle's plugin machinery, **before** this settings plugin can act on it, so it
is not substituted by `ltsboot { }`. Substitute it in `pluginManagement` (the settings file, same place, before `plugins {}`
of the build); the plugin is published under the ltsboot groupId as an ordinary artifact:

```groovy
pluginManagement {
    resolutionStrategy {
        eachPlugin {
            if (requested.id.id == 'org.springframework.boot') {
                useModule("io.github.ltsboot.boot:spring-boot-gradle-plugin:2.7.18.1")
            }
        }
    }
    repositories { mavenCentral(); gradlePluginPortal() }
}
```

(In a build that uses `buildscript { dependencies { classpath 'org.springframework.boot:spring-boot-gradle-plugin:2.7.18' } }`
the buildscript classpath **is** covered by this plugin, because the plugin adds the substitution to the buildscript
configurations of every project; the plugin must then be applied in `settings.gradle`, which is evaluated first.)
The plugin marker `org.springframework.boot:org.springframework.boot.gradle.plugin` is not published for the fork, which is why
`useModule` is needed.

## `io.spring.dependency-management` and the Boot BOM

The standard Boot 2.7 setup (`id("org.springframework.boot")` + `id("io.spring.dependency-management")`, dependencies and
`mavenBom("org.springframework.boot:spring-boot-dependencies:<v>")` with the **original** coordinates) works unchanged with this
plugin (apart from the `useModule` for the Boot Gradle plugin above).

Why it needs special handling: `io.spring.dependency-management` (and the Boot plugin's implicit
`org.springframework.boot:spring-boot-dependencies:<plugin version>` import) resolve BOM POMs in *detached* configurations, which
`Configuration.all {}` never reaches (there is no public hook for them), and the plugin matches the resolved POM back to its import by
`group:artifact`, so any resolution-time redirect (`eachDependency`, dependency substitution, module replacement, a
`DependencyResolutionListener`) makes it fail with a `NullPointerException`. Evaluated and rejected for that reason; the plugin instead
rewrites the dependency-management plugin's list of imported BOMs before it resolves anything
(`DependencyManagementBomRewriter`): `org.springframework[.boot|.security]:<bom>:<v>` becomes
`io.github.ltsboot.<line>:<bom>:<configured version>`, in `afterEvaluate` of every project that applies the plugin and as a safety net
before each configuration is resolved. Third-party versions then come from the ltsboot Boot BOM (same as Maven), and the
substitution rules above supply the versions of the three fork groups.

Constraints:

* The BOM list is dependency-management plugin **internals** (`DependencyManagementContainer` / `DependencyManagement.importedBoms`),
  accessed by reflection; tested with 1.0.15.RELEASE on Gradle 6.8.3, 7.6.3 and 8.5 and checked against the 1.1.4 sources. If the
  structure is not found the plugin logs a warning and changes nothing; then import the fork BOM explicitly
  (`mavenBom("io.github.ltsboot.boot:spring-boot-dependencies:2.7.18.1")`) and, because the Boot plugin's own import stays on the
  original coordinates, prefer the native workaround below.
* Only BOM imports made through `dependencyManagement { imports { mavenBom ... } }` / the Boot plugin are redirected; other detached
  configurations created by third-party plugins with `org.springframework*` coordinates are not.
* The ltsboot BOM must be resolvable and consistent: the Boot BOM of the fork has to point at the fork's own Security/Framework BOMs
  (T-REL-1 tracks `spring-security.version`).
* Workaround without dependency-management (always works, no reflection): drop `io.spring.dependency-management` and use
  `implementation(platform("io.github.ltsboot.boot:spring-boot-dependencies:2.7.18.1"))`.

## Limitations

* Gradle 6.8+; JDK 8+ (bytecode level 8). Gradle 6.8.3 (JDK 8), 7.6.3 and 8.5 are exercised by the tests (the
  dependency-management test downloads `io.spring.dependency-management` from the Gradle plugin portal).
* Substitution is a resolution rule, not a rewrite of published metadata: consumers of *your* published artifacts still see
  whatever coordinates your own POM/module declares.
* Version alignment between lines (e.g. Boot 2.7.18.1 needs Framework 5.3.39.x) is the user's responsibility; set all lines.
* Not published anywhere (no human gate passed); `publishToMavenLocal`/`gradlePlugin` marker generation is configured, nothing
  is pushed.

## Tests

TestKit functional tests, Docker only (the fixtures are fake `file://` repositories generated by the test, not the relocator):

```
docker/run-tests.sh gradle:7.6.3-jdk17 current,8.5
docker/run-tests.sh gradle:7.6.3-jdk8  6.8.3,7.6.3
```
