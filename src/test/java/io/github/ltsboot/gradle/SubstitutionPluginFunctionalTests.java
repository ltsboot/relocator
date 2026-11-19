/*
 * Copyright 2026 the ltsboot contributors.
 * SPDX-License-Identifier: Apache-2.0
 */

package io.github.ltsboot.gradle;

import java.io.IOException;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.List;
import java.util.jar.JarEntry;
import java.util.jar.JarOutputStream;
import java.util.stream.Collectors;

import org.gradle.testkit.runner.BuildResult;
import org.gradle.testkit.runner.GradleRunner;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.MethodSource;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * TestKit tests against file:// fixture repositories: the "original" repository holds
 * {@code org.springframework:*:5.3.39} and a third-party library that depends on it transitively; the "lts" repository
 * holds {@code io.github.ltsboot.*} fixtures. The jars are fake (one marker class entry each).
 */
class SubstitutionPluginFunctionalTests {

	@TempDir
	Path tmp;

	static List<String> gradleVersions() {
		return Arrays.asList(System.getProperty("ltsboot.test.gradleVersions", "current").split(","));
	}

	private void artifact(Path repo, String group, String artifact, String version, String deps, String classEntry)
			throws IOException {
		Path dir = repo.resolve(group.replace('.', '/')).resolve(artifact).resolve(version);
		Files.createDirectories(dir);
		String pom = "<project xmlns=\"http://maven.apache.org/POM/4.0.0\"><modelVersion>4.0.0</modelVersion>"
				+ "<groupId>" + group + "</groupId><artifactId>" + artifact + "</artifactId><version>" + version
				+ "</version><dependencies>" + deps + "</dependencies></project>";
		Files.write(dir.resolve(artifact + "-" + version + ".pom"), pom.getBytes(StandardCharsets.UTF_8));
		try (OutputStream out = Files.newOutputStream(dir.resolve(artifact + "-" + version + ".jar"));
				JarOutputStream jar = new JarOutputStream(out)) {
			jar.putNextEntry(new JarEntry(classEntry));
			jar.write(new byte[] { (byte) 0xCA, (byte) 0xFE, (byte) 0xBA, (byte) 0xBE });
			jar.closeEntry();
		}
	}

	private static String dep(String group, String artifact, String version) {
		return "<dependency><groupId>" + group + "</groupId><artifactId>" + artifact + "</artifactId><version>"
				+ version + "</version></dependency>";
	}

	private void fixtures() throws IOException {
		Path orig = this.tmp.resolve("orig-repo");
		Path lts = this.tmp.resolve("lts-repo");
		String o = "org.springframework";
		String l = "io.github.ltsboot.framework";
		artifact(orig, o, "spring-jcl", "5.3.39", "", "org/springframework/jcl/Marker.class");
		artifact(orig, o, "spring-core", "5.3.39", dep(o, "spring-jcl", "5.3.39"), "org/springframework/core/Marker.class");
		artifact(orig, o, "spring-context", "5.3.39", dep(o, "spring-core", "5.3.39"),
				"org/springframework/context/Marker.class");
		artifact(orig, "org.example", "thirdparty", "1.0", dep(o, "spring-core", "5.3.39"), "org/example/ThirdParty.class");
		artifact(orig, "org.springframework.boot", "spring-boot", "2.7.18", dep(o, "spring-core", "5.3.39"),
				"org/springframework/boot/Marker.class");
		artifact(orig, "org.springframework.data", "spring-data-commons", "2.7.18", "",
				"org/springframework/data/Marker.class");
		artifact(lts, l, "spring-jcl", "5.3.39.1", "", "org/springframework/jcl/Marker.class");
		artifact(lts, l, "spring-core", "5.3.39.1", dep(l, "spring-jcl", "5.3.39.1"), "org/springframework/core/Marker.class");
		artifact(lts, l, "spring-context", "5.3.39.1", dep(l, "spring-core", "5.3.39.1"),
				"org/springframework/context/Marker.class");
		// ltsboot Boot POMs still reference the original Framework coordinates (ADR-002 section 6)
		artifact(lts, "io.github.ltsboot.boot", "spring-boot", "2.7.18.1", dep(o, "spring-core", "5.3.39"),
				"org/springframework/boot/Marker.class");
	}

	private String repos() {
		return "repositories {\n  maven { url '" + this.tmp.resolve("lts-repo").toUri() + "' }\n"
				+ "  maven { url '" + this.tmp.resolve("orig-repo").toUri() + "' }\n}\n";
	}

	private static final String REPORT = "task report {\n  doFirst {\n"
			+ "    configurations.runtimeClasspath.resolvedConfiguration.resolvedArtifacts.each { println 'RESOLVED ' + it.moduleVersion.id }\n"
			+ "    def seen = [:]\n"
			+ "    configurations.runtimeClasspath.files.each { f -> new java.util.zip.ZipFile(f).withCloseable { z ->\n"
			+ "      z.entries().each { e -> if (!e.directory) { if (seen.containsKey(e.name)) println 'DUPLICATE ' + e.name + ' in ' + seen[e.name] + ' and ' + f.name; seen[e.name] = f.name } } } }\n"
			+ "    println 'CLASSES ' + seen.size()\n  }\n}\n";

