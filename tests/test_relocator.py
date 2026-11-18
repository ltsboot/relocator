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
