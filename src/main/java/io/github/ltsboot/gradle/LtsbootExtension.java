/*
 * Copyright 2026 the ltsboot contributors.
 * SPDX-License-Identifier: Apache-2.0
 */

package io.github.ltsboot.gradle;

/**
 * The {@code ltsboot { ... }} settings extension. Every version is optional; only the lines that have a version
 * configured are substituted.
 */
public class LtsbootExtension {

	private String frameworkVersion;

	private String bootVersion;

	private String securityVersion;

	/** Version of {@code io.github.ltsboot.framework} (replaces {@code org.springframework}), e.g. 5.3.39.1. */
	public String getFrameworkVersion() {
		return this.frameworkVersion;
	}

	public void setFrameworkVersion(String frameworkVersion) {
		this.frameworkVersion = frameworkVersion;
	}

	/** Version of {@code io.github.ltsboot.boot} (replaces {@code org.springframework.boot}), e.g. 2.7.18.1. */
	public String getBootVersion() {
		return this.bootVersion;
	}

	public void setBootVersion(String bootVersion) {
		this.bootVersion = bootVersion;
	}

	/** Version of {@code io.github.ltsboot.security} (replaces {@code org.springframework.security}), e.g. 5.7.14.1. */
	public String getSecurityVersion() {
		return this.securityVersion;
	}

	public void setSecurityVersion(String securityVersion) {
		this.securityVersion = securityVersion;
	}

}