	private BuildResult run(String gradleVersion, String settings, String build, String... args) throws IOException {
		Files.write(this.tmp.resolve("settings.gradle"), settings.getBytes(StandardCharsets.UTF_8));
		Files.write(this.tmp.resolve("build.gradle"), build.getBytes(StandardCharsets.UTF_8));
		Path project = this.tmp.resolve("project");
		Files.createDirectories(project);
		GradleRunner runner = GradleRunner.create().withProjectDir(this.tmp.toFile()).withPluginClasspath()
				.withArguments(args).forwardOutput();
		if (!"current".equals(gradleVersion)) {
			runner.withGradleVersion(gradleVersion);
		}
		return runner.build();
	}

	private static String settings(String ltsboot) {
		return "plugins { id 'io.github.ltsboot.substitution' }\nrootProject.name = 'app'\n" + ltsboot;
	}

	@ParameterizedTest
	@MethodSource("gradleVersions")
	void frameworkIsSubstitutedDirectlyAndTransitively(String gradleVersion) throws IOException {
		fixtures();
		String build = "plugins { id 'java' }\n" + repos() + "dependencies {\n"
				+ "  implementation 'org.springframework:spring-context:5.3.39'\n"
				+ "  implementation 'org.example:thirdparty:1.0'\n}\n" + REPORT;
		BuildResult result = run(gradleVersion, settings("ltsboot { frameworkVersion = '5.3.39.1' }\n"), build, "report",
				"dependencies", "--configuration", "runtimeClasspath", "-q");
		String out = result.getOutput();
		assertThat(out).contains("RESOLVED io.github.ltsboot.framework:spring-context:5.3.39.1",
				"RESOLVED io.github.ltsboot.framework:spring-core:5.3.39.1",
				"RESOLVED io.github.ltsboot.framework:spring-jcl:5.3.39.1", "RESOLVED org.example:thirdparty:1.0");
		assertThat(out).doesNotContain("RESOLVED org.springframework:").doesNotContain("DUPLICATE");
		assertThat(out).contains("CLASSES 4");
		// the dependencies report: no org.springframework artifact remains as a resolved (non "->") node
		List<String> deps = Arrays.stream(out.split("\n")).filter((l) -> l.contains("org.springframework:"))
				.collect(Collectors.toList());
		assertThat(deps).allMatch((l) -> l.contains("-> io.github.ltsboot.framework:"), deps.toString());
	}

	@ParameterizedTest
	@MethodSource("gradleVersions")
	void withoutConfiguredVersionNothingIsSubstituted(String gradleVersion) throws IOException {
		fixtures();
		String build = "plugins { id 'java' }\n" + repos() + "dependencies {\n"
				+ "  implementation 'org.springframework:spring-context:5.3.39'\n}\n" + REPORT;
		BuildResult result = run(gradleVersion, settings(""), build, "report");
		assertThat(result.getOutput()).contains("RESOLVED org.springframework:spring-context:5.3.39")
				.doesNotContain("io.github.ltsboot");
	}

	@ParameterizedTest
	@MethodSource("gradleVersions")
	void onlyConfiguredLinesAreSubstitutedAndOtherSpringGroupsUntouched(String gradleVersion) throws IOException {
		fixtures();
		String build = "plugins { id 'java' }\n" + repos() + "dependencies {\n"
				+ "  implementation 'org.springframework.boot:spring-boot:2.7.18'\n"
				+ "  implementation 'org.springframework.data:spring-data-commons:2.7.18'\n}\n" + REPORT;
		// only the framework line is configured: boot stays original, but its transitive framework dependency moves
		BuildResult result = run(gradleVersion, settings("ltsboot { frameworkVersion = '5.3.39.1' }\n"), build, "report");
		String out = result.getOutput();
		assertThat(out).contains("RESOLVED org.springframework.boot:spring-boot:2.7.18",
				"RESOLVED org.springframework.data:spring-data-commons:2.7.18",
				"RESOLVED io.github.ltsboot.framework:spring-core:5.3.39.1").doesNotContain("DUPLICATE");
	}

	@ParameterizedTest
	@MethodSource("gradleVersions")
	void bootLineAndTransitiveFrameworkAreBothSubstituted(String gradleVersion) throws IOException {
		fixtures();
		String build = "plugins { id 'java' }\n" + repos() + "dependencies {\n"
				+ "  implementation 'org.springframework.boot:spring-boot:2.7.18'\n}\n" + REPORT;
		BuildResult result = run(gradleVersion,
				settings("ltsboot { bootVersion = '2.7.18.1'; frameworkVersion = '5.3.39.1' }\n"), build, "report");
		String out = result.getOutput();
		assertThat(out).contains("RESOLVED io.github.ltsboot.boot:spring-boot:2.7.18.1",
				"RESOLVED io.github.ltsboot.framework:spring-core:5.3.39.1");
		assertThat(out).doesNotContain("RESOLVED org.springframework").doesNotContain("DUPLICATE");
	}

