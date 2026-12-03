#!/usr/bin/env python3
# Copyright 2026 the ltsboot contributors.
# SPDX-License-Identifier: Apache-2.0
"""lts-relocator: re-publish ltsboot artifacts under the original org.springframework.* groupIds.

Sub-commands:
  relocate  rewrite a Maven repository layout (POMs, Gradle .module, checksums, optional GPG signatures)
  deploy    PUT a repository layout to a Maven repository manager (Nexus / Artifactory)
  sign      write checksums (+ .asc) for every file of a repository layout (e.g. the lts-bom POMs)
  bundle    check the Maven Central Portal requirements and zip a repository layout
  central-upload / central-status   Central Portal Publisher API (USER_MANAGED by default: a human clicks Publish)
  fetch     download artifacts (pom, jar, sources + upstream .sha1) from a Maven repository, for tests

`relocate` forward (default): io.github.ltsboot.* -> org.springframework.*, version unchanged (X.Y.Z.N).
`relocate --reverse`: original groupIds -> public groupIds (test helper; use --version-map OLD=NEW).
Jars without Maven descriptors (META-INF/maven/plugin.xml or mapped pom.properties/pom.xml) and all non-POM payloads
are copied byte-for-byte. When a jar contains those descriptors, only them are rewritten and every other entry stays
byte-identical. Python 3 standard library only (plus the `gpg` binary for signing).
"""
import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile

CHECKSUMS = (("md5", ".md5"), ("sha1", ".sha1"), ("sha256", ".sha256"), ("sha512", ".sha512"))
SKIP_SUFFIXES = (".md5", ".sha1", ".sha256", ".sha512", ".asc", ".lastUpdated", ".repositories")
SKIP_NAMES = ("maven-metadata.xml", "maven-metadata-local.xml", "_remote.repositories")

# ---------------------------------------------------------------- POM rewriting (text-preserving)

_TOKEN = re.compile(
    r"<!--.*?-->|<\?.*?\?>|<!\[CDATA\[.*?\]\]>|<!(?!--|\[)[^>]*>"
    r"|<(/?)([A-Za-z_][\w.:-]*)((?:[^>\"']|\"[^\"]*\"|'[^']*')*?)(/?)>", re.S)
_COORD_PARENTS = {"parent", "dependency", "exclusion", "plugin", "extension"}


class _Node:
    __slots__ = ("name", "start", "open_end", "close_start", "end", "children", "parent")

    def __init__(self, name, open_end, parent, start=0):
        self.name, self.open_end, self.close_start, self.children, self.parent = name, open_end, None, [], parent
        self.start, self.end = start, None


def _parse(text):
    root = _Node("#doc", 0, None)
    cur = root
    for m in _TOKEN.finditer(text):
        if m.group(2) is None:
            continue
        closing, name, selfclose = m.group(1), m.group(2), m.group(4)
        if closing:
            if cur.name == name and cur.parent is not None:
                cur.close_start, cur.end = m.start(), m.end()
                cur = cur.parent
        else:
            node = _Node(name, m.end(), cur, m.start())
            cur.children.append(node)
            if selfclose:
                node.close_start = node.end = m.end()
            else:
                cur = node
    return root


def _child(node, name):
    for c in node.children:
        if c.name == name and c.close_start is not None and not c.children:
            return c
    return None


def rewrite_pom(text, map_gav):
    """map_gav(group, artifact, version_or_None) -> (group, version_or_None) or None when untouched."""
    doc = _parse(text)
    project = next((c for c in doc.children if c.name == "project"), None)
    if project is None:
        raise ValueError("no <project> element")
    edits = []

    def val(n):
        return text[n.open_end:n.close_start].strip() if n is not None else None

    def _child_node(node, name):
        return next((c for c in node.children if c.name == name), None)

    props = {}
    props_node = _child_node(project, "properties")
    if props_node is not None:
        for c in props_node.children:
            if c.close_start is not None and not c.children:
                props[c.name] = val(c)
    parent_node = _child_node(project, "parent")
    parent_ver = val(_child(parent_node, "version")) if parent_node is not None else None
    root_ver = val(_child(project, "version")) or parent_ver
    if root_ver and "${" not in root_ver:
        props["project.version"] = root_ver
    if parent_ver and "${" not in parent_ver:
        props["project.parent.version"] = parent_ver

    def resolve_ver(raw):
        if not raw:
            return None
        if "${" not in raw:
            return raw
        if raw.startswith("${") and raw.endswith("}") and "${" not in raw[2:-1]:
            resolved = props.get(raw[2:-1])
            if resolved and "${" not in resolved:
                return resolved
        return None

    def visit(node, is_root=False):
        if node.name in _COORD_PARENTS or is_root:
            g, a, v = _child(node, "groupId"), _child(node, "artifactId"), _child(node, "version")
            group, art, ver = val(g), val(a), val(v)
            if is_root and group is None:  # inherited from <parent>
                group = val(_child(parent_node, "groupId")) if parent_node is not None else None
            if group and art and "${" not in group and "${" not in art:
                res = map_gav(group, art, resolve_ver(ver))
                if res:
                    ng, nv = res
                    if g is not None and ng != group:
                        edits.append((g.open_end, g.close_start, ng))
                    if v is not None and ver and "${" not in ver and nv and nv != ver:
                        edits.append((v.open_end, v.close_start, nv))
        for c in node.children:
            visit(c)

    visit(project, True)
    for s, e, new in sorted(edits, reverse=True):
        text = text[:s] + new + text[e:]
    return text


