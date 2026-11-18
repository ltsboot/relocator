#!/usr/bin/env bash
# Copyright 2026 the ltsboot contributors.
# SPDX-License-Identifier: Apache-2.0
# End-to-end test (T-8.1), Docker only:
#   Central 5.3.39 -> (relocate --reverse) io.github.ltsboot.framework:5.3.39.1 -> (relocate) org.springframework:5.3.39.1
#   -> GPG-sign -> deploy to a throwaway Nexus 3 -> Maven app (JDK 8) resolves ONLY from that Nexus and loads a context.
# Everything it creates (containers, network, volumes, work dir) is removed on exit.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
ROOT="${LTS_ROOT:-$(cd "$HERE/../.." && pwd)}"
NET=lts-relocator-net; NEXUS=lts-nexus; M2VOL=lts-relocator-m2; NEXUS_VOL=lts-relocator-nexus-data
NEXUS_IMAGE="${NEXUS_IMAGE:-sonatype/nexus3:3.70.4}"
export LTS_RELOCATOR_WORK="$HERE/work"
GAVS=(org.springframework:spring-jcl:5.3.39 org.springframework:spring-core:5.3.39 org.springframework:spring-beans:5.3.39
      org.springframework:spring-aop:5.3.39 org.springframework:spring-expression:5.3.39 org.springframework:spring-context:5.3.39
      org.springframework:spring-framework-bom:5.3.39)
GA=(); for g in "${GAVS[@]}"; do GA+=(--gav "$g"); done
R() { "$HERE/relocator.sh" "$@"; }
cleanup() {
  set +e
  docker rm -f "$NEXUS" >/dev/null 2>&1; docker network rm "$NET" >/dev/null 2>&1
  docker volume rm "$M2VOL" "$NEXUS_VOL" >/dev/null 2>&1
  docker run --rm --entrypoint rm -v "$HERE/work":/w lts-relocator:local -rf /w/central /w/ltsboot /w/relocated 2>/dev/null
  rmdir "$HERE/work" 2>/dev/null; echo "== cleanup done"
}
trap cleanup EXIT
rm -rf "$HERE/work"; mkdir -p "$HERE/work"

echo "== 1. start Nexus ($NEXUS_IMAGE) on user-defined network"
docker network create "$NET" >/dev/null
docker volume create "$NEXUS_VOL" >/dev/null
docker run -d --name "$NEXUS" --network "$NET" --memory=3g --cpus=2 -p 127.0.0.1:18081:8081 \
  -v "$NEXUS_VOL":/nexus-data -e NEXUS_SECURITY_RANDOMPASSWORD=false \
  -e INSTALL4J_ADD_VM_PARAMS="-Xms512m -Xmx1200m -XX:MaxDirectMemorySize=1g" "$NEXUS_IMAGE" >/dev/null
for i in $(seq 1 90); do
  curl -sf -o /dev/null http://127.0.0.1:18081/service/rest/v1/status/writable && break; sleep 5
done
curl -sf -u admin:admin123 http://127.0.0.1:18081/service/rest/v1/repositories | python3 -c \
  'import json,sys; [print("   repo:",r["name"],r["type"],r["format"]) for r in json.load(sys.stdin)]'

echo "== 2. fetch real Central artifacts (5.3.39)"
R fetch "${GA[@]}" --dest /work/central
echo "== 3. synthesize input: relocate --reverse -> io.github.ltsboot.framework:5.3.39.1"
R relocate --reverse --source /work/central --dest /work/ltsboot --version-map 5.3.39=5.3.39.1
echo "== 4. throwaway GPG key + forward relocation (+ signing)"
# keygen + relocate + verify in ONE container: the gpg home must live in the container FS (agent sockets do not work on bind mounts)
R --entrypoint bash -c '
  set -e; export GNUPGHOME=/tmp/gnupg; mkdir -p $GNUPGHOME && chmod 700 $GNUPGHOME; echo throwaway-pass > /tmp/pass
  gpg --batch --pinentry-mode loopback --passphrase-file /tmp/pass \
      --quick-generate-key "lts-relocator test <test@example.invalid>" rsa2048 sign never 2>&1 | tail -1
  python3 -I /opt/lts-relocator/lts_relocator.py relocate --source /work/ltsboot --dest /work/relocated --version 5.3.39.1 \
      --sign-key "lts-relocator test" --gpg-home $GNUPGHOME --gpg-passphrase-file /tmp/pass
  cd /work/relocated; n=0; t=0
  for f in $(find . -name "*.asc"); do t=$((t+1)); gpg --verify $f ${f%.asc} 2>&1 | grep -q "Good signature" && n=$((n+1)); done
  echo "   good signatures: $n of $t"; [ "$n" = "$t" ]'
echo "== 5. deploy to Nexus maven-releases"
LTS_DEPLOY_USER=admin LTS_DEPLOY_PASSWORD=admin123 R --network "$NET" deploy --repo-dir /work/relocated \
  --url http://$NEXUS:8081/repository/maven-releases

echo "== 6. checksum comparison: Central original vs relocated vs downloaded back from Nexus"
fail=0
for g in "${GAVS[@]}"; do
  IFS=: read -r grp art ver <<<"$g"; nv=$ver.1
  d=${grp//.//}/$art
  for suffix in .jar -sources.jar; do
    orig="$HERE/work/central/$d/$ver/$art-$ver$suffix.sha1"; [[ -f $orig ]] || continue
    o=$(awk '{print $1}' "$orig")
    rel=$(cat "$HERE/work/relocated/$d/$nv/$art-$nv$suffix.sha1")
    nx=$(curl -sf -u admin:admin123 "http://127.0.0.1:18081/repository/maven-releases/$d/$nv/$art-$nv$suffix" | shasum -a 1 | awk '{print $1}')
    st=OK; [[ $o == "$rel" && $o == "$nx" ]] || { st=MISMATCH; fail=1; }
    printf '   %-8s %s-%s%s sha1=%s\n' "$st" "$art" "$nv" "$suffix" "$o"
  done
done
[[ $fail == 0 ]] || { echo "CHECKSUM MISMATCH"; exit 1; }
echo "   no io.github.ltsboot left in relocated POMs: $(grep -rl 'io.github.ltsboot' "$HERE/work/relocated" --include=*.pom | wc -l) file(s) match (expected 0)"
echo "   spring-context POM: original vs relocated"
diff "$HERE/work/central/org/springframework/spring-context/5.3.39/spring-context-5.3.39.pom" \
     "$HERE/work/relocated/org/springframework/spring-context/5.3.39.1/spring-context-5.3.39.1.pom" || true

echo "== 7. Maven app on JDK 8, resolving ONLY from Nexus"
docker volume create "$M2VOL" >/dev/null
docker run --rm --network "$NET" --memory=2g --cpus=2 -v "$HERE/it":/app -w /app -v "$M2VOL":/root/.m2/repository \
  maven:3.9-eclipse-temurin-8 mvn -B -s settings.xml -Dmaven.repo.local=/root/.m2/repository -Dmaven.test.skip=false clean test
echo "== dependency tree (from Nexus)"
docker run --rm --network "$NET" --memory=2g -v "$HERE/it":/app -w /app -v "$M2VOL":/root/.m2/repository \
  maven:3.9-eclipse-temurin-8 mvn -B -ntp -s settings.xml -Dmaven.repo.local=/root/.m2/repository dependency:tree | grep -E 'springframework|BUILD'
echo "== IT PASSED"
