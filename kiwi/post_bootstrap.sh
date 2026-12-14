#!/bin/bash
# Seed GRUB's preserved cng config before system-package transaction scripts run.
set -euo pipefail

install -d -m 0755 /etc/default
printf '\nGRUB_DISABLE_OS_PROBER=true\n' >> /etc/default/grub