# ---------------------------------------------------------------- Jar Maven descriptor rewriting

_PROP_LINE = re.compile(r"^([ \t]*)(groupId|artifactId|version)([ \t]*[=:][ \t]*)(.*?)([ \t]*\r?\n?)$")
_MAVEN_POM_ENTRY = re.compile(r"^META-INF/maven/([^/]+)/([^/]+)/(pom\.properties|pom\.xml)$")


def rewrite_plugin_xml(text, map_gav, old_ver=None):
    """Rewrite a Maven plugin descriptor (META-INF/maven/plugin.xml) text-preservingly:
    top-level <groupId> (and <version> if it equals old_ver, or when old_ver is None) plus
    <dependencies>/<dependency> entries matching mapped groups; everything else stays byte-identical."""
    doc = _parse(text)
    plugin = next((c for c in doc.children if c.name == "plugin"), None)
    if plugin is None:
        raise ValueError("no <plugin> element")
    edits = []

    def val(n):
        return text[n.open_end:n.close_start].strip() if n is not None else None

    def rewrite_node(node, check_old_ver=False):
        g, a, v = _child(node, "groupId"), _child(node, "artifactId"), _child(node, "version")
        group, art, ver = val(g), val(a), val(v)
        if group and art and "${" not in group and "${" not in art:
            ver_plain = ver if (ver and "${" not in ver) else None
            ver_arg = ver_plain if (not check_old_ver or old_ver is None or ver_plain == old_ver) else None
            res = map_gav(group, art, ver_arg)
            if res:
                ng, nv = res
                if g is not None and ng != group:
                    edits.append((g.open_end, g.close_start, ng))
                if v is not None and ver_arg and nv and nv != ver_arg:
                    edits.append((v.open_end, v.close_start, nv))

    rewrite_node(plugin, check_old_ver=True)
    deps = next((c for c in plugin.children if c.name == "dependencies"), None)
    if deps is not None:
        for dep in deps.children:
            if dep.name == "dependency":
                rewrite_node(dep, check_old_ver=False)

    for s, e, new in sorted(edits, reverse=True):
        text = text[:s] + new + text[e:]
    return text


def rewrite_pom_properties(text, map_gav, path_group=None, path_art=None, old_ver=None):
    """Rewrite groupId (and version if mapped) in META-INF/maven/<g>/<a>/pom.properties.
    Returns (new_text, new_group)."""
    lines = text.splitlines(True)
    vals = {}
    for line in lines:
        m = _PROP_LINE.match(line)
        if m:
            vals[m.group(2)] = m.group(4)
    g = vals.get("groupId") or path_group
    a = vals.get("artifactId") or path_art
    v = vals.get("version")
    if not g or not a:
        return text, path_group
    v_arg = v if (old_ver is None or v == old_ver) else None
    res = map_gav(g, a, v_arg)
    if not res:
        return text, path_group
    ng, nv = res
    out = []
    for line in lines:
        m = _PROP_LINE.match(line)
        if m:
            key = m.group(2)
            if key == "groupId" and ng != m.group(4):
                line = m.group(1) + key + m.group(3) + ng + m.group(5)
            elif key == "version" and nv and (old_ver is None or m.group(4) == old_ver) and nv != m.group(4):
                line = m.group(1) + key + m.group(3) + nv + m.group(5)
        out.append(line)
    return "".join(out), ng


def _pom_root_version(text):
    doc = _parse(text)
    project = next((c for c in doc.children if c.name == "project"), None)
    if project is None:
        return None
    val = lambda n: text[n.open_end:n.close_start].strip() if n is not None else None
    parent_node = next((c for c in project.children if c.name == "parent"), None)
    parent_ver = val(_child(parent_node, "version")) if parent_node is not None else None
    root_ver = val(_child(project, "version")) or parent_ver
    return root_ver if (root_ver and "${" not in root_ver) else None


