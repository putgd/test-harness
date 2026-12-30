#!/bin/sh
# Starts the lab's SFTP server beside one desktop, in the same pod. It listens on localhost only and its keys and password are new.
# Three folders in memory, which the job mounts:
#   /server         host key, password and configuration; only this container has it
#   /client         what a server's admin gives a person: a key, a password and the host key's fingerprint; the desktop reads it
#   /srv/sftp       the served files; the desktop can look at them, but not change them. /srv/sftp/full has to be a 1 MB tmpfs of its own.
set -eu
umask 077
desktop=${DESKTOP_UID:-1000}
grep -q ' /srv/sftp/full tmpfs ' /proc/mounts || { echo 'sftp-beside: /srv/sftp/full is not a tmpfs, and it gets filled' >&2; exit 1; }
if [ ! -f /client/ready ]; then # it is there when the server was started again: the keys stay as they are
    chown root:root /server /client /srv/sftp
    chmod 0755 /server /client /srv/sftp
    mkdir -p /server/hostkeys
    rm -f /server/hostkeys/* /client/*
    ssh-keygen -q -t ed25519 -N '' -C '' -f /server/hostkeys/ssh_host_ed25519_key
    ssh-keygen -q -t ed25519 -N '' -C '' -f /client/id_ed25519
    mv /client/id_ed25519.pub /server/authorized_keys.putgd-key
    chmod 0644 /server/authorized_keys.putgd-key
    head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32 > /server/password
    cp /server/password /client/password
    ssh-keygen -lf /server/hostkeys/ssh_host_ed25519_key.pub | awk '{print "ED25519", $2}' > /client/fingerprint
    # The shared configuration, but one port on localhost and one host key.
    sed -e 's/^Port .*/Port 2222\nListenAddress 127.0.0.1/' -e '/^HostKey .*_rsa_key$/d' /etc/putgd-lab/sshd_config.sftp > /server/sshd_config.sftp
    chown "$desktop:$desktop" /client/*
    chmod 0400 /client/*
    : > /client/ready
    chmod 0444 /client/ready
fi
ln -sf /server/password /run/putgd-pw.password
exec /usr/local/bin/entrypoint sftp
