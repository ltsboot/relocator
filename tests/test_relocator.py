# Copyright 2026 the ltsboot contributors.
# SPDX-License-Identifier: Apache-2.0
import hashlib
import json
import os
import sys
import tempfile
import unittest
import zipfile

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


PLUGIN_XML_TEMPLATE = (
    '<?xml version="1.0" encoding="UTF-8"?>\r\n'
    '<!-- <groupId>{group}</groupId> in a comment stays -->\r\n'
    '<plugin>\r\n'
    '  <name>Spring Boot Maven Plugin</name>\r\n'
    '  <description></description>\r\n'
    '  <groupId>{group}</groupId>\r\n'
    '  <artifactId>spring-boot-maven-plugin</artifactId>\r\n'
    '  <version>{ver}</version>\r\n'
    '  <goalPrefix>spring-boot</goalPrefix>\r\n'
    '  <mojos>\r\n'
    '    <mojo>\r\n'
    '      <goal>repackage</goal>\r\n'
    '      <implementation>org.springframework.boot.maven.RepackageMojo</implementation>\r\n'
    '      <configuration>\r\n'
    '        <jmxName default-value="org.springframework.boot:type=Admin,name=SpringApplication"/>\r\n'
    '      </configuration>\r\n'
    '    </mojo>\r\n'
    '  </mojos>\r\n'
    '  <dependencies>\r\n'
    '    <dependency>\r\n'
    '      <groupId>{group}</groupId>\r\n'
    '      <artifactId>spring-boot-loader-tools</artifactId>\r\n'
    '      <type>jar</type>\r\n'
    '      <version>{ver}</version>\r\n'
    '    </dependency>\r\n'
    '    <dependency>\r\n'
    '      <groupId>{fw_group}</groupId>\r\n'
    '      <artifactId>spring-core</artifactId>\r\n'
    '      <type>jar</type>\r\n'
    '      <version>{fw_ver}</version>\r\n'
    '    </dependency>\r\n'
    '    <dependency>\r\n'
    '      <groupId>org.sonatype.plexus</groupId>\r\n'
    '      <artifactId>plexus-build-api</artifactId>\r\n'
    '      <type>jar</type>\r\n'
    '      <version>0.0.7</version>\r\n'
    '    </dependency>\r\n'
    '  </dependencies>\r\n'
    '</plugin>\r\n'
)


