/*
 * Copyright 2026 the ltsboot contributors.
 * SPDX-License-Identifier: Apache-2.0
 */

package io.github.ltsboot.gradle;

import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.util.ArrayList;
import java.util.Collection;
import java.util.List;
import java.util.Map;

import org.gradle.api.Project;
import org.gradle.api.logging.Logger;
import org.gradle.api.logging.Logging;

/**
 * Redirects the BOM imports of the {@code io.spring.dependency-management} plugin to the ltsboot coordinates.
 *
 * <p>
 * That plugin (and the Spring Boot Gradle plugin, which imports {@code org.springframework.boot:spring-boot-dependencies}
 * through it) resolves BOMs in <em>detached</em> configurations, which {@code Configuration.all {}} never sees, and it
 * matches the resolved artifacts back to its imports by {@code group:artifact}, so a resolution-time substitution
 * ({@code eachDependency}, dependency substitution, module replacement) cannot be used: it fails with an NPE in
 * {@code MavenPomResolver}. The only reliable place is the list of imported BOM references that the plugin keeps
 * before it resolves anything; this class rewrites those entries ({@code org.springframework*:<bom>:<v>} to
 * {@code io.github.ltsboot.*:<bom>:<configured version>}) by reflection, because the list is plugin-internal
 * (the field names are the same in 1.0.x and 1.1.x). If the internals are not what is expected nothing is changed.
 */
final class DependencyManagementBomRewriter {

	private static final Logger logger = Logging.getLogger(DependencyManagementBomRewriter.class);

	private DependencyManagementBomRewriter() {
	}

	/** Rewrites the imported BOMs of {@code project}; idempotent, a no-op when the plugin is not applied. */
	static void rewrite(Project project, LtsbootExtension extension) {
		Object dependencyManagement = project.getExtensions().findByName("dependencyManagement");
		if (dependencyManagement == null) {
			return;
		}
		try {
			Object container = fieldValue(dependencyManagement, "io.spring.gradle.dependencymanagement.internal.DependencyManagementContainer");
			if (container == null) {
				return;
			}
			for (Object management : managements(container)) {
				rewriteImports(management, extension);
			}
		}
		catch (ReflectiveOperationException | RuntimeException ex) {
			logger.warn("ltsboot: could not redirect the io.spring.dependency-management BOM imports of {} ({}); "
					+ "import the io.github.ltsboot.* BOM explicitly instead", project.getPath(), ex.toString());
		}
	}

	private static List<Object> managements(Object container) throws ReflectiveOperationException {
		List<Object> result = new ArrayList<>();
		for (Class<?> type = container.getClass(); type != null; type = type.getSuperclass()) {
			for (Field field : type.getDeclaredFields()) {
				field.setAccessible(true);
				Object value = field.get(container);
				if (value != null && value.getClass().getName().endsWith(".internal.DependencyManagement")) {
					result.add(value);
				}
				else if (value instanceof Map) {
					for (Object entry : ((Map<?, ?>) value).values()) {
						if (entry != null && entry.getClass().getName().endsWith(".internal.DependencyManagement")) {
							result.add(entry);
						}
					}
				}
			}
		}
		return result;
	}

	@SuppressWarnings("unchecked")
	private static void rewriteImports(Object management, LtsbootExtension extension)
			throws ReflectiveOperationException {
		Field field = management.getClass().getDeclaredField("importedBoms");
		field.setAccessible(true);
		List<Object> references = (List<Object>) field.get(management);
		for (int i = 0; i < references.size(); i++) {
			Object reference = references.get(i);
			Object coordinates = reference.getClass().getMethod("getCoordinates").invoke(reference);
			Class<?> coordinatesType = coordinates.getClass();
			String group = (String) coordinatesType.getMethod("getGroupId").invoke(coordinates);
			String name = (String) coordinatesType.getMethod("getArtifactId").invoke(coordinates);
			LtsbootSubstitutionPlugin.Target target = LtsbootSubstitutionPlugin.target(extension, group);
			if (target == null) {
				continue;
			}
			Object properties = reference.getClass().getMethod("getProperties").invoke(reference);
			Object replacedCoordinates = coordinatesType.getConstructor(String.class, String.class, String.class)
					.newInstance(target.group, name, target.version);
			Object replaced = null;
			for (Constructor<?> candidate : reference.getClass().getConstructors()) {
				if (candidate.getParameterCount() == 2) {
					replaced = candidate.newInstance(replacedCoordinates, properties);
				}
			}
			if (replaced == null) {
				throw new NoSuchMethodException(reference.getClass() + "(Coordinates, PropertySource)");
			}
			references.set(i, replaced);
			logger.info("ltsboot: dependency-management import {}:{}:{} -> {}:{}:{}", group, name,
					coordinatesType.getMethod("getVersion").invoke(coordinates), target.group, name, target.version);
		}
	}

	private static Object fieldValue(Object owner, String typeName) throws ReflectiveOperationException {
		for (Class<?> type = owner.getClass(); type != null; type = type.getSuperclass()) {
			for (Field field : type.getDeclaredFields()) {
				if (field.getType().getName().equals(typeName)) {
					field.setAccessible(true);
					return field.get(owner);
				}
			}
		}
		return null;
	}

}
