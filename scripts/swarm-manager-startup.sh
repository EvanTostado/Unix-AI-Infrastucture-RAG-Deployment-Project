#!/bin/bash
#error handling exit when command fails/undefined variables/pipefail
set -euo pipefail

#log into the startup process
exec > >(tee -a /var/log/linux-ai-startup.log) 2>&1
#tee takes input and sends it to the terminal and a file
echo "Starting Linux AI VM setup..."

#Update packages and install Docker
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y docker.io lvm2


# Start Docker and enable it on boot
systemctl enable --now docker

#verify Docker is running
docker --version
systemctl is-active docker

#initialize docker swarm only when necessary
SWARM_STATE=$(docker info --format '{{.Swarm.LocalNodeState}}')

if [ "$SWARM_STATE" = "inactive" ]; then
	echo "Initializing Docker Swarm..."

	PRIVATE_IP=$(ip -4 -o addr show dev ens4 | awk '{print $4}' | cut -d/ -f1)

	docker swarm init --advertise-addr "$PRIVATE_IP"

elif [ "$SWARM_STATE" = "active" ]; then
	echo "Docker Swarm is already active."

else
	echo "ERROR: Unexpected Docker Swarm state: $SWARM_STATE"
	exit 1
fi

#verify this node is a Docker swarm manager
MANAGER_STATUS=$(docker info --format '{{.Swarm.ControlAvailable}}')

if [ "$MANAGER_STATUS" != "true" ]; then
	echo "ERROR: this node is not a Docker Swarm manager."
	exit 1
fi

echo "Docker Swarm manager verified."


#deploy the stack only if it does not already exist
if docker stack ls --format '{{.Name}}' | grep -Fxq "linux-ai"; then
	echo "Stack linux-ai already exists. Skipping deployment."
else
	echo "Retrieving stack configuration from GCP metadata..."


	METADATA_URL="http://metadata.google.internal/computeMetadata/v1/instance/attributes/swarm-stack"

	curl -fsS \
		-H "Metadata-Flavor: Google" \
		"$METADATA_URL" \
		-o /opt/swarm-stack.yml

	echo "Deploying Docker Swarm stack..."

	docker stack deploy \
		-c /opt/swarm-stack.yml \
		linux-ai

	echo "Docker Swarm stack deployed."
fi


echo "Docker Swarm setup verification complete."
echo "Linux AI VM setup complete!"
