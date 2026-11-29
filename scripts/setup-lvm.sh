#!/bin/bash
set -euo pipefail

DISK="/dev/disk/by-id/google-rag-data"
VG_NAME="rag_vg"
LV_NAME="rag_lv"
LV_PATH="/dev/$VG_NAME/$LV_NAME"
MOUNT_POINT="/mnt/rag_lvm"
INITIALIZE=false

#Initialization requires explicit authorization
case "${1:-}" in
	"")
	  ;;
	"--initialize")
	  INITIALIZE=true
	  ;;
	*)
	  echo "Usage: $0 [--initialize]"
	  exit 1
	  ;;
esac

#require root privileges
if [ "$(id -u)" -ne 0 ]; then
	echo "ERROR: Run this script as root."
	exit 1
fi

echo "Starting RAG LVM storage setup..."

#verify the dedicated GCP disk
if [ ! -b "$DISK" ]; then
	echo "ERROR: Database disk not found: $DISK"
	exit 1
fi

RESOLVED_DISK=$(readlink -f "$DISK")
ROOT_SOURCE=$(findmnt -n -o SOURCE /)
ROOT_DISK=$(lsblk -spno NAME "$ROOT_SOURCE" | tail -n 1)

if [ -z "$ROOT_DISK" ] || [ "$RESOLVED_DISK" = "$ROOT_DISK" ]; then
	echo "ERROR: Cannot safely distinguish database disk from root disk."
	exit 1
fi

if [ "$(lsblk -dn -o TYPE "$DISK")" != "disk" ]; then
	echo "ERROR: Target is not a whole disk."
	exit 1
fi

echo "Target disk: $RESOLVED_DISK"

#Determine whether the disk is already an LVM physical volume
if pvs "$DISK" >/dev/null 2>&1; then
	EXISTING_VG=$(pvs --noheadings -o vg_name "$DISK" | xargs)

	if [ "$EXISTING_VG" != "$VG_NAME" ]; then
		echo "ERROR: Disk is not assigned to expected VG $VG_NAME."
		exit 1
	fi

	echo "Existing LVM physical volume verified."

else
	echo "No recognized LVM physical volume found."

	#never initialize without explicit authorization
	if [ "$INITIALIZE" != true ]; then
		echo "Initialization requires --initialize."
		exit 1
	fi

	#refuse disks with existing signatures
	SIGNATURES=$(wipefs --no-act --no-headings "$DISK")

	if [ -n "$SIGNATURES" ]; then
		echo "ERROR: Existing disk signatures detected."
		exit 1

	fi

	#refuse disks with partitions or mapped child devices
	if lsblk -nr -o TYPE "$DISK" | grep -qv '^disk$'; then
		echo "ERROR: Disk has child devices."
		exit 1

	fi

	#refuse mounted devices
	if findmnt -rn -S "$DISK" >/dev/null; then
		echo "ERROR: Disk is mounted."
		exit 1
	fi

	#refuse conflicts with an existing volume group
	if vgs "$VG_NAME" >/dev/null 2>&1; then
		echo "ERROR: Volume group name already exists."
		exit 1
	fi

	echo "Initialization empy LVM disk..."

	pvcreate "$DISK"
	vgcreate "$VG_NAME" "$DISK"
	lvcreate -n "$LV_NAME" -l 100%FREE "$VG_NAME"

	echo "Creating ext4 filesystem..."
	mkfs.ext4 "$LV_PATH"

fi

#verify the expected logical volume exists
if ! lvs "$VG_NAME/$LV_NAME" >/dev/null 2>&1; then
	echo "ERROR; Expected logical volume does not exist."
	exit 1
fi

#never format an existing logical volume
FS_TYPE=$(blkid -s TYPE -o value "$LV_PATH" || true)

if [ "$FS_TYPE" != "ext4" ]; then
	echo "ERROR: Expected ext4 filesystem, found: ${FS_TYPE:-none}"
	exit 1
fi

UUID=$(blkid -s UUID -o value "$LV_PATH")

if [ -z "$UUID" ]; then
	echo "ERROR: Filesystem UUID not found."
	exit 1
fi

#prevent mounting over an existing nonempty directory
if ! mountpoint -q "$MOUNT_POINT"; then
	if [ -d "$MOUNT_POINT" ] &&
	   [ -n "$(ls -A "$MOUNT_POINT")" ]; then
	    echo "ERROR: Mount directory contains files but is not mounted."
	    exit 1
	fi
fi


mkdir -p "$MOUNT_POINT"

#Check for conflicting fstab entries
mapfile -t FSTAB_SOURCES < <(
	awk -v mp="$MOUNT_POINT" \
		'$1 !~ /^#/ && $2 == mp {print $1}' /etc/fstab
)

if [ "${#FSTAB_SOURCES[@]}" -gt 1 ]; then
	echo "ERROR: Multiple fstab entries for $MOUNT_POINT."
	exit 1
elif [ "${#FSTAB_SOURCES[@]}" -eq 1 ]; then
	if [ "${FSTAB_SOURCES[0]}" != "UUID=$UUID" ]; then
		echo "ERROR: Conflicting fstab mount source."
		exit 1
	fi
else
	echo "Adding persistent mount to /etc/fstab..."
	cp /etc/fstab "/etc/fstab.backup.$(date +%s)"
	echo "UUID=$UUID $MOUNT_POINT ext4 defaults,nofail 0 2" >> /etc/fstab
fi

#mount only if not already mounted
if mountpoint -q "$MOUNT_POINT"; then
	echo "Storage is already mounted."
else
	echo "Mounting database storage..."
	mount "$MOUNT_POINT"
fi

#confirm the correct logical volume is mounted
MOUNT_SOURCE=$(findmnt -n -o SOURCE -M "$MOUNT_POINT")

if [ "$(readlink -f "$MOUNT_SOURCE")" != "$(readlink -f "$LV_PATH")" ]; then
	echo "ERROR: Unexpected filesystem mounted at $MOUNT_POINT."
	exit 1
fi

mkdir -p "$MOUNT_POINT/postgres_data"

echo "LVM storage ready."
echo "Database directory: $MOUNT_POINT/postgres_data"
