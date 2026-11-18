/*
 * Copyright 2026 the ltsboot contributors.
 * SPDX-License-Identifier: Apache-2.0
 */
package it;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;

import org.junit.jupiter.api.Test;
import org.springframework.context.annotation.AnnotationConfigApplicationContext;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.core.SpringVersion;

class ContextLoadsTests {

	@Test
	void loadsApplicationContext() {
		try (AnnotationConfigApplicationContext ctx = new AnnotationConfigApplicationContext(Config.class)) {
			assertEquals("hello", ctx.getBean(Greeter.class).greet());
			assertEquals("hello world", ctx.getBean(Service.class).run());
			assertNotNull(ctx.getBean(Config.class));
		}
		System.out.println("IT-EVIDENCE spring-core version (manifest, byte-identical jar) = " + SpringVersion.getVersion());
		System.out.println("IT-EVIDENCE ApplicationContext loaded from "
				+ AnnotationConfigApplicationContext.class.getProtectionDomain().getCodeSource().getLocation());
	}

	@Configuration
	static class Config {

		@Bean
		Greeter greeter() {
			return new Greeter();
		}

		@Bean
		Service service(Greeter greeter) {
			return new Service(greeter);
		}
	}

	static class Greeter {

		String greet() {
			return "hello";
		}
	}

	static class Service {

		private final Greeter greeter;

		Service(Greeter greeter) {
			this.greeter = greeter;
		}

		String run() {
			return this.greeter.greet() + " world";
		}
	}
}