	@ParameterizedTest
	@MethodSource("gradleVersions")
	void appliesToEveryProject(String gradleVersion) throws IOException {
		fixtures();
		Path sub = this.tmp.resolve("sub");
		Files.createDirectories(sub);
		Files.write(sub.resolve("build.gradle"), ("plugins { id 'java' }\n" + repos() + "dependencies {\n"
				+ "  implementation 'org.springframework:spring-core:5.3.39'\n}\n" + REPORT)
						.getBytes(StandardCharsets.UTF_8));
		BuildResult result = run(gradleVersion,
				settings("include 'sub'\nltsboot { frameworkVersion = '5.3.39.1' }\n"), "", ":sub:report");
		assertThat(result.getOutput()).contains("RESOLVED io.github.ltsboot.framework:spring-core:5.3.39.1")
				.doesNotContain("RESOLVED org.springframework:");
	}

	private void bom(Path repo, String group, String artifact, String version, String managedGroup,
			String managedVersion) throws IOException {
		Path dir = repo.resolve(group.replace('.', '/')).resolve(artifact).resolve(version);
		Files.createDirectories(dir);
		StringBuilder managed = new StringBuilder();
		for (String name : new String[] { "spring-jcl", "spring-core", "spring-context" }) {
			managed.append(dep(managedGroup, name, managedVersion));
		}
		managed.append(dep("org.example", "thirdparty", "1.0"));
		String pom = "<project xmlns=\"http://maven.apache.org/POM/4.0.0\"><modelVersion>4.0.0</modelVersion>"
				+ "<groupId>" + group + "</groupId><artifactId>" + artifact + "</artifactId><version>" + version
				+ "</version><packaging>pom</packaging><dependencyManagement><dependencies>" + managed
				+ "</dependencies></dependencyManagement></project>";
		Files.write(dir.resolve(artifact + "-" + version + ".pom"), pom.getBytes(StandardCharsets.UTF_8));
	}

	private static final String DEPENDENCY_MANAGEMENT_PLUGIN = "plugins { id 'java'\n"
			+ "  id 'io.spring.dependency-management' version '1.0.15.RELEASE' }\n";

	/**
	 * The original BOM is NOT in any repository: the only way this build resolves is that the plugin rewrites the
	 * BOM import made by io.spring.dependency-management in its detached configuration. Needs the Gradle plugin portal.
	 */
	@ParameterizedTest
	@MethodSource("gradleVersions")
	void dependencyManagementBomImportIsRedirectedToTheLtsBom(String gradleVersion) throws IOException {
		fixtures();
		bom(this.tmp.resolve("lts-repo"), "io.github.ltsboot.boot", "spring-boot-dependencies", "2.7.18.1",
				"io.github.ltsboot.framework", "5.3.39.1");
		String build = DEPENDENCY_MANAGEMENT_PLUGIN + repos()
				+ "dependencyManagement { imports { mavenBom 'org.springframework.boot:spring-boot-dependencies:2.7.18' } }\n"
				+ "dependencies {\n  implementation 'org.springframework:spring-context'\n"
				+ "  implementation 'org.example:thirdparty'\n}\n" + REPORT;
		BuildResult result = run(gradleVersion,
				settings("ltsboot { frameworkVersion = '5.3.39.1'; bootVersion = '2.7.18.1' }\n"), build, "report");
		String out = result.getOutput();
		assertThat(out).contains("RESOLVED io.github.ltsboot.framework:spring-context:5.3.39.1",
				"RESOLVED io.github.ltsboot.framework:spring-core:5.3.39.1",
				"RESOLVED io.github.ltsboot.framework:spring-jcl:5.3.39.1", "RESOLVED org.example:thirdparty:1.0", "CLASSES 4");
		assertThat(out).doesNotContain("RESOLVED org.springframework").doesNotContain("DUPLICATE");
	}

	/** Control: without a configured ltsboot version the BOM import is left alone (and the absent original fails). */
	@ParameterizedTest
	@MethodSource("gradleVersions")
	void dependencyManagementWithoutLtsbootStillFailsOnTheMissingBom(String gradleVersion) throws IOException {
		fixtures();
		String build = DEPENDENCY_MANAGEMENT_PLUGIN + repos()
				+ "dependencyManagement { imports { mavenBom 'org.springframework.boot:spring-boot-dependencies:2.7.18' } }\n"
				+ "dependencies {\n  implementation 'org.springframework:spring-context'\n}\n" + REPORT;
		// control: without a configured version the BOM is not rewritten, so the (absent) original BOM is requested
		Files.write(this.tmp.resolve("settings.gradle"), settings("").getBytes(StandardCharsets.UTF_8));
		Files.write(this.tmp.resolve("build.gradle"), build.getBytes(StandardCharsets.UTF_8));
		GradleRunner runner = GradleRunner.create().withProjectDir(this.tmp.toFile()).withPluginClasspath()
				.withArguments("report");
		if (!"current".equals(gradleVersion)) {
			runner.withGradleVersion(gradleVersion);
		}
		BuildResult result = runner.buildAndFail();
		assertThat(result.getOutput()).contains("spring-boot-dependencies:2.7.18");
	}

}