def _clone_zipinfo(zi, new_name, keep_extra=True):
    dt = zi.date_time if zi.date_time >= (1980, 1, 1, 0, 0, 0) else (1980, 1, 1, 0, 0, 0)
    nzi = zipfile.ZipInfo(new_name, date_time=dt)
    nzi.compress_type = zi.compress_type
    nzi.comment = zi.comment
    nzi.create_system = zi.create_system
    nzi.internal_attr = zi.internal_attr
    nzi.external_attr = zi.external_attr
    if keep_extra:
        nzi.extra = zi.extra
    return nzi


def rewrite_jar(src_path, dst_path, map_gav, old_ver=None):
    """Copy a jar to dst_path, rewriting META-INF/maven/plugin.xml and mapped
    META-INF/maven/<g>/<a>/pom.{properties,xml} entries if present. Returns True when rewritten;
    otherwise copies src_path byte-for-byte and returns False."""
    if not zipfile.is_zipfile(src_path):
        shutil.copyfile(src_path, dst_path)
        return False
    try:
        zin = zipfile.ZipFile(src_path, "r")
    except zipfile.BadZipFile:
        shutil.copyfile(src_path, dst_path)
        return False
    with zin:
        infos = zin.infolist()
        candidates = [zi.filename for zi in infos
                      if zi.filename == "META-INF/maven/plugin.xml" or _MAVEN_POM_ENTRY.match(zi.filename)]
        if not candidates:
            shutil.copyfile(src_path, dst_path)
            return False

        prop_versions = {}
        for name in candidates:
            m = _MAVEN_POM_ENTRY.match(name)
            if m and m.group(3) == "pom.properties":
                for line in zin.read(name).decode("utf-8").splitlines():
                    pm = _PROP_LINE.match(line)
                    if pm and pm.group(2) == "version":
                        prop_versions[(m.group(1), m.group(2))] = pm.group(4)

        rewritten = {}
        for name in candidates:
            raw = zin.read(name)
            text = raw.decode("utf-8")
            if name == "META-INF/maven/plugin.xml":
                new_text = rewrite_plugin_xml(text, map_gav, old_ver=old_ver)
                new_bytes = new_text.encode("utf-8")
                if new_bytes != raw:
                    rewritten[name] = (name, new_bytes)
            else:
                m = _MAVEN_POM_ENTRY.match(name)
                pg, pa, leaf = m.group(1), m.group(2), m.group(3)
                if leaf == "pom.properties":
                    new_text, ng = rewrite_pom_properties(text, map_gav, pg, pa, old_ver=old_ver)
                    new_name = "META-INF/maven/%s/%s/pom.properties" % (ng, pa)
                    new_bytes = new_text.encode("utf-8")
                    if new_name != name or new_bytes != raw:
                        rewritten[name] = (new_name, new_bytes)
                else:
                    new_text = rewrite_pom(text, map_gav)
                    rv = _pom_root_version(text) or prop_versions.get((pg, pa))
                    rv_arg = rv if (old_ver is None or rv == old_ver) else None
                    res = map_gav(pg, pa, rv_arg)
                    ng = res[0] if res else pg
                    new_name = "META-INF/maven/%s/%s/pom.xml" % (ng, pa)
                    new_bytes = new_text.encode("utf-8")
                    if new_name != name or new_bytes != raw:
                        rewritten[name] = (new_name, new_bytes)

        if not rewritten:
            shutil.copyfile(src_path, dst_path)
            return False

        final_files = set()
        moved_dirs = {}
        for zi in infos:
            if zi.filename.endswith("/"):
                continue
            new_name = rewritten[zi.filename][0] if zi.filename in rewritten else zi.filename
            final_files.add(new_name)
            if zi.filename in rewritten and new_name != zi.filename:
                om = _MAVEN_POM_ENTRY.match(zi.filename)
                nm = _MAVEN_POM_ENTRY.match(new_name)
                if om and nm:
                    moved_dirs["META-INF/maven/%s/" % om.group(1)] = "META-INF/maven/%s/" % nm.group(1)
                    moved_dirs["META-INF/maven/%s/%s/" % (om.group(1), om.group(2))] = (
                        "META-INF/maven/%s/%s/" % (nm.group(1), nm.group(2)))

        written = set()
        with zipfile.ZipFile(dst_path, "w") as zout:
            for zi in infos:
                name = zi.filename
                if name in moved_dirs:
                    new_dir = moved_dirs[name]
                    if any(f.startswith(name) for f in final_files) and name not in written:
                        zout.writestr(_clone_zipinfo(zi, name, keep_extra=True), b"")
                        written.add(name)
                    if new_dir not in written:
                        zout.writestr(_clone_zipinfo(zi, new_dir, keep_extra=False), b"")
                        written.add(new_dir)
                elif name in rewritten:
                    new_name, data = rewritten[name]
                    zout.writestr(_clone_zipinfo(zi, new_name, keep_extra=False), data)
                    written.add(new_name)
                else:
                    if name not in written:
                        zout.writestr(_clone_zipinfo(zi, name, keep_extra=True), zin.read(name))
                        written.add(name)
    return True


