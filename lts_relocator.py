#!/usr/bin/env python3
# Copyright 2026 the ltsboot contributors.
# SPDX-License-Identifier: Apache-2.0
"""lts-relocator: re-publish ltsboot artifacts under the original org.springframework.* groupIds.

Sub-commands:
  relocate  rewrite a Maven repository layout (POMs, Gradle .module, checksums, optional GPG signatures)
  deploy    PUT a repository layout to a Maven repository manager (Nexus / Artifactory)
  fetch     download artifacts (pom, jar, sources + upstream .sha1) from a Maven repository, for tests

`relocate` forward (default): io.github.ltsboot.* -> org.springframework.*, version unchanged (X.Y.Z.N).
`relocate --reverse`: original groupIds -> public groupIds (test helper; use --version-map OLD=NEW).
Jars and every non-POM payload are copied byte-for-byte. Python 3 standard library only (plus the `gpg` binary for signing).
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

CHECKSUMS = (("md5", ".md5"), ("sha1", ".sha1"), ("sha256", ".sha256"), ("sha512", ".sha512"))
SKIP_SUFFIXES = (".md5", ".sha1", ".sha256", ".sha512", ".asc", ".lastUpdated", ".repositories")
SKIP_NAMES = ("maven-metadata.xml", "maven-metadata-local.xml", "_remote.repositories")

# ---------------------------------------------------------------- POM rewriting (text-preserving)

_TOKEN = re.compile(
    r"<!--.*?-->|<\?.*?\?>|<!\[CDATA\[.*?\]\]>|<!(?!--|\[)[^>]*>"
    r"|<(/?)([A-Za-z_][\w.:-]*)((?:[^>\"']|\"[^\"]*\"|'[^']*')*?)(/?)>", re.S)
_COORD_PARENTS = {"parent", "dependency", "exclusion", "plugin", "extension"}


class _Node:
    __slots__ = ("name", "open_end", "close_start", "children", "parent")

    def __init__(self, name, open_end, parent):
        self.name, self.open_end, self.close_start, self.children, self.parent = name, open_end, None, [], parent


def _parse(text):
    root = _Node("#doc", 0, None)
    cur = root
    for m in _TOKEN.finditer(text):
        if m.group(2) is None:
            continue
        closing, name, selfclose = m.group(1), m.group(2), m.group(4)
        if closing:
            if cur.name == name and cur.parent is not None:
                cur.close_start = m.start()
                cur = cur.parent
        else:
            node = _Node(name, m.end(), cur)
            cur.children.append(node)
            if selfclose:
                node.close_start = m.end()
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

    def visit(node, is_root=False):
        if node.name in _COORD_PARENTS or is_root:
            g, a, v = _child(node, "groupId"), _child(node, "artifactId"), _child(node, "version")
            group, art, ver = val(g), val(a), val(v)
            if is_root and group is None:  # inherited from <parent>
                p = _child_node(node, "parent")
                group = val(_child(p, "groupId")) if p is not None else None
            if group and art and "${" not in group and "${" not in art:
                res = map_gav(group, art, ver if ver and "${" not in ver else None)
                if res:
                    ng, nv = res
                    if g is not None and ng != group:
                        edits.append((g.open_end, g.close_start, ng))
                    if v is not None and ver and nv and nv != ver:
                        edits.append((v.open_end, v.close_start, nv))
        for c in node.children:
            visit(c)

    def _child_node(node, name):
        return next((c for c in node.children if c.name == name), None)

    visit(project, True)
    for s, e, new in sorted(edits, reverse=True):
        text = text[:s] + new + text[e:]
    return text


# ---------------------------------------------------------------- Gradle module metadata

def rewrite_module(text, map_gav):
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
            req = ver.get("requires") if isinstance(ver, dict) else None
            res = map_gav(g, m, req)
            if res:
                dep["group"] = res[0]
                if isinstance(ver, dict) and req and res[1]:
                    for k in ("requires", "prefers", "strictly"):
                        if ver.get(k) == req:
                            ver[k] = res[1]
    return json.dumps(d, indent=2) + "\n"


# ---------------------------------------------------------------- relocate

def load_mapping(path):
    with open(path, encoding="utf-8") as fh:
        groups = json.load(fh)["groups"]
    if len(set(groups.values())) != len(groups):
        raise SystemExit("mapping.json: target groupIds must be unique")
    return groups


def discover(src, src_groups, only_version):
    """Yield (group, artifact, version, filename, abspath) for files in a Maven repo layout."""
    for dirpath, _dirs, files in os.walk(src):
        rel = os.path.relpath(dirpath, src).split(os.sep)
        if len(rel) < 3 or rel == ["."]:
            continue
        group, art, ver = ".".join(rel[:-2]), rel[-2], rel[-1]
        if group not in src_groups or (only_version and ver != only_version):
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
    items = list(discover(args.source, set(group_map), args.version))
    if not items:
        raise SystemExit("nothing to relocate under %s for groups %s" % (args.source, sorted(group_map)))
    known = {(g, a) for g, a, *_ in items}

    def map_gav(group, art, ver):
        if group not in group_map:
            return None
        if args.reverse and (group, art) not in known:  # original groupIds are shared with upstream: only touch our artifacts
            return None
        return group_map[group], version_map.get(ver, ver) if ver else ver

    if args.sign_key:
        if not shutil.which("gpg"):
            raise SystemExit("gpg not found")
    count = 0
    for group, art, ver, fname, path in items:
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
            with open(out, "w", encoding="utf-8", newline="") as fh:
                fh.write(new)
        elif fname.endswith(".module"):
            with open(path, encoding="utf-8") as fh:
                new = rewrite_module(fh.read(), map_gav)
            with open(out, "w", encoding="utf-8", newline="") as fh:
                fh.write(new)
        else:
            shutil.copyfile(path, out)  # byte-identical payload (jars, sources, javadoc, ...)
        write_checksums(out)
        if args.sign_key:
            gpg_sign(out, args.sign_key, args.gpg_home, args.gpg_passphrase_file)
        count += 1
    print("relocated %d files (%d artifacts) -> %s" % (count, len(known), args.dest))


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
    for gav in args.gav:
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
    r.add_argument("--version", help="only process this version")
    r.add_argument("--reverse", action="store_true")
    r.add_argument("--version-map", action="append", default=[], metavar="OLD=NEW")
    r.add_argument("--sign-key", help="GPG key id/fingerprint; writes .asc for every file")
    r.add_argument("--gpg-home")
    r.add_argument("--gpg-passphrase-file")
    r.set_defaults(fn=relocate)
    d = sub.add_parser("deploy")
    d.add_argument("--repo-dir", required=True)
    d.add_argument("--url", required=True, help="repository URL, e.g. https://nexus/repository/maven-releases")
    d.add_argument("--user")
    d.add_argument("--password")
    d.set_defaults(fn=deploy)
    f = sub.add_parser("fetch")
    f.add_argument("--repo", default="https://repo.maven.apache.org/maven2")
    f.add_argument("--gav", action="append", required=True, metavar="G:A:V")
    f.add_argument("--dest", required=True)
    f.set_defaults(fn=fetch)
    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