def _make_jar(path, entries):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            zi = zipfile.ZipInfo(name, date_time=(2026, 12, 2, 12, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(zi, data.encode("utf-8") if isinstance(data, str) else data)


class JarDescriptorTests(unittest.TestCase):
    def test_rewrite_plugin_xml_forward_preserves_mojos_comments_and_crlf(self):
        xml = PLUGIN_XML_TEMPLATE.format(
            group="io.github.ltsboot.boot", ver="2.7.18.1",
            fw_group="io.github.ltsboot.framework", fw_ver="5.3.39.1",
        )
        gmap = {"io.github.ltsboot.boot": "org.springframework.boot",
                "io.github.ltsboot.framework": "org.springframework"}
        out = r.rewrite_plugin_xml(xml, lambda g, a, v: (gmap[g], v) if g in gmap else None)
        expected = PLUGIN_XML_TEMPLATE.format(
            group="org.springframework.boot", ver="2.7.18.1",
            fw_group="org.springframework", fw_ver="5.3.39.1",
        ).replace(
            "<!-- <groupId>org.springframework.boot</groupId> in a comment stays -->",
            "<!-- <groupId>io.github.ltsboot.boot</groupId> in a comment stays -->",
        )
        self.assertEqual(out, expected)

    def test_rewrite_plugin_xml_only_rewrites_version_matching_old_ver(self):
        xml_match = PLUGIN_XML_TEMPLATE.format(
            group="org.springframework.boot", ver="2.7.18",
            fw_group="org.springframework", fw_ver="5.3.39",
        )
        xml_mismatch = xml_match.replace("<version>2.7.18</version>", "<version>9.9.9</version>", 1)

        def rev(g, a, v):
            if g == "org.springframework.boot":
                return "io.github.ltsboot.boot", {"2.7.18": "2.7.18.1"}.get(v, v)
            return None

        out_match = r.rewrite_plugin_xml(xml_match, rev, old_ver="2.7.18")
        self.assertIn("<groupId>io.github.ltsboot.boot</groupId>\r\n  <artifactId>spring-boot-maven-plugin</artifactId>\r\n  <version>2.7.18.1</version>", out_match)
        out_mismatch = r.rewrite_plugin_xml(xml_mismatch, rev, old_ver="2.7.18")
        self.assertIn("<groupId>io.github.ltsboot.boot</groupId>\r\n  <artifactId>spring-boot-maven-plugin</artifactId>\r\n  <version>9.9.9</version>", out_mismatch)

    def test_relocate_plugin_jar_reverse_forward_roundtrip_and_central_check(self):
        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        plugin_xml = PLUGIN_XML_TEMPLATE.format(
            group="org.springframework.boot", ver="2.7.18.1",
            fw_group="org.springframework", fw_ver="5.3.39.1",
        )
        help_xml = "<plugin><groupId>org.springframework.boot</groupId><artifactId>spring-boot-maven-plugin</artifactId></plugin>\n"
        class_bytes = b"\xca\xfe\xba\xbe\x00\x00\x00\x34plugin-mojo"
        manifest = b"Manifest-Version: 1.0\r\nImplementation-Version: 2.7.18.1\r\n\r\n"
        plugin_pom = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>'
            '<groupId>org.springframework.boot</groupId><artifactId>spring-boot-maven-plugin</artifactId>'
            '<version>2.7.18.1</version><packaging>maven-plugin</packaging><name>Spring Boot Maven Plugin</name>'
            '<dependencies>'
            '<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-loader-tools</artifactId><version>2.7.18.1</version></dependency>'
            '<dependency><groupId>org.sonatype.plexus</groupId><artifactId>plexus-build-api</artifactId><version>0.0.7</version></dependency>'
            '</dependencies></project>\n'
        )
        tools_pom = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>'
            '<groupId>org.springframework.boot</groupId><artifactId>spring-boot-loader-tools</artifactId>'
            '<version>2.7.18.1</version><name>Spring Boot Loader Tools</name></project>\n'
        )
        core_pom = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>'
            '<groupId>org.springframework</groupId><artifactId>spring-core</artifactId>'
            '<version>5.3.39.1</version><name>Spring Core</name></project>\n'
        )
        with tempfile.TemporaryDirectory() as d:
            src, rev_dst, fwd_dst = os.path.join(d, "in"), os.path.join(d, "rev"), os.path.join(d, "fwd")
            pdir = os.path.join(src, "org/springframework/boot/spring-boot-maven-plugin/2.7.18.1")
            tdir = os.path.join(src, "org/springframework/boot/spring-boot-loader-tools/2.7.18.1")
            cdir = os.path.join(src, "org/springframework/spring-core/5.3.39.1")
            for x in (pdir, tdir, cdir):
                os.makedirs(x)

            plugin_jar = os.path.join(pdir, "spring-boot-maven-plugin-2.7.18.1.jar")
            _make_jar(plugin_jar, [
                ("META-INF/", b""),
                ("META-INF/MANIFEST.MF", manifest),
                ("org/springframework/boot/maven/RepackageMojo.class", class_bytes),
                ("META-INF/maven/", b""),
                ("META-INF/maven/plugin.xml", plugin_xml),
                ("META-INF/maven/org.springframework.boot/", b""),
                ("META-INF/maven/org.springframework.boot/spring-boot-maven-plugin/", b""),
                ("META-INF/maven/org.springframework.boot/spring-boot-maven-plugin/plugin-help.xml", help_xml),
            ])
            _make_jar(os.path.join(pdir, "spring-boot-maven-plugin-2.7.18.1-sources.jar"), [("META-INF/MANIFEST.MF", manifest)])
            _make_jar(os.path.join(pdir, "spring-boot-maven-plugin-2.7.18.1-javadoc.jar"), [("META-INF/MANIFEST.MF", manifest)])
            open(os.path.join(pdir, "spring-boot-maven-plugin-2.7.18.1.pom"), "w").write(plugin_pom)
            orig_bytes = open(plugin_jar, "rb").read()
            mod = {
                "formatVersion": "1.1",
                "component": {"group": "org.springframework.boot", "module": "spring-boot-maven-plugin", "version": "2.7.18.1"},
                "variants": [{
                    "name": "runtimeElements",
                    "dependencies": [{"group": "org.springframework.boot", "module": "spring-boot-loader-tools", "version": {"requires": "2.7.18.1"}}],
                    "files": [{
                        "name": "spring-boot-maven-plugin-2.7.18.1.jar",
                        "url": "spring-boot-maven-plugin-2.7.18.1.jar",
                        "size": len(orig_bytes),
                        "sha1": hashlib.sha1(orig_bytes).hexdigest(),
                        "sha256": hashlib.sha256(orig_bytes).hexdigest(),
                        "sha512": hashlib.sha512(orig_bytes).hexdigest(),
                        "md5": hashlib.md5(orig_bytes).hexdigest(),
                    }],
                }],
            }
            open(os.path.join(pdir, "spring-boot-maven-plugin-2.7.18.1.module"), "w").write(json.dumps(mod))

            tools_jar = os.path.join(tdir, "spring-boot-loader-tools-2.7.18.1.jar")
            _make_jar(tools_jar, [("META-INF/MANIFEST.MF", manifest), ("org/springframework/boot/loader/tools/Repackager.class", b"abc")])
            _make_jar(os.path.join(tdir, "spring-boot-loader-tools-2.7.18.1-sources.jar"), [("META-INF/MANIFEST.MF", manifest)])
            _make_jar(os.path.join(tdir, "spring-boot-loader-tools-2.7.18.1-javadoc.jar"), [("META-INF/MANIFEST.MF", manifest)])
            open(os.path.join(tdir, "spring-boot-loader-tools-2.7.18.1.pom"), "w").write(tools_pom)

            core_jar = os.path.join(cdir, "spring-core-5.3.39.1.jar")
            _make_jar(core_jar, [("META-INF/MANIFEST.MF", manifest)])
            _make_jar(os.path.join(cdir, "spring-core-5.3.39.1-sources.jar"), [("META-INF/MANIFEST.MF", manifest)])
            _make_jar(os.path.join(cdir, "spring-core-5.3.39.1-javadoc.jar"), [("META-INF/MANIFEST.MF", manifest)])
            open(os.path.join(cdir, "spring-core-5.3.39.1.pom"), "w").write(core_pom)

            r.main([
                "relocate", "--reverse", "--source", src, "--dest", rev_dst,
                "--version", "2.7.18.1", "--version", "5.3.39.1",
                "--pom-metadata", os.path.join(root_dir, "ltsboot-metadata.json"),
            ])

            rev_pdir = os.path.join(rev_dst, "io/github/ltsboot/boot/spring-boot-maven-plugin/2.7.18.1")
            rev_jar = os.path.join(rev_pdir, "spring-boot-maven-plugin-2.7.18.1.jar")
            with zipfile.ZipFile(rev_jar, "r") as z:
                px = z.read("META-INF/maven/plugin.xml").decode("utf-8")
                self.assertIn("<groupId>io.github.ltsboot.boot</groupId>\r\n  <artifactId>spring-boot-maven-plugin</artifactId>", px)
                self.assertIn("<groupId>io.github.ltsboot.boot</groupId>\r\n      <artifactId>spring-boot-loader-tools</artifactId>", px)
                self.assertIn("<groupId>io.github.ltsboot.framework</groupId>\r\n      <artifactId>spring-core</artifactId>", px)
                self.assertIn("<groupId>org.sonatype.plexus</groupId>", px)
                self.assertIn("<!-- <groupId>org.springframework.boot</groupId> in a comment stays -->", px)
                self.assertIn('default-value="org.springframework.boot:type=Admin,name=SpringApplication"', px)
                self.assertEqual(z.read("org/springframework/boot/maven/RepackageMojo.class"), class_bytes)
                self.assertEqual(z.read("META-INF/MANIFEST.MF"), manifest)
                # plugin-help.xml stays at its original path so HelpMojo.class resource lookup keeps working
                self.assertEqual(
                    z.read("META-INF/maven/org.springframework.boot/spring-boot-maven-plugin/plugin-help.xml").decode("utf-8"),
                    help_xml,
                )

            # Regular jars stay byte-identical
            rev_tools_jar = os.path.join(rev_dst, "io/github/ltsboot/boot/spring-boot-loader-tools/2.7.18.1/spring-boot-loader-tools-2.7.18.1.jar")
            self.assertEqual(open(tools_jar, "rb").read(), open(rev_tools_jar, "rb").read())

            # .module embedded jar size and hashes match the rewritten jar
            rev_jar_bytes = open(rev_jar, "rb").read()
            rev_mod = json.load(open(os.path.join(rev_pdir, "spring-boot-maven-plugin-2.7.18.1.module"), encoding="utf-8"))
            fentry = rev_mod["variants"][0]["files"][0]
            self.assertEqual(fentry["size"], len(rev_jar_bytes))
            self.assertEqual(fentry["sha1"], hashlib.sha1(rev_jar_bytes).hexdigest())
            self.assertEqual(fentry["sha256"], hashlib.sha256(rev_jar_bytes).hexdigest())
            self.assertEqual(fentry["sha512"], hashlib.sha512(rev_jar_bytes).hexdigest())
            self.assertEqual(fentry["md5"], hashlib.md5(rev_jar_bytes).hexdigest())

            # Central check passes on fixed jar, and fails if an un-relocated plugin.xml is put back
            self.assertEqual(r.check_central(rev_dst, require_signatures=False), [])
            bad_dst = os.path.join(d, "bad")
            os.makedirs(os.path.join(bad_dst, "io/github/ltsboot/boot/spring-boot-maven-plugin/2.7.18.1"))
            for f in os.listdir(rev_pdir):
                open(os.path.join(bad_dst, "io/github/ltsboot/boot/spring-boot-maven-plugin/2.7.18.1", f), "wb").write(
                    open(os.path.join(rev_pdir, f), "rb").read()
                )
            open(os.path.join(bad_dst, "io/github/ltsboot/boot/spring-boot-maven-plugin/2.7.18.1/spring-boot-maven-plugin-2.7.18.1.jar"), "wb").write(orig_bytes)
            problems = r.check_central(bad_dst, require_signatures=False)
            self.assertTrue(any("plugin.xml <groupId>" in pr for pr in problems), problems)

            # Forward relocation back to org.springframework.boot restores plugin.xml byte-identically
            r.main(["relocate", "--source", rev_dst, "--dest", fwd_dst, "--version", "2.7.18.1", "--version", "5.3.39.1"])
            fwd_jar = os.path.join(fwd_dst, "org/springframework/boot/spring-boot-maven-plugin/2.7.18.1/spring-boot-maven-plugin-2.7.18.1.jar")
            with zipfile.ZipFile(fwd_jar, "r") as z:
                self.assertEqual(z.read("META-INF/maven/plugin.xml").decode("utf-8"), plugin_xml)
                self.assertEqual(z.read("org/springframework/boot/maven/RepackageMojo.class"), class_bytes)

    def test_relocate_plugin_jar_with_version_map(self):
        plugin_xml = PLUGIN_XML_TEMPLATE.format(
            group="org.springframework.boot", ver="2.7.18",
            fw_group="org.springframework", fw_ver="5.3.39",
        )
        with tempfile.TemporaryDirectory() as d:
            src, dst = os.path.join(d, "in"), os.path.join(d, "out")
            pdir = os.path.join(src, "org/springframework/boot/spring-boot-maven-plugin/2.7.18")
            tdir = os.path.join(src, "org/springframework/boot/spring-boot-loader-tools/2.7.18")
            os.makedirs(pdir)
            os.makedirs(tdir)
            _make_jar(os.path.join(pdir, "spring-boot-maven-plugin-2.7.18.jar"), [
                ("META-INF/maven/plugin.xml", plugin_xml),
            ])
            open(os.path.join(pdir, "spring-boot-maven-plugin-2.7.18.pom"), "w").write(
                '<project><groupId>org.springframework.boot</groupId><artifactId>spring-boot-maven-plugin</artifactId><version>2.7.18</version></project>'
            )
            open(os.path.join(tdir, "spring-boot-loader-tools-2.7.18.pom"), "w").write(
                '<project><groupId>org.springframework.boot</groupId><artifactId>spring-boot-loader-tools</artifactId><version>2.7.18</version></project>'
            )
            r.main(["relocate", "--reverse", "--source", src, "--dest", dst, "--version", "2.7.18", "--version-map", "2.7.18=2.7.18.1"])
            out_jar = os.path.join(dst, "io/github/ltsboot/boot/spring-boot-maven-plugin/2.7.18.1/spring-boot-maven-plugin-2.7.18.1.jar")
            with zipfile.ZipFile(out_jar, "r") as z:
                px = z.read("META-INF/maven/plugin.xml").decode("utf-8")
                self.assertIn("<groupId>io.github.ltsboot.boot</groupId>\r\n  <artifactId>spring-boot-maven-plugin</artifactId>\r\n  <version>2.7.18.1</version>", px)
                self.assertIn("<groupId>io.github.ltsboot.boot</groupId>\r\n      <artifactId>spring-boot-loader-tools</artifactId>\r\n      <type>jar</type>\r\n      <version>2.7.18.1</version>", px)
                # spring-core 5.3.39 not in source repo -> untouched in --reverse
                self.assertIn("<groupId>org.springframework</groupId>\r\n      <artifactId>spring-core</artifactId>", px)
                self.assertIn("<groupId>org.sonatype.plexus</groupId>", px)

    def test_relocate_jar_pom_properties_and_pom_xml_roundtrip(self):
        pom_props = "#Generated by Apache Maven\r\n#Tue Dec 02 12:00:00 UTC 2026\r\nartifactId=spring-sample\r\ngroupId=org.springframework\r\nversion=5.3.39\r\n"
        pom_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>'
            '<groupId>org.springframework</groupId><artifactId>spring-sample</artifactId><version>5.3.39</version>'
            '<dependencies><dependency><groupId>org.slf4j</groupId><artifactId>slf4j-api</artifactId><version>1.7.36</version></dependency></dependencies>'
            '</project>\n'
        )
        shaded_props = "groupId=com.thirdparty\nartifactId=helper\nversion=1.0\n"
        cls = b"\xca\xfe\xba\xbeSample"
        with tempfile.TemporaryDirectory() as d:
            src, rev_dst, fwd_dst = os.path.join(d, "in"), os.path.join(d, "rev"), os.path.join(d, "fwd")
            sdir = os.path.join(src, "org/springframework/spring-sample/5.3.39")
            os.makedirs(sdir)
            open(os.path.join(sdir, "spring-sample-5.3.39.pom"), "w").write(pom_xml)
            _make_jar(os.path.join(sdir, "spring-sample-5.3.39.jar"), [
                ("META-INF/MANIFEST.MF", b"Manifest-Version: 1.0\r\n\r\n"),
                ("org/springframework/Sample.class", cls),
                ("META-INF/maven/", b""),
                ("META-INF/maven/org.springframework/", b""),
                ("META-INF/maven/org.springframework/spring-sample/", b""),
                ("META-INF/maven/org.springframework/spring-sample/pom.properties", pom_props),
                ("META-INF/maven/org.springframework/spring-sample/pom.xml", pom_xml),
                ("META-INF/maven/com.thirdparty/helper/pom.properties", shaded_props),
            ])
            r.main(["relocate", "--reverse", "--source", src, "--dest", rev_dst, "--version", "5.3.39", "--version-map", "5.3.39=5.3.39.1"])
            rev_jar = os.path.join(rev_dst, "io/github/ltsboot/framework/spring-sample/5.3.39.1/spring-sample-5.3.39.1.jar")
            with zipfile.ZipFile(rev_jar, "r") as z:
                names = set(z.namelist())
                self.assertNotIn("META-INF/maven/org.springframework/spring-sample/pom.properties", names)
                self.assertNotIn("META-INF/maven/org.springframework/spring-sample/pom.xml", names)
                self.assertNotIn("META-INF/maven/org.springframework/", names)
                self.assertIn("META-INF/maven/io.github.ltsboot.framework/spring-sample/pom.properties", names)
                self.assertIn("META-INF/maven/io.github.ltsboot.framework/spring-sample/pom.xml", names)
                self.assertEqual(
                    z.read("META-INF/maven/io.github.ltsboot.framework/spring-sample/pom.properties").decode("utf-8"),
                    pom_props.replace("groupId=org.springframework", "groupId=io.github.ltsboot.framework").replace("version=5.3.39", "version=5.3.39.1"),
                )
                inner_pom = z.read("META-INF/maven/io.github.ltsboot.framework/spring-sample/pom.xml").decode("utf-8")
                self.assertIn("<groupId>io.github.ltsboot.framework</groupId><artifactId>spring-sample</artifactId><version>5.3.39.1</version>", inner_pom)
                self.assertIn("<groupId>org.slf4j</groupId>", inner_pom)
                self.assertEqual(z.read("META-INF/maven/com.thirdparty/helper/pom.properties").decode("utf-8"), shaded_props)
                self.assertEqual(z.read("org/springframework/Sample.class"), cls)

            r.main(["relocate", "--source", rev_dst, "--dest", fwd_dst, "--version", "5.3.39.1"])
            fwd_jar = os.path.join(fwd_dst, "org/springframework/spring-sample/5.3.39.1/spring-sample-5.3.39.1.jar")
            with zipfile.ZipFile(fwd_jar, "r") as z:
                self.assertIn("META-INF/maven/org.springframework/spring-sample/pom.properties", z.namelist())
                self.assertEqual(
                    z.read("META-INF/maven/org.springframework/spring-sample/pom.properties").decode("utf-8"),
                    pom_props.replace("version=5.3.39", "version=5.3.39.1"),
                )
                self.assertIn("<groupId>org.springframework</groupId>", z.read("META-INF/maven/org.springframework/spring-sample/pom.xml").decode("utf-8"))

    def test_gradle_plugin_marker_roundtrip_preserves_plugin_jar(self):
        marker_pom = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>'
            '<groupId>org.springframework.boot</groupId><artifactId>org.springframework.boot.gradle.plugin</artifactId>'
            '<version>2.7.18.1</version><packaging>pom</packaging>'
            '<dependencies><dependency><groupId>org.springframework.boot</groupId>'
            '<artifactId>spring-boot-gradle-plugin</artifactId><version>2.7.18.1</version></dependency></dependencies>'
            '</project>\n'
        )
        plugin_pom = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>'
            '<groupId>org.springframework.boot</groupId><artifactId>spring-boot-gradle-plugin</artifactId>'
            '<version>2.7.18.1</version></project>\n'
        )
        with tempfile.TemporaryDirectory() as d:
            src, rev_dst, fwd_dst = os.path.join(d, "in"), os.path.join(d, "rev"), os.path.join(d, "fwd")
            mdir = os.path.join(src, "org/springframework/boot/org.springframework.boot.gradle.plugin/2.7.18.1")
            gdir = os.path.join(src, "org/springframework/boot/spring-boot-gradle-plugin/2.7.18.1")
            os.makedirs(mdir)
            os.makedirs(gdir)
            open(os.path.join(mdir, "org.springframework.boot.gradle.plugin-2.7.18.1.pom"), "w").write(marker_pom)
            open(os.path.join(gdir, "spring-boot-gradle-plugin-2.7.18.1.pom"), "w").write(plugin_pom)
            gjar = os.path.join(gdir, "spring-boot-gradle-plugin-2.7.18.1.jar")
            _make_jar(gjar, [("META-INF/gradle-plugins/org.springframework.boot.properties",
                              "implementation-class=org.springframework.boot.gradle.plugin.SpringBootPlugin\n")])
            r.main(["relocate", "--reverse", "--source", src, "--dest", rev_dst, "--version", "2.7.18.1"])
            rev_marker = open(os.path.join(rev_dst, "io/github/ltsboot/boot/org.springframework.boot.gradle.plugin/2.7.18.1/org.springframework.boot.gradle.plugin-2.7.18.1.pom")).read()
            self.assertIn("<groupId>io.github.ltsboot.boot</groupId><artifactId>org.springframework.boot.gradle.plugin</artifactId>", rev_marker)
            self.assertIn("<groupId>io.github.ltsboot.boot</groupId><artifactId>spring-boot-gradle-plugin</artifactId>", rev_marker)
            # Gradle plugin jar has no META-INF/maven descriptors -> stays byte-identical
            self.assertEqual(
                open(gjar, "rb").read(),
                open(os.path.join(rev_dst, "io/github/ltsboot/boot/spring-boot-gradle-plugin/2.7.18.1/spring-boot-gradle-plugin-2.7.18.1.jar"), "rb").read(),
            )
            r.main(["relocate", "--source", rev_dst, "--dest", fwd_dst, "--version", "2.7.18.1"])
            fwd_marker = open(os.path.join(fwd_dst, "org/springframework/boot/org.springframework.boot.gradle.plugin/2.7.18.1/org.springframework.boot.gradle.plugin-2.7.18.1.pom")).read()
            self.assertEqual(fwd_marker, marker_pom)



class BundleTests(unittest.TestCase):
    def test_bundle_keeps_only_md5_and_sha1_by_default(self):
        import argparse
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(r, "check_central", return_value=[]):
            d = os.path.join(tmp, "repo", "io", "github", "ltsboot", "x", "a", "1.0")
            os.makedirs(d)
            for name in ("a-1.0.pom", "a-1.0.jar"):
                path = os.path.join(d, name)
                with open(path, "wb") as fh:
                    fh.write(b"content " + name.encode())
                r.write_checksums(path)
            out = os.path.join(tmp, "b.zip")
            r.bundle(argparse.Namespace(repo_dir=os.path.join(tmp, "repo"), out=out, allow_unsigned=True,
                                        all_checksums=False))
            names = zipfile.ZipFile(out).namelist()
            self.assertEqual(6, len(names))
            self.assertFalse([n for n in names if n.endswith((".sha256", ".sha512"))])
            r.bundle(argparse.Namespace(repo_dir=os.path.join(tmp, "repo"), out=out, allow_unsigned=True,
                                        all_checksums=True))
            self.assertEqual(10, len(zipfile.ZipFile(out).namelist()))

if __name__ == "__main__":
    unittest.main()
