# Copyright 2026 the ltsboot contributors.
# SPDX-License-Identifier: Apache-2.0
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import lts_relocator as r  # noqa: E402

FWD = {"io.github.ltsboot.framework": "org.springframework"}
POM = """<?xml version="1.0"?>
<!-- <groupId>io.github.ltsboot.framework</groupId> in a comment stays -->
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <parent>
    <groupId>io.github.ltsboot.framework</groupId>
    <artifactId>spring-framework-bom</artifactId>
    <version>5.3.39.1</version>
  </parent>
  <artifactId>spring-context</artifactId>
  <dependencies>
    <dependency>
      <groupId>io.github.ltsboot.framework</groupId><artifactId>spring-aop</artifactId><version>5.3.39.1</version>
      <exclusions><exclusion><groupId>io.github.ltsboot.framework</groupId><artifactId>spring-jcl</artifactId></exclusion></exclusions>
    </dependency>
    <dependency><groupId>org.slf4j</groupId><artifactId>slf4j-api</artifactId><version>1.7.36</version></dependency>
    <dependency><groupId>io.github.ltsboot.framework</groupId><artifactId>spring-beans</artifactId><version>${project.version}</version></dependency>
  </dependencies>
</project>
"""


def fwd(g, a, v):
    return (FWD[g], v) if g in FWD else None


class PomTests(unittest.TestCase):
    def test_forward_rewrites_parent_deps_exclusions_only(self):
        out = r.rewrite_pom(POM, fwd)
        self.assertEqual(out.count("<groupId>org.springframework</groupId>"), 4)
        self.assertIn("<!-- <groupId>io.github.ltsboot.framework</groupId> in a comment stays -->", out)
        self.assertEqual(out.count("io.github.ltsboot.framework"), 1)  # only the comment
        self.assertIn("<groupId>org.slf4j</groupId>", out)
        self.assertIn("<version>5.3.39.1</version>", out)
        self.assertIn("${project.version}", out)

    def test_reverse_only_known_artifacts_and_version_map(self):
        known = {("org.springframework", "spring-aop"), ("org.springframework", "spring-framework-bom")}
        pom = POM.replace("io.github.ltsboot.framework", "org.springframework").replace("5.3.39.1", "5.3.39")

        def rev(g, a, v):
            if (g, a) in known:
                return "io.github.ltsboot.framework", {"5.3.39": "5.3.39.1"}.get(v, v)
            return None
        out = r.rewrite_pom(pom, rev)
        self.assertIn("<groupId>io.github.ltsboot.framework</groupId>\n    <artifactId>spring-framework-bom</artifactId>\n    <version>5.3.39.1</version>", out)
        self.assertIn("<artifactId>spring-beans</artifactId>", out)
        self.assertEqual(out.count("<groupId>org.springframework</groupId>"), 3)  # comment + exclusion (spring-jcl) + spring-beans stay untouched

    def test_inherited_root_version(self):
        pom = "<project><parent><groupId>g1</groupId><artifactId>p</artifactId><version>1</version></parent><artifactId>c</artifactId><version>1</version></project>"
        out = r.rewrite_pom(pom, lambda g, a, v: ("g2", "2") if g == "g1" else None)
        self.assertEqual(out, "<project><parent><groupId>g2</groupId><artifactId>p</artifactId><version>2</version></parent><artifactId>c</artifactId><version>2</version></project>")


class ModuleTests(unittest.TestCase):
    def test_module(self):
        m = {"component": {"group": "io.github.ltsboot.framework", "module": "spring-core", "version": "5.3.39.1"},
             "variants": [{"name": "api", "dependencies": [{"group": "io.github.ltsboot.framework", "module": "spring-jcl", "version": {"requires": "5.3.39.1"}},
                                                           {"group": "x", "module": "y", "version": {"requires": "1"}}]}]}
        out = json.loads(r.rewrite_module(json.dumps(m), fwd))
        self.assertEqual(out["component"]["group"], "org.springframework")
        self.assertEqual(out["variants"][0]["dependencies"][0]["group"], "org.springframework")
        self.assertEqual(out["variants"][0]["dependencies"][1]["group"], "x")