# ---------------------------------------------------------------- POM project metadata (Maven Central)

METADATA_ELEMENTS = ("name", "description", "url", "organization", "licenses", "developers", "scm", "issueManagement")
APACHE = ("<licenses>\n    <license>\n      <name>Apache License, Version 2.0</name>\n"
          "      <url>https://www.apache.org/licenses/LICENSE-2.0</url>\n      <distribution>repo</distribution>\n"
          "    </license>\n  </licenses>")


def _esc(v):
    return v.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def apply_metadata(text, meta, artifact, group_id=None, version=None):
    """Replace the project-level name/description/url/organization/developers/scm/issueManagement of a POM with the
    ltsboot values in `meta` (one entry of the --pom-metadata file); licenses are kept (Apache 2.0 added if absent).
    Templates may use {artifactId} and {original_name}. When the POM inherits its groupId or version from the parent,
    `group_id` / `version` are written explicitly (the Central Portal validator does not resolve inherited coordinates)."""
    doc = _parse(text)
    project = next((c for c in doc.children if c.name == "project"), None)
    if project is None:
        raise ValueError("no <project> element")
    top = {c.name: c for c in project.children}
    orig_name = text[top["name"].open_end:top["name"].close_start].strip() if "name" in top else artifact
    fmt = lambda v: v.format(artifactId=artifact, original_name=orig_name)
    repo = meta["repository"]
    block = ["<name>%s</name>" % _esc(fmt(meta["name"])), "<description>%s</description>" % _esc(fmt(meta["description"])),
             "<url>%s</url>" % repo,
             "<organization>\n    <name>%s</name>\n    <url>%s</url>\n  </organization>" % (
                 _esc(meta["organization"]["name"]), meta["organization"]["url"])]
    lic = top.get("licenses")
    block.append(text[lic.start:lic.end] if lic is not None else APACHE)
    block.append("<developers>\n" + "".join(
        "    <developer>\n      <id>%s</id>\n      <name>%s</name>\n      <url>%s</url>\n    </developer>\n" % (
            d["id"], _esc(d["name"]), d["url"]) for d in meta["developers"]) + "  </developers>")
    block.append("<scm>\n    <connection>scm:git:%s.git</connection>\n    <developerConnection>scm:git:%s.git"
                 "</developerConnection>\n    <url>%s</url>\n  </scm>" % (repo, repo, repo))
    block.append("<issueManagement>\n    <system>GitHub</system>\n    <url>%s/issues</url>\n  </issueManagement>" % repo)
    remove = sorted((top[n] for n in METADATA_ELEMENTS if n in top), key=lambda n: n.start)
    anchor = top.get("version") or top.get("artifactId")
    if anchor is None:
        raise ValueError("POM without project artifactId")
    edits = [(n.start, n.end, "") for n in remove]
    art_el = top.get("artifactId")
    if group_id and "groupId" not in top and art_el is not None:
        edits.append((art_el.start, art_el.start, "<groupId>%s</groupId>\n  " % group_id))
    if version and "version" not in top:
        block.insert(0, "<version>%s</version>" % version)
    edits.append((anchor.end, anchor.end, "".join("\n  " + b for b in block)))
    for st, en, new in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
        if not new:  # drop the element and the whitespace before it on its line
            while st > 0 and text[st - 1] in " \t":
                st -= 1
            if st > 0 and text[st - 1] == "\n":
                st -= 1
        text = text[:st] + new + text[en:]
    return text


# ---------------------------------------------------------------- Gradle module metadata

def rewrite_module(text, map_gav, out_dir=None, ver_rename=None):
    d = json.loads(text)

    def fix(obj, gk="group", mk="module", vk="version", plain_version=True):
        g, m = obj.get(gk), obj.get(mk)
        if not g or not m:
            return
        v = obj.get(vk)
        res = map_gav(g, m, v if isinstance(v, str) else None)
        if res:
            obj[gk] = res[0]
            if isinstance(v, str) and res[1]:
                obj[vk] = res[1]

    comp = d.get("component", {})
    if comp:
        fix(comp)
    for var in d.get("variants", []):
        if "available-at" in var:
            fix(var["available-at"])
        for dep in list(var.get("dependencies", [])) + list(var.get("dependencyConstraints", [])):
            g, m, ver = dep.get("group"), dep.get("module"), dep.get("version", {})
            if not g or not m:
                continue
            req = (ver.get("requires") or ver.get("strictly") or ver.get("prefers")) if isinstance(ver, dict) else None
            res = map_gav(g, m, req)
            if res:
                dep["group"] = res[0]
                if isinstance(ver, dict) and req and res[1]:
                    for k in ("requires", "prefers", "strictly"):
                        if ver.get(k) == req:
                            ver[k] = res[1]
        for fobj in var.get("files", []):
            fname = fobj.get("name")
            if not fname:
                continue
            if ver_rename is not None:
                art, old_v, new_v = ver_rename
                if new_v != old_v and fname.startswith("%s-%s" % (art, old_v)):
                    new_fname = "%s-%s%s" % (art, new_v, fname[len(art) + 1 + len(old_v):])
                    if fobj.get("url") == fname:
                        fobj["url"] = new_fname
                    fobj["name"] = fname = new_fname
            if out_dir is not None:
                fpath = os.path.join(out_dir, fname)
                if os.path.isfile(fpath):
                    with open(fpath, "rb") as fh:
                        data = fh.read()
                    fobj["size"] = len(data)
                    for algo, _ext in CHECKSUMS:
                        if algo in fobj:
                            fobj[algo] = hashlib.new(algo, data).hexdigest()
    return json.dumps(d, indent=2) + "\n"


