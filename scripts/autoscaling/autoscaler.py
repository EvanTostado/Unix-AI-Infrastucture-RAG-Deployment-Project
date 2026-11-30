import json
import subprocess
import time
from pathlib import Path

SERVICE = "linux-ai_web"

MIN_REPLICAS = 3
MAX_REPLICAS = 6

SCALE_UP_CPU = 70.0
SCALE_DOWN_CPU = 30.0
COOLDOWN_SECONDS = 120

STATE_FILE = Path("/var/lib/linux-ai-autoscaler/last_scale")


def docker(*args):
    result = subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def get_replicas():
    return int(docker(
        "service", "inspect", SERVICE,
        "--format", "{{.Spec.Mode.Replicated.Replicas}}"
    ))


def get_average_cpu():
    output = docker("stats", "--no-stream", "--format", "{{json .}}")
    values = []

    for line in output.splitlines():
        container = json.loads(line)
        name = container["Name"]

        if name.startswith(SERVICE + "."):
            cpu = float(container["CPUPerc"].replace("%", ""))
            values.append(cpu)

    if not values:
        raise RuntimeError("No frontend containers found")

    return sum(values) / len(values), len(values)


def main():
    replicas = get_replicas()
    average_cpu, running = get_average_cpu()

    print(f"Service: {SERVICE}")
    print(f"Desired replicas: {replicas}")
    print(f"Running containers: {running}")
    print(f"Average CPU: {average_cpu:.2f}%")

    # Do not scale while tasks are starting or being replaced.
    if running != replicas:
        print("Scaling skipped: replicas are not yet stable")
        return

    now = time.time()

    if STATE_FILE.exists():
        last_scale = float(STATE_FILE.read_text())
        if now - last_scale < COOLDOWN_SECONDS:
            print("Scaling skipped: cooldown active")
            return

    desired = replicas

    if average_cpu > SCALE_UP_CPU and replicas < MAX_REPLICAS:
        desired = replicas + 1

    elif average_cpu < SCALE_DOWN_CPU and replicas > MIN_REPLICAS:
        desired = replicas - 1

    if desired == replicas:
        print("Decision: No scaling needed")
        return

    print(f"Scaling from {replicas} to {desired} replicas")

    docker("service", "scale", f"{SERVICE}={desired}")

    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(str(time.time()))

    print(f"Scaling command successful: {desired} replicas requested")


if __name__ == "__main__":
    main()