class RelocateTests(unittest.TestCase):
    def test_roundtrip_jar_identical_and_checksums(self):
        with tempfile.TemporaryDirectory() as t:
            d = os.path.join(t, "in/io/github/ltsboot/framework/spring-x/5.3.39.1")
            os.makedirs(d)
            open(os.path.join(d, "spring-x-5.3.39.1.jar"), "wb").write(b"\x00jar\xff")
            open(os.path.join(d, "spring-x-5.3.39.1.pom"), "w").write(POM)
            open(os.path.join(d, "spring-x-5.3.39.1.jar.asc"), "w").write("stale")
            cfg = os.path.join(t, "m.json")
            json.dump({"groups": FWD}, open(cfg, "w"))
            r.main(["relocate", "--config", cfg, "--source", os.path.join(t, "in"), "--dest", os.path.join(t, "out")])
            o = os.path.join(t, "out/org/springframework/spring-x/5.3.39.1")
            self.assertEqual(open(os.path.join(o, "spring-x-5.3.39.1.jar"), "rb").read(), b"\x00jar\xff")
            self.assertFalse(os.path.exists(os.path.join(o, "spring-x-5.3.39.1.jar.asc")))
            for ext in ("md5", "sha1", "sha256", "sha512"):
                self.assertTrue(os.path.exists(os.path.join(o, "spring-x-5.3.39.1.jar." + ext)))
            self.assertIn("org.springframework", open(os.path.join(o, "spring-x-5.3.39.1.pom")).read())


if __name__ == "__main__":
    unittest.main()


CENTRAL_META = {
    "organization": {"name": "ltsboot", "url": "https://github.com/ltsboot"},
    "developers": [{"id": "ltsboot", "name": "The ltsboot contributors", "url": "https://github.com/ltsboot"}],
    "name": "ltsboot framework: {artifactId}",
    "description": "{original_name}: LTS build of {artifactId}.",
    "repository": "https://github.com/ltsboot/framework",
}
UPSTREAM_POM = """<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>io.github.ltsboot.framework</groupId>
  <artifactId>spring-core</artifactId>
  <version>5.3.39.1</version>
  <name>Spring Core</name>
  <description>Spring Core</description>
  <url>https://github.com/spring-projects/spring-framework</url>
  <organization>
    <name>Spring IO</name>
    <url>https://spring.io/projects/spring-framework</url>
  </organization>
  <licenses>
    <license><name>Apache License, Version 2.0</name><url>https://www.apache.org/licenses/LICENSE-2.0</url></license>
  </licenses>
  <developers>
    <developer><id>jhoeller</id><name>Juergen Hoeller</name></developer>
  </developers>
  <scm>
    <url>https://github.com/spring-projects/spring-framework</url>
  </scm>
  <issueManagement><system>GitHub</system><url>https://github.com/spring-projects/spring-framework/issues</url></issueManagement>
  <dependencies>
    <dependency><groupId>io.github.ltsboot.framework</groupId><artifactId>spring-jcl</artifactId><version>5.3.39.1</version></dependency>
  </dependencies>
</project>
"""


