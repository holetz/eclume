set -euo pipefail
if [ -n "$(docker ps -aq --filter label=com.docker.compose.project=eclume-test)" ]; then echo BUSY; exit 75; fi
free -h
trap 'docker compose -p eclume-test -f deploy/docker-compose.test.yml down -v >/dev/null 2>&1; echo left $(docker ps -aq --filter label=com.docker.compose.project=eclume-test | wc -l)' EXIT
docker compose -p eclume-test -f deploy/docker-compose.test.yml up -d --wait 2>&1 | tail -3
export ECLUME_TEST_REQUIRE_SERVICES=1
UV="uvx --from uv>=0.11.25,<0.12 uv run"
timeout 500 $UV pytest "$@" 2>&1 | grep -vE "eclume_server.access" | tail -${TAIL:-400} || true