# ---------------------------------------------------------------- relocate

def load_mapping(path):
    with open(path, encoding="utf-8") as fh:
        groups = json.load(fh)["groups"]
    if len(set(groups.values())) != len(groups):
        raise SystemExit("mapping.json: target groupIds must be unique")
    return groups


def discover(src, src_groups, only_versions):
    """Yield (group, artifact, version, filename, abspath) for files in a Maven repo layout."""
    for dirpath, _dirs, files in os.walk(src):
        rel = os.path.relpath(dirpath, src).split(os.sep)
        if len(rel) < 3 or rel == ["."]:
            continue
        group, art, ver = ".".join(rel[:-2]), rel[-2], rel[-1]
        if group not in src_groups or (only_versions and ver not in only_versions):
            continue
        for f in sorted(files):
            if f in SKIP_NAMES or f.endswith(SKIP_SUFFIXES):
                continue
            yield group, art, ver, f, os.path.join(dirpath, f)


def write_checksums(path):
    data = open(path, "rb").read()
    for algo, ext in CHECKSUMS:
        with open(path + ext, "w", encoding="ascii") as fh:
            fh.write(hashlib.new(algo, data).hexdigest())


def gpg_sign(path, key, homedir, passphrase_file):
    cmd = ["gpg", "--batch", "--yes", "--armor", "--detach-sign", "--local-user", key, "--output", path + ".asc"]
    if homedir:
        cmd[1:1] = ["--homedir", homedir]
    if passphrase_file:
        cmd[1:1] = ["--pinentry-mode", "loopback", "--passphrase-file", passphrase_file]
    cmd.append(path)
    # gpg-agent needs a homedir on a filesystem that supports unix sockets (not a macOS/Docker bind mount)
    subprocess.run(cmd, check=True, timeout=120)


def relocate(args):
    mapping = load_mapping(args.config)
    version_map = dict(kv.split("=", 1) for kv in args.version_map)
    if args.reverse:
        group_map = {v: k for k, v in mapping.items()}
    else:
        group_map = dict(mapping)
    # all lines in ONE pass: cross-line references (Boot -> Framework 5.3.39.1) must be mapped too
    items = list(discover(args.source, set(group_map), set(args.version or ())))
    if not items:
        raise SystemExit("nothing to relocate under %s for groups %s" % (args.source, sorted(group_map)))
    known = {(g, a) for g, a, *_ in items}
    known_versions = {(g, a, v) for g, a, v, *_ in items}

    def map_gav(group, art, ver):
        if group not in group_map:
            return None
        if args.reverse:  # original groupIds are shared with upstream: only touch artifacts/versions in this pass
            if (group, art) not in known:
                return None
            if ver is not None and (group, art, ver) not in known_versions:
                return None
        return group_map[group], version_map.get(ver, ver) if ver else ver

    if args.sign_key:
        if not shutil.which("gpg"):
            raise SystemExit("gpg not found")
    pom_meta = None
    if args.pom_metadata:
        with open(args.pom_metadata, encoding="utf-8") as fh:
            pom_meta = json.load(fh)
    count = 0
    # Process .module files after payloads so embedded jar sizes/checksums reflect any rewritten jar descriptors.
    for group, art, ver, fname, path in sorted(items, key=lambda it: it[3].endswith(".module")):
        nver = version_map.get(ver, ver)
        nname = fname
        if nver != ver and fname.startswith("%s-%s" % (art, ver)):
            nname = "%s-%s%s" % (art, nver, fname[len(art) + 1 + len(ver):])
        out_dir = os.path.join(args.dest, *group_map[group].split("."), art, nver)
        os.makedirs(out_dir, exist_ok=True)
        out = os.path.join(out_dir, nname)
        if fname.endswith(".pom"):
            with open(path, encoding="utf-8") as fh:
                new = rewrite_pom(fh.read(), map_gav)
            if pom_meta is not None:
                meta = pom_meta.get(group_map[group])
                if meta is None:
                    raise SystemExit("--pom-metadata has no entry for %s" % group_map[group])
                new = apply_metadata(new, dict(pom_meta.get("_common", {}), **meta), art, group_map[group], nver)
            with open(out, "w", encoding="utf-8", newline="") as fh:
                fh.write(new)
        elif fname.endswith(".module"):
            with open(path, encoding="utf-8") as fh:
                new = rewrite_module(fh.read(), map_gav, out_dir=out_dir, ver_rename=(art, ver, nver))
            with open(out, "w", encoding="utf-8", newline="") as fh:
                fh.write(new)
        elif fname.endswith(".jar"):
            rewrite_jar(path, out, map_gav, old_ver=ver)
        else:
            shutil.copyfile(path, out)  # byte-identical payload
        write_checksums(out)
        if args.sign_key:
            gpg_sign(out, args.sign_key, args.gpg_home, args.gpg_passphrase_file)
        count += 1
    print("relocated %d files (%d artifacts) -> %s" % (count, len(known), args.dest))