class CentralTests(unittest.TestCase):
    def test_apply_metadata_writes_inherited_coordinates(self):
        pom = ("<project xmlns=\"http://maven.apache.org/POM/4.0.0\">\n  <modelVersion>4.0.0</modelVersion>\n  <parent>\n"
               "    <groupId>io.github.ltsboot.boot</groupId>\n    <artifactId>spring-boot-dependencies</artifactId>\n"
               "    <version>2.7.18.1</version>\n  </parent>\n  <artifactId>spring-boot-starter-parent</artifactId>\n"
               "  <packaging>pom</packaging>\n</project>\n")
        out = r.apply_metadata(pom, CENTRAL_META, "spring-boot-starter-parent", "io.github.ltsboot.boot", "2.7.18.1")
        self.assertIn("</parent>\n  <groupId>io.github.ltsboot.boot</groupId>\n  <artifactId>spring-boot-starter-parent</artifactId>\n"
                      "  <version>2.7.18.1</version>", out)
        explicit = r.apply_metadata(UPSTREAM_POM, CENTRAL_META, "spring-core", "x.y", "9.9")
        self.assertNotIn("<groupId>x.y</groupId>", explicit)
        self.assertNotIn("<version>9.9</version>", explicit)

    def test_apply_metadata_replaces_project_metadata_only(self):
        out = r.apply_metadata(UPSTREAM_POM, CENTRAL_META, "spring-core")
        self.assertNotIn("spring-projects", out)
        self.assertNotIn("Spring IO", out)
        self.assertNotIn("jhoeller", out)
        self.assertIn("<name>ltsboot framework: spring-core</name>", out)
        self.assertIn("<description>Spring Core: LTS build of spring-core.</description>", out)
        self.assertIn("<connection>scm:git:https://github.com/ltsboot/framework.git</connection>", out)
        self.assertIn("<url>https://github.com/ltsboot/framework/issues</url>", out)
        self.assertEqual(out.count("<licenses>"), 1)
        self.assertIn("<artifactId>spring-jcl</artifactId>", out)  # dependencies untouched
        self.assertEqual(out.count("<name>"), 4)  # project, organization, license, developer
        r._parse(out)  # still well-formed for our parser

    def _layout(self, d, packaging_pom=False, sources=True, signed=True):
        v = os.path.join(d, "io", "github", "ltsboot", "framework", "spring-core", "5.3.39.1")
        os.makedirs(v)
        pom = r.apply_metadata(UPSTREAM_POM, CENTRAL_META, "spring-core")
        if packaging_pom:
            pom = pom.replace("<modelVersion>4.0.0</modelVersion>", "<modelVersion>4.0.0</modelVersion><packaging>pom</packaging>")
        files = {"spring-core-5.3.39.1.pom": pom}
        if not packaging_pom:
            files["spring-core-5.3.39.1.jar"] = "jar"
            files["spring-core-5.3.39.1-javadoc.jar"] = "jd"
            if sources:
                files["spring-core-5.3.39.1-sources.jar"] = "src"
        for f, c in files.items():
            p = os.path.join(v, f)
            open(p, "w").write(c)
            r.write_checksums(p)
            if signed:
                open(p + ".asc", "w").write("sig")
        return v

    def test_check_central_accepts_complete_layout(self):
        with tempfile.TemporaryDirectory() as d:
            self._layout(d)
            self.assertEqual(r.check_central(d), [])

    def test_check_central_reports_missing_sources_and_signatures(self):
        with tempfile.TemporaryDirectory() as d:
            self._layout(d, sources=False, signed=False)
            problems = r.check_central(d)
            self.assertTrue(any("missing -sources.jar" in p for p in problems))
            self.assertTrue(any("missing .asc" in p for p in problems))
            self.assertEqual([p for p in r.check_central(d, require_signatures=False) if ".asc" in p], [])

    def test_check_central_pom_packaging_needs_no_jars(self):
        with tempfile.TemporaryDirectory() as d:
            self._layout(d, packaging_pom=True)
            self.assertEqual(r.check_central(d), [])

    def test_check_central_reports_missing_metadata(self):
        with tempfile.TemporaryDirectory() as d:
            v = self._layout(d)
            p = os.path.join(v, "spring-core-5.3.39.1.pom")
            open(p, "w").write(UPSTREAM_POM.replace("<developers>", "<x>").replace("</developers>", "</x>"))
            self.assertTrue(any("lacks <developers>" in pr for pr in r.check_central(d)))

    def test_reverse_maps_cross_line_references_when_all_versions_relocated_together(self):
        # Boot POM -> org.springframework:spring-core:5.3.39.1 must become io.github.ltsboot.framework (it exists only there)
        boot_pom = ('<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>'
                    '<groupId>org.springframework.boot</groupId><artifactId>spring-boot</artifactId><version>2.7.18.1</version>'
                    '<dependencies><dependency><groupId>org.springframework</groupId><artifactId>spring-core</artifactId>'
                    '<version>5.3.39.1</version></dependency></dependencies></project>')
        core_pom = ('<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>'
                    '<groupId>org.springframework</groupId><artifactId>spring-core</artifactId><version>5.3.39.1</version></project>')
        with tempfile.TemporaryDirectory() as d:
            src, dst = os.path.join(d, "in"), os.path.join(d, "out")
            for g, a, v, t in (("org/springframework/boot", "spring-boot", "2.7.18.1", boot_pom),
                               ("org/springframework", "spring-core", "5.3.39.1", core_pom),
                               ("org/springframework", "spring-core", "5.2.6.RELEASE", core_pom)):
                p = os.path.join(src, g, a, v)
                os.makedirs(p)
                open(os.path.join(p, "%s-%s.pom" % (a, v)), "w").write(t)
            r.main(["relocate", "--reverse", "--source", src, "--dest", dst, "--version", "2.7.18.1", "--version", "5.3.39.1"])
            out = open(os.path.join(dst, "io/github/ltsboot/boot/spring-boot/2.7.18.1/spring-boot-2.7.18.1.pom")).read()
            self.assertIn("<groupId>io.github.ltsboot.framework</groupId><artifactId>spring-core</artifactId>", out)
            self.assertFalse(os.path.exists(os.path.join(dst, "io/github/ltsboot/framework/spring-core/5.2.6.RELEASE")))

    def test_kafka_metadata_mapping_and_version_aware_cross_line_relocation(self):
        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        mapping = r.load_mapping(os.path.join(root_dir, "mapping.json"))
        self.assertEqual(mapping["io.github.ltsboot.kafka"], "org.springframework.kafka")
        meta = json.load(open(os.path.join(root_dir, "ltsboot-metadata.json"), encoding="utf-8"))
        self.assertEqual(meta["io.github.ltsboot.kafka"]["repository"], "https://github.com/ltsboot/kafka")
        self.assertIn("not affiliated", meta["io.github.ltsboot.kafka"]["description"])

        kafka_pom = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>'
            '<groupId>org.springframework.kafka</groupId><artifactId>spring-kafka</artifactId><version>2.8.11.1</version>'
            '<name>Spring Kafka Support</name>'
            '<dependencies>'
            '<dependency><groupId>org.springframework</groupId><artifactId>spring-context</artifactId><version>5.3.24</version></dependency>'
            '</dependencies></project>'
        )
        boot_bom = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>'
            '<groupId>org.springframework.boot</groupId><artifactId>spring-boot-dependencies</artifactId><version>2.7.18.1</version>'
            '<packaging>pom</packaging><name>spring-boot-dependencies</name>'
            '<properties><spring-framework.version>5.3.39.1</spring-framework.version><spring-kafka.version>2.8.11</spring-kafka.version></properties>'
            '<dependencyManagement><dependencies>'
            '<dependency><groupId>org.springframework</groupId><artifactId>spring-context</artifactId><version>${spring-framework.version}</version></dependency>'
            '<dependency><groupId>org.springframework.kafka</groupId><artifactId>spring-kafka</artifactId><version>${spring-kafka.version}</version></dependency>'
            '</dependencies></dependencyManagement></project>'
        )
        ctx_pom = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>'
            '<groupId>org.springframework</groupId><artifactId>spring-context</artifactId><version>5.3.39.1</version>'
            '<name>Spring Context</name></project>'
        )
        with tempfile.TemporaryDirectory() as d:
            src, dst, fwd_dst = os.path.join(d, "in"), os.path.join(d, "out"), os.path.join(d, "fwd")
            for g, a, v, t, jars in (
                ("org/springframework", "spring-context", "5.3.39.1", ctx_pom, True),
                ("org/springframework/boot", "spring-boot-dependencies", "2.7.18.1", boot_bom, False),
                ("org/springframework/kafka", "spring-kafka", "2.8.11.1", kafka_pom, True),
            ):
                p = os.path.join(src, g, a, v)
                os.makedirs(p)
                open(os.path.join(p, "%s-%s.pom" % (a, v)), "w").write(t)
                if jars:
                    for suf in (".jar", "-sources.jar", "-javadoc.jar"):
                        open(os.path.join(p, "%s-%s%s" % (a, v, suf)), "wb").write(b"jar")
            r.main([
                "relocate", "--reverse",
                "--source", src, "--dest", dst,
                "--version", "5.3.39.1", "--version", "2.7.18.1", "--version", "2.8.11.1",
                "--pom-metadata", os.path.join(root_dir, "ltsboot-metadata.json"),
            ])
            k_out_dir = os.path.join(dst, "io/github/ltsboot/kafka/spring-kafka/2.8.11.1")
            k_out = open(os.path.join(k_out_dir, "spring-kafka-2.8.11.1.pom")).read()
            self.assertIn("<groupId>io.github.ltsboot.kafka</groupId>", k_out)
            self.assertIn("<name>ltsboot kafka: spring-kafka</name>", k_out)
            self.assertIn("<url>https://github.com/ltsboot/kafka</url>", k_out)
            # 5.3.24 is upstream (not 5.3.39.1), so it must remain org.springframework
            self.assertIn("<groupId>org.springframework</groupId><artifactId>spring-context</artifactId><version>5.3.24</version>", k_out)
            # Boot BOM manages spring-framework 5.3.39.1 (rewritten) and upstream spring-kafka 2.8.11 (untouched)
            b_out = open(os.path.join(dst, "io/github/ltsboot/boot/spring-boot-dependencies/2.7.18.1/spring-boot-dependencies-2.7.18.1.pom")).read()
            self.assertIn("<groupId>io.github.ltsboot.framework</groupId><artifactId>spring-context</artifactId><version>${spring-framework.version}</version>", b_out)
            self.assertIn("<groupId>org.springframework.kafka</groupId><artifactId>spring-kafka</artifactId><version>${spring-kafka.version}</version>", b_out)
            # Central metadata/jar checks pass (unsigned dry-run)
            self.assertEqual(r.check_central(dst, require_signatures=False), [])
            # Forward relocation back to org.springframework.kafka works
            r.main(["relocate", "--source", dst, "--dest", fwd_dst, "--version", "2.8.11.1"])
            k_fwd = open(os.path.join(fwd_dst, "org/springframework/kafka/spring-kafka/2.8.11.1/spring-kafka-2.8.11.1.pom")).read()
            self.assertIn("<groupId>org.springframework.kafka</groupId>", k_fwd)
