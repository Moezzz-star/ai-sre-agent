"""Run the agent, ask for approval, apply the fix, then verify. Standard library only.

    python scripts/remediate.py inject    start a CPU fault
    python scripts/remediate.py           investigate and remediate
"""
import subprocess
import sys
import time

KUBECTL = ["kubectl", "--context", "kind-ai-sre", "-n", "ai-sre"]
INJECT = ("import urllib.request as u; u.urlopen(u.Request("
          "'http://localhost:8000/chaos/cpu?seconds=300', method='POST'))")


def kubectl(*args, capture=False):
    result = subprocess.run(KUBECTL + list(args), check=True, text=True,
                            encoding="utf-8", capture_output=capture)
    return result.stdout


def investigate():
    kubectl("delete", "job", "sre-agent", "--ignore-not-found")
    kubectl("apply", "-f", "infrastructure/agent.yaml")
    kubectl("wait", "--for=condition=complete", "job/sre-agent", "--timeout=300s")
    report = kubectl("logs", "job/sre-agent", capture=True)
    print(report.encode("ascii", "replace").decode())
    return report


def main():
    if "inject" in sys.argv[1:]:
        kubectl("exec", "deploy/demo-api", "--", "python", "-c", INJECT)
        print("CPU fault started. Wait 60 seconds, then run this script without 'inject'.")
        return
    if "PROPOSED_ACTION: restart" not in investigate():
        print("No action proposed.")
        return
    answer = input("Restart deployment demo-api in namespace ai-sre? Type yes to approve: ")
    if answer.strip().lower() != "yes":
        print("Rejected. Nothing was changed.")
        return
    kubectl("rollout", "restart", "deployment/demo-api")
    kubectl("rollout", "status", "deployment/demo-api", "--timeout=180s")
    print("Restarted. Waiting 90 seconds for fresh metrics...")
    time.sleep(90)
    after = investigate()
    if "CPU is within limits." in after and "(acceptable)" in after:
        print("VERIFIED: CPU is within limits and latency is acceptable.")
    else:
        print("NOT VERIFIED: check the report above.")


if __name__ == "__main__":
    main()