# ---------------------------------------------------------------- sign (any repository layout, e.g. lts-bom)

def _payloads(repo_dir):
    for dirpath, _d, fs in os.walk(repo_dir):
        for f in sorted(fs):
            if f in SKIP_NAMES or f.endswith(SKIP_SUFFIXES):
                continue
            yield os.path.join(dirpath, f)


def sign(args):
    if args.sign_key and not shutil.which("gpg"):
        raise SystemExit("gpg not found")
    n = 0
    for path in _payloads(args.repo_dir):
        write_checksums(path)
        if args.sign_key:
            gpg_sign(path, args.sign_key, args.gpg_home, args.gpg_passphrase_file)
        n += 1
    print("checksummed%s %d files in %s" % (" and signed" if args.sign_key else "", n, args.repo_dir))


# ---------------------------------------------------------------- bundle (Maven Central Portal)

REQUIRED_POM = ("name", "description", "url", "licenses", "developers", "scm")


def check_central(repo_dir, require_signatures=True):
    """Return a list of problems that would make the Central Portal reject the deployment."""
    problems = []
    for dirpath, _d, fs in os.walk(repo_dir):
        poms = [f for f in fs if f.endswith(".pom")]
        if not poms:
            continue
        rel = os.path.relpath(dirpath, repo_dir)
        parts = rel.split(os.sep)
        art, ver = parts[-2], parts[-1]
        if ver.endswith("-SNAPSHOT"):
            problems.append("%s: SNAPSHOT version" % rel)
        pom = "%s-%s.pom" % (art, ver)
        if pom not in fs:
            problems.append("%s: missing %s" % (rel, pom))
            continue
        text = open(os.path.join(dirpath, pom), encoding="utf-8").read()
        project = next((c for c in _parse(text).children if c.name == "project"), None)
        top = {c.name: c for c in project.children} if project is not None else {}
        for el in REQUIRED_POM:
            node = top.get(el)
            if node is None or not text[node.open_end:node.close_start].strip():
                problems.append("%s: POM lacks <%s>" % (rel, el))
        scm = top.get("scm")
        if scm is not None and not any(c.name in ("connection", "url") for c in scm.children):
            problems.append("%s: <scm> needs connection/url" % rel)
        pk = top.get("packaging")
        packaging = text[pk.open_end:pk.close_start].strip() if pk is not None else "jar"
        if packaging != "pom" and "%s-%s.jar" % (art, ver) in fs:
            for cls in ("sources", "javadoc"):
                if "%s-%s-%s.jar" % (art, ver, cls) not in fs:
                    problems.append("%s: missing -%s.jar" % (rel, cls))
            jar_path = os.path.join(dirpath, "%s-%s.jar" % (art, ver))
            if len(parts) >= 3 and zipfile.is_zipfile(jar_path):
                group = ".".join(parts[:-2])
                with zipfile.ZipFile(jar_path, "r") as z:
                    if "META-INF/maven/plugin.xml" in z.namelist():
                        ptxt = z.read("META-INF/maven/plugin.xml").decode("utf-8")
                        pnode = next((c for c in _parse(ptxt).children if c.name == "plugin"), None)
                        pg = _child(pnode, "groupId") if pnode is not None else None
                        pg_val = ptxt[pg.open_end:pg.close_start].strip() if pg is not None else None
                        if pg_val != group:
                            problems.append("%s: plugin.xml <groupId> is %r, expected %r" % (rel, pg_val, group))
        for f in fs:
            if f in SKIP_NAMES or f.endswith(SKIP_SUFFIXES):
                continue
            for ext in (".md5", ".sha1"):
                if f + ext not in fs:
                    problems.append("%s/%s: missing %s" % (rel, f, ext))
            if require_signatures and f + ".asc" not in fs:
                problems.append("%s/%s: missing .asc" % (rel, f))
    return problems


