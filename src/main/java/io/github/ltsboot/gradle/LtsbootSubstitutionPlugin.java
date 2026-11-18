/*
 * Copyright 2026 the ltsboot contributors.
 * SPDX-License-Identifier: Apache-2.0
 */

package io.github.ltsboot.gradle;

import org.gradle.api.Action;
import org.gradle.api.Plugin;
import org.gradle.api.Project;
import org.gradle.api.artifacts.Configuration;
import org.gradle.api.artifacts.DependencyResolveDetails;
import org.gradle.api.artifacts.ModuleVersionSelector;
import org.gradle.api.initialization.Settings;

/**
 * Settings plugin that rewrites {@code org.springframework}, {@code org.springframework.boot} and
 * {@code org.springframework.security} dependencies (direct and transitive) to the ltsboot public groupIds, keeping
 * the artifactId and using the version configured in the {@code ltsboot} extension. The mapping mirrors
 * {@code repos/lts-relocator/mapping.json}. Only exact group matches are rewritten: {@code org.springframework.data},
 * {@code org.springframework.kafka}, etc. are not part of the fork.
 */
public class LtsbootSubstitutionPlugin implements Plugin<Settings> {

	static final String FRAMEWORK_GROUP = "io.github.ltsboot.framework";

	static final String BOOT_GROUP = "io.github.ltsboot.boot";

	static final String SECURITY_GROUP = "io.github.ltsboot.security";

	@Override
	public void apply(Settings settings) {
		LtsbootExtension extension = settings.getExtensions().create("ltsboot", LtsbootExtension.class);
		Action<Configuration> substitute = (configuration) -> configuration.getResolutionStrategy()
				.eachDependency((details) -> substitute(extension, details));
		settings.getGradle().allprojects((Project project) -> {
			project.getConfigurations().all(substitute);
			// the buildscript classpath of the project (e.g. the Spring Boot Gradle plugin's own dependencies)
			project.getBuildscript().getConfigurations().all(substitute);
		});
	}

	static void substitute(LtsbootExtension extension, DependencyResolveDetails details) {
		ModuleVersionSelector requested = details.getRequested();
		String group = requested.getGroup();
		String targetGroup;
		String version;
		if ("org.springframework".equals(group)) {
			targetGroup = FRAMEWORK_GROUP;
			version = extension.getFrameworkVersion();
		}
		else if ("org.springframework.boot".equals(group)) {
			targetGroup = BOOT_GROUP;
			version = extension.getBootVersion();
		}
		else if ("org.springframework.security".equals(group)) {
			targetGroup = SECURITY_GROUP;
			version = extension.getSecurityVersion();
		}
		else {
			return;
		}
		if (version == null || version.trim().isEmpty()) {
			return;
		}
		details.useTarget(targetGroup + ":" + requested.getName() + ":" + version.trim());
		details.because("ltsboot: " + group + " -> " + targetGroup);
	}

}
