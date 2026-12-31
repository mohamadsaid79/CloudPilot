#!/bin/bash
set -euo pipefail
test "${SUDO_USER:-}" = moshelmy
test -r /etc/haproxy/cloudpilot.cfg
test -x /usr/sbin/haproxy
ssh-keygen -lf cloudpilot-pools.pub >/dev/null
pub=$(awk 'NR==1 && $1=="ssh-ed25519" {print $2}' cloudpilot-pools.pub)
[[ "$pub" =~ ^[A-Za-z0-9+/=]+$ ]]
dir=/etc/cloudpilot-pools
install -d -m 0750 -o root -g haproxy "$dir"
install -o root -g root -m 0644 site_deploy.py /usr/local/lib/cloudpilot_site_deploy.py
install -o root -g root -m 0644 site_catalog.json /usr/local/lib/cloudpilot_site_catalog.json
install -o root -g root -m 0755 pool_agent.py /usr/local/sbin/cloudpilot-pools
/usr/bin/python3 -I /usr/local/sbin/cloudpilot-pools --init
/usr/sbin/haproxy -c -f "$dir/pools.cfg"
cat >/etc/systemd/system/cloudpilot-pools.service <<'UNIT'
[Unit]
Description=CloudPilot managed pools
Wants=network-online.target
After=network-online.target cloudpilot-network.service
[Service]
Type=notify
User=haproxy
Group=haproxy
RuntimeDirectory=cloudpilot-pools
RuntimeDirectoryMode=0700
ExecStart=/usr/sbin/haproxy -Ws -f /etc/cloudpilot-pools/pools.cfg
ExecReload=/usr/sbin/haproxy -c -f /etc/cloudpilot-pools/pools.cfg
ExecReload=/bin/kill -USR2 $MAINPID
KillMode=mixed
Restart=on-failure
RestartSec=5
PrivateTmp=true
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now cloudpilot-pools
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
echo 'moshelmy ALL=(root) NOPASSWD: /usr/bin/python3 -I /usr/local/sbin/cloudpilot-pools' >"$tmp"
visudo -cf "$tmp"
install -m 0440 "$tmp" /etc/sudoers.d/cloudpilot-pools
# Write as moshelmy to avoid following user-controlled paths as root.
line="restrict,command=\"/usr/bin/sudo -n /usr/bin/python3 -I /usr/local/sbin/cloudpilot-pools\" ssh-ed25519 $pub cloudpilot-pools"
sudo -u moshelmy -H /bin/bash -ec '
umask 077
mkdir -p ~/.ssh
touch ~/.ssh/authorized_keys
grep -Fqx "$1" ~/.ssh/authorized_keys || printf "\n%s\n" "$1" >> ~/.ssh/authorized_keys
' bash "$line"
echo 'Managed service ready. Original listener unchanged.'