def bundle(args):
    problems = check_central(args.repo_dir, not args.allow_unsigned)
    for pr in problems:
        print("PROBLEM", pr)
    if problems:
        raise SystemExit("%d problem(s): the Central Portal would reject this bundle" % len(problems))
    n = 0
    with zipfile.ZipFile(args.out, "w", zipfile.ZIP_DEFLATED) as z:
        for dirpath, _d, fs in os.walk(args.repo_dir):
            for f in sorted(fs):
                if f in SKIP_NAMES or f.endswith((".lastUpdated", ".repositories")):
                    continue
                # Central needs only .md5/.sha1 next to each file (and its .asc); .sha256/.sha512 only count
                # against the Portal's monthly file-count/size limits.
                if not args.all_checksums and f.endswith((".sha256", ".sha512")):
                    continue
                full = os.path.join(dirpath, f)
                z.write(full, os.path.relpath(full, args.repo_dir).replace(os.sep, "/"))
                n += 1
    print("bundle %s: %d files, Central checks passed%s" % (args.out, n, " (UNSIGNED: dry run only)" if args.allow_unsigned else ""))


# ---------------------------------------------------------------- Central Portal Publisher API

CENTRAL_API = "https://central.sonatype.com/api/v1/publisher"


def _central_auth():
    user, token = os.environ.get("LTS_CENTRAL_USER"), os.environ.get("LTS_CENTRAL_TOKEN")
    if not user or not token:
        raise SystemExit("set LTS_CENTRAL_USER / LTS_CENTRAL_TOKEN (Central Portal user token)")
    return "Bearer " + base64.b64encode(("%s:%s" % (user, token)).encode()).decode()


def central_upload(args):
    """Upload a bundle. USER_MANAGED (default): the Portal validates it and a human must click Publish."""
    import urllib.parse
    import uuid
    boundary = uuid.uuid4().hex
    with open(args.bundle, "rb") as fh:
        payload = fh.read()
    body = (("--%s\r\nContent-Disposition: form-data; name=\"bundle\"; filename=\"%s\"\r\n"
             "Content-Type: application/octet-stream\r\n\r\n") % (boundary, os.path.basename(args.bundle))).encode()
    body += payload + ("\r\n--%s--\r\n" % boundary).encode()
    q = urllib.parse.urlencode({"name": args.name, "publishingType": args.publishing_type})
    req = urllib.request.Request("%s/upload?%s" % (CENTRAL_API, q), data=body, method="POST")
    req.add_header("Authorization", _central_auth())
    req.add_header("Content-Type", "multipart/form-data; boundary=%s" % boundary)
    with urllib.request.urlopen(req, timeout=600) as r:
        print("deployment id:", r.read().decode().strip())
    if args.publishing_type == "USER_MANAGED":
        print("validated deployments wait for a human: Publish at https://central.sonatype.com/publishing/deployments")


def central_status(args):
    import urllib.parse
    req = urllib.request.Request("%s/status?%s" % (CENTRAL_API, urllib.parse.urlencode({"id": args.id})), data=b"", method="POST")
    req.add_header("Authorization", _central_auth())
    with urllib.request.urlopen(req, timeout=60) as r:
        d = json.loads(r.read().decode())
    print(json.dumps(d, indent=2))


# ---------------------------------------------------------------- deploy

def _put(url, path, auth, timeout=120):
    with open(path, "rb") as fh:
        body = fh.read()
    req = urllib.request.Request(url, data=body, method="PUT")
    req.add_header("Authorization", auth)
    req.add_header("Content-Type", "application/octet-stream")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, ""
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:200]


def deploy(args):
    user = args.user or os.environ.get("LTS_DEPLOY_USER")
    pw = args.password or os.environ.get("LTS_DEPLOY_PASSWORD")
    if not user or pw is None:
        raise SystemExit("credentials required: --user/--password or LTS_DEPLOY_USER/LTS_DEPLOY_PASSWORD")
    auth = "Basic " + base64.b64encode(("%s:%s" % (user, pw)).encode()).decode()
    base = args.url.rstrip("/")
    files = []
    for dirpath, _d, fs in os.walk(args.repo_dir):
        for f in fs:
            if f in SKIP_NAMES:
                continue
            files.append(os.path.join(dirpath, f))
    # artifact payloads first, then .pom last per directory is not required by Nexus; keep the Maven order
    # (payload, then its checksums/signature) and publish POMs after jars so that no POM is visible without its jar.
    def key(p):
        base_name = re.sub(r"\.(md5|sha1|sha256|sha512|asc)$", "", p)
        return (os.path.dirname(p), base_name.endswith(".pom"), base_name, p != base_name, p)
    failures = 0
    for p in sorted(files, key=key):
        rel = os.path.relpath(p, args.repo_dir).replace(os.sep, "/")
        status, msg = _put("%s/%s" % (base, rel), p, auth)
        ok = 200 <= status < 300
        if not ok:
            failures += 1
        print("%s %s %s" % (status, "PUT", rel) + ("" if ok else "  " + msg.strip()))
    if failures:
        raise SystemExit("%d upload(s) failed" % failures)
    print("deployed %d files to %s" % (len(files), base))


