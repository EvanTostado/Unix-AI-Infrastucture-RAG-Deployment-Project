#!/bin/bash
#error handling exit when command fails/undefined variables/pipefail
set -euo pipefail

#log into the startup process
exec > >(tee -a /var/log/linux-ai-startup.log) 2>&1
#tee takes input and sends it to the terminal and a file
echo "Starting Linux AI VM setup.."

export DEBIAN_FRONTEND=noninteractive

#install storage utilities first
apt-get update
apt-get install -y lvm2 curl

#GCP Metadata endpoint
METADATA_BASE="http://metadata.google.internal/computeMetadata/v1/instance/attributes"

#download and install the LVM setup script
curl -fsS \
	-H "Metadata-Flavor: Google" \
	"$METADATA_BASE/rag-lvm-script" \
	-o /tmp/setup-rag-lvm.sh


install -m 0750 \
	/tmp/setup-rag-lvm.sh \
	/usr/local/sbin/setup-rag-lvm.sh

#install the systemd service
curl -fsS \
	-H "Metadata-Flavor: Google" \
	"$METADATA_BASE/rag-lvm-unit" \
	-o /etc/systemd/system/rag-lvm-setup.service

#install docker's lvm dependency
mkdir -p /etc/systemd/system/docker.service.d

curl -fsS \
	-H "Metadata-Flavor: Google" \
	"$METADATA_BASE/docker-lvm-override" \
	-o /etc/systemd/system/docker.service.d/override.conf

#register the systemd configuration
systemctl daemon-reload
systemctl enable rag-lvm-setup.service

#wait for terraform's attached database disk
DISK="/dev/disk/by-id/google-rag-data"

echo "Waiting for database disk..."

for attempt in $(seq 1 60); do
	if [ -b "$DISK" ]; then
		break
	fi
	sleep 2
done

if [ ! -b "$DISK" ]; then
	echo "ERROR: Database disk did not become available."
	exit 1
fi

#verify and mount existing LVM storage
echo "Verifying database storage..."
systemctl start rag-lvm-setup.service

#install and start docker only after storage is ready
apt-get install -y docker.io
systemctl enable --now docker

docker --version
systemctl is-active docker

#initialize docker swarm if necessary
SWARM_STATE=$(docker info --format '{{.Swarm.LocalNodeState}}')

if [ "$SWARM_STATE" = "inactive" ]; then
	echo "Initializing docker swarm..."

	PRIVATE_IP=$(ip -4 -o addr show dev ens4 | awk '{print $4}' | cut -d/ -f1)

	if [ -z "$PRIVATE_IP" ]; then
		echo "ERROR: Could not determine the VM's private IP."
		exit 1
	fi

	docker swarm init --advertise-addr "$PRIVATE_IP"

elif [ "$SWARM_STATE" = "active" ]; then
	echo "Docker Swarm is already active"

else
	echo "ERROR: Unexpected Swarm state: $SWARM_STATE"
	exit 1
fi

#verify this node has manager privileges
MANGAER_STATUS=$(docker info --format '{{.Swarm.ControlAvailable}}')

if [ "$MANAGER_STATUS" != "true" ]; then
	echo "ERROR: This node is not a docker swarm manager."
	exit 1
fi

echo "Docker swarm manager verified."
#deploy initial swarm stack only if it does not already exist
if docker stack ls --format '{{.Name}}' | grep -Fxq "linux-ai"; then
	echo "Stack linux-ai already exists. Skipping deployment"

else
	echo "Retrieving initial Swarm stack configuration..."


	METADATA_BASE="http://metadata.google.internal/computeMetadata/v1/instance/attributes"


	curl -fsS \
		-H "Metadata-Flavor: Google" \
		"$METADATA_BASE/swarm-stack" \
		-o /opt/swarm-stack.yml

	echo "Deploying initial Docker swarm stack..."

	docker stack deploy \
		-c /opt/swarm-stack.yml \
		linux-ai

	echo "Initial Docker Swarm stack deployed"
fi
echo "Linux AI VM setup completed!"
