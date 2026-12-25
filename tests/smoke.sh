set -e
B=http://127.0.0.1:8000
curl -fsS $B/health; echo
curl -fsS $B/work; echo
curl -fsS -X POST "$B/chaos/cpu?seconds=3"; echo
curl -s -o /dev/null -w "second cpu fault: %{http_code}\n" -X POST "$B/chaos/cpu?seconds=3"
curl -s -o /dev/null -w "error fault: %{http_code}\n" $B/chaos/error
curl -fsS $B/metrics | grep '^http_requests_total'