# ---------------------------------------------------------------- fetch (test helper)

def fetch(args):
    base = args.repo.rstrip("/")
    gavs = list(args.gav)
    if args.gav_file:
        with open(args.gav_file, encoding="utf-8") as fh:
            gavs += [l.strip() for l in fh if l.strip() and not l.lstrip().startswith("#")]
    if not gavs:
        raise SystemExit("fetch: pass --gav or --gav-file")
    for gav in gavs:
        g, a, v = gav.split(":")
        d = "%s/%s/%s" % (g.replace(".", "/"), a, v)
        for suffix, required in ((".pom", True), (".jar", False), ("-sources.jar", False)):
            fn = "%s-%s%s" % (a, v, suffix)
            out_dir = os.path.join(args.dest, d)
            os.makedirs(out_dir, exist_ok=True)
            for ext in ("", ".sha1"):
                try:
                    with urllib.request.urlopen("%s/%s/%s%s" % (base, d, fn, ext), timeout=120) as r:
                        data = r.read()
                except urllib.error.HTTPError as e:
                    if e.code == 404 and not required:
                        break
                    raise
                with open(os.path.join(out_dir, fn + ext), "wb") as fh:
                    fh.write(data)
        print("fetched", gav)


def main(argv=None):
    p = argparse.ArgumentParser(prog="lts_relocator", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("relocate")
    r.add_argument("--config", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "mapping.json"))
    r.add_argument("--source", required=True)
    r.add_argument("--dest", required=True)
    r.add_argument("--version", action="append", help="only process this version (repeatable: pass every line of a release)")
    r.add_argument("--reverse", action="store_true")
    r.add_argument("--version-map", action="append", default=[], metavar="OLD=NEW")
    r.add_argument("--sign-key", help="GPG key id/fingerprint; writes .asc for every file")
    r.add_argument("--gpg-home")
    r.add_argument("--gpg-passphrase-file")
    r.add_argument("--pom-metadata", help="JSON with ltsboot project metadata per target groupId (Maven Central)")
    r.set_defaults(fn=relocate)
    sg = sub.add_parser("sign", help="(re)write checksums and optional .asc for every file of a repository layout")
    sg.add_argument("--repo-dir", required=True)
    sg.add_argument("--sign-key")
    sg.add_argument("--gpg-home")
    sg.add_argument("--gpg-passphrase-file")
    sg.set_defaults(fn=sign)
    b = sub.add_parser("bundle", help="check Central Portal requirements and zip a repository layout")
    b.add_argument("--repo-dir", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--allow-unsigned", action="store_true", help="dry run without signatures (never upload it)")
    b.add_argument("--all-checksums", action="store_true",
                   help="also include .sha256/.sha512 (default: only the .md5/.sha1 that Central requires)")
    b.set_defaults(fn=bundle)
    cu = sub.add_parser("central-upload", help="upload a bundle to the Central Portal (LTS_CENTRAL_USER/LTS_CENTRAL_TOKEN)")
    cu.add_argument("--bundle", required=True)
    cu.add_argument("--name", required=True)
    cu.add_argument("--publishing-type", choices=("USER_MANAGED", "AUTOMATIC"), default="USER_MANAGED")
    cu.set_defaults(fn=central_upload)
    cs = sub.add_parser("central-status")
    cs.add_argument("--id", required=True)
    cs.set_defaults(fn=central_status)
    d = sub.add_parser("deploy")
    d.add_argument("--repo-dir", required=True)
    d.add_argument("--url", required=True, help="repository URL, e.g. https://nexus/repository/maven-releases")
    d.add_argument("--user")
    d.add_argument("--password")
    d.set_defaults(fn=deploy)
    f = sub.add_parser("fetch")
    f.add_argument("--repo", default="https://repo.maven.apache.org/maven2")
    f.add_argument("--gav", action="append", default=[], metavar="G:A:V")
    f.add_argument("--gav-file", help="file with one G:A:V per line (# comments allowed), e.g. releases/2.7.18.1.txt")
    f.add_argument("--dest", required=True)
    f.set_defaults(fn=fetch)
    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
