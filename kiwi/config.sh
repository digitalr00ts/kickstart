#!/bin/bash
# Apply the base image security policy and remove build-time state.
set -euxo pipefail

# Refuse the known probing mount before KIWI recursively relabels this tree.
mounts=$(findmnt -rn -o TARGET)
if grep -Eq '^/var/lib/os-prober/mount(/|$)' <<< "$mounts"; then
  echo 'Refusing image configuration with a mounted os-prober filesystem.' >&2
  exit 1
fi
printf '\nGRUB_DISABLE_OS_PROBER=true\n' >> /etc/default/grub

passwd -l root
passwd -l admin

install -d -m 0755 /etc/ssh/sshd_config.d
cat > /etc/ssh/sshd_config.d/00-image.conf << 'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
PubkeyAuthentication yes
EOF

cat >> /etc/dnf/dnf.conf << 'EOF'
install_weak_deps=False
fastestmirror=True
repo_gpgcheck=True
timeout=10
max_parallel_downloads=8
EOF

rm -f /var/lib/systemd/random-seed /etc/machine-id && touch /etc/machine-id

systemctl enable sshd NetworkManager firewalld

[[ -f /etc/selinux/config ]] && sed -i 's/^SELINUX=.*/SELINUX=enforcing/' /etc/selinux/config

dnf clean all
truncate -c -s 0 /var/log/dnf*.log 2> /dev/null || true

rpm -qa | sort

rm -f /var/lib/rpm/__db* /root/build-post.log
journalctl --vacuum-time=1s || true
rm -rf /tmp/* /var/tmp/* || true
